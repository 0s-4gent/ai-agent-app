"""AuraAI FastAPI application: auth, chat, plugins, agents, voice calls, and PWA."""
import asyncio
import json
import re
import time

import httpx
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, db
from . import plugins as plugin_service
from .agent import core
from .llm import LLMClient
from .providers import ProviderError, ProviderUnavailable
from .settings_utils import merge_preserving_secrets, public_settings
from .security import (DEMO_USER, decode_oauth_state, decode_session, get_current_user,
                       get_current_user_or_401, make_oauth_state, make_session_token,
                       random_id)

FRONTEND_DIR = config.FRONTEND_DIR
app = FastAPI(title=config.APP_NAME, version=config.APP_VERSION)
db.init_db()


class ChatRequest(BaseModel):
    message: str
    conversation_id: str | None = None
    provider: str | None = None
    task: str | None = None


class ConversationRequest(BaseModel):
    title: str | None = None


class AgentRequest(BaseModel):
    name: str = "Custom agent"
    kind: str = "model"
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    enabled: bool = True


class ProviderRequest(BaseModel):
    name: str = ""
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    enabled: bool = True
    anonymous: bool = False
    allow_no_key: bool = True
    supports_tools: bool = True
    clear_api_key: bool = False


class PluginConnectRequest(BaseModel):
    url: str = ""
    api_key: str = ""


class SettingsRequest(BaseModel):
    payload: dict


class SkillRequest(BaseModel):
    name: str
    content: str


class SelfModifyRequest(BaseModel):
    kind: str
    name: str = ""
    value: str = ""


class CallRequest(BaseModel):
    reason: str = ""


class CodePatchRequest(BaseModel):
    path: str
    diff: str
    summary: str = ""


class TTSRequest(BaseModel):
    text: str
    voice: str = ""


def set_session(response, user: dict):
    response.set_cookie(
        "session", make_session_token(user), max_age=config.SESSION_MAX_AGE,
        httponly=True, samesite="lax", secure=config.PUBLIC_BASE_URL.startswith("https"),
        path="/",
    )


def public_user(user: dict) -> dict:
    return {key: user.get(key, "") for key in ("id", "email", "name", "picture")}


def owned_conversation(user_id: str, conversation_id: str):
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM conversations WHERE id=? AND user_id=?",
                           (conversation_id, user_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return row


def create_conversation(user_id: str, title: str = "New conversation") -> str:
    conversation_id = random_id("conv")
    with db.connect() as conn:
        conn.execute("INSERT INTO conversations (id,user_id,title) VALUES (?,?,?)",
                     (conversation_id, user_id, title[:120]))
    return conversation_id


def add_message(user_id: str, conversation_id: str, role: str, content: str):
    with db.connect() as conn:
        conn.execute("INSERT INTO messages (conv_id,user_id,role,content) VALUES (?,?,?,?)",
                     (conversation_id, user_id, role, content))


def conversation_history(user_id: str, conversation_id: str) -> list[dict]:
    owned_conversation(user_id, conversation_id)
    with db.connect() as conn:
        rows = conn.execute("SELECT role,content FROM messages WHERE conv_id=? AND user_id=? ORDER BY id",
                            (conversation_id, user_id)).fetchall()
    return [{"role": row["role"], "content": row["content"]} for row in rows
            if row["role"] in {"user", "assistant"}]


@app.get("/api/health")
def health():
    """Cheap liveness/readiness probe used by every host and by failover checks.

    It deliberately does no network or database work, so a free instance that is
    cold-starting answers as soon as the process is up.
    """
    return {"ok": True, "app": config.APP_NAME, "version": config.APP_VERSION,
            "database": str(config.DB_PATH), "real_provider_routing": config.FREE_ROUTING_ENABLED,
            "offline_demo": config.OFFLINE_DEMO, "platform": config.PLATFORM,
            "deploy_role": config.DEPLOY_ROLE or "unlabelled",
            "public_base_url": config.PUBLIC_BASE_URL,
            "android_assetlinks": bool(
                config.ANDROID_ASSETLINKS_JSON
                or (config.ANDROID_PACKAGE_NAME and config.ANDROID_SHA256_CERT_FINGERPRINT))}


def _android_fingerprints(raw: str) -> list[str]:
    """Normalise SHA-256 signing fingerprints to the colon-separated upper-case form."""
    fingerprints = []
    for item in re.split(r"[\s,]+", raw):
        cleaned = item.strip().upper()
        if not cleaned:
            continue
        hex_digits = re.sub(r"[^0-9A-F]", "", cleaned)
        if len(hex_digits) != 64:
            raise HTTPException(
                status_code=500,
                detail="ANDROID_SHA256_CERT_FINGERPRINT must contain 64 hex characters per fingerprint.")
        fingerprints.append(":".join(hex_digits[i:i + 2] for i in range(0, 64, 2)))
    return fingerprints


@app.get("/.well-known/assetlinks.json")
def android_asset_links():
    """Digital Asset Links for the Android Trusted Web Activity wrapper.

    A TWA only opens without a browser address bar when the app's package name and
    signing-certificate fingerprint are published here. Nothing private is
    exposed: the fingerprint is already public in the APK signature.
    """
    headers = {"Cache-Control": "public, max-age=3600"}
    if config.ANDROID_ASSETLINKS_JSON:
        try:
            payload = json.loads(config.ANDROID_ASSETLINKS_JSON)
        except ValueError as exc:
            raise HTTPException(status_code=500,
                                detail="ANDROID_ASSETLINKS_JSON is not valid JSON.") from exc
        return JSONResponse(payload, headers=headers)
    if not config.ANDROID_PACKAGE_NAME or not config.ANDROID_SHA256_CERT_FINGERPRINT:
        raise HTTPException(status_code=404, detail="Android app links are not configured.")
    return JSONResponse([{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {
            "namespace": "android_app",
            "package_name": config.ANDROID_PACKAGE_NAME,
            "sha256_cert_fingerprints": _android_fingerprints(config.ANDROID_SHA256_CERT_FINGERPRINT),
        },
    }], headers=headers)


@app.get("/api/config")
def public_config():
    return {"app_name": config.APP_NAME, "google_login_configured": bool(config.GOOGLE_CLIENT_ID),
            "demo_login": config.ENABLE_DEV_LOGIN, "browser_voice": True,
            "server_tts": bool(config.TTS_BASE_URL), "public_base_url": config.PUBLIC_BASE_URL}


# ---------- Authentication ----------
@app.post("/api/auth/demo")
def demo_login():
    if not config.ENABLE_DEV_LOGIN:
        raise HTTPException(status_code=403, detail="Demo login is disabled.")
    from fastapi.responses import JSONResponse
    response = JSONResponse({"user": public_user(DEMO_USER)})
    set_session(response, DEMO_USER)
    return response


@app.get("/api/auth/google/url")
def google_login_url():
    if not config.GOOGLE_CLIENT_ID or not config.GOOGLE_CLIENT_SECRET:
        raise HTTPException(status_code=400, detail="Add Google OAuth client credentials to the server .env file.")
    state = make_oauth_state("login", purpose="login")
    url = plugin_service.google_oauth_url(
        config.GOOGLE_CLIENT_ID, config.GOOGLE_REDIRECT_URI, "openid email profile", state)
    return {"url": url}


@app.get("/api/auth/google/login")
def google_login_redirect():
    if not config.GOOGLE_CLIENT_ID or not config.GOOGLE_CLIENT_SECRET:
        raise HTTPException(status_code=400, detail="Google sign-in is not configured.")
    state = make_oauth_state("login", purpose="login")
    url = plugin_service.google_oauth_url(
        config.GOOGLE_CLIENT_ID, config.GOOGLE_REDIRECT_URI, "openid email profile", state)
    return RedirectResponse(url)


@app.get("/api/auth/google/callback")
async def google_callback(code: str = "", state: str = "", error: str = ""):
    if error:
        raise HTTPException(status_code=400, detail=error)
    try:
        payload = decode_oauth_state(state)
        if payload.get("purpose") != "login":
            raise ValueError("Wrong OAuth flow")
        async with httpx.AsyncClient(timeout=45) as client:
            token_response = await client.post("https://oauth2.googleapis.com/token", data={
                "code": code, "client_id": config.GOOGLE_CLIENT_ID,
                "client_secret": config.GOOGLE_CLIENT_SECRET,
                "redirect_uri": config.GOOGLE_REDIRECT_URI, "grant_type": "authorization_code"})
            token_response.raise_for_status()
            token = token_response.json()
            info_response = await client.get("https://openidconnect.googleapis.com/v1/userinfo",
                                             headers={"Authorization": f"Bearer {token['access_token']}"})
            info_response.raise_for_status()
            info = info_response.json()
        email = info.get("email", "").lower()
        if not email:
            raise ValueError("Google did not return an email address")
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if row:
                user = dict(row)
            else:
                user = {"id": random_id("user"), "email": email, "name": info.get("name", email),
                        "picture": info.get("picture", "")}
                conn.execute("INSERT INTO users (id,email,name,picture) VALUES (?,?,?,?)",
                             (user["id"], user["email"], user["name"], user["picture"]))
        response = RedirectResponse("/", status_code=302)
        set_session(response, user)
        return response
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Google sign-in failed: {str(exc)[:300]}") from exc


@app.get("/api/auth/me")
def me(request: Request):
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Not signed in")
    return public_user(user)


@app.post("/api/auth/logout")
def logout():
    from fastapi.responses import JSONResponse
    response = JSONResponse({"ok": True})
    response.delete_cookie("session", path="/")
    return response


# ---------- Conversations and chat ----------
@app.get("/api/conversations")
def conversations(request: Request):
    user = get_current_user_or_401(request)
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM conversations WHERE user_id=? ORDER BY created_at DESC LIMIT 100",
                            (user["id"],)).fetchall()
    return [dict(row) for row in rows]


@app.post("/api/conversations", status_code=201)
def new_conversation(request: Request, body: ConversationRequest | None = None):
    user = get_current_user_or_401(request)
    title = (body.title if body else None) or "New conversation"
    return {"conversation_id": create_conversation(user["id"], title), "title": title}


@app.get("/api/conversations/{conversation_id}/messages")
def messages(conversation_id: str, request: Request):
    user = get_current_user_or_401(request)
    owned_conversation(user["id"], conversation_id)
    with db.connect() as conn:
        rows = conn.execute("SELECT id,role,content,ts FROM messages WHERE conv_id=? AND user_id=? ORDER BY id",
                            (conversation_id, user["id"])).fetchall()
    return [dict(row) for row in rows]


async def prepare_chat(request: Request, body: ChatRequest):
    user = get_current_user_or_401(request)
    message = body.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")
    if len(message) > config.MAX_MESSAGE_CHARS:
        raise HTTPException(status_code=400, detail="Message is too long.")
    conversation_id = body.conversation_id or create_conversation(user["id"], message[:60])
    owned_conversation(user["id"], conversation_id)
    add_message(user["id"], conversation_id, "user", message)
    options = {"provider": body.provider, "task": body.task}
    return user, conversation_id, conversation_history(user["id"], conversation_id), options


@app.post("/api/chat")
async def chat(body: ChatRequest, request: Request):
    user, conversation_id, history, options = await prepare_chat(request, body)
    result = {}
    try:
        result = await core.run_chat(user["id"], conversation_id, history, **options)
        reply = result.get("message") or "I could not generate a response."
    except Exception as exc:
        reply = f"I hit a temporary error: {str(exc)[:300]}"
    add_message(user["id"], conversation_id, "assistant", reply)
    return {"conversation_id": conversation_id, "message": reply, "reply": reply,
            "provider": result.get("provider"), "provider_name": result.get("provider_name"),
            "route": result.get("route"), "code_patches": result.get("code_patches", [])}


@app.post("/api/chat/stream")
async def chat_stream(body: ChatRequest, request: Request):
    user, conversation_id, history, options = await prepare_chat(request, body)

    async def generate():
        full_text = ""
        try:
            async for event in core.chat_stream(user["id"], conversation_id, history, **options):
                if event.get("type") == "token":
                    full_text += event.get("content", "")
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            add_message(user["id"], conversation_id, "assistant", full_text)
        except Exception as exc:
            error = f"I hit a temporary error: {str(exc)[:300]}"
            add_message(user["id"], conversation_id, "assistant", error)
            yield f"data: {json.dumps({'type': 'error', 'content': error})}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------- Plugins ----------
@app.get("/api/plugins")
def list_plugins(request: Request):
    user = get_current_user_or_401(request)
    rows = db.list_plugins(user["id"])
    result = []
    for spec in plugin_service.list_specs():
        row = rows.get(spec.key, {})
        result.append({"key": spec.key, "name": spec.name, "description": spec.description,
                       "icon": spec.icon, "enabled": bool(row.get("enabled")),
                       "account": row.get("account", ""),
                       "oauth_configured": spec.provider == "supabase" or bool(plugin_service.oauth_client(spec.key).get("client_id"))})
    return result


@app.post("/api/plugins/{key}/connect")
async def connect_plugin(key: str, request: Request, body: PluginConnectRequest | None = None):
    user = get_current_user_or_401(request)
    spec = plugin_service.get_spec(key)
    if not spec:
        raise HTTPException(status_code=404, detail="Unknown plugin")
    if spec.provider == "supabase":
        if not body or not body.url.startswith("https://") or not body.api_key:
            raise HTTPException(status_code=400, detail="Enter your Supabase project URL and anon/service key.")
        db.put_plugin(user["id"], key, True, {"url": body.url, "api_key": body.api_key}, body.url)
        return {"ok": True, "connected": True}
    try:
        state = make_oauth_state(user["id"], key, "plugin")
        return {"url": plugin_service.oauth_url(key, state)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/plugins/{key}/disconnect")
def disconnect_plugin(key: str, request: Request):
    user = get_current_user_or_401(request)
    if not plugin_service.get_spec(key):
        raise HTTPException(status_code=404, detail="Unknown plugin")
    db.put_plugin(user["id"], key, False, {}, "")
    return {"ok": True}


@app.post("/api/plugins/confirmations/{confirmation_id}/approve")
async def approve_plugin_confirmation(confirmation_id: str, request: Request):
    user = get_current_user_or_401(request)
    result = await core.approve_plugin_write(user["id"], confirmation_id)
    if result.get("error") and result.get("error") == "Confirmation request not found.":
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@app.post("/api/plugins/confirmations/{confirmation_id}/decline")
async def decline_plugin_confirmation(confirmation_id: str, request: Request):
    user = get_current_user_or_401(request)
    result = await core.decline_plugin_write(user["id"], confirmation_id)
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.get("/api/plugins/oauth/callback")
async def plugin_oauth_callback(code: str = "", state: str = "", error: str = ""):
    if error:
        return RedirectResponse(f"/?tab=plugins&error={error}", status_code=302)
    try:
        payload = decode_oauth_state(state)
        if payload.get("purpose") != "plugin":
            raise ValueError("Wrong OAuth flow")
        key = payload.get("plugin", "")
        credentials, account = await plugin_service.exchange_code(key, code)
        db.put_plugin(payload["sub"], key, True, credentials, account)
        return RedirectResponse(f"/?tab=plugins&connected={key}", status_code=302)
    except Exception as exc:
        return RedirectResponse(f"/?tab=plugins&error={str(exc)[:200]}", status_code=302)


# ---------- Model providers and smart routing ----------
@app.get("/api/providers")
def provider_status(request: Request):
    user = get_current_user_or_401(request)
    return LLMClient(user["id"]).router.public_status()


@app.put("/api/providers/{key}")
def update_provider(key: str, body: ProviderRequest, request: Request):
    user = get_current_user_or_401(request)
    settings = db.get_settings(user["id"])
    providers = settings.setdefault("providers", {})
    old = providers.get(key, {}) if isinstance(providers.get(key), dict) else {}
    effective = next((p for p in LLMClient(user["id"]).router.providers if p.key == key), None)
    data = body.model_dump()
    clear_key = data.pop("clear_api_key", False)
    if not data.get("api_key") and not clear_key:
        if "api_key" in old:
            data["api_key"] = old.get("api_key", "")
        elif effective and effective.api_key:
            # Keep the effective environment/default credential server-side;
            # the browser still receives only a redacted has_api_key flag.
            data["api_key"] = effective.api_key
        else:
            data["api_key"] = ""
    if clear_key:
        data["api_key"] = ""
        data["clear_api_key"] = True
    data["name"] = data.get("name") or old.get("name") or key
    providers[key] = {**old, **data}
    providers[key].pop("clear_api_key", None)
    db.put_settings(user["id"], settings)
    return {"ok": True, "provider": public_settings(providers[key])}


@app.post("/api/providers/{key}/test")
async def test_provider(key: str, request: Request):
    user = get_current_user_or_401(request)
    router = LLMClient(user["id"]).router
    provider = next((p for p in router.providers if p.key == key), None)
    if not provider or not provider.enabled or not provider.configured:
        raise HTTPException(status_code=400, detail="Enable and configure this provider first.")
    try:
        result = await router.request(provider, [{"role": "user", "content": "Reply with exactly: AURA_READY"}], tools=None)
        text = result.get("choices", [{}])[0].get("message", {}).get("content", "")
        return {"ok": True, "provider": key, "response": text or "Provider returned a response."}
    except ProviderError as exc:
        if exc.retry_after:
            router.cooldowns[provider.key] = time.time() + min(max(exc.retry_after, 1), 3600)
        elif exc.status in {401, 402, 403, 429}:
            router.cooldowns[provider.key] = time.time() + 300
        elif exc.status and exc.status >= 500:
            router.cooldowns[provider.key] = time.time() + 60
        elif exc.retryable:
            router.cooldowns[provider.key] = time.time() + 30
        raise HTTPException(status_code=502, detail=f"{provider.name}: {exc.message[:300]}") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"{provider.name}: {str(exc)[:300]}") from exc


# ---------- Sub-agents and settings ----------
@app.get("/api/agents")
def agents(request: Request):
    user = get_current_user_or_401(request)
    rows = db.list_agents(user["id"])
    for row in rows:
        row["has_api_key"] = bool(row.pop("api_key", ""))
    return rows


@app.post("/api/agents", status_code=201)
def create_agent(body: AgentRequest, request: Request):
    user = get_current_user_or_401(request)
    agent_id = random_id("agent")
    data = body.model_dump()
    db.add_agent(user["id"], agent_id, data)
    return {"id": agent_id, **{k: v for k, v in data.items() if k != "api_key"}, "has_api_key": bool(data.get("api_key"))}


@app.put("/api/agents/{agent_id}")
def update_agent(agent_id: str, body: AgentRequest, request: Request):
    user = get_current_user_or_401(request)
    db.save_agent(user["id"], agent_id, body.model_dump())
    return {"ok": True}


@app.delete("/api/agents/{agent_id}")
def remove_agent(agent_id: str, request: Request):
    user = get_current_user_or_401(request)
    db.delete_agent(user["id"], agent_id)
    return {"ok": True}


@app.get("/api/settings")
def get_settings(request: Request):
    user = get_current_user_or_401(request)
    return {"settings": public_settings(db.get_settings(user["id"])), "profile": core.load_profile(user["id"])}


@app.put("/api/settings")
def put_settings(body: SettingsRequest, request: Request):
    user = get_current_user_or_401(request)
    if not isinstance(body.payload, dict):
        raise HTTPException(status_code=400, detail="Settings payload must be an object.")
    existing = db.get_settings(user["id"])
    merged = merge_preserving_secrets(existing, body.payload)
    db.put_settings(user["id"], merged)
    return {"ok": True, "settings": public_settings(merged)}


@app.get("/api/skills")
def skills(request: Request):
    user = get_current_user_or_401(request)
    return {"skills": db.list_skills(user["id"]), "profile": core.load_profile(user["id"])}


@app.post("/api/skills")
def save_skill(body: SkillRequest, request: Request):
    user = get_current_user_or_401(request)
    db.save_skill(user["id"], body.name.strip(), body.content)
    return {"ok": True}


@app.post("/api/agent/self-modify")
async def self_modify(body: SelfModifyRequest, request: Request):
    user = get_current_user_or_401(request)
    return await core.tool_self_modify(user["id"], body.model_dump())


@app.post("/api/agent/code-patch")
async def propose_code_patch(body: CodePatchRequest, request: Request):
    user = get_current_user_or_401(request)
    return await core.request_code_patch(user["id"], body.model_dump())


@app.post("/api/agent/code-patches/{patch_id}/approve")
async def approve_code_patch(patch_id: str, request: Request):
    user = get_current_user_or_401(request)
    return await core.approve_code_patch(user["id"], patch_id)


@app.post("/api/agent/code-patches/{patch_id}/decline")
async def decline_code_patch(patch_id: str, request: Request):
    user = get_current_user_or_401(request)
    return await core.decline_code_patch(user["id"], patch_id)


@app.get("/api/agent/tools")
def tools(request: Request):
    get_current_user_or_401(request)
    return {"tools": core.tool_definitions()}


# ---------- In-app voice calls and realtime events ----------
@app.post("/api/agent/call")
async def start_call(body: CallRequest, request: Request):
    user = get_current_user_or_401(request)
    call_id = random_id("call")
    core.CALLS[call_id] = {"id": call_id, "user_id": user["id"], "reason": body.reason,
                           "status": "ringing", "created_at": time.time()}
    await core.publish(user["id"], {"type": "incoming_call", "call": core.CALLS[call_id]})
    return {"call": core.CALLS[call_id]}


def owned_call(call_id: str, user_id: str) -> dict:
    call = core.CALLS.get(call_id)
    if not call or call.get("user_id") != user_id:
        raise HTTPException(status_code=404, detail="Call not found")
    return call


@app.get("/api/agent/calls/{call_id}")
def get_call(call_id: str, request: Request):
    user = get_current_user_or_401(request)
    return owned_call(call_id, user["id"])


@app.post("/api/agent/calls/{call_id}/accept")
async def accept_call(call_id: str, request: Request):
    user = get_current_user_or_401(request)
    call = owned_call(call_id, user["id"])
    call["status"] = "active"
    await core.publish(user["id"], {"type": "call_updated", "call": call})
    return {"call": call}


@app.post("/api/agent/calls/{call_id}/decline")
async def decline_call(call_id: str, request: Request):
    user = get_current_user_or_401(request)
    call = owned_call(call_id, user["id"])
    call["status"] = "declined"
    await core.publish(user["id"], {"type": "call_updated", "call": call})
    return {"call": call}


@app.post("/api/agent/calls/{call_id}/end")
async def end_call(call_id: str, request: Request):
    user = get_current_user_or_401(request)
    call = owned_call(call_id, user["id"])
    call["status"] = "ended"
    await core.publish(user["id"], {"type": "call_updated", "call": call})
    return {"call": call}


async def event_socket(websocket: WebSocket):
    token = websocket.cookies.get("session")
    try:
        payload = decode_session(token) if token else None
        if not payload:
            await websocket.close(code=4401)
            return
        user_id = payload["sub"]
    except Exception:
        await websocket.close(code=4401)
        return
    await websocket.accept()
    queue = asyncio.Queue(maxsize=100)
    core.register_events(user_id, queue)
    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=25)
            except asyncio.TimeoutError:
                event = {"type": "ping"}
            await websocket.send_json(event)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        core.unregister_events(user_id, queue)


@app.websocket("/api/ws/events")
async def events(websocket: WebSocket):
    await event_socket(websocket)


@app.websocket("/api/ws/voice")
async def voice_events(websocket: WebSocket):
    await event_socket(websocket)


@app.post("/api/tts")
async def tts(body: TTSRequest, request: Request):
    get_current_user_or_401(request)
    if not config.TTS_BASE_URL:
        raise HTTPException(status_code=503, detail="Server TTS is not configured; the app uses browser speech with en-IN voices.")
    async with httpx.AsyncClient(timeout=90) as client:
        response = await client.post(config.TTS_BASE_URL.rstrip("/") + "/tts", json={
            "text": body.text[:12000], "voice": body.voice or config.TTS_VOICE})
        response.raise_for_status()
        return Response(content=response.content,
                        media_type=response.headers.get("content-type", "audio/mpeg"))


# Serve the lightweight PWA only after all API and WebSocket routes.
if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
else:
    @app.get("/{full_path:path}")
    def frontend_missing(full_path: str):
        return {"error": "Frontend has not been created yet.", "path": full_path}

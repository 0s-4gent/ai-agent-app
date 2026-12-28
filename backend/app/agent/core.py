"""AuraAI's main agent: model loop, tools, sub-agents, calls, and self-modification.

The agent is deliberately permissioned. It can read connected data, but external
writes require an explicit confirmation from the user. Self-modification is
limited to the app's JSON profile and user skills; it cannot execute arbitrary
operating-system commands or rewrite source files.
"""
import asyncio
import hashlib
import json
import time
from pathlib import Path

import httpx

from .. import config, db, llm
from ..plugins import list_specs
from ..security import random_id

CALLS: dict[str, dict] = {}
PENDING_WRITES: dict[str, dict] = {}
EVENT_SUBSCRIBERS: dict[str, set] = {}


def register_events(user_id: str, queue: asyncio.Queue):
    EVENT_SUBSCRIBERS.setdefault(user_id, set()).add(queue)


def unregister_events(user_id: str, queue: asyncio.Queue):
    subscribers = EVENT_SUBSCRIBERS.get(user_id)
    if subscribers:
        subscribers.discard(queue)
        if not subscribers:
            EVENT_SUBSCRIBERS.pop(user_id, None)


async def publish(user_id: str, event: dict):
    for queue in list(EVENT_SUBSCRIBERS.get(user_id, set())):
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            pass


def profile_path(user_id: str) -> Path:
    # Hash the user id so one user's self-modifications never overwrite another's.
    directory = config.DATA_DIR / "profiles"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{hashlib.sha256(user_id.encode()).hexdigest()}.json"


def load_profile(user_id: str) -> dict:
    try:
        data = json.loads(profile_path(user_id).read_text())
        if isinstance(data, dict) and data.get("user_id") == user_id:
            return data.get("profile", {})
    except (OSError, ValueError):
        pass
    return {}


def save_profile(user_id: str, profile: dict):
    profile_path(user_id).write_text(json.dumps({"user_id": user_id, "profile": profile}, indent=2))


def tool_definitions() -> list[dict]:
    return [
        {"type": "function", "function": {"name": "list_plugins", "description": "List connected apps and their status.",
                                           "parameters": {"type": "object", "properties": {}, "required": []}}},
        {"type": "function", "function": {"name": "plugin_read", "description": "Read data from a connected app. Use list/read actions only.",
                                           "parameters": {"type": "object", "properties": {
                                               "plugin": {"type": "string"}, "action": {"type": "string"},
                                               "payload": {"type": "object"}}, "required": ["plugin"]}}},
        {"type": "function", "function": {"name": "plugin_write", "description": "Request the user's explicit in-app approval for an external write. The app executes it only after approval.",
                                           "parameters": {"type": "object", "properties": {
                                               "plugin": {"type": "string"}, "action": {"type": "string"},
                                               "payload": {"type": "object"}}, "required": ["plugin", "action"]}}},
        {"type": "function", "function": {"name": "list_agents", "description": "List available sub-agents and models.",
                                           "parameters": {"type": "object", "properties": {}, "required": []}}},
        {"type": "function", "function": {"name": "call_subagent", "description": "Ask a configured sub-agent or model to do a task.",
                                           "parameters": {"type": "object", "properties": {
                                               "agent_id": {"type": "string"}, "message": {"type": "string"}},
                                           "required": ["agent_id", "message"]}}},
        {"type": "function", "function": {"name": "call_user", "description": "Ring the user in the AuraAI app for a real-time voice chat. Ask first and only call when needed.",
                                           "parameters": {"type": "object", "properties": {"reason": {"type": "string"}},
                                           "required": []}}},
        {"type": "function", "function": {"name": "self_modify", "description": "Update AuraAI's own persona, interface preferences, or a reusable skill. No arbitrary code execution.",
                                           "parameters": {"type": "object", "properties": {
                                               "kind": {"type": "string", "enum": ["persona", "setting", "skill"]},
                                               "name": {"type": "string"}, "value": {"type": "string"}},
                                           "required": ["kind"]}}},
        {"type": "function", "function": {"name": "get_skills", "description": "Read AuraAI's saved skills and persona.",
                                           "parameters": {"type": "object", "properties": {}, "required": []}}},
    ]


def _tool_result(name: str, call_id: str, content: str) -> dict:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": content}}


async def execute_tool(user_id: str, name: str, raw_arguments: str) -> dict:
    try:
        args = json.loads(raw_arguments or "{}")
    except (TypeError, ValueError):
        return {"error": "Tool arguments were not valid JSON."}
    if name == "list_plugins":
        rows = db.list_plugins(user_id)
        return {"plugins": [{"name": item.name, "key": item.key, "connected": bool(rows.get(item.key, {}).get("enabled"))}
                            for item in list_specs()]}
    if name == "plugin_read":
        return await _plugin(user_id, args.get("plugin", ""), args.get("action", "list"), args, read_only=True)
    if name == "plugin_write":
        return await request_plugin_write(user_id, args)
    if name == "list_agents":
        return {"agents": [{k: row.get(k) for k in ("id", "name", "kind", "model", "enabled", "base_url")}
                           for row in db.list_agents(user_id)]}
    if name == "call_subagent":
        return await call_subagent(user_id, args.get("agent_id", ""), args.get("message", ""))
    if name == "call_user":
        call_id = random_id("call")
        CALLS[call_id] = {"id": call_id, "user_id": user_id, "reason": args.get("reason", ""),
                          "status": "ringing", "created_at": time.time()}
        await publish(user_id, {"type": "incoming_call", "call": CALLS[call_id]})
        return {"call_id": call_id, "status": "ringing", "message": "The in-app call has been sent to the user."}
    if name == "self_modify":
        return await tool_self_modify(user_id, args)
    if name == "get_skills":
        return {"skills": db.list_skills(user_id), "profile": load_profile(user_id)}
    return {"error": f"Unknown tool: {name}"}


async def request_plugin_write(user_id: str, args: dict) -> dict:
    """Defer an external write until the signed-in user approves it in the app."""
    from ..plugins import get_spec
    key = args.get("plugin", "")
    action = args.get("action", "")
    spec = get_spec(key)
    if not spec:
        return {"error": "Unknown plugin."}
    row = db.get_plugin(user_id, key)
    if not row or not row["enabled"]:
        return {"error": f"Connect {spec.name} in Settings → Plugins first."}
    write_actions = {"send", "create", "append", "update", "delete", "query_write", "create_folder"}
    if action not in write_actions:
        return {"error": "This is not an external write action."}
    payload = args.get("payload") or {}
    if not isinstance(payload, dict):
        return {"error": "Plugin payload must be an object."}
    payload = {**payload, **{k: v for k, v in args.items() if k not in {"plugin", "action", "payload"}}}
    confirmation_id = random_id("confirm")
    PENDING_WRITES[confirmation_id] = {
        "id": confirmation_id, "user_id": user_id, "plugin": key, "action": action,
        "payload": payload, "status": "pending", "created_at": time.time(),
    }
    await publish(user_id, {"type": "plugin_confirmation", "confirmation": {
        "id": confirmation_id, "plugin": key, "plugin_name": spec.name, "action": action,
        "summary": json.dumps(payload, ensure_ascii=False)[:1000],
    }})
    return {"requires_confirmation": True, "confirmation_id": confirmation_id,
            "message": f"Please approve the {spec.name} {action} action in the app."}


async def approve_plugin_write(user_id: str, confirmation_id: str) -> dict:
    pending = PENDING_WRITES.get(confirmation_id)
    if not pending or pending["user_id"] != user_id:
        return {"error": "Confirmation request not found."}
    if pending["status"] != "pending":
        return {"error": "This confirmation request has already been handled."}
    pending["status"] = "approved"
    try:
        result = await _plugin(user_id, pending["plugin"], pending["action"],
                               {"payload": {**pending["payload"], "confirm": True}})
    except Exception as exc:
        result = {"error": str(exc)[:500]}
    pending["status"] = "completed" if not result.get("error") and not result.get("requires_confirmation") else "failed"
    pending["result"] = result
    await publish(user_id, {"type": "plugin_write_complete", "confirmation_id": confirmation_id,
                            "result": result})
    return result


async def decline_plugin_write(user_id: str, confirmation_id: str) -> dict:
    pending = PENDING_WRITES.get(confirmation_id)
    if not pending or pending["user_id"] != user_id:
        return {"error": "Confirmation request not found."}
    if pending["status"] != "pending":
        return {"error": "This confirmation request has already been handled."}
    pending["status"] = "declined"
    await publish(user_id, {"type": "plugin_write_complete", "confirmation_id": confirmation_id,
                            "result": {"error": "The user declined this write."}})
    return {"ok": True, "status": "declined"}


async def _plugin(user_id: str, key: str, action: str, args: dict, read_only: bool = False) -> dict:
    from ..plugins import execute, get_spec, refresh_credentials
    spec = get_spec(key)
    if not spec:
        return {"error": "Unknown plugin."}
    row = db.get_plugin(user_id, key)
    if not row or not row["enabled"]:
        return {"error": f"Connect {spec.name} in Settings → Plugins first."}
    try:
        credentials = json.loads(row["credentials"] or "{}")
    except ValueError:
        credentials = {}
    if spec.provider == "supabase" and not credentials.get("url"):
        credentials["url"] = config.SUPABASE_URL
    if spec.provider == "supabase" and not _token(credentials):
        credentials["api_key"] = config.SUPABASE_KEY
    if spec.provider != "supabase":
        original = dict(credentials)
        try:
            credentials = await refresh_credentials(key, credentials)
        except Exception as exc:
            return {"error": str(exc)[:400]}
        if credentials != original:
            db.put_plugin(user_id, key, True, credentials, row["account"] or "")
    if read_only:
        args = dict(args)
        args["payload"] = {**(args.get("payload") or {}), "confirm": False}
    return await execute(key, credentials, action, {**(args.get("payload") or {}), **{
        k: v for k, v in args.items() if k not in {"plugin", "action", "payload"}}})


def _token(credentials: dict) -> str:
    return credentials.get("access_token") or credentials.get("token") or credentials.get("api_key") or ""


def subagent_urls(row: dict) -> list[str]:
    """Support the common Open WebUI/Hermes/OpenHands gateway URL layouts."""
    base = (row.get("base_url") or "").rstrip("/")
    if not base:
        return []
    if base.endswith("/chat/completions"):
        return [base]
    if base.endswith("/v1"):
        return [f"{base}/chat/completions"]
    candidates = []
    if row.get("kind") == "openwebui":
        candidates.append(f"{base}/api/v1/chat/completions")
    candidates.extend([f"{base}/v1/chat/completions", f"{base}/api/v1/chat/completions",
                       f"{base}/chat/completions"])
    # Preserve order while removing duplicates.
    return list(dict.fromkeys(candidates))


async def call_subagent(user_id: str, agent_id: str, message: str) -> dict:
    rows = db.list_agents(user_id)
    row = next((item for item in rows if item["id"] == agent_id or item["name"].lower() == agent_id.lower()), None)
    if not row:
        return {"error": "Sub-agent not found. Add it in Settings → Agents & models."}
    if not row.get("enabled") and row.get("kind") != "demo":
        return {"error": f"{row['name']} is disabled. Enable it in Settings → Agents & models."}
    urls = subagent_urls(row)
    if not urls:
        return {"agent": row["name"], "error": f"{row['name']} is not configured. Add its endpoint in Settings, then ask me again."}
    headers = {"Content-Type": "application/json"}
    if row.get("api_key"):
        headers["Authorization"] = f"Bearer {row['api_key']}"
    body = {"model": row.get("model") or "default", "messages": [
        {"role": "system", "content": "You are a sub-agent of AuraAI. Return a concise, useful answer."},
        {"role": "user", "content": message}], "stream": False}
    last_error = "No compatible endpoint responded."
    try:
        async with httpx.AsyncClient(timeout=180) as client:
            for url in urls:
                try:
                    response = await client.post(url, json=body, headers=headers)
                    response.raise_for_status()
                    data = response.json()
                    choices = data.get("choices") if isinstance(data, dict) else None
                    text = choices[0].get("message", {}).get("content", "") if choices else ""
                    if not isinstance(text, str) or not text.strip():
                        last_error = f"{url}: response did not contain message content"
                        continue
                    return {"agent": row["name"], "result": text, "endpoint": url}
                except httpx.HTTPStatusError as exc:
                    last_error = f"{url}: HTTP {exc.response.status_code}"
                    if exc.response.status_code in {404, 405, 429, 500, 502, 503, 504}:
                        continue
                    return {"agent": row["name"], "error": f"Sub-agent request failed: {last_error}"}
                except Exception as exc:
                    last_error = f"{url}: {str(exc)[:250]}"
                    continue
    except Exception as exc:
        return {"agent": row["name"], "error": f"Sub-agent request failed: {str(exc)[:400]}"}
    return {"agent": row["name"], "error": f"Sub-agent request failed: {last_error}"}


async def tool_self_modify(user_id: str, args: dict) -> dict:
    kind = args.get("kind", "")
    value = str(args.get("value", "")).strip()
    if not value:
        return {"error": "A value is required for self-modification."}
    if kind == "persona":
        profile = load_profile(user_id)
        profile["persona"] = value[:4000]
        save_profile(user_id, profile)
        return {"modified": "persona", "message": "Your persona has been updated. Restart a conversation to use it."}
    if kind == "setting":
        name = args.get("name", "").strip()
        if name not in {"accent", "voice", "voice_rate", "compact_mode", "notifications"}:
            return {"error": "Allowed settings: accent, voice, voice_rate, compact_mode, notifications."}
        profile = load_profile(user_id)
        profile[name] = value
        save_profile(user_id, profile)
        # Keep the regular settings store in sync for accent/compact/voice so
        # the change survives a reload as well as a realtime update.
        settings = db.get_settings(user_id)
        if name in {"accent", "compact_mode"}:
            settings.setdefault("ui", {})[name] = value if name == "accent" else value.lower() == "true"
        elif name in {"voice", "voice_rate"}:
            settings.setdefault("voice", {})[name] = value
        db.put_settings(user_id, settings)
        await publish(user_id, {"type": "profile_updated", "profile": profile})
        return {"modified": f"setting:{name}", "message": "The app preference has been updated."}
    if kind == "skill":
        name = args.get("name", "").strip() or "custom_skill"
        if len(name) > 80 or len(value) > 12000:
            return {"error": "Skill name or content is too long."}
        db.save_skill(user_id, name, value)
        return {"modified": f"skill:{name}", "message": "The skill has been saved and can be reviewed in Settings → Skills."}
    return {"error": "Kind must be persona, setting, or skill."}


def system_prompt(user_id: str) -> str:
    profile = load_profile(user_id)
    persona = profile.get("persona", "You are AuraAI, a warm, capable personal AI assistant.")
    return f"""{persona}
You are the main cloud-hosted agent inside the AuraAI app. You communicate naturally, concisely, and with a human-like Indian English voice when voice mode is enabled.
You may use tools for connected apps, sub-agents, in-app voice calls, and self-modification. Never invent a successful tool result. For Gmail or other external writes, use plugin_write to request the user's explicit in-app approval; the app executes the write only after the user approves it. A call to call_user is an in-app call, not a telephone-number call.
You can modify your own persona, small app preferences, and reusable skills with self_modify. Do not request arbitrary code execution or secret disclosure. If a requested action is unsafe or outside your permissions, explain why and offer a safe alternative.
Current skills: {json.dumps(db.list_skills(user_id))[:5000]}
"""


async def run_chat(user_id: str, conversation_id: str, messages: list[dict],
                   provider: str | None = None, task: str | None = None) -> dict:
    client = llm.LLMClient(user_id)
    history = [{"role": "system", "content": system_prompt(user_id)}] + messages[-40:]
    attempted = []
    route = {"task": task or "general", "attempted": attempted}
    for _ in range(8):
        response = await client.chat(history, tools=tool_definitions() if client.enabled else None,
                                     task=task, requested=provider)
        reported = response.get("route", {}).get("attempted", [])
        for key in reported + ([response["provider"]] if response.get("provider") else []):
            if key and key not in attempted:
                attempted.append(key)
        if response.get("route"):
            route = response["route"]
            route["attempted"] = attempted
        choice = response.get("choices", [{}])[0]
        message = choice.get("message", {})
        if message.get("content") is None:
            message["content"] = ""
        history.append(message)
        tool_calls = message.get("tool_calls") or []
        metadata = {"provider": response.get("provider"), "provider_name": response.get("provider_name"),
                    "route": route}
        if not tool_calls:
            return {"message": message.get("content", ""), "tool_calls": tool_calls,
                    "history": history, **metadata}
        for call in tool_calls:
            function = call.get("function", {})
            name = function.get("name", "")
            raw = function.get("arguments", "{}")
            try:
                result = await execute_tool(user_id, name, raw)
            except Exception as exc:
                result = {"error": str(exc)[:500]}
            history.append({"role": "tool", "tool_call_id": call.get("id", random_id("call")),
                            "name": name, "content": json.dumps(result, ensure_ascii=False)})
    return {"message": "I reached the tool-step limit. Please tell me which step you want to continue.",
            "tool_calls": [], "history": history, "provider": attempted[-1] if attempted else None,
            "provider_name": "AuraAI", "route": route}


async def chat_stream(user_id: str, conversation_id: str, messages: list[dict],
                      provider: str | None = None, task: str | None = None):
    """Yield small UI events; model responses are streamed in readable chunks."""
    result = await run_chat(user_id, conversation_id, messages, provider=provider, task=task)
    text = result.get("message", "")
    yield {"type": "route", "provider": result.get("provider"),
           "provider_name": result.get("provider_name"), "route": result.get("route", {})}
    # Keep chunks small enough for smooth rendering on low-end phones.
    chunks = [text[i:i + 24] for i in range(0, len(text), 24)] or [""]
    for chunk in chunks:
        yield {"type": "token", "content": chunk}
        await asyncio.sleep(0.015)
    yield {"type": "done", "message": text}

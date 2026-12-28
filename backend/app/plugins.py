"""Plugin registry, OAuth helpers, and safe API dispatch.

Tokens stay on the server. The browser only receives connected/account status.
External writes are deferred by the agent core until the signed-in user approves
them in the app; the model cannot approve its own write request.
"""
import base64
import json
import time
from dataclasses import dataclass
from email.message import EmailMessage
from urllib.parse import urlencode

import httpx

from . import config


@dataclass(frozen=True)
class PluginSpec:
    key: str
    name: str
    description: str
    icon: str
    oauth: bool
    scopes: str = ""
    provider: str = ""


PLUGIN_REGISTRY = [
    PluginSpec("gmail", "Gmail", "Read mail and send email with your permission.", "✉", True,
               "https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send", "google"),
    PluginSpec("gdrive", "Google Drive", "Find and read files in your Drive.", "▣", True,
               "https://www.googleapis.com/auth/drive.readonly", "google"),
    PluginSpec("gdocs", "Google Docs", "Create documents and add text.", "▤", True,
               "https://www.googleapis.com/auth/documents", "google"),
    PluginSpec("gsheets", "Google Sheets", "Create sheets and read cell values.", "▦", True,
               "https://www.googleapis.com/auth/spreadsheets", "google"),
    PluginSpec("gslides", "Google Slides", "Create presentations.", "▥", True,
               "https://www.googleapis.com/auth/presentations", "google"),
    PluginSpec("gcalendar", "Google Calendar", "Read calendars and create events.", "◷", True,
               "https://www.googleapis.com/auth/calendar", "google"),
    PluginSpec("dropbox", "Dropbox", "Browse folders and create folders.", "◇", True, "", "dropbox"),
    PluginSpec("notion", "Notion", "Search pages and append notes.", "N", True, "", "notion"),
    PluginSpec("linear", "Linear", "Read issues and create tasks.", "L", True, "read,write", "linear"),
    PluginSpec("supabase", "Supabase", "Connect your Postgres-backed app data.", "S", False, "", "supabase"),
]


def get_spec(key: str) -> PluginSpec | None:
    return next((item for item in PLUGIN_REGISTRY if item.key == key), None)


def list_specs() -> list[PluginSpec]:
    return PLUGIN_REGISTRY


def oauth_client(key: str) -> dict:
    spec = get_spec(key)
    if not spec or spec.provider == "supabase":
        return {}
    redirect = f"{config.PUBLIC_BASE_URL}/api/plugins/oauth/callback"
    if spec.provider == "google":
        return {"client_id": config.GOOGLE_CLIENT_ID, "client_secret": config.GOOGLE_CLIENT_SECRET,
                "auth_url": "https://accounts.google.com/o/oauth2/v2/auth",
                "token_url": "https://oauth2.googleapis.com/token", "redirect_uri": redirect,
                "scopes": "openid email profile " + spec.scopes}
    if spec.provider == "dropbox":
        return {"client_id": config.DROPBOX_CLIENT_ID, "client_secret": config.DROPBOX_CLIENT_SECRET,
                "auth_url": "https://www.dropbox.com/oauth2/authorize",
                "token_url": "https://api.dropboxapi.com/oauth2/token", "redirect_uri": redirect,
                "scopes": spec.scopes}
    if spec.provider == "notion":
        return {"client_id": config.NOTION_CLIENT_ID, "client_secret": config.NOTION_CLIENT_SECRET,
                "auth_url": "https://api.notion.com/v1/oauth/authorize",
                "token_url": "https://api.notion.com/v1/oauth/token", "redirect_uri": redirect,
                "scopes": spec.scopes}
    if spec.provider == "linear":
        return {"client_id": config.LINEAR_CLIENT_ID, "client_secret": config.LINEAR_CLIENT_SECRET,
                "auth_url": "https://linear.app/oauth/authorize",
                "token_url": "https://api.linear.app/oauth/token", "redirect_uri": redirect,
                "scopes": spec.scopes}
    return {}


def oauth_url(key: str, state: str) -> str:
    client = oauth_client(key)
    if not client or not client.get("client_id"):
        raise ValueError("OAuth is not configured for this plugin.")
    params = {"client_id": client["client_id"], "redirect_uri": client["redirect_uri"],
              "response_type": "code", "state": state}
    if client["scopes"]:
        params["scope"] = client["scopes"]
    if get_spec(key).provider == "google":
        params.update({"access_type": "offline", "prompt": "consent"})
    elif get_spec(key).provider == "dropbox":
        params["token_access_type"] = "offline"
    elif get_spec(key).provider == "notion":
        params["owner"] = "user"
    return f"{client['auth_url']}?{urlencode(params)}"


def google_oauth_url(client_id: str, redirect_uri: str, scopes: str, state: str,
                     access_type: str = "online") -> str:
    """Build the Google sign-in URL without requesting unnecessary offline access."""
    params = {"client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
              "scope": scopes, "state": state, "access_type": access_type,
              "prompt": "select_account" if access_type == "online" else "consent"}
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)


async def exchange_code(key: str, code: str) -> tuple[dict, str]:
    client = oauth_client(key)
    if not client or not client.get("client_id") or not client.get("client_secret"):
        raise ValueError("OAuth client credentials are not configured.")
    data = {"code": code, "client_id": client["client_id"],
            "client_secret": client["client_secret"], "redirect_uri": client["redirect_uri"],
            "grant_type": "authorization_code"}
    async with httpx.AsyncClient(timeout=45) as http:
        response = await http.post(client["token_url"], data=data)
        if response.status_code >= 400:
            try:
                detail = response.json().get("error_description") or response.json().get("error")
            except ValueError:
                detail = "token exchange failed"
            raise ValueError(str(detail)[:300])
        token = response.json()
    credentials = {"access_token": token.get("access_token", ""),
                   "refresh_token": token.get("refresh_token", ""),
                   "token_type": token.get("token_type", "Bearer"),
                   "scope": token.get("scope", "")}
    if token.get("expires_in"):
        credentials["expires_at"] = time.time() + max(0, int(token["expires_in"]) - 60)
    account = await _fetch_account(key, credentials)
    return credentials, account


async def refresh_credentials(key: str, credentials: dict) -> dict:
    """Refresh an expiring OAuth token without exposing it to the browser."""
    if not credentials.get("refresh_token") or not credentials.get("expires_at"):
        return credentials
    if time.time() < float(credentials["expires_at"]):
        return credentials
    client = oauth_client(key)
    if not client.get("client_id") or not client.get("client_secret"):
        raise ValueError(f"Cannot refresh {key}: OAuth client is not configured.")
    async with httpx.AsyncClient(timeout=45) as http:
        response = await http.post(client["token_url"], data={
            "grant_type": "refresh_token", "refresh_token": credentials["refresh_token"],
            "client_id": client["client_id"], "client_secret": client["client_secret"]})
        if response.status_code >= 400:
            raise ValueError(f"Could not refresh {key} token: {response.text[:200]}")
        token = response.json()
    updated = dict(credentials)
    updated["access_token"] = token.get("access_token", updated.get("access_token", ""))
    if token.get("refresh_token"):
        updated["refresh_token"] = token["refresh_token"]
    if token.get("expires_in"):
        updated["expires_at"] = time.time() + max(0, int(token["expires_in"]) - 60)
    return updated


async def _fetch_account(key: str, credentials: dict) -> str:
    provider = get_spec(key).provider
    token = credentials.get("access_token", "")
    try:
        async with httpx.AsyncClient(timeout=30) as http:
            if provider == "google":
                response = await http.get("https://openidconnect.googleapis.com/v1/userinfo",
                                          headers={"Authorization": f"Bearer {token}"})
                return response.json().get("email", "") if response.status_code < 400 else ""
            if provider == "dropbox":
                response = await http.post("https://api.dropboxapi.com/2/users/get_current_account",
                                           headers={"Authorization": f"Bearer {token}"})
                return response.json().get("email", "") if response.status_code < 400 else ""
            if provider == "notion":
                response = await http.get("https://api.notion.com/v1/users/me",
                                          headers={"Authorization": f"Bearer {token}",
                                                   "Notion-Version": "2022-06-28"})
                return response.json().get("name", "") if response.status_code < 400 else ""
            if provider == "linear":
                response = await http.post("https://api.linear.app/graphql",
                                           headers={"Authorization": f"Bearer {token}"},
                                           json={"query": "query { viewer { id name email } }"})
                viewer = response.json().get("data", {}).get("viewer", {})
                return viewer.get("email") or viewer.get("name") or ""
    except Exception:
        return ""
    return ""


def _token(credentials: dict) -> str:
    return credentials.get("access_token") or credentials.get("token") or credentials.get("api_key") or ""


def _headers(credentials: dict, provider: str) -> dict:
    headers = {"Authorization": f"Bearer {_token(credentials)}"}
    if provider == "notion":
        headers["Notion-Version"] = "2022-06-28"
    if provider == "supabase":
        headers["apikey"] = _token(credentials)
    return headers


async def _json_request(method: str, url: str, credentials: dict, provider: str,
                        payload=None, params=None):
    async with httpx.AsyncClient(timeout=45) as http:
        response = await http.request(method, url, headers=_headers(credentials, provider),
                                      json=payload, params=params)
        if response.status_code >= 400:
            try:
                detail = response.json()
            except ValueError:
                detail = response.text[:300]
            raise ValueError(f"{provider} API error: {str(detail)[:400]}")
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            return {"content": response.text[:12000],
                    "content_type": response.headers.get("content-type", "text/plain")}


def _gmail_text(payload: dict) -> str:
    """Decode the text bodies of a Gmail message without external libraries."""
    if not isinstance(payload, dict):
        return ""
    chunks = []
    body = payload.get("body") or {}
    if body.get("data"):
        try:
            encoded = body["data"]
            chunks.append(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode("utf-8", "replace"))
        except (ValueError, TypeError):
            pass
    for part in payload.get("parts") or []:
        text = _gmail_text(part)
        if text:
            chunks.append(text)
    return "\n".join(chunks)


def _short(value) -> dict:
    text = json.dumps(value, ensure_ascii=False)
    return json.loads(text[:12000]) if len(text) <= 12000 else {"truncated": text[:12000]}


async def execute(key: str, credentials: dict, action: str, payload: dict) -> dict:
    """Execute a small, useful set of plugin actions using the stored token."""
    spec = get_spec(key)
    if not spec:
        return {"error": "Unknown plugin"}
    action = (action or "list").lower().replace("-", "_")
    provider = spec.provider
    confirmed = bool(payload.get("confirm"))
    write_actions = {"send", "create", "append", "update", "delete", "query_write", "create_folder"}
    if action in write_actions and not confirmed:
        return {"requires_confirmation": True,
                "error": "Ask the user to confirm this write action before continuing."}
    token = _token(credentials)
    if not token and provider != "supabase":
        return {"error": f"{spec.name} is connected but has no access token."}
    try:
        if provider == "google":
            return await _google_execute(key, action, token, payload)
        if provider == "dropbox":
            if action == "list":
                result = await _json_request("POST", "https://api.dropboxapi.com/2/files/list_folder",
                                             credentials, provider, {"path": payload.get("path", "")})
            elif action == "create_folder":
                result = await _json_request("POST", "https://api.dropboxapi.com/2/files/create_folder_v2",
                                             credentials, provider,
                                             {"path": payload.get("path", ""), "autorename": True})
            else:
                return {"error": "Supported Dropbox actions: list, create_folder."}
        elif provider == "notion":
            if action in {"list", "search"}:
                result = await _json_request("POST", "https://api.notion.com/v1/search", credentials,
                                             provider, {"query": payload.get("query", ""), "page_size": 10})
            elif action == "append":
                block_id = payload.get("block_id", "")
                children = payload.get("children", [])
                result = await _json_request("PATCH", f"https://api.notion.com/v1/blocks/{block_id}/children",
                                             credentials, provider, {"children": children})
            else:
                return {"error": "Supported Notion actions: list, append."}
        elif provider == "linear":
            if action in {"list", "read"}:
                result = await _json_request("POST", "https://api.linear.app/graphql", credentials, provider,
                                             {"query": "query { viewer { id name email } issues(first: 10) { nodes { id title state { name } } } }"})
            elif action == "create":
                mutation = ("mutation CreateIssue($teamId: String!, $title: String!) { "
                            "issueCreate(input: {teamId: $teamId, title: $title}) { success issue { id title } } }")
                result = await _json_request("POST", "https://api.linear.app/graphql", credentials, provider,
                                             {"query": mutation, "variables": {
                                                 "teamId": payload.get("team_id", ""), "title": payload.get("title", "")}})
            else:
                return {"error": "Supported Linear actions: list, create."}
        elif provider == "supabase":
            base = credentials.get("url", "").rstrip("/")
            table = payload.get("table", "")
            if not base.startswith("https://") or not table:
                return {"error": "Supabase needs an HTTPS project URL and table name."}
            if action in {"list", "read"}:
                result = await _json_request("GET", f"{base}/rest/v1/{table}", credentials, provider,
                                             params={"select": payload.get("select", "*"), "limit": "20"})
            else:
                return {"error": "Supported Supabase actions: list/read. Use the Supabase dashboard for migrations."}
        else:
            return {"error": "This plugin is not configured."}
        return {"plugin": key, "action": action, "result": _short(result)}
    except Exception as exc:
        return {"plugin": key, "action": action, "error": str(exc)[:500]}


async def _google_execute(key: str, action: str, token: str, payload: dict) -> dict:
    credentials = {"access_token": token}
    if key == "gmail":
        if action in {"list", "read"} and action == "list":
            result = await _json_request("GET", "https://gmail.googleapis.com/gmail/v1/users/me/messages",
                                         credentials, "google", params={"q": payload.get("q", ""),
                                                                         "maxResults": str(min(int(payload.get("max_results", 10)), 20))})
        elif action == "read":
            result = await _json_request("GET", f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{payload.get('message_id', '')}",
                                         credentials, "google", params={"format": "full"})
            if isinstance(result, dict):
                result = {"id": result.get("id"), "snippet": result.get("snippet", ""),
                          "body": _gmail_text(result.get("payload", {}))}
        elif action == "send":
            message = EmailMessage()
            message["To"] = payload.get("to", "")
            message["Subject"] = payload.get("subject", "")
            message.set_content(payload.get("body", ""))
            raw = base64.urlsafe_b64encode(message.as_bytes()).decode().rstrip("=")
            result = await _json_request("POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                                         credentials, "google", {"raw": raw})
        else:
            return {"error": "Supported Gmail actions: list, read, send."}
    elif key == "gdrive":
        if action in {"list", "read"} and action == "list":
            result = await _json_request("GET", "https://www.googleapis.com/drive/v3/files", credentials, "google",
                                         params={"q": payload.get("q", "trashed = false"), "pageSize": "20",
                                                 "fields": "files(id,name,mimeType,modifiedTime)"})
        elif action == "read":
            result = await _json_request("GET", f"https://www.googleapis.com/drive/v3/files/{payload.get('file_id', '')}",
                                         credentials, "google", params={"alt": "media"})
        else:
            return {"error": "Supported Drive actions: list, read."}
    elif key == "gdocs":
        if action == "create":
            result = await _json_request("POST", "https://docs.googleapis.com/v1/documents", credentials, "google",
                                         {"title": payload.get("title", "Untitled document")})
        elif action == "append":
            document_id = payload.get("document_id", "")
            result = await _json_request("POST", f"https://docs.googleapis.com/v1/documents/{document_id}:batchUpdate",
                                         credentials, "google", {"requests": [{"insertText": {
                                             "text": payload.get("text", ""), "location": {"index": int(payload.get("index", 1))}}}]})
        else:
            return {"error": "Supported Docs actions: create, append."}
    elif key == "gsheets":
        if action == "create":
            result = await _json_request("POST", "https://sheets.googleapis.com/v4/spreadsheets", credentials, "google",
                                         {"properties": {"title": payload.get("title", "Untitled spreadsheet")}})
        elif action in {"list", "read"}:
            result = await _json_request("GET", f"https://sheets.googleapis.com/v4/spreadsheets/{payload.get('spreadsheet_id', '')}/values/{payload.get('range', 'A1:Z100')}",
                                         credentials, "google")
        else:
            return {"error": "Supported Sheets actions: create, read."}
    elif key == "gslides":
        if action == "create":
            result = await _json_request("POST", "https://slides.googleapis.com/v1/presentations", credentials, "google",
                                         {"title": payload.get("title", "Untitled presentation")})
        else:
            return {"error": "Supported Slides action: create."}
    elif key == "gcalendar":
        if action in {"list", "read"}:
            result = await _json_request("GET", "https://www.googleapis.com/calendar/v3/calendarList", credentials, "google")
        elif action == "create":
            result = await _json_request("POST", "https://www.googleapis.com/calendar/v3/calendars/primary/events",
                                         credentials, "google", payload.get("event", {}))
        else:
            return {"error": "Supported Calendar actions: list, create."}
    else:
        return {"error": "Unknown Google plugin."}
    return {"plugin": key, "action": action, "result": _short(result)}

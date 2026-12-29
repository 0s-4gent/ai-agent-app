"""AuraAI's main agent: model loop, tools, sub-agents, calls, and self-modification.

The agent is deliberately permissioned. It can read connected data, but external
writes require an explicit confirmation from the user. Self-modification is
limited to the app's JSON profile, user skills, and reviewed source diffs; the
model cannot execute operating-system commands or apply its own code changes.
"""
import asyncio
import hashlib
import json
import os
import re
import stat
import tempfile
import time
from pathlib import Path

import httpx

from .. import config, db, llm
from ..plugins import list_specs
from ..security import random_id

CALLS: dict[str, dict] = {}
PENDING_WRITES: dict[str, dict] = {}
PENDING_CODE_PATCHES: dict[str, dict] = {}
EVENT_SUBSCRIBERS: dict[str, set] = {}


def _find_project_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "frontend").is_dir() and ((parent / "backend" / "app").is_dir() or (parent / "app").is_dir()):
            return parent
    return config.BASE_DIR.parent


PROJECT_ROOT = _find_project_root()
MAX_CODE_DIFF_CHARS = 100_000
MAX_CODE_FILE_CHARS = 2_000_000
ALLOWED_CODE_PATHS = {
    "frontend/index.html", "frontend/app.js", "frontend/styles.css", "frontend/sw.js",
    "frontend/manifest.webmanifest", "frontend/icon.svg",
    "backend/app/__init__.py", "backend/app/config.py", "backend/app/db.py", "backend/app/llm.py",
    "backend/app/main.py", "backend/app/plugins.py", "backend/app/providers.py", "backend/app/security.py",
    "backend/app/settings_utils.py", "backend/app/agent/__init__.py", "backend/app/agent/core.py",
    "app/__init__.py", "app/config.py", "app/db.py", "app/llm.py", "app/main.py", "app/plugins.py",
    "app/providers.py", "app/security.py", "app/settings_utils.py", "app/agent/__init__.py", "app/agent/core.py",
}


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


def _code_target(relative: str) -> tuple[Path, str]:
    if not isinstance(relative, str) or not relative or relative.startswith("/") or "\\" in relative:
        raise ValueError("Use a relative source-file path.")
    normalized = Path(relative).as_posix()
    if normalized != relative or any(part in {"", ".", ".."} for part in Path(relative).parts):
        raise ValueError("The source path is not normalized.")
    if relative not in ALLOWED_CODE_PATHS:
        raise ValueError("This file is not in the approved source allowlist.")
    root = PROJECT_ROOT.resolve()
    target = (root / relative).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError("The source path escapes the project.") from exc
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Symbolic links cannot be modified.")
    if not target.is_file():
        raise ValueError("The source file does not exist; patches can only edit existing files.")
    return target, relative


def _read_code_text(target: Path) -> str:
    text = target.read_text(encoding="utf-8")
    if len(text) > MAX_CODE_FILE_CHARS:
        raise ValueError("This source file is too large to patch safely.")
    return text


def _code_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _diff_header_path(value: str) -> str:
    value = value.split("\t", 1)[0].strip()
    if value.startswith(("a/", "b/")):
        value = value[2:]
    if value == "/dev/null" or value.startswith("/"):
        raise ValueError("New or deleted files are not allowed.")
    return value


def _parse_code_diff(diff: str, original: str, expected_path: str) -> str:
    if not isinstance(diff, str) or not diff.strip():
        raise ValueError("A unified diff is required.")
    if len(diff) > MAX_CODE_DIFF_CHARS:
        raise ValueError("This diff is too large to review safely.")
    lines = diff.splitlines()
    header = next((index for index, line in enumerate(lines) if line.startswith("--- ")), None)
    if header is None or header + 2 >= len(lines) or not lines[header + 1].startswith("+++ "):
        raise ValueError("Expected one unified diff with --- and +++ headers.")
    if _diff_header_path(lines[header][4:]) != expected_path or _diff_header_path(lines[header + 1][4:]) != expected_path:
        raise ValueError("The diff header does not match the requested source path.")
    if not lines[header + 2].startswith("@@ "):
        raise ValueError("Expected a hunk immediately after the file headers.")

    original_lines = original.splitlines()
    output: list[str] = []
    cursor = 0
    index = header + 2
    while index < len(lines):
        match = _HUNK_RE.match(lines[index])
        if not match:
            raise ValueError("Unexpected content outside a valid hunk.")
        old_start = int(match.group(1))
        old_count = int(match.group(2)) if match.group(2) is not None else 1
        new_count = int(match.group(4)) if match.group(4) is not None else 1
        start = old_start - 1 if old_count else old_start
        if start < cursor or start > len(original_lines):
            raise ValueError("A hunk is outside the file or overlaps another hunk.")
        output.extend(original_lines[cursor:start])
        cursor = start
        old_seen = 0
        new_seen = 0
        index += 1
        # Use the hunk counts, rather than line prefixes, to find its end. A
        # removed source line can itself begin with "--", and an added line can
        # begin with "++"; those are valid content, not new file headers.
        while old_seen < old_count or new_seen < new_count:
            if index >= len(lines):
                raise ValueError("Hunk line counts do not match the diff header.")
            line = lines[index]
            if line.startswith("\\"):
                raise ValueError("No-newline markers are not supported; keep a final newline.")
            if line.startswith(" "):
                content = line[1:]
                if cursor >= len(original_lines) or original_lines[cursor] != content:
                    raise ValueError("Patch context does not match the current file.")
                output.append(original_lines[cursor])
                cursor += 1
                old_seen += 1
                new_seen += 1
            elif line.startswith("-"):
                content = line[1:]
                if cursor >= len(original_lines) or original_lines[cursor] != content:
                    raise ValueError("Patch context does not match the current file.")
                cursor += 1
                old_seen += 1
            elif line.startswith("+"):
                output.append(line[1:])
                new_seen += 1
            else:
                raise ValueError("Invalid line in the unified diff.")
            if old_seen > old_count or new_seen > new_count:
                raise ValueError("Hunk line counts do not match the diff header.")
            index += 1
    output.extend(original_lines[cursor:])
    if not output:
        raise ValueError("A patch cannot empty a source file.")
    newline = "\r\n" if "\r\n" in original else "\n"
    result = newline.join(output)
    if original.endswith(("\n", "\r")):
        result += newline
    if len(result) > MAX_CODE_FILE_CHARS:
        raise ValueError("The patched file would be too large.")
    return result


def _atomic_write_code(target: Path, content: str, expected_hash: str):
    if target.is_symlink():
        raise ValueError("Symbolic links cannot be modified.")
    # Recheck immediately before replacement so a concurrent edit cannot be
    # overwritten after the review-time hash check.
    if _code_hash(_read_code_text(target)) != expected_hash:
        raise ValueError("The file changed since review. Ask Aura for a fresh diff.")
    mode = stat.S_IMODE(target.stat().st_mode)
    fd, temporary = tempfile.mkstemp(prefix=".auraai-patch-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        os.chmod(temporary, mode)
        if target.is_symlink():
            raise ValueError("Symbolic links cannot be modified.")
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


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
        {"type": "function", "function": {"name": "propose_code_change", "description": "Propose a unified diff for an existing allowlisted AuraAI source file. The user must review and approve it; the model cannot apply changes itself.",
                                           "parameters": {"type": "object", "properties": {
                                               "path": {"type": "string"}, "diff": {"type": "string"}, "summary": {"type": "string"}},
                                           "required": ["path", "diff"]}}},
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
    if name == "propose_code_change":
        return await request_code_patch(user_id, args)
    if name == "self_modify":
        return await tool_self_modify(user_id, args)
    if name == "get_skills":
        return {"skills": db.list_skills(user_id), "profile": load_profile(user_id)}
    return {"error": f"Unknown tool: {name}"}


def _public_code_patch(patch: dict) -> dict:
    return {key: patch[key] for key in ("id", "path", "summary", "diff", "status")}


async def request_code_patch(user_id: str, args: dict) -> dict:
    try:
        target, relative = _code_target(args.get("path", ""))
        original = _read_code_text(target)
        diff = args.get("diff", "")
        updated = _parse_code_diff(diff, original, relative)
        if updated == original:
            return {"error": "This diff does not change the source file."}
        patch_id = random_id("codepatch")
        pending = {
            "id": patch_id, "user_id": user_id, "path": relative,
            "summary": str(args.get("summary") or "")[:500], "diff": diff,
            "status": "pending", "created_at": time.time(),
            "original_hash": _code_hash(original), "updated_hash": _code_hash(updated),
        }
        PENDING_CODE_PATCHES[patch_id] = pending
        await publish(user_id, {"type": "code_patch_requested", "patch": _public_code_patch(pending)})
        return {"requires_confirmation": True, "confirmation_id": patch_id,
                "message": "Review the proposed code diff in the app. Nothing has been changed yet."}
    except (OSError, ValueError) as exc:
        return {"error": str(exc)[:500]}


async def approve_code_patch(user_id: str, patch_id: str) -> dict:
    pending = PENDING_CODE_PATCHES.get(patch_id)
    if not pending or pending["user_id"] != user_id:
        return {"error": "Code patch request not found."}
    if pending["status"] != "pending":
        return {"error": "This code patch has already been handled."}
    try:
        target, relative = _code_target(pending["path"])
        original = _read_code_text(target)
        if _code_hash(original) != pending["original_hash"]:
            raise ValueError("The file changed since review. Ask Aura for a fresh diff.")
        updated = _parse_code_diff(pending["diff"], original, pending["path"])
        if _code_hash(updated) != pending["updated_hash"]:
            raise ValueError("The patched content failed final verification.")
        _atomic_write_code(target, updated, pending["original_hash"])
    except (OSError, ValueError) as exc:
        pending["status"] = "failed"
        result = {"error": str(exc)[:500]}
        await publish(user_id, {"type": "code_patch_complete", "patch": _public_code_patch(pending), "result": result})
        return result
    pending["status"] = "completed"
    result = {"ok": True, "status": "completed", "path": relative}
    await publish(user_id, {"type": "code_patch_complete", "patch": _public_code_patch(pending), "result": result})
    return result


async def decline_code_patch(user_id: str, patch_id: str) -> dict:
    pending = PENDING_CODE_PATCHES.get(patch_id)
    if not pending or pending["user_id"] != user_id:
        return {"error": "Code patch request not found."}
    if pending["status"] != "pending":
        return {"error": "This code patch has already been handled."}
    pending["status"] = "declined"
    result = {"ok": True, "status": "declined"}
    await publish(user_id, {"type": "code_patch_complete", "patch": _public_code_patch(pending), "result": result})
    return result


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
You can modify your own persona, small app preferences, and reusable skills with self_modify. If asked to change app source code, use propose_code_change with the exact relative path and a unified diff; never claim the change was applied before the user approves it. Do not request shell commands, secrets, or changes outside the allowlist. Write conversationally in short natural sentences and avoid unnecessary emojis, Markdown symbols, or URLs. Do not request arbitrary code execution or secret disclosure. If a requested action is unsafe or outside your permissions, explain why and offer a safe alternative.
Current skills: {json.dumps(db.list_skills(user_id))[:5000]}
"""


async def run_chat(user_id: str, conversation_id: str, messages: list[dict],
                   provider: str | None = None, task: str | None = None,
                   activity_sink=None) -> dict:
    client = llm.LLMClient(user_id)
    history = [{"role": "system", "content": system_prompt(user_id)}] + messages[-40:]
    attempted = []
    code_patches = []
    activity = []
    route = {"task": task or "general", "attempted": attempted}
    tool_titles = {
        "list_plugins": "Checking connected apps", "plugin_read": "Reading connected app data",
        "plugin_write": "Requesting an app action", "list_agents": "Checking sub-agents",
        "call_subagent": "Delegating to a sub-agent", "call_user": "Starting an in-app call",
        "propose_code_change": "Preparing a code diff", "self_modify": "Updating Aura preferences",
        "get_skills": "Reading Aura skills",
    }

    async def report(step: str, kind: str, title: str, status: str = "completed",
                     detail: str = ""):
        # One visible item per step; every transition is emitted to the UI.
        existing = next((item for item in activity if item["step"] == step), None)
        if existing is None:
            existing = {"step": step, "kind": kind, "title": title, "status": status,
                        "detail": detail[:180], "ts": time.time()}
            activity.append(existing)
        else:
            existing.update({"kind": kind, "title": title, "status": status,
                             "detail": detail[:180], "ts": time.time()})
        if activity_sink is not None:
            await activity_sink({"type": "activity", "conversation_id": conversation_id,
                                 "activity": dict(existing)})

    await report("request", "request", "Request received", "running",
                 "Starting a structured agent run.")
    for step_index in range(8):
        model_step = f"model-{step_index + 1}"
        await report(model_step, "model", "Contacting model", "running")
        try:
            response = await client.chat(history, tools=tool_definitions() if client.enabled else None,
                                         task=task, requested=provider)
        except Exception:
            await report(model_step, "model", "Model request failed", "error",
                         "The model could not be reached.")
            raise
        await report(model_step, "model", "Model response received",
                     detail=response.get("provider_name") or response.get("provider") or "Model")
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
            await report("complete", "complete", "Response ready")
            return {"message": message.get("content", ""), "tool_calls": tool_calls,
                    "history": history, "code_patches": code_patches, "activity": activity, **metadata}
        for call_index, call in enumerate(tool_calls):
            function = call.get("function", {})
            name = function.get("name", "")
            raw = function.get("arguments", "{}")
            title = tool_titles.get(name, name.replace("_", " ").title() or "Tool step")
            tool_step = f"tool-{step_index + 1}-{call_index + 1}"
            await report(tool_step, "tool", title, "running")
            try:
                result = await execute_tool(user_id, name, raw)
            except Exception:
                result = {"error": "The tool could not be completed."}
                await report(tool_step, "tool", title, "error", "The tool could not be completed.")
            else:
                if result.get("error"):
                    await report(tool_step, "tool", title, "error", "The tool returned an error.")
                elif result.get("requires_confirmation"):
                    await report(tool_step, "tool", title, "awaiting_approval",
                                 "Waiting for your approval.")
                elif name == "call_user" and result.get("call_id"):
                    await report(tool_step, "tool", title, "awaiting_approval",
                                 "Waiting for you to answer the call.")
                else:
                    await report(tool_step, "tool", title)
            if name == "propose_code_change" and result.get("requires_confirmation"):
                pending = PENDING_CODE_PATCHES.get(result.get("confirmation_id"))
                if pending and pending["user_id"] == user_id:
                    public_patch = _public_code_patch(pending)
                    if public_patch not in code_patches:
                        code_patches.append(public_patch)
            history.append({"role": "tool", "tool_call_id": call.get("id", random_id("call")),
                            "name": name, "content": json.dumps(result, ensure_ascii=False)})
    await report("limit", "complete", "Tool-step limit reached", "error",
                 "Please choose the next step.")
    return {"message": "I reached the tool-step limit. Please tell me which step you want to continue.",
            "tool_calls": [], "history": history, "code_patches": code_patches, "activity": activity,
            "provider": attempted[-1] if attempted else None,
            "provider_name": "AuraAI", "route": route}


async def chat_stream(user_id: str, conversation_id: str, messages: list[dict],
                      provider: str | None = None, task: str | None = None):
    """Stream safe activity events first, then readable model text chunks."""
    queue = asyncio.Queue(maxsize=100)

    async def activity_sink(event: dict):
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            pass

    run_task = asyncio.create_task(run_chat(user_id, conversation_id, messages,
                                            provider=provider, task=task,
                                            activity_sink=activity_sink))
    try:
        while True:
            if run_task.done() and queue.empty():
                break
            try:
                event = await asyncio.wait_for(queue.get(), timeout=0.05)
            except asyncio.TimeoutError:
                continue
            yield event
        result = await run_task
        text = result.get("message", "")
        for patch in result.get("code_patches", []):
            yield {"type": "code_patch_requested", "patch": patch}
        yield {"type": "route", "provider": result.get("provider"),
               "provider_name": result.get("provider_name"), "route": result.get("route", {})}
        chunks = [text[i:i + 24] for i in range(0, len(text), 24)] or [""]
        for chunk in chunks:
            yield {"type": "token", "content": chunk}
            await asyncio.sleep(0.015)
        yield {"type": "done", "message": text}
    finally:
        # If a browser disconnects, do not leave a model/tool loop running.
        if not run_task.done():
            run_task.cancel()
            try:
                await run_task
            except asyncio.CancelledError:
                pass

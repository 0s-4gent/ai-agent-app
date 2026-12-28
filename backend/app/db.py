"""Small SQLite persistence layer with no external database service."""
import json
import sqlite3
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    name TEXT,
    picture TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conv_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    tool_calls TEXT,
    ts TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    user_id TEXT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    base_url TEXT,
    api_key TEXT,
    model TEXT,
    enabled INTEGER DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS plugins (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    enabled INTEGER DEFAULT 0,
    credentials TEXT,
    account TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS settings (
    user_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    content TEXT NOT NULL,
    updated_at TEXT DEFAULT (datetime('now'))
);
"""
DEFAULT_AGENTS = [
    {"key": "openwebui", "name": "Open WebUI", "kind": "openwebui", "model": ""},
    {"key": "openhands", "name": "OpenHands Agent Canvas", "kind": "openhands", "model": ""},
    {"key": "hermes", "name": "Hermes Agent", "kind": "hermes", "model": ""},
    {"key": "qwen3-8-27b", "name": "Qwen3.8 27B (Abliterated)", "kind": "model", "model": "Qwen3.8-27B-Abliterated"},
    {"key": "qwen3-5-9b", "name": "Qwen3.5 9B (Abliterated)", "kind": "model", "model": "Qwen3.5-9B-Abliterated"},
]


@contextmanager
def connect():
    conn = sqlite3.connect(str(config.DB_PATH), timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def init_db():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)
        # Migrate databases created by the first scaffold.
        if "account" not in _columns(conn, "plugins"):
            conn.execute("ALTER TABLE plugins ADD COLUMN account TEXT")
        # Older scaffold rows did not have uniqueness constraints. Remove only
        # duplicate plugin/skill rows, retaining the newest row.
        conn.execute("""DELETE FROM plugins WHERE rowid NOT IN (
            SELECT MAX(rowid) FROM plugins GROUP BY user_id, name)""")
        conn.execute("""DELETE FROM skills WHERE rowid NOT IN (
            SELECT MAX(rowid) FROM skills GROUP BY user_id, name)""")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_plugins_user_name ON plugins(user_id, name)")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_skills_user_name ON skills(user_id, name)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conv_id, id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_agents_user ON agents(user_id)")


def ensure_user_agents(user_id: str):
    """Create a lightweight, per-user set of configurable sub-agents."""
    with connect() as conn:
        for item in DEFAULT_AGENTS:
            conn.execute(
                "INSERT OR IGNORE INTO agents (id,user_id,name,kind,base_url,api_key,model,enabled) "
                "VALUES (?,?,?,?,?,?,?,0)",
                (f"{user_id}:{item['key']}", user_id, item["name"], item["kind"], "", "", item["model"]),
            )


def to_json_safe(row):
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def get_settings(user_id: str) -> dict:
    with connect() as conn:
        row = conn.execute("SELECT payload FROM settings WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        return {}
    try:
        return json.loads(row["payload"])
    except (TypeError, ValueError):
        return {}


def put_settings(user_id: str, payload: dict):
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO settings (user_id,payload) VALUES (?,?)",
            (user_id, json.dumps(payload)),
        )


def list_skills(user_id: str) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT name,content,updated_at FROM skills WHERE user_id=? ORDER BY name", (user_id,)
        ).fetchall()
    return [to_json_safe(row) for row in rows]


def save_skill(user_id: str, name: str, content: str):
    with connect() as conn:
        conn.execute(
            "INSERT INTO skills (user_id,name,content,updated_at) VALUES (?,?,?,datetime('now')) "
            "ON CONFLICT(user_id,name) DO UPDATE SET content=excluded.content, updated_at=datetime('now')",
            (user_id, name, content),
        )


def get_plugin(user_id: str, key: str):
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM plugins WHERE user_id=? AND name=?", (user_id, key)
        ).fetchone()


def put_plugin(user_id: str, key: str, enabled: bool, credentials: dict | None = None,
               account: str = ""):
    plugin_id = f"{user_id}:{key}"
    with connect() as conn:
        conn.execute(
            "INSERT INTO plugins (id,user_id,name,enabled,credentials,account) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(user_id,name) DO UPDATE SET enabled=excluded.enabled, "
            "credentials=excluded.credentials, account=excluded.account",
            (plugin_id, user_id, key, int(enabled), json.dumps(credentials or {}), account),
        )


def list_plugins(user_id: str) -> dict[str, dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM plugins WHERE user_id=?", (user_id,)).fetchall()
    return {row["name"]: to_json_safe(row) for row in rows}


def list_agents(user_id: str) -> list[dict]:
    ensure_user_agents(user_id)
    with connect() as conn:
        rows = conn.execute("SELECT * FROM agents WHERE user_id=? ORDER BY name", (user_id,)).fetchall()
    return [to_json_safe(row) for row in rows]


def save_agent(user_id: str, agent_id: str, data: dict):
    with connect() as conn:
        existing = conn.execute("SELECT api_key FROM agents WHERE id=? AND user_id=?",
                                (agent_id, user_id)).fetchone()
        api_key = data.get("api_key", "")
        # A blank password field means “keep the saved key”, not “erase it”.
        if not api_key and existing:
            api_key = existing["api_key"]
        conn.execute(
            "UPDATE agents SET name=?, kind=?, base_url=?, api_key=?, model=?, enabled=? "
            "WHERE id=? AND user_id=?",
            (data.get("name", ""), data.get("kind", "model"), data.get("base_url", ""),
             api_key, data.get("model", ""), int(bool(data.get("enabled", False))),
             agent_id, user_id),
        )


def add_agent(user_id: str, agent_id: str, data: dict):
    with connect() as conn:
        conn.execute(
            "INSERT INTO agents (id,user_id,name,kind,base_url,api_key,model,enabled) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (agent_id, user_id, data.get("name", "Custom agent"), data.get("kind", "model"),
             data.get("base_url", ""), data.get("api_key", ""), data.get("model", ""),
             int(bool(data.get("enabled", True))),
            )
        )


def delete_agent(user_id: str, agent_id: str):
    with connect() as conn:
        conn.execute("DELETE FROM agents WHERE id=? AND user_id=?", (agent_id, user_id))

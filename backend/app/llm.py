"""OpenAI-compatible model client backed by automatic free-provider routing."""
import httpx

from . import config, db
from .providers import ProviderRouter, ProviderUnavailable, chat_completions_url


class LLMClient:
    """Load model settings from the environment or the signed-in user's settings.

    Built-in free routes are enabled by default. A keyword-based offline demo is
    used only when the user explicitly enables it; normal chats never pretend
    that a simulated response came from a model.
    """

    def __init__(self, user_id: str | None = None):
        saved = db.get_settings(user_id) if user_id else {}
        self.settings = saved
        self.router = ProviderRouter(saved)
        self.enabled = any(p.enabled and p.configured for p in self.router.providers)
        self.allow_offline_demo = bool(saved.get("routing", {}).get("allow_offline_demo", config.OFFLINE_DEMO))
        # Legacy fields remain available to older frontend code, but routing is
        # now the source of truth for actual requests.
        legacy = saved.get("llm", {})
        self.base_url = legacy.get("base_url") or config.LLM_BASE_URL
        self.api_key = legacy.get("api_key", config.LLM_API_KEY)
        self.model = legacy.get("model") or config.LLM_MODEL
        self.allow_no_key = bool(legacy.get("allow_no_key", config.LLM_ALLOW_NO_KEY))

    async def chat(self, messages: list[dict], tools=None, temperature: float = 0.7,
                   task: str | None = None, requested: str | None = None) -> dict:
        if self.enabled:
            try:
                return await self.router.chat(messages, tools=tools, temperature=temperature,
                                              task=task, requested=requested)
            except ProviderUnavailable:
                if not self.allow_offline_demo:
                    raise
                # Opt-in fallback only. It is labelled explicitly and never
                # reported as a response from a real model.
                result = demo_chat(messages)
                result["provider"] = "offline_demo"
                result["provider_name"] = "Offline demo (explicitly enabled)"
                result["route"] = {"task": task or "general", "attempted": ["offline_demo"]}
                return result
        if self.allow_offline_demo:
            result = demo_chat(messages)
            result["provider"] = "offline_demo"
            result["provider_name"] = "Offline demo (explicitly enabled)"
            result["route"] = {"task": "general", "attempted": ["offline_demo"]}
            return result
        raise ProviderUnavailable([{"provider": "router", "error": "No model endpoint is configured. Add a free route or a local model in Settings → Agents & models."}])


def _last_user(messages: list[dict]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            content = message.get("content", "")
            return content if isinstance(content, str) else str(content)
    return ""


def demo_chat(messages: list[dict]) -> dict:
    """Explicit offline fallback; normal routing does not call this function."""
    text = _last_user(messages).lower()
    if "agent" in text or "model" in text:
        reply = ("I can coordinate Open WebUI, OpenHands, Hermes, and Qwen endpoints. "
                 "Open Settings → Agents & models to add an endpoint. This is the explicit offline demo mode.")
    elif "plugin" in text or "connect" in text or "gmail" in text:
        reply = ("Open Settings → Plugins to connect Gmail, Drive, Docs, Sheets, Slides, "
                 "Dropbox, Notion, Linear, or Supabase. You stay in control of every connection.")
    elif "call" in text or "voice" in text:
        reply = ("I can ring your app and have a real-time voice conversation. Use the voice call button, "
                 "allow microphone access, and I’ll choose an Indian English voice when available.")
    elif "skill" in text or "modify" in text or "edit" in text:
        reply = ("I can improve my persona, theme, and skills through the guarded Self-modify tools. "
                 "Open Settings → Skills to review or edit what I have learned.")
    else:
        reply = ("Namaste! I’m AuraAI in explicit offline demo mode. The interface, voice calls, plugins, "
                 "agents, and self-modification can be explored, but this is not a live model response. "
                 "Enable a free provider or add a local endpoint in Settings → Agents & models for real AI.")
    return {"choices": [{"message": {"role": "assistant", "content": reply}}]}

"""Free-provider discovery and resilient OpenAI-compatible routing.

The router never sends credentials to the browser. It tries a provider only when
that provider is configured, remembers short rate-limit cooldowns in memory, and
falls back when a provider returns a quota, authentication, or server error.
"""
from __future__ import annotations

import asyncio
import copy
import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from . import config


# Provider quotas are shared by the app's outbound IP, not by one chat request.
# Keep short cooldowns for the life of the server so failover remains effective.
_COOLDOWN_STORE: dict[str, float] = {}
_LAST_ERRORS: dict[str, dict] = {}
_LAST_SUCCESS: dict[str, float] = {}


def _record_error(provider: "Provider", message: str, status: int | None = None):
    _LAST_SUCCESS.pop(provider.key, None)
    _LAST_ERRORS[provider.key] = {"error": message[:400], "status": status, "checked_at": time.time()}


def _record_success(provider: "Provider"):
    _LAST_ERRORS.pop(provider.key, None)
    _LAST_SUCCESS[provider.key] = time.time()


@dataclass
class Provider:
    key: str
    name: str
    base_url: str
    model: str
    api_key: str = ""
    enabled: bool = True
    anonymous: bool = False
    allow_no_key: bool = True
    supports_tools: bool = True
    timeout: int = 90
    privacy: str = "Check the provider's current privacy policy."
    task_weights: dict[str, float] = field(default_factory=dict)

    @property
    def url(self) -> str:
        return chat_completions_url(self.base_url)

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.model and (self.api_key or self.anonymous or self.allow_no_key))

    def public(self) -> dict:
        return {
            "key": self.key, "name": self.name, "base_url": self.base_url,
            "model": self.model, "enabled": self.enabled, "anonymous": self.anonymous,
            "allow_no_key": self.allow_no_key, "supports_tools": self.supports_tools,
            "configured": self.configured, "has_api_key": bool(self.api_key),
            "privacy": self.privacy, "timeout": self.timeout,
        }


def chat_completions_url(base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        return ""
    if base.endswith("/chat/completions"):
        return base
    # Free.ai also accepts /v1/chat (without completions); the completions route
    # is the common denominator and is supported by the providers used here.
    return f"{base}/chat/completions"


def _provider(key: str, name: str, base_url: str, model: str, **kwargs) -> Provider:
    return Provider(key=key, name=name, base_url=base_url, model=model, **kwargs)


def default_providers() -> list[Provider]:
    """Built-in routes are real network providers, not simulated responses.

    Anonymous gateways have per-IP limits and can change. The router treats them
    as best-effort free routes and falls back rather than pretending to succeed.
    """
    return [
        _provider(
            "free_ai", "Free.ai · free pool", "https://api.free.ai/v1", "mistral",
            anonymous=True, supports_tools=True,
            privacy="Anonymous free pool; provider terms and limits apply. Do not send sensitive data.",
            task_weights={"code": 1.0, "reasoning": 1.0, "general": 1.0},
        ),
        _provider(
            "kilo", "Kilo · Auto Free", "https://api.kilo.ai/api/gateway", "kilo-auto/free",
            anonymous=True, supports_tools=True,
            privacy="Kilo warns that free-route prompts may be logged by upstream providers.",
            task_weights={"code": 0.9, "reasoning": 0.8, "general": 0.9},
        ),
        _provider(
            "pollinations", "Pollinations Classic · free", "https://text.pollinations.ai/openai", "gpt-oss-20b",
            anonymous=True, supports_tools=True,
            privacy="Anonymous Classic route; prompts may be cached/logged by the public gateway.",
            task_weights={"code": 0.7, "reasoning": 0.65, "general": 0.75},
        ),
        _provider(
            "groq", "Groq · free tier", "https://api.groq.com/openai/v1", "openai/gpt-oss-20b",
            api_key="", anonymous=False, allow_no_key=False, supports_tools=True,
            privacy="Free tier requires an API key. Check Groq's current limits and data policy.",
            task_weights={"code": 1.0, "reasoning": 0.9, "general": 0.95},
        ),
        _provider(
            "openrouter", "OpenRouter · free models", "https://openrouter.ai/api/v1", "openrouter/free",
            api_key="", anonymous=False, allow_no_key=False, supports_tools=True,
            privacy="Free models require an API key. Provider data-use settings and limits apply.",
            task_weights={"code": 0.9, "reasoning": 0.85, "general": 0.9},
        ),
        _provider(
            "llm7", "LLM7 · anonymous", "https://api.llm7.io/v1", "default",
            api_key="", anonymous=True, supports_tools=True,
            privacy="Anonymous gateway; model availability and shared rate limits vary.",
            task_weights={"general": 0.55},
        ),
        _provider(
            "ovh", "OVH AI Endpoints · anonymous", "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1", "gpt-oss-120b",
            anonymous=True, supports_tools=True,
            privacy="Anonymous OVH endpoint; per-IP/model limits apply.",
            task_weights={"reasoning": 0.5},
        ),
        _provider(
            "ollama", "Local Ollama", "http://127.0.0.1:11434/v1", "qwen3.5:0.8b",
            api_key="", anonymous=True, enabled=False,
            privacy="Runs on your own machine; enable only after starting Ollama and pulling a model.",
            task_weights={"code": 0.8, "reasoning": 0.6},
        ),
    ]


class ProviderError(Exception):
    def __init__(self, provider: str, message: str, status: int | None = None,
                 retry_after: int | None = None, retryable: bool = True):
        super().__init__(message)
        self.provider = provider
        self.message = message
        self.status = status
        self.retry_after = retry_after
        self.retryable = retryable


class ProviderUnavailable(Exception):
    """Raised after every real route has been tried and failed.

    The message keeps a short, human-readable trace of the failover: which
    routes were attempted and why each one was skipped or rejected. That is how
    the UI can explain an outage instead of a generic error, without inventing a
    successful model response.
    """

    def __init__(self, errors: list[dict]):
        self.errors = errors
        summary = []
        for error in errors[:3]:
            key = str(error.get("provider", "route"))
            detail = str(error.get("error") or error.get("status") or "failed").strip()
            summary.append(f"{key}: {detail[:70]}")
        if len(errors) > 3:
            summary.append(f"and {len(errors) - 3} more")
        suffix = "; ".join(summary)
        base = "No configured model provider is currently available."
        super().__init__(f"{base} Tried {len(errors)} route(s): {suffix}" if suffix else base)


def _apply_env(providers: list[Provider]) -> list[Provider]:
    """Allow environment-based customisation without putting secrets in source."""
    import os
    mapping = {
        "FREE_AI_API_KEY": ("free_ai", "api_key"),
        "KILO_API_KEY": ("kilo", "api_key"),
        "POLLINATIONS_API_KEY": ("pollinations", "api_key"),
        "LLM7_API_KEY": ("llm7", "api_key"),
        "OVH_API_KEY": ("ovh", "api_key"),
        "GROQ_API_KEY": ("groq", "api_key"),
        "GROQ_MODEL": ("groq", "model"),
        "OPENROUTER_API_KEY": ("openrouter", "api_key"),
        "OPENROUTER_MODEL": ("openrouter", "model"),
        "OLLAMA_BASE_URL": ("ollama", "base_url"),
        "OLLAMA_MODEL": ("ollama", "model"),
    }
    for env_name, (key, field_name) in mapping.items():
        value = os.environ.get(env_name)
        provider = next((p for p in providers if p.key == key), None)
        if value is not None and provider is not None:
            setattr(provider, field_name, value)
    # A JSON environment variable is useful for a VPS with many custom routes.
    raw = os.environ.get("AURA_PROVIDERS_JSON")
    if raw:
        try:
            custom = json.loads(raw)
            if isinstance(custom, list):
                for item in custom:
                    if isinstance(item, dict) and item.get("key"):
                        providers.append(Provider(**{k: v for k, v in item.items() if k in Provider.__dataclass_fields__}))
        except (ValueError, TypeError):
            pass
    return providers


def _classify_task(messages: list[dict], hint: str | None = None) -> str:
    if hint in {"code", "reasoning", "general", "voice", "plugin"}:
        return hint
    text = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user").lower()
    if any(word in text for word in ("code", "debug", "python", "javascript", "github", "error", "build", "deploy")):
        return "code"
    if any(word in text for word in ("plan", "reason", "explain", "compare", "strategy", "analyse", "analyze")):
        return "reasoning"
    if any(word in text for word in ("call", "voice", "speak", "listen")):
        return "voice"
    if any(word in text for word in ("gmail", "drive", "notion", "plugin", "email", "sheet", "dropbox", "linear")):
        return "plugin"
    return "general"


class ProviderRouter:
    def __init__(self, settings: dict | None = None):
        self.settings = settings or {}
        self.providers = _apply_env(default_providers())
        self._merge_saved(settings or {})
        if not config.FREE_ROUTING_ENABLED:
            for provider in self.providers:
                if provider.key in {"free_ai", "kilo", "pollinations", "groq", "openrouter", "llm7", "ovh"}:
                    provider.enabled = False
        routing = self.settings.get("routing", {})
        # New settings use provider/fallback; accept the older aliases too.
        selected = routing.get("provider", routing.get("selected", "auto"))
        fallback = routing.get("fallback", routing.get("auto_fallback", True))
        self.routing = {
            "mode": routing.get("mode", "auto"),
            "selected": selected,
            "provider": selected,
            "auto_fallback": fallback,
            "fallback": fallback,
            "disabled": list(routing.get("disabled", [])),
            "task_providers": dict(routing.get("task_providers", {})),
        }
        # Short-lived cooldowns prevent immediately retrying an exhausted route.
        self.cooldowns: dict[str, float] = _COOLDOWN_STORE
        self.last_route: dict[str, Any] = {}

    def _merge_saved(self, saved: dict):
        saved_providers = saved.get("providers", {})
        if isinstance(saved_providers, dict):
            for key, values in saved_providers.items():
                if not isinstance(values, dict):
                    continue
                existing = next((p for p in self.providers if p.key == key), None)
                if existing is None:
                    existing = Provider(key=key, name=values.get("name", key), base_url="", model="")
                    self.providers.append(existing)
                for field_name in ("name", "base_url", "model", "api_key", "enabled", "anonymous",
                                   "allow_no_key", "supports_tools", "timeout", "privacy"):
                    if field_name in values:
                        setattr(existing, field_name, values[field_name])
        legacy = saved.get("llm", {})
        if isinstance(legacy, dict) and legacy.get("base_url"):
            custom = next((p for p in self.providers if p.key == "custom_main"), None)
            if custom is None:
                custom = Provider(key="custom_main", name="Custom main endpoint", base_url="", model="")
                self.providers.append(custom)
            custom.base_url = legacy.get("base_url", "")
            custom.model = legacy.get("model", "qwen3-8b")
            if legacy.get("api_key") or not config.LLM_API_KEY or legacy.get("clear_api_key"):
                custom.api_key = legacy.get("api_key", "")
            else:
                custom.api_key = config.LLM_API_KEY
            custom.enabled = bool(legacy.get("enabled", True))
            custom.allow_no_key = bool(legacy.get("allow_no_key", False))
            custom.anonymous = not bool(custom.api_key) and custom.allow_no_key
        # Environment-based main endpoint support (used by run.sh, Docker, and
        # Oracle) must feed the same router as Settings → Agents & models.
        if config.LLM_BASE_URL and not any(p.key == "custom_main" and p.base_url for p in self.providers):
            custom = next((p for p in self.providers if p.key == "custom_main"), None)
            if custom is None:
                custom = Provider(key="custom_main", name="Custom main endpoint", base_url="", model="")
                self.providers.append(custom)
            custom.base_url = config.LLM_BASE_URL
            custom.model = config.LLM_MODEL
            custom.api_key = config.LLM_API_KEY
            custom.enabled = config.LLM_ENABLED
            custom.allow_no_key = config.LLM_ALLOW_NO_KEY
            custom.anonymous = not bool(custom.api_key) and custom.allow_no_key
        # Explicit user disabling of a built-in route is supported in settings.
        for key, values in (saved.get("provider_enabled", {}) or {}).items():
            provider = next((p for p in self.providers if p.key == key), None)
            if provider and isinstance(values, dict) and "enabled" in values:
                provider.enabled = bool(values["enabled"])

    def public_status(self) -> dict:
        now = time.time()
        providers = []
        for provider in self.providers:
            item = provider.public()
            last_error = _LAST_ERRORS.get(provider.key)
            item["status"] = (
                "disabled" if not provider.enabled else
                "needs_configuration" if not provider.configured else
                "cooling_down" if self.cooldowns.get(provider.key, 0) > now else
                "error" if last_error else
                "ready" if provider.key in _LAST_SUCCESS else "configured"
            )
            item["cooldown_seconds"] = max(0, int(self.cooldowns.get(provider.key, 0) - now))
            item["last_error"] = last_error["error"] if last_error else ""
            item["last_checked"] = last_error["checked_at"] if last_error else _LAST_SUCCESS.get(provider.key)
            providers.append(item)
        return {"providers": providers, "routing": self.routing,
                "defaults": {"mode": "auto", "auto_fallback": True}}
    def candidates(self, messages: list[dict], hint: str | None = None, requested: str | None = None) -> list[Provider]:
        disabled = set(self.routing.get("disabled", []))
        task = _classify_task(messages, hint)
        available = [p for p in self.providers if p.enabled and p.configured and p.key not in disabled]
        # Never immediately retry a provider whose quota/rate-limit cooldown is active.
        available = [p for p in available if self.cooldowns.get(p.key, 0) <= time.time()]
        requested = requested or self.routing.get("provider", self.routing.get("selected", "auto"))
        task_preference = self.routing.get("task_providers", {}).get(task)
        if requested == "auto" and task_preference:
            requested = task_preference
        if self.routing.get("mode") == "manual" and requested == "auto":
            return []
        preferred = None
        if requested != "auto":
            preferred = next((p for p in available if p.key == requested), None)
            if preferred is not None:
                # Identity-based move: Provider values are compared by dataclass
                # equality, so two same-shaped routes must not be confused.
                available = [preferred] + [p for p in available if p is not preferred]
            elif self.routing.get("mode") == "manual" or not self.routing.get("auto_fallback", True):
                return []
        if not self.routing.get("auto_fallback", True):
            return available[:1]
        # Task weights provide a deterministic best-effort order without making
        # network health checks on every keystroke. Declaration order breaks ties
        # so the ordering never depends on provider identity or value equality.
        order = {id(p): index for index, p in enumerate(self.providers)}
        available.sort(key=lambda p: (-p.task_weights.get(task, 0.5), order.get(id(p), len(order))))
        return available

    def cooldown_report(self) -> list[dict]:
        """Explain every route that is temporarily skipped, with a retry time."""
        now = time.time()
        report = []
        for provider in self.providers:
            remaining = int(self.cooldowns.get(provider.key, 0) - now)
            if remaining > 0:
                report.append({"provider": provider.key,
                               "error": f"Rate-limit or error cooldown; retry in {remaining}s."})
        return report

    async def request(self, provider: Provider, messages: list[dict], tools=None,
                      temperature: float = 0.7) -> dict:
        """Make one real request and record its health for the status panel."""
        try:
            result = await self._request(provider, messages, tools, temperature)
        except ProviderError as exc:
            _record_error(provider, exc.message, exc.status)
            raise
        except Exception as exc:
            message = str(exc)[:300] or exc.__class__.__name__
            _record_error(provider, message)
            raise ProviderError(provider.key, message, retryable=True) from exc
        _record_success(provider)
        self.cooldowns.pop(provider.key, None)
        return result

    async def chat(self, messages: list[dict], tools=None, temperature: float = 0.7,
                   task: str | None = None, requested: str | None = None) -> dict:
        candidates = self.candidates(messages, task, requested)
        if not candidates:
            raise ProviderUnavailable(self.cooldown_report() or [
                {"provider": "router", "error": "No enabled, configured provider is available."}])
        errors: list[dict] = []
        attempted: list[str] = []
        for provider in candidates:
            if provider.key in self.cooldowns and self.cooldowns[provider.key] > time.time():
                errors.append({"provider": provider.key, "error": "Provider is in a rate-limit cooldown."})
                continue
            try:
                result = await self.request(provider, messages, tools, temperature)
                result["provider"] = provider.key
                result["provider_name"] = provider.name
                result["route"] = {"task": _classify_task(messages, task), "attempted": attempted + [provider.key]}
                self.last_route = {"provider": provider.key, "name": provider.name, "task": _classify_task(messages, task)}
                return result
            except ProviderError as exc:
                errors.append({"provider": provider.key, "status": exc.status, "error": exc.message})
                attempted.append(provider.key)
                if exc.retry_after:
                    self.cooldowns[provider.key] = time.time() + min(max(exc.retry_after, 1), 3600)
                elif exc.status in {401, 402, 403, 429}:
                    self.cooldowns[provider.key] = time.time() + 300
                elif exc.status and exc.status >= 500:
                    self.cooldowns[provider.key] = time.time() + 60
                elif exc.retryable:
                    self.cooldowns[provider.key] = time.time() + 30
                if not exc.retryable:
                    break
            except (httpx.HTTPError, asyncio.TimeoutError, ValueError) as exc:
                message = str(exc)[:300] or exc.__class__.__name__
                errors.append({"provider": provider.key, "error": message})
                attempted.append(provider.key)
                self.cooldowns[provider.key] = time.time() + 30
        raise ProviderUnavailable(errors)

    async def _request(self, provider: Provider, messages: list[dict], tools=None, temperature: float = 0.7) -> dict:
        if not provider.url:
            raise ProviderError(provider.key, "Provider has no base URL.", retryable=False)
        body: dict[str, Any] = {
            "model": provider.model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
            "max_tokens": 1200,
        }
        if tools and not provider.supports_tools:
            raise ProviderError(provider.key, "This route does not support tool calls; try another provider.", 400, retryable=True)
        if tools:
            body["tools"] = tools
        headers = {"Content-Type": "application/json"}
        if provider.api_key:
            headers["Authorization"] = f"Bearer {provider.api_key}"
        try:
            async with httpx.AsyncClient(timeout=provider.timeout) as client:
                response = await client.post(provider.url, json=body, headers=headers)
        except (httpx.HTTPError, asyncio.TimeoutError) as exc:
            raise ProviderError(provider.key, f"Network error: {str(exc)[:250]}", retryable=True) from exc
        if response.status_code >= 400:
            try:
                detail = response.json()
            except ValueError:
                detail = response.text[:300]
            message = str(detail)[:400]
            retry_after = None
            try:
                retry_after = int(response.headers.get("retry-after", ""))
            except ValueError:
                pass
            retryable = response.status_code in {400, 401, 402, 403, 404, 405, 429, 500, 502, 503, 504}
            # A model-unavailable response is safe to route elsewhere; other 400s
            # are retried without tools once by the caller only if supported.
            raise ProviderError(provider.key, message, response.status_code, retry_after, retryable)
        try:
            result = response.json()
        except ValueError as exc:
            raise ProviderError(provider.key, "Provider returned non-JSON output.", response.status_code, retryable=True) from exc
        if not isinstance(result, dict) or not result.get("choices"):
            raise ProviderError(provider.key, "Provider response did not contain a chat choice.", response.status_code, retryable=True)
        return result


# Kept for backwards compatibility with code that imports this helper from llm.
def router_for_settings(settings: dict | None = None) -> ProviderRouter:
    return ProviderRouter(settings)

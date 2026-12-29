"""Offline tests for automatic provider failover.

These tests never touch the network: `_request` is scripted, so the routing,
ordering, cooldown and error-reporting behaviour can be checked deterministically.

Run from the repository root:

    .venv/bin/python -m unittest discover -s backend/tests -t backend -v
"""
import asyncio
import time
import unittest

from app import providers
from app.providers import Provider, ProviderError, ProviderRouter, ProviderUnavailable


def completion(text: str = "hello") -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


class ScriptedRouter(ProviderRouter):
    """A router whose providers are in-memory scripts instead of real gateways."""

    def __init__(self, script: dict, settings: dict | None = None):
        super().__init__(settings or {})
        weights = {"a": {"code": 1.0, "general": 0.9},
                   "b": {"code": 0.6, "general": 0.8},
                   "c": {"code": 0.4, "general": 0.7}}
        self.providers = [
            Provider(key=key, name=key.upper(), base_url="https://example.invalid/v1",
                     model="test-model", api_key="test-key", task_weights=weights[key])
            for key in script
        ]
        self.script = {key: list(steps) for key, steps in script.items()}
        self.calls: list[str] = []

    async def _request(self, provider, messages, tools=None, temperature=0.7):
        self.calls.append(provider.key)
        step = self.script[provider.key].pop(0)
        if step == "ok":
            return completion(provider.key)
        if step == "stop":
            raise ProviderError(provider.key, "permanent failure", status=400, retryable=False)
        raise ProviderError(provider.key, f"upstream error {step}", status=step)


class FailoverTests(unittest.TestCase):
    def setUp(self):
        providers._COOLDOWN_STORE.clear()
        providers._LAST_ERRORS.clear()
        providers._LAST_SUCCESS.clear()

    def run_chat(self, router, task="general", requested=None):
        return asyncio.run(router.chat([{"role": "user", "content": "hi"}],
                                       task=task, requested=requested))

    def test_rate_limited_route_falls_back_to_the_next_one(self):
        router = ScriptedRouter({"a": [429], "b": ["ok"]})
        result = self.run_chat(router)
        self.assertEqual(result["provider"], "b")
        self.assertEqual(router.calls, ["a", "b"])
        self.assertEqual(result["route"]["attempted"], ["a", "b"])
        # A 429 puts the failing route in a cooldown instead of retrying it now.
        self.assertGreater(router.cooldowns["a"], 0)
        self.assertNotIn("b", router.cooldowns)

    def test_cooling_route_is_skipped_on_the_next_request(self):
        router = ScriptedRouter({"a": [429], "b": ["ok", "ok"]})
        self.run_chat(router)
        self.run_chat(router)
        self.assertEqual(router.calls, ["a", "b", "b"])
        self.assertEqual(router.cooldown_report()[0]["provider"], "a")
        self.assertIn("retry in", router.cooldown_report()[0]["error"])

    def test_success_clears_an_expired_cooldown(self):
        router = ScriptedRouter({"a": ["ok"], "b": ["ok"]})
        router.cooldowns["a"] = time.time() - 1  # expired, still stored
        self.assertEqual(self.run_chat(router)["provider"], "a")
        self.assertNotIn("a", router.cooldowns)

    def test_manual_without_fallback_uses_only_the_selected_route(self):
        router = ScriptedRouter({"a": [503], "b": ["ok"]},
                                {"routing": {"mode": "manual", "provider": "a", "fallback": False}})
        with self.assertRaises(ProviderUnavailable) as caught:
            self.run_chat(router)
        self.assertEqual(router.calls, ["a"])
        self.assertIn("a:", str(caught.exception))

    def test_task_weights_order_the_routes(self):
        router = ScriptedRouter({"a": ["ok"], "b": ["ok"], "c": ["ok"]})
        self.assertEqual([p.key for p in router.candidates([{"role": "user", "content": "code?"}], "code")],
                         ["a", "b", "c"])
        self.assertEqual([p.key for p in router.candidates([{"role": "user", "content": "hi"}], "general")],
                         ["a", "b", "c"])

    def test_non_retryable_error_stops_the_failover_chain(self):
        router = ScriptedRouter({"a": ["stop"], "b": ["ok"]})
        with self.assertRaises(ProviderUnavailable):
            self.run_chat(router)
        self.assertEqual(router.calls, ["a"])

    def test_all_routes_failing_explains_each_attempt(self):
        router = ScriptedRouter({"a": [429], "b": [500]})
        with self.assertRaises(ProviderUnavailable) as caught:
            self.run_chat(router)
        message = str(caught.exception)
        self.assertIn("Tried 2 route(s)", message)
        self.assertIn("a:", message)
        self.assertIn("b:", message)

    def test_cooldown_only_router_reports_retry_time(self):
        router = ScriptedRouter({"a": ["ok"]})
        router.cooldowns["a"] = 1e12  # far future
        with self.assertRaises(ProviderUnavailable) as caught:
            self.run_chat(router)
        self.assertIn("retry in", str(caught.exception))
        self.assertEqual(router.calls, [])

    def test_disabled_or_unconfigured_routes_are_never_tried(self):
        router = ScriptedRouter({"a": ["ok"], "b": ["ok"]})
        router.providers[0].enabled = False
        router.providers[1].model = ""  # not configured any more
        with self.assertRaises(ProviderUnavailable):
            self.run_chat(router)
        self.assertEqual(router.calls, [])


if __name__ == "__main__":
    unittest.main()

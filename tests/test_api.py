import json
import os
import unittest

from test_support import HOUR, NOW, DatabaseCase, counter, heartbeat
from ai_usage_dashboard import __version__, api, gateway, storage
from ai_usage_dashboard.config import Config, ConfigError, LiteLLMConfig, ServerConfig

T0 = NOW - HOUR


def quota(at, percent, seconds, **extra):
    return {
        "type": "quota",
        "limit_id": f"w{seconds}",
        "observed_at_ms": at,
        "percent_used": percent,
        "window_seconds": seconds,
    } | extra


def balance(at, value, field="credits"):
    return {"type": "balance", "field": field, "observed_at_ms": at, "value": value}


class ApiTests(DatabaseCase):
    def build(self, litellm=LiteLLMConfig(), poller=None):
        config = Config(server=ServerConfig(device_label="example-kiosk"), litellm=litellm)
        poller = poller or gateway.GatewayPoller(litellm, str(self.path))
        return api.build_dashboard(self.conn, config, poller, NOW, 24)

    def codex(self, *records, source="example-codex"):
        return self.send(*records, source=source, provider="codex")

    def test_empty_database(self):
        result = self.build()
        self.assertEqual(result["version"], __version__)
        self.assertTrue(result["stale"])
        self.assertIsNone(result["last_success_ms"])
        usage = result["providers"]["claude"]["usage"]
        self.assertEqual(usage["coverage"], "none")
        self.assertIsNone(usage["total_tokens"])
        self.assertIsNone(usage["estimated_cost_usd"])
        self.assertFalse(result["litellm"]["visible"])
        self.assertEqual(result["litellm"]["readiness"], "disabled")

    def test_usage_cost_and_models(self):
        self.codex(
            heartbeat(T0),
            counter(T0 + 10, 1000, epoch_ms=T0, model="gpt-6-sol"),
            counter(T0 + 11, 1000, epoch_ms=T0, model="codex-auto-review"),
        )
        usage = self.build()["providers"]["codex"]["usage"]
        self.assertEqual(usage["total_tokens"], 2000)
        self.assertEqual(usage["estimated_cost_usd"], "0.002000")
        self.assertTrue(usage["cost_partial"])
        models = {item["model"]: item for item in usage["models"]}
        self.assertEqual(models["gpt-6-sol"]["tokens"]["input"], 1000)
        self.assertIsNone(models["codex-auto-review"]["estimated_cost_usd"])

    def test_reported_cost_is_preferred(self):
        self.send(
            heartbeat(T0),
            counter(T0 + 10, 1000, epoch_ms=T0, model="claude-opus-5-6", cost_micro_usd=7),
            source="example-claude",
            provider="claude",
        )
        usage = self.build()["providers"]["claude"]["usage"]
        self.assertEqual(usage["estimated_cost_usd"], "0.000007")

    def test_allowances_by_duration_and_newest_source(self):
        self.codex(quota(T0, 10, 604_800), quota(T0, 20, 18_000, plan="example-plan"))
        self.codex(quota(T0 + 10, 30, 18_000), source="other-source")
        codex = self.build()["providers"]["codex"]
        self.assertEqual(codex["five_hour"]["percent_used"], 30)
        self.assertEqual(codex["weekly"]["percent_used"], 10)
        self.assertEqual(codex["plan"], "example-plan")
        self.assertTrue(codex["weekly"]["stale"])
        self.assertIsNone(self.build()["providers"]["claude"]["weekly"])

    def test_balances(self):
        storage.set_manual_value(self.conn, "codex", "credits", "5", T0)
        self.assertTrue(self.build()["providers"]["codex"]["credits"]["manual"])
        self.codex(balance(T0 + 10, "9"))
        credits = self.build()["providers"]["codex"]["credits"]
        self.assertEqual(credits, {"value": "9", "manual": False, "updated_at_ms": T0 + 10})
        self.assertEqual(self.codex(balance(T0 + 5, "1")).duplicates, 1)
        storage.set_manual_value(self.conn, "codex", "credits", "7", T0 + 20)
        self.assertEqual(self.build()["providers"]["codex"]["credits"]["value"], "7")
        self.assertEqual(storage.get_reported_values(self.conn)[0][2], "9")
        storage.clear_manual_value(self.conn, "codex", "credits")
        self.assertEqual(self.build()["providers"]["codex"]["credits"]["value"], "9")

    def test_balance_validation(self):
        for record in (
            balance(T0, ""),
            balance(T0, "x" * 33),
            balance(T0, 1),
            balance(T0, "a\n"),
            balance(T0, "1", field="other"),
        ):
            with self.subTest(record=record), self.assertRaises(ValueError):
                self.codex(record)

    def test_litellm_section_hides_configuration(self):
        key = self.path.with_name("litellm.key")
        key.write_text("sk-CANARY-key")
        os.chmod(key, 0o600)
        litellm = LiteLLMConfig(
            base_url="https://gateway.example.invalid",
            credential_file=str(key),
            scope_id="CANARY-scope",
        )

        def transport(url, headers, timeout, max_bytes):
            if "readiness" in url:
                return 200, b'{"status":"healthy"}'
            data = [] if "page=2" in url else [
                {"request_id": "r1", "startTime": "2027-01-15T07:00:00", "spend": 0.5}
            ]
            return 200, json.dumps({"data": data, "total_is_capped": True}).encode()

        poller = gateway.GatewayPoller(
            litellm, str(self.path), transport=transport, clock_ms=lambda: NOW
        )
        poller.check_readiness()
        poller.poll_spend()
        result = self.build(litellm, poller)
        section = result["litellm"]
        self.assertTrue(section["visible"])
        self.assertEqual(section["coverage"], "complete")
        self.assertEqual(section["spend_usd"], "0.50000000")
        self.assertEqual(section["requests"], 1)
        self.assertEqual(len(section["series"]), 16)
        text = json.dumps(result)
        for secret in ("CANARY", "example.invalid", str(key.parent)):
            self.assertNotIn(secret, text)

    def test_display_changes(self):
        defaults = Config().display
        for changes in ({}, {"backlight": "x"}, {"dim_percent": 0}, [], {"off_after_minutes": 1}, {"normal_percent": 0}):
            with self.subTest(changes=changes), self.assertRaises(ConfigError):
                api.change_display(self.conn, defaults, changes, NOW)
        api.change_display(self.conn, defaults, {"always_on": True, "normal_percent": 70, "dim_percent": 45}, NOW)
        view = api.display_view(self.conn, defaults, None, False)
        self.assertTrue(view["always_on"])
        self.assertEqual((view["normal_percent"], view["dim_percent"]), (70, 45))
        self.assertNotIn("touchscreen", view)


if __name__ == "__main__":
    unittest.main()

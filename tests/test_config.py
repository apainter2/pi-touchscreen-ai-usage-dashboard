import ipaddress
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

import test_support  # noqa: F401  (adds src to the path)
from ai_usage_dashboard.config import (
    CollectorTimes,
    ConfigError,
    DisplayConfig,
    collector_times,
    load_config,
    parse_config,
    validate_display_policy,
)

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "dashboard.example.toml"

LAN_HOST = ipaddress.ip_network("10.0.0.0/8")[5]


class ConfigTests(unittest.TestCase):
    def test_example_file_matches_defaults(self):
        self.assertEqual(load_config(EXAMPLE), parse_config({}))

    def test_rejected_values(self):
        cases = [
            ("server", "host", "0.0.0.0"),
            ("server", "host", "localhost"),
            ("server", "host", "192.0.2.1"),
            ("server", "port", 0),
            ("server", "port", 65536),
            ("server", "port", True),
            ("server", "unknown", 1),
            ("storage", "retention_days", 4),
            ("storage", "retention_days", True),
            ("collection", "gap_after_seconds", 0),
            ("collection", "stale_after_seconds", 1.5),
            ("litellm", "scope_type", "team"),
            ("litellm", "timeout_seconds", 0),
            ("litellm", "base_url", "http://gateway.example.invalid"),
            ("litellm", "base_url", "ftp://127.0.0.1"),
            ("litellm", "base_url", "https://user:pass@gateway.example.invalid"),
            ("litellm", "base_url", "https://gateway.example.invalid/?a=1"),
            ("litellm", "base_url", "https://gateway.example.invalid/?"),
            ("litellm", "base_url", "https://gateway.example.invalid/#x"),
            ("litellm", "base_url", "https://gateway.example.invalid:99999"),
            ("display", "normal_percent", 0),
            ("display", "normal_percent", 101),
            ("display", "dim_percent", True),
            ("display", "dim_after_minutes", 0),
            ("display", "dim_after_minutes", 45),
            ("display", "always_on", 1),
            ("display", "backlight", ""),
        ]
        for section, key, value in cases:
            with self.subTest(section=section, key=key, value=value):
                data = {section: {key: value}}
                if key == "base_url":
                    data[section]["scope_id"] = "example-scope"
                with self.assertRaises(ConfigError):
                    parse_config(data)

    def test_lan_http_needs_an_explicit_opt_in(self):
        def parse(url, allowed):
            values = {"base_url": url, "scope_id": "example-scope", "allow_lan_http": allowed}
            return parse_config({"litellm": values})

        lan = f"http://{LAN_HOST}:4000"
        self.assertEqual(parse(lan, True).litellm.base_url, lan)
        for url, allowed in (
            (lan, False),
            (lan, 1),
            ("http://gateway.example.invalid", True),
            ("http://203.0.113.5:4000", True),
            (f"http://user:pass@{LAN_HOST}", True),
        ):
            with self.subTest(url=url, allowed=allowed), self.assertRaises(ConfigError):
                parse(url, allowed)

    def test_collector_times_are_optional(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "collector.toml"
            self.assertEqual(collector_times(path), CollectorTimes())
            for text, expected in (
                ("[codex]\nenabled = true\n", CollectorTimes(300, 60)),
                (
                    "[transfer]\ninterval_seconds = 90\n[claude]\nenabled = true\n"
                    'claude_binary = "x"\n'
                    "limits_interval_seconds = 600\n",
                    CollectorTimes(600, 90),
                ),
                ("[codex]\nenabled = false\n[claude]\nenabled = true\n", CollectorTimes()),
                ('[transfer]\ninterval_seconds = "x"\n[codex]\nenabled = true\n', CollectorTimes()),
                ("codex = 1\n", CollectorTimes()),
                ("not toml", CollectorTimes()),
            ):
                path.write_text(text)
                self.assertEqual(collector_times(path), expected)

    def test_unknown_section(self):
        with self.assertRaises(ConfigError):
            parse_config({"extra": {}})

    def test_accepted_urls(self):
        for url in (
            "https://gateway.example.invalid/prefix/path",
            "http://127.0.0.1:4000",
            "http://[::1]:4000/llm",
            "http://localhost:4000",
        ):
            with self.subTest(url=url):
                parse_config({"litellm": {"base_url": url, "scope_id": "example-scope"}})

    def test_scope_id_required_with_base_url(self):
        with self.assertRaises(ConfigError):
            parse_config({"litellm": {"base_url": "https://gateway.example.invalid"}})

    def test_display_validator_needs_every_field(self):
        values = asdict(DisplayConfig())
        self.assertEqual(validate_display_policy(values), DisplayConfig())
        del values["dim_percent"]
        with self.assertRaises(ConfigError):
            validate_display_policy(values)


if __name__ == "__main__":
    unittest.main()

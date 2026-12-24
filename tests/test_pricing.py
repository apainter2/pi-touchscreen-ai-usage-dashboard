import unittest

import test_support  # noqa: F401  (adds src to the path)
from ai_usage_dashboard.pricing import estimate_micro_usd, table


class PricingTests(unittest.TestCase):
    def test_disjoint_categories_and_reasoning_excluded(self):
        tokens = {"input": 1000, "cached_input": 1000, "cache_write": 1000, "output": 1000}
        self.assertEqual(estimate_micro_usd("claude-opus-5-6", tokens), 29200)
        self.assertEqual(
            estimate_micro_usd("claude-opus-5-6", tokens | {"reasoning_output": 999}), 29200
        )

    def test_tier_boundaries(self):
        cases = [
            ("gpt-6-sol", 272_000, 544_000),
            ("gpt-6-sol", 272_001, 1_088_004),
            ("claude-haiku-5-5", 100_000, 10_000),
            ("claude-haiku-5-5", 100_001, 50_001),  # 50,000.5 rounds up
        ]
        for model, count, expected in cases:
            with self.subTest(model=model, count=count):
                self.assertEqual(estimate_micro_usd(model, {"input": count}), expected)

    def test_long_rate_covers_whole_request(self):
        tokens = {"input": 200_000, "cached_input": 100_000, "output": 10}
        self.assertEqual(estimate_micro_usd("gpt-6-sol", tokens), 800_000 + 40_000 + 150)

    def test_rounds_once_at_the_end(self):
        tokens = {"input": 4, "cached_input": 40}  # 0.4 + 0.4
        self.assertEqual(estimate_micro_usd("claude-haiku-5-5", tokens), 1)

    def test_unknown_and_unpriced(self):
        self.assertIsNone(estimate_micro_usd("codex-auto-review", {"input": 1}))
        self.assertIsNone(estimate_micro_usd(None, {}))
        self.assertIsNone(estimate_micro_usd("gpt-5.5", {"cache_write": 1}))
        self.assertEqual(estimate_micro_usd("gpt-5.5", {"cache_write": 0, "input": 1}), 5)

    def test_date_suffix_only(self):
        self.assertEqual(estimate_micro_usd("claude-haiku-4-5-20251001", {"input": 1}), 1)
        self.assertIsNone(estimate_micro_usd("claude-haiku-4-5-latest", {"input": 1}))

    def test_table_is_versioned(self):
        self.assertEqual(table()["version"], "2026-12-23")
        self.assertEqual(len(table()["sources"]), 2)


if __name__ == "__main__":
    unittest.main()

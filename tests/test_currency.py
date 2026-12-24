"""Daily exchange rate, its storage and the served currency."""

from datetime import datetime, timedelta

from test_support import NOW, DatabaseCase

from ai_usage_dashboard import currency, storage
from ai_usage_dashboard.config import ConfigError, parse_config

FEED = (
    b"<Cube><Cube time='2030-01-09'><Cube currency='USD' rate='1.2000'/>"
    b"<Cube currency='GBP' rate='0.90000'/></Cube></Cube>"
)


class CurrencyTests(DatabaseCase):
    def updater(self, transport):
        return currency.RateUpdater("GBP", self.path, lambda: NOW, transport)

    def test_rate_is_a_quotient_of_the_euro_rates(self):
        self.assertEqual(currency.parse_rate(FEED, "GBP"), ("0.750000", "2030-01-09"))

    def test_bad_feeds_are_refused(self):
        for body in (
            b"",
            FEED.replace(b"GBP", b"SEK"),
            FEED.replace(b"USD", b"SEK"),
            FEED.replace(b"1.2000", b"0"),
            FEED.replace(b"1.2000", b"1.2.0"),
            FEED.replace(b"0.90000", b"90000"),
            FEED.replace(b"2030-01-09", b"2030-13-09"),
        ):
            with self.subTest(body=body):
                self.assertIsNone(currency.parse_rate(body, "GBP"))

    def test_failure_keeps_the_last_rate(self):
        self.assertEqual(currency.current(self.conn, "GBP")["code"], "USD")
        self.assertTrue(self.updater(lambda *_: (200, FEED)).update())

        def broken(*_):
            raise TimeoutError

        for transport in (broken, lambda *_: (503, b""), lambda *_: (200, b"<html>")):
            self.assertFalse(self.updater(transport).update())
        expected = {"code": "GBP", "rate": "0.750000", "rate_date": "2030-01-09"}
        self.assertEqual(currency.current(self.conn, "GBP"), expected)
        self.assertEqual(currency.current(self.conn, "USD")["rate"], "1")

    def test_schedule_follows_publication(self):
        def at(day, hour, minute):
            return datetime(2030, 1, day, hour, minute, tzinfo=currency.ZONE)

        # 9 January 2030 is a Wednesday.
        wednesday = at(9, 16, 10)
        self.assertEqual(currency.latest_check(at(9, 16, 9)), at(8, 16, 10))
        self.assertEqual(currency.latest_check(wednesday), wednesday)
        self.assertEqual(currency.latest_check(at(13, 20, 0)), at(11, 16, 10))
        self.assertEqual(currency.latest_check(at(14, 9, 0)), at(11, 16, 10))
        summer = datetime(2030, 7, 10, 16, 10, tzinfo=currency.ZONE)
        self.assertEqual(summer.utcoffset(), timedelta(hours=2))

        due = currency.is_due
        self.assertTrue(due(at(9, 9, 0), None, None, False))
        self.assertFalse(due(at(9, 16, 9), "2030-01-08", None, False))
        self.assertTrue(due(wednesday, "2030-01-08", at(8, 16, 10), True))
        self.assertFalse(due(at(9, 16, 20), "2030-01-08", wednesday, True))
        self.assertTrue(due(at(9, 16, 25), "2030-01-08", wednesday, True))
        self.assertFalse(due(at(9, 16, 25), "2030-01-09", wednesday, True))
        self.assertFalse(due(at(12, 12, 0), "2030-01-11", None, False))
        # No new rate two hours later: a bank holiday. A failure retries sooner.
        self.assertFalse(due(at(9, 22, 0), "2030-01-08", at(9, 18, 0), True))
        self.assertTrue(due(at(10, 0, 0), "2030-01-08", at(9, 18, 0), True))
        self.assertTrue(due(at(9, 22, 0), "2030-01-08", at(9, 21, 45), False))

    def test_request_sends_no_headers(self):
        calls = []
        self.updater(lambda *call: calls.append(call) or (200, FEED)).update()
        self.assertEqual(calls[0][:2], (currency.URL, {}))
        self.assertIsNotNone(storage.get_setting(self.conn, currency.SETTING))

    def test_configuration(self):
        self.assertEqual(parse_config({"currency": {"code": "GBP"}}).currency.code, "GBP")
        for code in ("gbp", "EUR", 1, []):
            with self.subTest(code=code), self.assertRaises(ConfigError):
                parse_config({"currency": {"code": code}})

"""When a build is due, and that one deal is told once. Run: python -m unittest discover tests"""
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import price_watch  # noqa: E402
import run_state  # noqa: E402


class InATempFolder(unittest.TestCase):
    def setUp(self):
        self.was, self.dir = os.getcwd(), tempfile.TemporaryDirectory()
        os.chdir(self.dir.name)

    def tearDown(self):
        os.chdir(self.was)
        self.dir.cleanup()

    def save(self, name, data):
        with open(name, "w") as f:
            json.dump(data, f)


class Stale(InATempFolder):
    def test_age_of_the_report(self):
        now = datetime(2026, 12, 27, 18, 0, tzinfo=timezone.utc)
        self.assertTrue(run_state.stale(25, now), "no report yet")
        self.save("report.json", {"updated": "2026-12-27T17:40+00:00"})
        self.assertFalse(run_state.stale(25, now))
        self.assertTrue(run_state.stale(25, now + timedelta(minutes=10)))


class OneDealOneAlert(InATempFolder):
    def test_a_check_that_fails_does_not_make_it_a_new_deal(self):
        self.deals([])

    def test_a_shop_that_always_refuses_does_not_silence_the_others(self):
        self.deals([{"type": "never", "url": "https://y.example", "retailer": "Other"}])

    def deals(self, others):
        self.save("watchlist.json", {"items": [{"id": "k", "name": "Kettle", "rule": "below", "target": 105, "sources": [{"type": "t", "url": "https://x.example", "retailer": "Shop"}] + others}]})
        sent, real, now = [], (price_watch.SOURCES, price_watch.open_issue), [None]
        offer = lambda p: [{"retailer": "Shop", "price": p, "was": None, "delivery": "free", "link": "https://x.example", "detail": ""}]

        def refuses(s):
            raise urllib.error.HTTPError("u", 403, "no", {}, None)

        def source(s):
            if isinstance(now[0], Exception):
                raise now[0]
            return offer(now[0])
        price_watch.SOURCES, price_watch.open_issue = {"t": source, "never": refuses}, lambda t, b: sent.append(t)
        try:
            counts = []
            for step in (99, urllib.error.HTTPError("u", 403, "no", {}, None), 99, TimeoutError(), 99, 120, 99):
                now[0] = step
                price_watch.main()
                counts.append(len(sent))
        finally:
            price_watch.SOURCES, price_watch.open_issue = real
        self.assertEqual(counts, [1, 1, 1, 1, 1, 1, 2], "again only after the price was really back above the target")


class PagePrice(unittest.TestCase):
    def test_a_comma_in_the_price(self):
        real = price_watch.fetch
        try:
            for text, want in (('{"price":"1,299.00","listPrice":"1,479.00"}', (1299, 1479)), ('{"price":89.5,"x":1}', (89.5, None)), ('{"price": "1299"}', (1299, None))):
                price_watch.fetch = lambda url: text
                got = price_watch.src_page_price({"url": "u", "retailer": "r"})[0]
                self.assertEqual((got["price"], got["was"]), want)
        finally:
            price_watch.fetch = real


if __name__ == "__main__":
    unittest.main()

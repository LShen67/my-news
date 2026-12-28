"""The morning brief (scripts/brief.py), on a made-up report. Run: python -m unittest discover tests"""
import copy
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import brief  # noqa: E402
import split_report  # noqa: E402

NOW = datetime(2026, 12, 28, 7, 30, tzinfo=timezone.utc)
YESTERDAY = NOW - timedelta(days=1)


def report(**x):
    v = dict({"swap": 3.61, "swap_date": "2026-12-24", "easy": 4.60, "fix": 3.99, "cpi": (3.2, "2026 Nov"), "kettle": 40.0, "hits": [], "new": 0}, **x)
    return {"sections": [
        {"name": "4. News", "blocks": [
            {"type": "swap", "name": "Swap", "rate": v["swap"], "date": v["swap_date"], "years": 1.5},
            {"type": "economy", "name": "UK", "rows": [{"name": "CPI inflation", "value": v["cpi"][0], "when": v["cpi"][1]}]},
            {"type": "feed", "name": "F", "items": [{"title": "S%d" % i, "new": i < v["new"]} for i in range(5)]}]},
        {"name": "6. Money", "private": True, "blocks": [
            {"type": "bestbuys", "name": "B", "savings": [{"group": "isa", "rate": 9, "bank": "No"}, {"group": "easy", "rate": v["easy"], "bank": "Bank A"}], "mortgage": {"rate": v["fix"], "provider": "Lender B"}},
            {"type": "watchlist", "name": "W", "items": [{"name": "Kettle, red (1.7 l)", "best": {"price": v["kettle"], "retailer": "Shop C"}, "hits": v["hits"]}]}]}]}


def text(b):
    return [x["text"] for x in b["lines"]]


class Brief(unittest.TestCase):
    def test_the_first_day_has_nothing_to_compare_with(self):
        b = brief.make(report(new=2), None, now=YESTERDAY)
        self.assertEqual((text(b), b["since"]), (["📰 2 new stories"], None))
        self.assertEqual(b["facts"]["savings"], [4.60, "Bank A"])

    def test_what_moved_since_yesterday_all_day_long(self):
        first = brief.make(report(), None, now=YESTERDAY)
        r = report(swap=3.55, swap_date="2026-12-27", easy=4.75, cpi=(3.0, "2026 Dec"), kettle=30.0)
        morning = brief.make(r, first, now=NOW)
        self.assertEqual(text(morning), [
            "🏦 Best easy-access savings rate up to 4.75% (Bank A; was 4.60%)", "🇬🇧 CPI inflation: 3%, was 3.2% (2026 Dec)",
            "🏷 Kettle is cheaper: £30 at Shop C (was £40)", "📉 1.5-year swap rate down to 3.55% (was 3.61%)"])
        self.assertEqual(morning["since"], "2026-12-27")
        evening = brief.make(r, morning, now=NOW + timedelta(hours=12))
        self.assertEqual(text(evening), text(morning), "a later build of the same day says the same")
        self.assertEqual(text(brief.make(r, evening, now=NOW + timedelta(days=1))), [], "and the next day it is old")

    def test_a_price_alert_is_told_once_and_comes_first(self):
        first = brief.make(report(), None, now=YESTERDAY)
        r = report(hits=[{"price": 24.5, "retailer": "Shop D"}], easy=4.75)
        b = brief.make(r, first, now=NOW)
        self.assertEqual(text(b)[0], "🏷 Kettle: £24.50 at Shop D, at or below your alert price")
        self.assertEqual(text(brief.make(r, b, now=NOW + timedelta(days=1))), [])

    def test_a_box_that_could_not_be_read_is_no_change_and_is_remembered(self):
        first = brief.make(report(), None, now=YESTERDAY)
        gone = report()
        gone["sections"][1]["blocks"] = [{"type": "bestbuys", "name": "B", "error": "x"}]
        b = brief.make(gone, first, now=NOW)
        self.assertEqual((text(b), b["facts"]["savings"]), ([], [4.60, "Bank A"]))
        self.assertIn("up to 4.75%", text(brief.make(report(easy=4.75), b, now=NOW + timedelta(days=1)))[0])

    def test_portfolio_in_percent_only_and_only_for_a_new_trading_day(self):
        p = lambda day, date: {"groups": [{"day": day}], "rows": [{"date": date}], "total": 123456}
        first = brief.make(report(), None, p(0.4, "2026-12-24"), now=YESTERDAY)
        self.assertEqual(text(brief.make(report(), first, p(0.4, "2026-12-24"), now=NOW)), [])
        b = brief.make(report(), first, p(-1.2, "2026-12-28"), now=NOW)
        self.assertEqual(text(b), ["📈 Portfolio: -1.2% on the last trading day"])
        self.assertNotIn("123456", json.dumps(b))

    def test_one_price_or_figure_that_could_not_be_read_is_remembered(self):
        b = brief.make(report(), None, now=YESTERDAY)
        r = report()
        r["sections"][0]["blocks"][1]["rows"][0]["kept"] = "2026-12-27"
        r["sections"][1]["blocks"][1]["items"][0]["best"] = None
        r["sections"][1]["blocks"][1]["items"].append({"name": "Lamp", "best": {"price": 9.0, "retailer": "S"}, "hits": []})
        b = brief.make(r, b, now=NOW)
        self.assertEqual(text(b), [])
        self.assertEqual(text(brief.make(report(cpi=(3.9, "2026 Dec"), kettle=20.0), b, now=NOW + timedelta(days=1))),
                         ["🇬🇧 CPI inflation: 3.9%, was 3.2% (2026 Dec)", "🏷 Kettle is cheaper: £20 at Shop C (was £40)"])

    def test_a_source_that_fails_later_the_same_day(self):
        b = brief.make(report(easy=4.75), brief.make(report(), None, now=YESTERDAY), now=NOW)
        gone = report()
        gone["sections"][1]["blocks"][0] = {"type": "bestbuys", "name": "B", "error": "x"}
        evening = brief.make(gone, b, now=NOW + timedelta(hours=10))
        self.assertEqual(text(evening), text(b))
        self.assertEqual(text(brief.make(report(easy=4.75), evening, now=NOW + timedelta(days=1))), [])

    def test_a_deal_that_ends_and_comes_back_is_told_again(self):
        hit = report(hits=[{"price": 24.5, "retailer": "Shop D"}])
        b = brief.make(hit, None, now=YESTERDAY)
        b = brief.make(report(), b, now=NOW)
        self.assertEqual(len(text(brief.make(hit, b, now=NOW + timedelta(days=1)))), 1)

    def test_an_offer_has_no_alert_price(self):
        r = report(hits=[{"price": 38.0, "retailer": "Shop D"}])
        r["sections"][1]["blocks"][1]["items"][0]["rule"] = "promo"
        self.assertEqual(text(brief.make(r, brief.make(report(), None, now=YESTERDAY), now=NOW)), ["🏷 Kettle: £38 at Shop D, on offer"])

    def test_the_same_energy_deal_is_told_once(self):
        def deal(net):
            r = report()
            r["sections"][1]["blocks"].append({"type": "energy_deals", "name": "E", "alert": {"label": "T", "net": net}})
            return r
        b = brief.make(deal(80), brief.make(report(), None, now=YESTERDAY), now=NOW)
        self.assertEqual(text(b), ["⚡ Energy deal: T saves about £80 a year"])
        b = brief.make(deal(82), b, now=NOW + timedelta(days=1))
        self.assertEqual(text(b), [])
        self.assertEqual(len(text(brief.make(deal(130), b, now=NOW + timedelta(days=2)))), 1, "better still")

    def test_the_same_trading_day_is_told_once(self):
        p = lambda day, rows: {"groups": [{"day": day}], "day_date": "2026-12-24", "rows": [{"date": rows}]}
        b = brief.make(report(), None, p(1.42, "2026-12-24"), now=YESTERDAY)
        self.assertEqual(text(brief.make(report(), b, p(1.43, "2026-12-28"), now=NOW)), [])

    def test_at_most_five_lines_the_days_own_news_first(self):
        first = brief.make(report(), None, now=YESTERDAY)
        r = report(swap=3.0, swap_date="2026-12-27", easy=5, fix=3.5, cpi=(3.0, "2026 Dec"), kettle=30.0, new=3)
        r["coming_up"] = [{"title": "Match", "date": "2026-12-28", "time": "15:00"}, {"title": "Later", "date": "2026-12-30"}]
        b = brief.make(r, first, now=NOW)
        self.assertEqual((len(b["lines"]), b["more"], text(b)[0]), (5, 2, "📅 Today: Match at 15:00"))

    def test_it_is_sealed_with_the_private_part(self):
        r = dict(report(), brief={"lines": [{"text": "secret"}]}, updated="2026-12-28T07:30+00:00")
        was = split_report.private_names
        split_report.private_names = lambda: set()
        try:
            pub, priv = split_report.split_report(copy.deepcopy(r))
        finally:
            split_report.private_names = was
        self.assertNotIn("secret", json.dumps(pub))
        self.assertEqual(split_report.join_report(pub, priv)["brief"], r["brief"])


if __name__ == "__main__":
    unittest.main()

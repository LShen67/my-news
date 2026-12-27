"""The report's own rules, on made-up feeds and pages (nothing is fetched). Run: python -m unittest discover tests"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.environ.get("BUILD_REPORT_DIR") or os.path.join(os.path.dirname(__file__), "..", "scripts"))
import build_report as r  # noqa: E402

NOW = datetime(2026, 12, 27, 18, 0, tzinfo=timezone.utc)   # a Sunday


def ago(days):
    return (NOW - timedelta(days=days)).isoformat()


def feed(*items, source=None):
    rows = "".join("<item><title>%s</title><link>%s</link><pubDate>%s</pubDate>%s</item>" % (
        t, l, d.strftime("%a, %d %b %Y %H:%M:%S GMT"), "<source url='x'>%s</source>" % source if source else "") for t, l, d in items)
    return ("<rss><channel><title>Feed</title>%s</channel></rss>" % rows).encode()


class Case(unittest.TestCase):
    """Runs in an empty folder, with the clock at NOW and no network."""

    def setUp(self):
        self.was, self.dir, self.real = os.getcwd(), tempfile.TemporaryDirectory(), dict(vars(r))
        os.chdir(self.dir.name)
        os.mkdir("archive")
        r.NOW = NOW
        r.fetch = self.no_network
        r.SHOWN[:] = []
        r.FETCH_FAILS[0] = 0
        if hasattr(r, "PREVIOUS"):
            r.PREVIOUS.clear()
        self.quiet = contextlib.redirect_stdout(io.StringIO())
        self.quiet.__enter__()

    def tearDown(self):
        self.quiet.__exit__(None, None, None)
        for k, v in self.real.items():
            setattr(r, k, v)
        os.chdir(self.was)
        self.dir.cleanup()

    @staticmethod
    def no_network(url, *a, **k):
        raise TimeoutError(url)

    def save(self, name, data):
        with open(name, "w", encoding="utf-8") as f:
            json.dump(data, f)


class Feeds(Case):
    def titles(self, xml, url="https://news.google.com/x"):
        r.fetch = lambda u, *a, **k: xml
        return r.rss(url)

    def test_a_title_does_not_end_in_a_dash(self):
        got = self.titles(feed(("Zable Launches New Product - - Insurance Edge", "https://a.example/1", NOW), source="Insurance Edge"))
        self.assertEqual(got[0]["title"], "Zable Launches New Product")
        self.assertEqual(self.titles(feed(("Experian on transfers - YouTube - Site", "https://a.example/2", NOW), source="Site"))[0]["title"], "Experian on transfers")
        self.assertEqual(self.titles(feed(("A 1-2 win for Mid-Table FC", "https://a.example/3", NOW)))[0]["title"], "A 1-2 win for Mid-Table FC")

    def test_episodes_that_share_a_page_are_told_apart(self):
        got = self.titles(feed(("Ep. 621 - One", "https://p.example/", NOW), ("Ep. 620 - Two", "https://p.example/", NOW), ("Other", "https://p.example/o", NOW)))
        self.assertEqual([i["link"] for i in got], ["https://p.example/#ep-621-one", "https://p.example/#ep-620-two", "https://p.example/o"])

    def test_a_feed_with_its_own_topics_is_not_filtered_twice(self):
        r.fetch = lambda u, *a, **k: feed(("COO Adam Shapiro on logistics", "https://p.example/1", NOW), ("Gardening", "https://p.example/2", NOW))
        got = r.block_feed({"feeds": [{"url": "https://p.example/f", "title_topic": ["coo"]}], "title_topic": ["leadership"], "max_age_days": 14, "limit": 5})
        self.assertEqual([i["title"] for i in got["items"]], ["COO Adam Shapiro on logistics"])
        self.assertNotIn("own_topic", got["items"][0])

    def test_junk_and_figures(self):
        for title in ("Monzo Bank, Ltd. Stolen Credit Cards: 14,809 Recovered", "Funding Circle Holdings Stock Price Forecast 2030", "Zilch Stock Price and Data"):
            self.assertTrue(r.is_junk({"title": title, "source": "x"}), title)
        self.assertIn("781000", r.headline_words("Equifax fined £781,000 by FCA"))


class Companies(Case):
    conf = {"companies": [{"name": "Monzo", "q": "m", "title_must": ["monzo"]}, {"name": "Zopa", "q": "z", "title_must": ["zopa"]}, {"name": "Zilch", "q": "i", "title_must": ["zilch"]}],
            "max_age_days": 14, "per_company": 2}

    def test_a_search_that_failed_is_not_no_news(self):
        def google(q, days):
            if q == "z":
                raise RuntimeError("refused")
            return [{"title": "Monzo opens in Leeds", "link": "l", "source": "BBC", "time": ago(1)}] if q == "m" else []
        r.google = google
        got = r.block_companies(self.conf)
        self.assertEqual(got["note"], "No news in the last 14 days for: Zilch")


class Swap(Case):
    def curve(self, *rows):
        import openpyxl
        import zipfile
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "4. spot curve"
        ws.append(["years:", 1.0, 1.5, 2.0])
        for d, v in rows:
            ws.append([d, 0, v, 0])
        x, z = io.BytesIO(), io.BytesIO()
        wb.save(x)
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("OIS daily data current month.xlsx", x.getvalue())
        r.fetch = lambda u, *a, **k: z.getvalue()
        return r.block_swap({"years": 1.5})

    def test_the_first_day_of_a_month_compares_with_the_last_close(self):
        r.PREVIOUS["Swap"] = ({"type": "swap", "name": "Swap", "years": 1.5, "rate": 4.47, "date": "2026-12-17", "change_day_bp": 0.5, "change_month_bp": -25.0, "month_start": "2026-12-01"}, NOW.isoformat())
        got = self.curve((datetime(2027, 1, 4), 4.50))
        self.assertEqual((got["change_day_bp"], got["change_month_bp"], got["month_start"]), (3.0, 3.0, "2026-12-17"))
        r.PREVIOUS["Swap"] = (dict(got, type="swap", name="Swap"), NOW.isoformat())
        self.assertEqual(self.curve((datetime(2027, 1, 4), 4.50))["change_day_bp"], 3.0, "the next build the same day says the same")
        got = self.curve((datetime(2027, 1, 4), 4.50), (datetime(2027, 1, 5), 4.45))
        self.assertEqual((got["change_day_bp"], got["month_start"]), (-5.0, "2027-01-04"))


class Homes(Case):
    def test_a_timeout_does_not_go_back_a_month(self):
        asked = []

        def fetch(url, *a, **k):
            asked.append(url)
            if "december-2026" in url:
                raise urllib.error.HTTPError(url, 404, "not yet", {}, None)
            if "november-2026" in url:
                raise TimeoutError()
            return b'"https://x.example/Average-prices-Property-Type-2026-08.csv"'
        r.fetch = fetch
        with self.assertRaises(TimeoutError):
            r.hpi_release()
        self.assertEqual(len(asked), 2)

    def test_a_listing_page_that_did_not_answer_keeps_the_home(self):
        had = {"place": "A Street", "id": "7", "ids": ["7"], "link": "x", "photo": None, "photos": 3, "floorplan": None, "beds": 3, "title": "3-bed flat", "price": 500000, "was": 550000,
               "price_changed": "2026-12-26", "qualifier": "", "sqft": 900, "per_sqft": 555, "agents": ["Agent"], "epc": "C", "status": "", "top_floor": False, "found": "2026-12-20"}
        self.save(r.LISTINGS_FILE, {"checked": "2026-12-26", "v": 2, "listings": [had], "gone": [], "seen": {"7": "2026-12-20"}, "archive": {}})

        def state(url):
            if "details" in url:
                raise TimeoutError()
            return {"results": {"list": [{"id": 7, "address": "Long Road", "bedrooms": 3, "price": "£500,000", "details-url": "/details/7/"}]}}
        r.otm_state = state
        r.time.sleep, sleep = lambda s: None, r.time.sleep
        try:
            got = r.block_listings({"searches": [{"place": "A Street", "url": "https://x.example/search", "match": "A Street", "also_check": "Long Road"}]})
        finally:
            r.time.sleep = sleep
        self.assertEqual(([x["id"] for x in got["listings"]], got["gone"], got["listings"][0].get("was")), (["7"], [], 550000))


class Dates(Case):
    def test_spans_over_new_year(self):
        self.assertEqual(r.date_span("19 December – 3 January 2027"), ("2026-12-19", "2027-01-03"))
        self.assertEqual(r.date_span("Sat 19 – Sun 20 Dec 2026"), ("2026-12-19", "2026-12-20"))
        self.assertEqual(r.date_span("15th - 19th February 2027"), ("2027-02-15", "2027-02-19"))
        r.NOW = datetime(2027, 1, 2, 9, tzinfo=timezone.utc)
        self.assertEqual(r.date_span("19 Dec - 3 Jan"), ("2026-12-19", "2027-01-03"))


class Economy(Case):
    def test_an_old_figure_says_so_and_goes_after_three_days(self):
        r.money_and_credit = lambda: [{"name": "Consumer credit", "value": 9.8, "prev": 9.7, "when": "", "link": "x"}]   # the Bank Rate and the ONS don't answer
        r.PREVIOUS["Economy"] = ({"type": "economy", "name": "Economy", "rows": [{"name": "Bank Rate", "value": 4.0}, {"name": "Consumer credit", "value": 9.7}]}, "2026-12-27T17:00+00:00")
        for days, want in ((0, [("Bank Rate", "2026-12-27"), ("Consumer credit", None)]), (3, [("Bank Rate", "2026-12-27"), ("Consumer credit", None)]), (4, [("Consumer credit", None)])):
            r.NOW = NOW + timedelta(days=days)
            got = r.block_economy({})
            self.assertEqual([(x["name"], x.get("kept")) for x in got["rows"]], want)
            r.PREVIOUS["Economy"] = (dict(got, type="economy", name="Economy"), r.NOW.isoformat())


class Morning(unittest.TestCase):
    def test_a_box_from_an_earlier_day_is_not_told_as_news(self):
        import notify
        box = {"type": "run_bests", "new_best": ["5K"]}
        lines = lambda **k: notify.running({"sections": [{"blocks": [dict(box, **k)]}]})
        self.assertEqual((len(lines()), len(lines(kept_from=datetime.now(timezone.utc).isoformat())), len(lines(kept_from="2026-01-02T08:00+00:00"))), (1, 1, 0))
        self.assertEqual(notify.portfolio.__name__, "portfolio")


class Claude(Case):
    post = '<article class="C__post" data-post=""><div><span class="C__postDate x">%s</span><h2 class="h"><a href="/changelog/%s">%s</a></h2><div><p class="b">What it does.</p></div></div></article>'

    def test_the_changelog(self):
        r.fetch = lambda url, *a, **k: (self.post % ("Dec 22, 2026", "one", "Projects &amp; messages") + self.post % ("Dec 1, 2026", "two", "Old")).encode()
        got = r.claude_release_notes("https://claude.com/changelog", 14)
        self.assertEqual([(i["title"], i["link"], i["summary"], i["time"][:10]) for i in got], [("Projects & messages", "https://claude.com/changelog/one", "What it does.", "2026-12-22")])
        r.fetch = lambda url, *a, **k: b"<h1>A new design</h1>"
        with self.assertRaises(RuntimeError):
            r.claude_release_notes("https://claude.com/changelog", 14)

    def test_a_channel_that_did_not_answer_keeps_its_videos(self):
        self.save("report_config.json", {"sections": []})
        video = lambda n, source: {"title": n, "link": n, "kind": "", "source": source, "date": "2026-12-20", "video": True, "views": 1}
        down = []

        def yt(feed, source, days, must):
            if source.split()[0] in down:
                raise TimeoutError()
            return [video(source.split()[0] + " video", source)]
        r.yt_videos, r.academy_lessons = yt, lambda url: [{"link": "a", "title": "A", "kind": "", "length": ""}]
        conf = {"academy": ["x"], "channels": [{"id": "1", "name": "Claude"}, {"id": "2", "name": "Anthropic"}]}
        shown = lambda: sorted(x["title"] for x in r.block_learn_new(conf)["lessons"])
        r.NOW = NOW - timedelta(days=1)
        self.assertEqual(len(shown()), 2)
        r.NOW, down[:] = NOW - timedelta(hours=3), ["Claude"]
        self.assertEqual(shown(), ["Anthropic video", "Claude video"])
        down[:] = ["Anthropic"]
        self.assertEqual(json.load(open(r.LEARN_FILE))["failed"], ["Claude on YouTube"])
        r.NOW = NOW
        shown()
        self.assertEqual(json.load(open(r.LEARN_FILE))["failed"], ["Anthropic on YouTube"], "asked again the same day")


class SmartMeter(Case):
    def test_only_a_refusal_blames_the_login(self):
        def answer(code):
            def urlopen(*a, **k):
                raise urllib.error.HTTPError("u", code, "x", {}, None)
            return urlopen
        real = r.urllib.request.urlopen
        try:
            r.urllib.request.urlopen = answer(503)
            with self.assertRaises(urllib.error.HTTPError):
                r.bright_days("u", "p", NOW.date(), 31)
            r.urllib.request.urlopen = answer(401)
            with self.assertRaises(RuntimeError):
                r.bright_days("u", "p", NOW.date(), 31)
        finally:
            r.urllib.request.urlopen = real


class Housel(Case):
    def test_a_feed_that_did_not_answer_is_asked_again(self):
        self.save(r.HOUSEL_LIBRARY, {"quotes": [{"text": "Old line", "link": "o"}]})
        post = {"text": "New line", "link": "n", "date": "2026-12-27"}

        def down(cache):
            raise TimeoutError()
        first = lambda: r.block_housel({})["quotes"][0]["text"]
        r.NOW, r.housel_new_posts = NOW - timedelta(hours=10), down
        self.assertEqual(first(), "Old line")
        r.housel_new_posts = lambda cache: ([post], {})
        r.NOW = NOW - timedelta(hours=9)
        self.assertEqual(first(), "Old line", "not every hour")
        r.NOW = NOW - timedelta(hours=7)
        self.assertEqual(first(), "New line")


class Garmin(Case):
    def error(self, code):
        def token(key):
            raise urllib.error.HTTPError("u", code, "x", {}, None)
        r.garmin_token = token
        os.environ["GARMIN_PERSONAL_API_KEY"] = "x"
        try:
            return r.block_workouts({})
        finally:
            del os.environ["GARMIN_PERSONAL_API_KEY"]

    def test_only_a_refusal_blames_the_key(self):
        self.assertIn("didn't accept the key (HTTP 401)", self.error(401)["error"])
        with self.assertRaises(urllib.error.HTTPError):
            self.error(504)


class Tube(Case):
    stations = [{"id": "S", "name": "Park's End", "lines": ["circle", "district"]}, {"id": "V", "name": "Central", "lines": ["circle", "district", "central"]}, {"id": "P", "name": "Mill Road", "lines": ["central"]}]

    def box(self, *notices):
        """notices: (line, severity, reason, [(from, to)], ends of the closed part)"""
        def tfl_json(path):
            if "Route/Sequence" in path:
                return {"orderedLineRoutes": [{"naptanIds": ["A", "S", "V", "P", "Z", "Y"]}]}
            if "StopPoint" in path or "/to/" in path:
                return []
            return [{"id": line, "name": {"hammersmith-city": "Hammersmith & City"}.get(line, line.title()), "lineStatuses": [{"statusSeverityDescription": sev, "reason": why, "disruption": {"affectedStops": [{"id": e} for e in ends]},
                     "validityPeriods": [{"fromDate": a, "toDate": z} for a, z in when]}]} for line, sev, why, when, ends in notices]
        r.tfl_json, r.tube_late_starts = tfl_json, lambda *a, **k: []
        return {x["name"]: x for x in r.block_tfl_stations({"stations": self.stations})["rows"]}

    def test_one_closure_on_two_lines(self):
        when = [("2027-02-06T04:30:00Z", "2027-02-08T01:29:00Z")]
        got = self.box(("circle", "Planned Closure", "CIRCLE LINE: Engineering works. No service.", when, []), ("district", "Part Closure", "DISTRICT LINE: Works west of here.", when, ["A", "V"]))
        self.assertEqual([(n["from"][:10], n["to"][:10], n["what"]) for n in got["Park's End"]["next"]], [("2027-02-06", "2027-02-07", "no trains")], "once, and Sunday is its last day")
        self.assertEqual([n["what"] for n in got["Central"]["next"]], ["no Circle or District line trains"], "the Central line still runs")
        self.assertEqual(got["Mill Road"]["next"], [])

    def test_a_line_with_the_name_of_a_station(self):
        now = [("2026-12-27T04:30:00Z", "2026-12-28T01:29:00Z")]
        got = self.box(("central", "Part Closure", "CENTRAL LINE: No service between Zoo and Yard.", now, ["Z", "Y"]))
        self.assertEqual((got["Central"]["today"], got["Mill Road"]["today"]), ("", ""))
        got = self.box(("central", "Part Closure", "CENTRAL LINE: No service between Central and Zoo.", now, ["V", "Z"]))
        self.assertEqual((got["Central"]["today"], got["Mill Road"]["today"], got["Mill Road"]["today_to"]), ("no Central line trains", "no trains", "2026-12-27T23:59"))

    def test_evening_closures_are_not_one_long_one(self):
        nights = [("2026-12-%dT22:00:00Z" % d, "2026-12-%dT01:29:00Z" % (d + 1)) for d in (26, 27, 28)]
        got = self.box(("central", "Planned Closure", "CENTRAL LINE: Closed late evenings.", nights, []))["Mill Road"]
        self.assertEqual((got["today"], [n["from"] for n in got["next"]]), ("", ["2026-12-27T22:00", "2026-12-28T22:00"]))

    def test_a_strike_is_never_left_out(self):
        nights = [("2027-01-%02dT22:00:00Z" % d, "2027-01-%02dT01:29:00Z" % (d + 1)) for d in (4, 5, 6, 7, 11, 12)]
        got = self.box(("central", "Planned Closure", "CENTRAL LINE: Closed late evenings.", nights, []), ("central", "Special Service", "CENTRAL LINE: Strike action.", [("2027-01-22T00:01:00Z", "2027-01-22T23:59:00Z")], []))["Mill Road"]["next"]
        self.assertEqual(([n["what"] for n in got], got[-1]["from"][:10]), (["no trains"] * 4 + ["strike"], "2027-01-22"))

    def test_lines_go_by_their_id(self):
        self.stations = [{"id": "S", "name": "End", "lines": ["circle", "hammersmith-city"]}]
        when = [("2027-02-06T04:30:00Z", "2027-02-08T01:29:00Z")]
        named = lambda *ids: [(i, "Planned Closure", "%s LINE: Works." % i.upper(), when, []) for i in ids]
        self.assertEqual(self.box(*named("circle", "hammersmith-city"))["End"]["next"][0]["what"], "no trains")

    def test_a_station_that_is_only_mentioned_is_open(self):
        when = [("2027-02-06T04:30:00Z", "2027-02-08T01:29:00Z")]
        got = self.box(("central", "Part Closure", "CENTRAL LINE: No service between Zoo and Yard. Buses run from Mill Road.", when, ["Z", "Y"]))
        self.assertEqual(got["Mill Road"]["next"], [])
        got = self.box(("circle", "Special Service", "CIRCLE LINE: Trains do not stop at Mill Road.", when, []))
        self.assertEqual(got["Mill Road"]["next"], [], "not one of its lines")

    def test_a_few_hours_of_the_night_tube_are_not_a_day_without_trains(self):
        got = self.box(("central", "Part Closure", "CENTRAL LINE: No service.", [("2027-01-03T02:15:00Z", "2027-01-03T04:45:00Z"), ("2027-01-03T04:46:00Z", "2027-01-04T01:29:00Z")], ["V", "Z"]))
        self.assertEqual([n["from"] for n in got["Mill Road"]["next"]], ["2027-01-03T04:46"])

    def test_after_midnight_yesterdays_closure_is_over(self):
        r.NOW = datetime(2026, 12, 28, 0, 20, tzinfo=timezone.utc)
        got = self.box(("central", "Planned Closure", "CENTRAL LINE: Works.", [("2026-12-27T04:30:00Z", "2026-12-28T01:29:00Z")], []))["Mill Road"]
        self.assertEqual((got["today"], got["next"]), ("", []))

    def test_summer_time(self):
        self.assertEqual((r.tfl_time("2027-07-03T03:30:00Z"), r.tfl_time("2027-01-03T04:30:00Z"), r.tfl_time(None)), ("2027-07-03T04:30", "2027-01-03T04:30", ""))


class Kids(Case):
    def show(self, title, times, low=10, n_low=None, end="2027-01-10"):
        dates = [{"at": t, "link": "x"} for t in times[:3]]
        return {"title": title, "venue": "V", "walk_min": 20, "how": "walk", "start": "2026-12-01", "end": end, "fit": "both", "from": 20, "next": times[:3], "wk": times,
                "prices": [{"seller": "S", "url": "u", "low": low, "for": 4, "n_low": len(times) if n_low is None else n_low, "dates": dates}], "link": "l"}

    def picks(self, *shows):
        return r.weekend_picks({"sections": [{"blocks": [{"type": "shows", "shows": list(shows)}]}]})

    def test_the_weekend_is_what_is_left_of_it(self):
        a, b = self.show("Morning", ["2026-12-27T11:00", "2027-01-02T11:00"]), self.show("Both", ["2026-12-27T11:00", "2026-12-27T17:30"])
        r.NOW = datetime(2026, 12, 27, 14, tzinfo=timezone.utc)
        got = self.picks(a, b)
        self.assertEqual((got["days"], [(p["title"], p["when"]) for p in got["picks"]]), (["2026-12-27"], [("Both", "Sun 17:30")]))
        r.NOW = datetime(2026, 12, 27, 18, tzinfo=timezone.utc)
        got = self.picks(a, b)
        self.assertEqual((got["days"], [(p["title"], p["when"]) for p in got["picks"]]), (["2027-01-02", "2027-01-03"], [("Morning", "Sat 11:00")]))

    def test_ticket_deals_drop_what_is_over(self):
        shows = [self.show("Tonight and later", ["2026-12-27T11:00", "2026-12-27T19:00", "2026-12-29T14:00"], n_low=5), self.show("All over", ["2026-12-27T11:00"]),
                 self.show("Closed", ["2027-01-02T11:00"], end="2026-12-26")]
        self.save(r.SHOWS_FILE, {"date": "2026-12-27", "block": {"shows": shows}})
        got = r.block_ticket_deals({})
        self.assertEqual([(x["title"], x["n_low"], x["dates"][0]["at"]) for x in got["rows"]], [("Tonight and later", 4, "2026-12-27T19:00")])
        self.assertNotIn("kept_from", got)
        self.save(r.SHOWS_FILE, {"date": "2026-12-26", "block": {"shows": shows}})
        self.assertEqual(r.block_ticket_deals({})["kept_from"][:10], "2026-12-26")

    def test_journeys_are_for_an_ordinary_saturday(self):
        asked = []

        def tfl_json(path):
            asked.append(path)
            raise TimeoutError()
        r.tfl_json = tfl_json
        r.fetch = lambda u, *a, **k: tfl_json(u)
        for d, want in ((22, "20270109"), (27, "20270109")):
            r.NOW = datetime(2026, 12, d, 9, tzinfo=timezone.utc)
            with self.assertRaises(Exception):
                r.tfl_trip((51.5, -0.1), 51.6, -0.2)
            self.assertIn(want, asked[-1])
        self.assertEqual([r.trip_old(x) for x in (None, {"checked": "2026-12-20"}, {"checked": "2026-12-27"}, {"checked": "2026-11-01"})], [True, True, False, True])

    def test_a_museum_that_did_not_answer_is_asked_again(self):
        event = {"title": "Family day", "start": "2026-12-30", "end": "2026-12-30", "link": "e"}
        answers = [dict(event), TimeoutError(), dict(event, title="Family day, new")]

        def source(m):
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return [a]
        r.MUSEUM_SOURCES = {"m": source}
        r.artfund_venue = lambda slug, venues: {"name": "Museum", "lat": 51.5, "lon": -0.1, "artfund": "a", "postcode": "X"}
        conf = {"from": [51.5, -0.1], "museums": [{"artfund": "museum", "source": "m"}]}
        titles = lambda x: ([e["title"] for e in x["events"]], x["failed"])
        r.NOW = NOW - timedelta(days=1)
        self.assertEqual(titles(r.block_museums(conf)), (["Family day"], []))
        r.NOW = NOW - timedelta(hours=11)
        self.assertEqual(titles(r.block_museums(conf)), (["Family day"], ["Museum"]), "yesterday's events stay")
        r.NOW = NOW - timedelta(hours=10)
        self.assertEqual(titles(r.block_museums(conf)), (["Family day"], ["Museum"]), "not every hour")
        r.NOW = NOW
        self.assertEqual(titles(r.block_museums(conf)), (["Family day, new"], []))
        self.assertEqual(titles(r.block_museums(conf)), (["Family day, new"], []))


class Alerts(Case):
    def test_an_offer_is_over_after_its_deadline_and_can_come_back(self):
        offer = lambda d: {"provider": "P", "headline": "Up to £1,500 cashback", "summary": "", "deadline": d, "top": 1650, "hold": "", "cashback": True}
        other = dict(offer(""), provider="Q", headline="Q offer")
        sent, conf = [], {"switch_from": "2027-05-14"}
        r.open_github_issue = lambda t, b, l: sent.append(t)
        steps = [("2026-12-27", [offer("31st January"), other], 2, 0), ("2027-02-03", [offer("31st January"), other], 1, 0), ("2027-02-20", [other], 1, 0),
                 ("2027-03-10", [offer("30th June 2027"), other], 2, 1)]
        for d, offers, shown, alerts in steps:
            r.NOW = datetime.fromisoformat(d + "T09:00+00:00")
            r.pension_offers = lambda offers=offers: ([dict(o) for o in offers], d)
            self.assertEqual((len(r.block_pension_deals(conf)["offers"]), len(sent)), (shown, alerts), d)

    def test_trouble_at_github_does_not_repeat_alerts(self):
        offers = [{"provider": p, "headline": "£900 cashback", "summary": "", "deadline": "", "top": 900, "hold": "", "cashback": True} for p in "ABC"]
        r.pension_offers = lambda: ([dict(offers[2])], "")
        r.block_pension_deals({"switch_from": "2027-05-14"})
        sent, broken = [], [True]

        def issue(t, b, l):
            if t.startswith("Pension deal: B") and broken[0]:
                raise urllib.error.HTTPError("u", 502, "x", {}, None)
            sent.append(t[14:15])
        r.open_github_issue = issue
        r.pension_offers = lambda: ([dict(o) for o in offers], "")
        r.NOW = NOW + timedelta(days=1)
        self.assertEqual(len(r.block_pension_deals({"switch_from": "2027-05-14"})["offers"]), 3)
        r.block_pension_deals({"switch_from": "2027-05-14"})
        self.assertEqual(sent, ["A"])

    def test_an_offer_that_could_not_be_told_is_told_the_next_day(self):
        offer = lambda p, d="": {"provider": p, "headline": "£900 cashback", "summary": "", "deadline": d, "top": 900, "hold": "", "cashback": True}
        sent, ok, conf = [], [False], {"switch_from": "2028-05-14"}

        def issue(t, b, l):
            if not ok[0]:
                raise TimeoutError()
            sent.append(t[14:15])
        r.open_github_issue = issue
        for day, offers, works, want in ((27, [offer("A", "31 December 2026")], True, []), (28, [offer("A", "31 December 2026"), offer("B", "31 December 2026")], False, []),
                                         (29, [offer("A", "31 December 2026"), offer("B", "31 December 2026")], True, ["B"]), (60, [], True, ["B"]), (61, [offer("C")], True, ["B", "C"])):
            r.NOW, ok[0] = datetime(2026, 12, 1, 9, tzinfo=timezone.utc) + timedelta(days=day - 1), works
            r.pension_offers = lambda offers=offers: ([dict(o) for o in offers], "")
            r.block_pension_deals(conf)
            self.assertEqual(sent, want, day)

    def test_dates_in_words(self):
        d = datetime(2026, 12, 27).date()
        self.assertEqual([str(r.offer_ends(x, d)) for x in ("31st January 2027", "31st January", "30 November", "ongoing", "31st June 2027")], ["2027-01-31", "2027-01-31", "2026-11-30", "None", "None"])

    def test_moneyfacts_updated(self):
        self.assertEqual([r.mf_when(x) for x in ("6 hours ago", "20 hours ago", "an hour ago", "3 days ago", "27/12/2026")], ["27 Dec", "26 Dec", "27 Dec", "24 Dec", "27/12/2026"])


class Energy(Case):
    def deals(self, *deals, alerted=()):
        """The end of block_energy_deals with made-up prices: what is told."""
        src = open(r.__file__, encoding="utf-8").read()
        a, z = src.index("    best = rows[0]\n    threshold = float("), src.index("    window_key = \"window|\"")
        sent, told = [], list(alerted)
        env = dict(vars(r), rows=[dict({"e_unit": 1, "e_sc": 1, "g_unit": 1, "g_sc": 1, "link": "l", "term": "12m", "total": 1000, "exit_now": 0}, code=c, label=c, net=n) for c, n in deals],
                   b={}, cache={"alerted": told}, cur={"ends": "2027-05-31", "supplier": "S", "tariff": "T"}, ce={"kwh": 1}, cg={"kwh": 1}, cur_total=1200, energy_label=lambda s, x: x,
                   tell=lambda t, b, l: sent.append(t) or True, open_github_issue=lambda t, b, l: sent.append(t))
        import textwrap
        exec(textwrap.dedent(src[a:z]), env)
        return sent, env["alerted"]

    def test_the_biggest_saving_is_told_and_only_again_when_better(self):
        sent, told = self.deals(("Cheapest", 20), ("Own supplier", 187))
        self.assertEqual(sent, ["Energy alert: Own supplier could save £187 a year"])
        self.assertEqual(self.deals(("Own supplier", 174), alerted=told)[0], [], "less is no news")
        self.assertEqual(len(self.deals(("Own supplier", 240), alerted=told)[0]), 1)

    def test_the_same_tariff_with_a_new_date_is_no_news(self):
        told = ["2027-05-31|OE-FIX-12M-26-12-16|7"]   # as earlier versions noted it
        self.assertEqual(self.deals(("OE-FIX-12M-26-12-23", 186), alerted=told)[0], [])
        self.assertEqual(len(self.deals(("OE-FIX-18M-26-12-23", 186), alerted=told)[0]), 1)
        self.assertEqual([r.energy_family(c) for c in ("VAR-22-11-01", "NEXT_FIX_12M_V63", "NEXT_FIX_12M_GAS_V63")], ["VAR", "NEXT_FIX_12M", "NEXT_FIX_12M"])


class BestBuys(Case):
    def test_a_part_that_failed_is_read_again_and_keeps_the_last_figure(self):
        rate, ok = [4.87], [True]

        def mortgage():
            if not ok[0]:
                raise TimeoutError()
            return {"id": "m%s" % rate[0], "rate": rate[0]}
        r.mf_products = lambda url, group: ([{"bank": "B", "group": group, "rate": 5.0, "limited": False}], "6 hours ago")
        r.mf_cards = lambda: ([{"name": "C", "ongoing": 1, "no_rate": False}], "6 hours ago")
        r.mf_mortgage5, r.ons_cpih = mortgage, lambda: {"value": 3.6}
        r.NOW = NOW - timedelta(days=1)
        r.block_bestbuys({})
        r.NOW, ok[0] = NOW - timedelta(hours=11), False
        self.assertEqual(r.block_bestbuys({})["mortgage"], {"id": "m4.87", "rate": 4.87})
        ok[0], rate[0] = True, 4.75
        r.NOW = NOW - timedelta(hours=10)
        self.assertEqual(r.block_bestbuys({})["mortgage"]["rate"], 4.87, "not every hour")
        r.NOW = NOW
        got = r.block_bestbuys({})
        self.assertEqual((got["mortgage"]["rate"], got["mortgage"].get("was"), got["mortgage"].get("new"), got["savings"][0].get("new")), (4.75, 4.87, True, None))


class Running(Case):
    def test_a_best_is_new_when_it_is_first_seen(self):
        runs = [{"activityId": 1, "startTimeLocal": "2026-11-08 09:00", "distance": 5000, "movingDuration": 1700, "averageSpeed": 3.3, "fastestSplit_5000": 1700}]
        r.garmin_token = lambda k: "t"
        r.garmin_get = lambda t, path, p=None: list(runs) if (p or {}).get("activityType") else []
        os.environ["GARMIN_PERSONAL_API_KEY"] = "x"
        try:
            def look(hours):
                r.NOW = NOW + timedelta(hours=hours)
                got = r.block_run_bests({})
                r.PREVIOUS["Bests"] = (dict(got, type="run_bests", name="Bests"), r.NOW.isoformat())
                return "5K" in got["new_best"]
            self.assertFalse(look(0), "nothing is new the first time")
            runs.append(dict(runs[0], activityId=2, startTimeLocal="2026-12-24 18:00", movingDuration=1650, fastestSplit_5000=1650))   # synced three days late
            self.assertEqual([look(h) for h in (1, 12, 24, 26, 48)], [True, True, True, False, False])
        finally:
            del os.environ["GARMIN_PERSONAL_API_KEY"]


class WholeReport(Case):
    """main() with a few made-up boxes."""

    def build(self, handlers, blocks, name="1. News", **sec):
        r.HANDLERS = handlers
        r.load_config = lambda: {"title": "News", "sections": [dict({"name": name, "blocks": blocks}, **sec)]}
        r.daily_jokes = lambda: {}
        r.coming_up = lambda cfg, out: []
        r.main()
        return json.load(open("report.json", encoding="utf-8"))

    def test_a_box_keeps_its_last_contents_for_three_days(self):
        box = [{"name": "Economy", "type": "economy"}]
        good = lambda b: {"rows": [{"name": "Bank Rate", "value": 4.0}]}

        def bad(b):
            raise TimeoutError()
        self.build({"economy": good}, box)
        r.NOW = NOW + timedelta(hours=5)
        got = self.build({"economy": bad}, box)["sections"][0]["blocks"][0]
        self.assertEqual((got["rows"][0]["value"], got["kept_from"][:16], got.get("error")), (4.0, NOW.isoformat()[:16], None))
        r.NOW = NOW + timedelta(hours=60)
        self.assertEqual(self.build({"economy": bad}, box)["sections"][0]["blocks"][0]["kept_from"][:16], NOW.isoformat()[:16], "the first time counts, not the last build")
        r.NOW = NOW + timedelta(hours=80)
        self.assertIn("error", self.build({"economy": bad}, box)["sections"][0]["blocks"][0], "too old to show")
        r.NOW = NOW + timedelta(hours=81)
        self.assertNotIn("kept_from", self.build({"economy": good}, box)["sections"][0]["blocks"][0])

    def test_yesterdays_trains_are_not_kept(self):
        box = [{"name": "Tube", "type": "tfl_stations"}, {"name": "Air", "type": "air_quality"}]

        def bad(b):
            raise TimeoutError()
        r.NOW = NOW + timedelta(hours=5)   # 23:00
        self.build({"tfl_stations": lambda b: {"rows": [{"name": "End", "today": "no trains"}]}, "air_quality": lambda b: {"local": {}}}, box)
        r.NOW = NOW + timedelta(hours=7)   # after midnight
        got = self.build({"tfl_stations": bad, "air_quality": bad}, box)["sections"][0]["blocks"]
        self.assertEqual(("error" in got[0], "kept_from" in got[1]), (True, True))

    def test_the_age_of_old_stories_does_not_start_again(self):
        box = [{"name": "Filings", "type": "companies_house", "max_age_days": 30}]
        filing = lambda n: {"title": "Appointment of a director", "key": "k%d" % n, "link": "", "source": "Companies House", "time": ago(2)}

        def bad(b):
            r.FETCH_FAILS[0] += 1
            raise TimeoutError()
        self.build({"companies_house": lambda b: {"items": [filing(1), filing(2)]}}, box)
        for hours in (24, 60, 80, 81, 100):
            r.NOW = NOW + timedelta(hours=hours)
            self.save("archive/%s.json" % r.NOW.date(), json.load(open("report.json")))
            got = self.build({"companies_house": bad}, box)["sections"][0]["blocks"][0]
            self.assertEqual((len(got.get("items", [])), got.get("kept_from", "")[:16]), (2, NOW.isoformat()[:16]), hours)

    def test_filings_with_the_same_words_are_all_kept(self):
        filing = lambda n: {"title": "Appointment of a director", "key": "k%d" % n, "link": "", "source": "Companies House", "time": ago(2)}
        self.save("archive/2026-12-27.json", {"sections": [{"name": "1. News", "blocks": [{"name": "Filings", "type": "companies_house", "items": [filing(1), filing(2), filing(3)]}]}]})

        def half(b):
            r.FETCH_FAILS[0] += 1
            return {"items": [filing(1)]}
        got = self.build({"companies_house": half}, [{"name": "Filings", "type": "companies_house", "max_age_days": 30}])
        self.assertEqual(([i["key"] for i in got["sections"][0]["blocks"][0]["items"]], got["kept"]), (["k1", "k2", "k3"], ["Filings"]))

    def test_a_refill_does_not_bring_back_dropped_stories(self):
        titles = ["", "Bank Rate held again", "Lenders tighten mortgage checks", "Budget date announced", "Payday firm fined"]
        story = lambda n, **k: dict({"title": titles[n], "link": "l%s" % n, "source": "BBC", "time": ago(1)}, **k)
        self.save("archive/2026-12-27.json", {"sections": [{"name": "1. News", "blocks": [{"name": "Box", "type": "feed", "items": [story(1), story(2), story(3, earlier=True), story(4, earlier=True)]}]}]})

        def one_failed(b):
            r.FETCH_FAILS[0] += 1
            return {"items": [story(1)]}
        got = self.build({"feed": one_failed}, [{"name": "Box", "type": "feed", "max_age_days": 14}])
        self.assertEqual([i["link"] for i in got["sections"][0]["blocks"][0]["items"]], ["l1", "l2"])

    def refill(self, now, old, before=(), **conf):
        """What a box shows when a source failed: it has `now`, and showed `old` earlier today; `before` is in the box above it."""
        conf = dict({"name": "Box", "type": "feed", "max_age_days": 14}, **conf)
        self.save("archive/2026-12-27.json", {"sections": [{"name": "1. News", "blocks": [{"name": "Box", "type": conf["type"], "items": old}]}]})
        failed = conf.pop("failed", None)

        def half(b):
            r.FETCH_FAILS[0] += 1
            return dict({"items": now}, **({"failed": failed} if failed is not None else {}))
        got = self.build({"top": lambda b: {"items": list(before)}, conf["type"]: half}, [{"name": "Top", "type": "top"}, conf])
        return [i["title"] for i in got["sections"][0]["blocks"][1]["items"]], got["kept"]

    @staticmethod
    def told(title, days=1, **k):
        return dict({"title": title, "link": "l:" + title, "source": "BBC", "time": ago(days)}, **k)

    def test_filings_of_the_last_month_come_back(self):
        filings = [self.told("Filing %d" % d, d, key="k%d" % d) for d in (3, 10, 20, 28)]
        self.assertEqual(len(self.refill(filings[:1], filings, type="companies_house", days=30, max_age_days=None)[0]), 4)

    def test_a_refill_does_not_repeat_a_story_in_other_words(self):
        top = self.told("FCA fines Equifax £781,000 over failures in complaints handling")
        again = self.told("UK regulator fines Equifax £781,000 over complaints handling failures")
        self.assertEqual(self.refill([], [again, self.told("Experian opens Leeds office")], [top])[0], ["Experian opens Leeds office"])

    def test_an_old_filler_does_not_hide_that_a_source_failed(self):
        sky, guardian, old = self.told("Fulham win at Everton"), self.told("Silva praises young striker"), self.told("Robinson red card appeal rejected", 8, older=True)
        self.assertEqual(self.refill([guardian, old], [sky, guardian]), (["Silva praises young striker", "Fulham win at Everton"], ["Box"]))

    def test_only_the_company_that_failed_is_refilled(self):
        monzo, zable, zilch = self.told("Monzo opens in Leeds", tag="Monzo"), self.told("Zable launches car insurance", tag="Zable"), self.told("Zilch raises money", tag="Zilch")
        got = self.refill([monzo], [monzo, zable, zilch], type="companies", failed=["Zilch"], companies=[{"name": n} for n in ("Monzo", "Zable", "Zilch")])
        self.assertEqual(got[0], ["Monzo opens in Leeds", "Zilch raises money"])

    def test_saved_results_are_no_failure(self):
        r.GCACHE["q|7"] = {"at": ago(0.5), "items": [self.told("A")]}
        r.rss, r.time.sleep, sleep = r.fetch, lambda s: None, r.time.sleep
        try:
            self.assertEqual((len(r.google("q", 7)), r.FETCH_FAILS[0]), (1, 0))
            with self.assertRaises(TimeoutError):
                r.google("other", 7)
            self.assertEqual(r.FETCH_FAILS[0], 1)
        finally:
            r.time.sleep = sleep
            r.GCACHE.pop("q|7", None)

    def test_old_stories_are_not_new_and_not_todays_headlines(self):
        self.save("seen_history.json", {"2026-12-22": {"links": ["l3"], "titles": ["Seen before Christmas entirely"]}, "2026-12-26": {"links": [], "titles": []}})
        items = [{"title": "Fresh breakthrough announced", "link": "l1", "source": "BBC", "time": ago(0), "outlets": 1},
                 {"title": "Ancient regulator paperwork resurfaces", "link": "l2", "source": "BBC", "time": ago(11), "outlets": 9, "older": True},
                 {"title": "Seen before Christmas entirely", "link": "l3", "source": "BBC", "time": ago(5), "outlets": 2}]
        got = self.build({"feed": lambda b: {"items": [dict(i) for i in items]}}, [{"name": "Box", "type": "feed"}])
        self.assertEqual([i["new"] for i in got["sections"][0]["blocks"][0]["items"]], [True, False, False])
        self.assertEqual(got["briefing"]["bullets"], ["Seen before Christmas entirely (BBC)", "Fresh breakthrough announced (BBC)"])

    def test_the_week_in_review(self):
        def day(d, sections):
            self.save("archive/%s.json" % (NOW - timedelta(days=d)).date().isoformat(), {"sections": sections})
        credit = {"name": "4. AI and credit news", "blocks": [{"name": "Bureaus", "type": "feed", "items": [{"title": "Equifax fined heavily", "link": "e", "time": ago(4), "outlets": 6}]}]}
        career = {"name": "9. Career", "screen": "board", "blocks": [{"name": "Podcasts", "type": "feed", "items": [{"title": "Episode about healthcare logistics", "link": "p", "time": ago(12)}]}]}
        old = {"name": "5. Hobbies", "blocks": [{"name": "F1", "type": "feed", "items": [{"title": "Yesteryear race recalled", "link": "o", "time": ago(12), "outlets": 30}]}]}
        for d in range(1, 7):
            day(d, [credit, career, old])
        self.assertEqual([i["title"] for i in r.weekly_recap()["items"]], ["Equifax fined heavily"])


if __name__ == "__main__":
    unittest.main()

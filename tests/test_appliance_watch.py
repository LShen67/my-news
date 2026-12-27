"""The daily appliance check on made-up shop pages. Run: python -m unittest discover tests"""
import json
import os
import sys
import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import appliance_watch as w  # noqa: E402

UK = ZoneInfo("Europe/London")
DAY = datetime(2026, 12, 28, 6, 41, tzinfo=UK)                             # a Monday
BIG = {"id": "big", "short": "Miele WEK365 WCS", "name": "Miele WEK365 WCS (10kg)", "model": "WEK365 WCS", "ean": "4002516789932", "baseline": 1185, "alert": 1100}
CFG = {"marketplaces": "ebay|amazon|onbuy", "plausible": [400, 3000]}


def page(name="Miele WEK365 WCS 10kg Washing Machine", price="1185.00", stock="InStock", cond="NewCondition", extra="", **p):
    offer = {"@type": "Offer", "price": price, "priceCurrency": "GBP", "availability": "https://schema.org/" + stock, "itemCondition": "https://schema.org/" + cond}
    offer.update(p.pop("offer", {}))
    data = dict({"@context": "https://schema.org", "@type": "Product", "name": name, "offers": offer}, **p)
    return "<html><head><script type=\"application/ld+json\">%s</script></head><body><h1>%s</h1><p>%s</p></body></html>" % (json.dumps(data), name, extra)


def model(*shops, **more):
    return dict(BIG, shops=[dict({"retailer": n, "url": "https://%s.example/p" % n.lower().replace(" ", "")}, **s) for n, s in shops], **more)


def reader(pages):
    def read(url):
        got = pages[url.split("//")[1].split(".")[0]]
        if isinstance(got, Exception):
            raise got
        return got
    return read


def go(m, pages, old=None, when=DAY):
    return w.run(dict(CFG, models=[m]), old or {"summary": "2026-12-27"}, when, read=reader(pages), wait=0)


class ExactModel(unittest.TestCase):
    def ok(self, *names, **k):
        return w.is_model(BIG, *names, **k)

    def test_the_model_in_the_ways_shops_write_it(self):
        for n in ("Miele WEK365 WCS PWash&10kg", "MIELE WEK365WCS 10kg", "Miele WEK 365 WCS", "Miele WEK-365 washing machine", "wek365wcs"):
            self.assertTrue(self.ok(n), n)
        self.assertTrue(self.ok("Miele W1 10kg", gtins=["04002516789932"]))

    def test_not_its_relatives(self):
        for n in ("Miele WEG365 WCS 9kg", "Miele WEJ365", "Miele WER865 WPS", "Miele WWK360 10kg", "Miele WEK665 WCS", "Miele WEK3651", "Miele washing machine",
                  "Miele WEG365 WCS (replaces WEK365 WCS)"):
            self.assertFalse(self.ok(n), n)
        self.assertFalse(self.ok("Miele W1", gtins=["4002516789949"]))


class ShopPages(unittest.TestCase):
    shop = {"retailer": "Fields", "url": "https://fields.example/p"}

    def get(self, p, shop=None):
        return w.shop_offer(dict(CFG, **BIG), shop or self.shop, p)

    def why(self, p):
        with self.assertRaises(LookupError) as e:
            self.get(p)
        return str(e.exception)

    def test_price_and_delivery(self):
        self.assertEqual(self.get(page())["price"], 1185.0)
        self.assertIsNone(self.get(page())["delivery"])
        self.assertEqual(self.get(page(), dict(self.shop, delivery=25))["delivery"], 25)
        self.assertEqual(self.get(page(offer={"shippingDetails": {"shippingRate": {"value": "0", "currency": "GBP"}}}), dict(self.shop, delivery=25))["delivery"], 0)
        self.assertEqual(self.get(page(price="1,149.00"))["price"], 1149.0)

    def test_nested_data_and_offer_lists(self):
        inner = json.loads(page().split("ld+json\">")[1].split("</script>")[0])
        inner["offers"] = {"@type": "AggregateOffer", "offers": [inner["offers"], dict(inner["offers"], price="1100", availability="https://schema.org/OutOfStock")]}
        self.assertEqual(self.get('<script type="application/ld+json">%s</script>' % json.dumps({"@graph": [{"@type": "WebPage"}, inner]}))["price"], 1185.0)

    def test_what_does_not_count(self):
        self.assertIn("out of stock", self.why(page(stock="OutOfStock")))
        self.assertIn("does not say", self.why(page(offer={"availability": None})))
        self.assertIn("graded or refurbished", self.why(page(cond="RefurbishedCondition")))
        self.assertIn("graded or refurbished", self.why(page(name="Miele WEK365 WCS 10kg Ex-Display")))
        self.assertIn("another model", self.why(page(name="Miele WEG365 WCS 9kg", extra="See also the WEK365")))
        self.assertIn("marketplace", self.why(page(offer={"seller": {"name": "Bargain Whites Ltd"}})))
        self.assertIn("cannot be right", self.why(page(price="11.85")))
        self.assertIn("no price that can be read", self.why("<html><body>WEK365 £1,185</body></html>"))
        self.assertEqual(self.get(page(offer={"seller": {"name": "Fields"}}))["price"], 1185.0)

    def test_extras(self):
        got = self.get(page(extra="Free installation. We offer free removal of your old machine. 5 year guarantee. Use code: MIELE50 at checkout."))["extras"]
        self.assertEqual(got, ["free installation", "free removal of the old machine", "5-year guarantee mentioned", "voucher code MIELE50"])
        self.assertEqual(self.get(page(extra="2 year guarantee. Postcode: enter yours."))["extras"], [])

    def test_extras_of_other_machines_do_not_count(self):
        shown = ("<nav>5 Year Warranty TVs</nav><p>Miele WEK365WCS In Stock Installation £ 39.00 Recycling £ 25.00 2 Years Parts & Labour</p><h2>You May Also Like</h2>"
                 "<p>Siemens. Save £50 with voucher code: SIEMENS50. Free installation. Claim A Free 5 Year Warranty. Miele WEK365 in black, 10 year guarantee</p>")
        got = self.get(page().replace("</body>", shown + "</body>"))["extras"]
        self.assertEqual(got, ["installation £39 extra", "removal of the old machine £25 extra"])
        self.assertEqual(self.get(page(), dict(self.shop, extras=["installation from £30"]))["extras"], ["installation from £30"])

    def test_a_shop_whose_page_was_never_found(self):
        m = model(("AO", {"url": None, "unchecked": True, "why": "refuses automatic checks"}), ("Hughes", {"url": None, "why": "does not list this model"}))
        offers, unchecked, absent = w.check(dict(CFG, **m), 0, reader({}))
        self.assertEqual(([u["retailer"] for u in unchecked], [a["retailer"] for a in absent]), (["AO"], ["Hughes"]))

    def test_the_range_page_of_a_shop(self):
        m = model(("John Lewis", {"type": "range"}))
        def result(p):
            _, unchecked, absent = w.check(dict(CFG, **m), 0, reader({"johnlewis": p}))
            return [u["why"] for u in unchecked], [a["why"] for a in absent]
        self.assertEqual(result("<p>Miele WWK360 Freestanding</p>"), ([], ["does not list this model"]))
        self.assertIn("seems to sell it now", result("<p>Miele WWK360</p><p>Miele WEK365 WCS</p>")[0][0])
        self.assertIn("could not be read", result("<p>Please wait</p>")[0][0])

    def test_sent_on_to_the_whole_range(self):
        self.assertIn("does not list this model now", self.why(page(name="Miele WWD380WCS 9kg")))

    def test_pricespy(self):
        def row(shop, price, title="Miele WEK365 WCS", cond="New", stock="in_stock", ship='{"price":{"amount":20}}'):
            return ('{"clickoutUrl":"https://pricespy.co.uk/go-to-shop/%d","price":{"amount":%s},"name":"%s","condition":"%s","stockStatus":"%s",'
                    '"shop":{"name":"%s"},"shipping":{"nodes":[%s]}}') % (abs(hash(shop)) % 999, price, title, cond, stock, shop, ship) + " " * 3000
        p = (row("Hughes", 1150) + row("eBay", 900) + row("Grader", 950, cond="Refurbished") + row("Late", 960, stock="out_of_stock")
             + row("Wrong", 970, title="Miele WEG365 WCS") + row("Bright", 1160, ship=""))
        got = w.pricespy_offers(dict(CFG, **BIG), {"url": "https://pricespy.example/p"}, p.replace('"', '\\"'))
        self.assertEqual([(o["retailer"], o["price"], o["delivery"]) for o in got], [("Hughes (on PriceSpy)", 1150.0, 20.0), ("Bright (on PriceSpy)", 1160.0, None)])


class Alerts(unittest.TestCase):
    m = model(("Fields", {"delivery": 0}), ("Hughes", {"delivery": 30}))

    def test_an_ordinary_day_is_quiet(self):
        state, msgs = go(self.m, {"fields": page(price="1185"), "hughes": page(price="1160")})
        self.assertEqual(msgs, [])
        r = state["models"]["big"]
        self.assertEqual((r["cheapest"]["retailer"], r["history"]), ("Fields", {"2026-12-28": 1185.0}))   # 1160 and 30 for delivery is dearer
        self.assertEqual(r["shops"], {"Fields": 1185.0, "Hughes": 1190.0})

    def test_the_alert_price_itself_counts_and_is_told_once(self):
        pages = {"fields": page(price="1100"), "hughes": w.Refused("refuses automatic checks")}
        state, msgs = go(self.m, pages)
        self.assertEqual(len(msgs), 1)
        title, body, link = msgs[0]
        self.assertEqual(title, "Miele WEK365 WCS: £1,100.00, your alert price")
        for part in ("Model: Miele WEK365 WCS (10kg)", "Price: £1,100.00, free delivery", "Shop: Fields", "Link: https://fields.example/p", "Checked: 28 Dec 2026, 06:41",
                     "Compared: £85.00 (7.2%) below the baseline of £1,185.00", "Could NOT check: Hughes (refuses automatic checks)."):
            self.assertIn(part, body)
        self.assertEqual(link, "https://fields.example/p")
        state, msgs = go(self.m, pages, state, DAY + timedelta(days=1))
        self.assertEqual(msgs, [], "the same price is not told twice")
        state, msgs = go(self.m, dict(pages, fields=page(price="1090")), state, DAY + timedelta(days=2))
        self.assertEqual(len(msgs), 1, "a lower one is")
        state, _ = go(self.m, dict(pages, fields=page(price="1150")), state, DAY + timedelta(days=3))
        _, msgs = go(self.m, dict(pages, fields=page(price="1100")), state, DAY + timedelta(days=4))
        self.assertEqual(len(msgs), 1, "after it was above, it counts again")

    def test_a_day_the_shop_refused_does_not_make_it_a_new_deal(self):
        both = {"fields": page(price="1100"), "hughes": page(price="1370")}
        state, _ = go(self.m, both)
        for i in (1, 2):
            state, msgs = go(self.m, dict(both, fields=w.Refused("refuses automatic checks")), state, DAY + timedelta(days=i))
            self.assertEqual(msgs, [])
        self.assertEqual(go(self.m, both, state, DAY + timedelta(days=3))[1], [], "already told")

    def test_above_the_alert_by_a_penny_is_quiet(self):
        self.assertEqual(go(self.m, {"fields": page(price="1100.01"), "hughes": page(price="1500")})[1], [])

    def test_delivery_is_part_of_the_price(self):
        self.assertEqual(go(self.m, {"fields": page(price="1200"), "hughes": page(price="1090")})[1], [])

    def test_a_fall_of_five_percent_at_any_shop(self):
        state, _ = go(self.m, {"fields": page(price="1185"), "hughes": page(price="1370")})
        _, msgs = go(self.m, {"fields": page(price="1185"), "hughes": page(price="1300")}, state, DAY + timedelta(days=1))
        self.assertEqual([t for t, _, _ in msgs], ["Miele WEK365 WCS: down 5% at Hughes"])
        self.assertIn("Dropped from £1,400.00 to £1,330.00 since 28 Dec.", msgs[0][1])
        self.assertEqual(go(self.m, {"fields": page(price="1185"), "hughes": page(price="1310")}, state, DAY + timedelta(days=1))[1], [], "4.3% is not enough")
        self.assertEqual(go(self.m, {"fields": page(price="1185"), "hughes": page(price="1300")}, state, DAY + timedelta(days=5))[1], [], "not after a gap of days")

    def test_a_fall_after_a_day_the_shop_refused(self):
        state, _ = go(self.m, {"fields": page(price="1185"), "hughes": page(price="1370")})
        for i in (1, 2):
            state, _ = go(self.m, {"fields": page(price="1185"), "hughes": w.Refused("refuses automatic checks")}, state, DAY + timedelta(days=i))
        after, msgs = go(self.m, {"fields": page(price="1185"), "hughes": page(price="1300")}, state, DAY + timedelta(days=3))
        self.assertIn("Dropped from £1,400.00 to £1,330.00 since 28 Dec.", msgs[0][1])
        self.assertEqual(after["models"]["big"]["seen"], {"Fields": "2026-12-31", "Hughes": "2026-12-31"})
        self.assertEqual(go(self.m, {"fields": page(price="1185"), "hughes": page(price="1300")}, state, DAY + timedelta(days=5))[1], [], "too long ago")

    def test_one_message_when_both_happen(self):
        state, _ = go(self.m, {"fields": page(price="1185"), "hughes": page(price="1370")})
        self.assertEqual(len(go(self.m, {"fields": page(price="1050"), "hughes": page(price="1370")}, state, DAY + timedelta(days=1))[1]), 1)

    def test_nothing_can_be_checked(self):
        state, _ = go(self.m, {"fields": page(), "hughes": page(price="1300")})
        state, msgs = go(self.m, {"fields": w.Refused("refuses automatic checks"), "hughes": TimeoutError()}, state, DAY + timedelta(days=1))
        r = state["models"]["big"]
        self.assertEqual((msgs, r["cheapest"], r["last"]["price"], r["last"]["date"]), ([], None, 1185.0, "2026-12-28"))
        self.assertEqual(r["shops"]["Fields"], 1185.0, "the last price stays, to compare with")
        self.assertIn("couldn't check Fields, Hughes", r["page"]["more"])
        self.assertIn("did not answer (TimeoutError)", r["page"]["note"])


class FirstChoice(unittest.TestCase):
    m = model(("Costco", {"preferred": True, "note": "Costco membership needed"}), ("Fields", {"delivery": 0}))
    ship = {"shippingDetails": {"shippingRate": {"value": 0, "currency": "GBP"}}}

    def costco(self, price="999.99", stock="InStock"):
        """The way Costco writes it: "product" in small letters, and the EAN under gtin8."""
        return page(price=price, stock=stock, offer=self.ship, gtin8="4002516789932").replace('"@type": "Product"', '"@type": "product"')

    def test_out_of_stock_then_back(self):
        state, msgs = go(self.m, {"costco": self.costco(stock="OutOfStock"), "fields": page(price="1299")})
        r = state["models"]["big"]
        self.assertEqual((msgs, r["cheapest"]["retailer"], r["first_in"]), ([], "Fields", False), "a price you can't buy at does not count")
        self.assertIn("Costco, your first choice: has it out of stock at £999.99", r["page"]["more"])
        held, _ = go(self.m, {"costco": w.Refused("refuses automatic checks"), "fields": page(price="1299")}, state, DAY + timedelta(days=1))
        self.assertIs(held["models"]["big"]["first_in"], False, "a day without an answer changes nothing")
        self.assertIn("Costco, your first choice: could not be checked", held["models"]["big"]["page"]["more"])
        back, msgs = go(self.m, {"costco": self.costco(), "fields": page(price="1299")}, held, DAY + timedelta(days=2))
        self.assertEqual([t for t, _, _ in msgs], ["Miele WEK365 WCS: £999.99, your alert price"], "one message, not two")
        self.assertIn("Extras: Costco membership needed", msgs[0][1])
        self.assertEqual(go(self.m, {"costco": self.costco(), "fields": page(price="1299")}, back, DAY + timedelta(days=3))[1], [])

    def test_back_in_stock_is_told_at_any_price(self):
        state, _ = go(self.m, {"costco": self.costco("1249.99", "OutOfStock"), "fields": page(price="1199")})
        _, msgs = go(self.m, {"costco": self.costco("1249.99"), "fields": page(price="1199")}, state, DAY + timedelta(days=1))
        self.assertEqual([t for t, _, _ in msgs], ["Miele WEK365 WCS: back in stock at Costco, £1,249.99"])

    def test_another_shop_hits_the_price_and_costco_is_named(self):
        _, msgs = go(self.m, {"costco": self.costco(stock="OutOfStock"), "fields": page(price="1099")})
        self.assertIn("Shop: Fields", msgs[0][1])
        self.assertIn("Costco, your first choice: has it out of stock at £999.99", msgs[0][1])


class Hints(unittest.TestCase):
    m = model(("Fields", {"delivery": 0}), ("PriceSpy UK", {"type": "overview", "product": 15}))

    def over(self, price, name="Miele WEK365 (White)"):
        card = '<a href="/product.php?p=%d"><p>%s</p></a><p>10 kg, Washing machine</p><span>from</span> <b>£%s</b><a href="/product.php?p=%d">Compare</a>'
        return card % (14, "Miele WEG365 WCS", "700.00", 14) + card % (15, name, price, 15)

    def test_a_low_price_without_a_shop_is_only_a_hint(self):
        pages = {"fields": page(price="1299"), "pricespyuk": self.over("1,051.00")}
        state, msgs = go(self.m, pages)
        self.assertEqual([t for t, _, _ in msgs], ["Miele WEK365 WCS: maybe from £1,051.00, please check"])
        self.assertTrue(msgs[0][1].startswith("NOT confirmed."))
        self.assertIn("Lowest confirmed: £1,299.00 at Fields", msgs[0][1])
        r = state["models"]["big"]
        self.assertEqual((r["cheapest"]["price"], r["history"]["2026-12-28"], r["page"]["hits"]), (1299.0, 1299.0, []))
        self.assertIn("not confirmed", r["page"]["more"])
        self.assertEqual([(a["date"], a["link"]) for a in r["page"]["alerts"]], [("2026-12-28", "https://pricespy.co.uk/product.php?p=15")])
        later, _ = go(self.m, pages, state, DAY + timedelta(days=6))
        self.assertEqual(len(later["models"]["big"]["page"]["alerts"]), 1, "stays on the page for a week")
        later, _ = go(self.m, pages, state, DAY + timedelta(days=7))
        self.assertEqual(later["models"]["big"]["page"]["alerts"], [])
        state, msgs = go(self.m, pages, state, DAY + timedelta(days=1))
        self.assertEqual(msgs, [], "told once")
        _, msgs = go(self.m, dict(pages, pricespyuk=self.over("1,000.00")), state, DAY + timedelta(days=2))
        self.assertEqual(len(msgs), 1)

    def test_quiet_when_not_low_or_another_model_or_refused(self):
        for p in (self.over("1,150.00"), self.over("900.00", "Miele WEG365 WCS"), w.Refused("refuses automatic checks"), "<p>nothing</p>"):
            self.assertEqual(go(self.m, {"fields": page(price="1299"), "pricespyuk": p})[1], [])


class Sundays(unittest.TestCase):
    m = model(("Fields", {"delivery": 0}), ("AO", {"url": None, "why": "does not sell this model"}))

    def test_the_summary(self):
        state = {"summary": "2026-12-27"}
        sent = []
        for i, price in enumerate(("1185", "1180", "1180", "1175", "1170", "1170", "1160")):       # Monday to Sunday
            state, msgs = go(self.m, {"fields": page(price=price)}, state, DAY + timedelta(days=i))
            sent.append(msgs)
        self.assertEqual([len(x) for x in sent], [0, 0, 0, 0, 0, 0, 1])
        title, body, _ = sent[-1][0]
        self.assertEqual(title, "Washing machines: the week")
        for part in ("Lowest now: £1,160.00 at Fields, free delivery", "https://fields.example/p", "£25.00 (2.1%) below the baseline of £1,185.00; down £25.00 this week. Alert at £1,100.00.",
                     "Nothing to compare: AO (does not sell this model).", "Checked: 3 Jan 2027, 06:41"):
            self.assertIn(part, body)

    def test_once_a_week_also_when_a_sunday_was_missed(self):
        d = lambda s: datetime.fromisoformat(s).date()
        self.assertTrue(w.summary_due("2026-12-27", d("2027-01-03")))
        self.assertFalse(w.summary_due("2027-01-03", d("2027-01-03")), "not twice on a Sunday")
        self.assertFalse(w.summary_due("2027-01-03", d("2027-01-06")))
        self.assertTrue(w.summary_due("2026-12-27", d("2027-01-04")), "on Monday when Sunday had none")
        self.assertTrue(w.summary_due(None, d("2026-12-27")))
        self.assertFalse(w.summary_due(None, d("2026-12-28")))


class ThePage(unittest.TestCase):
    def test_it_looks_like_the_other_watches(self):
        state, _ = go(model(("Fields", {"delivery": 0}), ("Hughes", {})), {"fields": page(price="1099"), "hughes": page(price="1150")})
        p = state["models"]["big"]["page"]
        self.assertEqual((p["goal"], p["best"]["price"], p["hits"][0]["retailer"], p["low"]), ("Alert at £1,100 or less", 1099.0, "Fields", 1099.0))
        self.assertIn("£86.00 (7.3%) below the baseline", p["more"])
        self.assertIn("Also: Hughes £1,150.00.", p["note"])
        json.dumps(state)

    def test_the_github_message_keeps_the_details_private(self):
        sent, real = [], w.urllib.request.urlopen
        class Answer:
            __enter__ = lambda s: s
            __exit__ = lambda s, *a: None
            read = lambda s: b'{"number": 1}'
        w.urllib.request.urlopen = lambda req, timeout: sent.append(json.loads(req.data)) or Answer()
        os.environ.update(GITHUB_TOKEN="x", GITHUB_REPOSITORY="a/b", PRIVATE_PASSPHRASE="x")
        try:
            w.open_issue([("Miele WEK365", "secret", "l")], True)
            w.open_issue([(w.SUMMARY, "secret", "l")], False)
            os.environ.pop("PRIVATE_PASSPHRASE")
            w.open_issue([("Miele WEK365", "all of it", "l")], True)
        finally:
            w.urllib.request.urlopen = real
            for k in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "PRIVATE_PASSPHRASE"):
                os.environ.pop(k, None)
        self.assertEqual([s["title"] for s in sent], ["Price alert: see your page", "Weekly price summary: see your page", "Miele WEK365"])
        self.assertNotIn("secret", sent[0]["body"] + sent[1]["body"])
        self.assertIn("all of it", sent[2]["body"])

    def test_the_rules_of_a_shop_are_followed(self):
        w._robots.clear()
        real, w.get = w.get, lambda url, timeout=30: "User-agent: *\nDisallow: /p\n"
        try:
            with self.assertRaises(w.Refused):
                w.fetch("https://shop.example/p/1")
        finally:
            w.get = real
            w._robots.clear()


if __name__ == "__main__":
    unittest.main()

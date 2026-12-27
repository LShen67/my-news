"""Daily price watch for exact appliance models at several shops (appliance_watch.json, a private file).

Once a day it reads each shop's own product page and keeps the lowest price that is new, in stock, sold by the shop itself
and for exactly the model that is wanted. It tells the phone straight away when a model is at or below its alert price, or
when a shop's price has dropped 5% or more since the last check; on Sundays it sends a short summary. Every message has the
model, price, shop, link, date and how that compares with the baseline, and names the shops that could not be checked.

Only reads pages that allow automated access, says who it is, and never works around a block. It only reads: nothing is
ever put in a basket. Results: appliance_prices.json (private), shown with the price watch on the page.

  python scripts/appliance_watch.py            check, and send what is due
  python scripts/appliance_watch.py --dry      check and print; send and save nothing
"""
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import urllib.robotparser
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

UA = "my-news-price-watch/1.0 (personal price alert; github.com/LShen67/my-news)"
UK = ZoneInfo("Europe/London")
CONFIG, STATE = "appliance_watch.json", "appliance_prices.json"
PAGE = "https://lshen67.github.io/my-news/index.html"
SUMMARY = "Washing machines: the week"
DROP = 0.05            # a fall of this share since the last check is worth a message
MOVE_GAP = 4           # days: an older price is not "the day before", so no drop alert from it
REFUSED = (401, 403, 429, 451)

NOT_NEW = re.compile(r"\b(refurb\w*|renewed|re-?conditioned|graded?|b-?grade|ex-?display|ex-?demo\w*|open(?:ed)?[- ]box|used|second[- ]hand|"
                     r"clearance[- ]graded|damaged|pre-?owned)\b", re.I)
EXTRAS = [(re.compile(p, re.I), words) for p, words in (
    (r"free (?:standard )?install\w*|install\w* included", "free installation"),
    (r"free (?:recycling|removal|collection)[^.<]{0,40}(?:old|appliance|machine)|(?:old|existing) (?:appliance|machine)[^.<]{0,40}(?:removed|recycled|taken away) (?:for )?free|free (?:old )?(?:appliance|machine) (?:recycling|removal)", "free removal of the old machine"))]
COSTS = [(re.compile(r"\b%s\s*(?:from\s*)?£\s?(\d+(?:\.\d\d)?)" % p, re.I), words) for p, words in (
    ("installation", "installation £%g extra"), ("(?:recycling|removal)", "removal of the old machine £%g extra"))]
OTHERS = re.compile(r"you may also (?:like|need)|related products|similar (?:products|items)|customers? (?:who|also)|people also|recently viewed|frequently bought", re.I)
WARRANTY = re.compile(r"\b(?:free )?(\d{1,2})[- ]years?'?s?[- ](?:parts (?:and|&) labour |manufacturer'?s? |free |extended )*(?:warranty|guarantee|parts (?:and|&) labour)", re.I)
VOUCHER = re.compile(r"(?:voucher|discount|promo(?:tion)?(?:al)?)?\s*code:?\s+[\"'“‘]?([A-Z][A-Z0-9]{3,14})\b")


class Refused(Exception):
    """The shop does not want automatic visitors. That is respected."""


_robots = {}


def allowed(url):
    """What the shop's robots.txt says about this page. A robots.txt that is refused counts as a refusal."""
    host = "{0.scheme}://{0.netloc}".format(urlsplit(url))
    if host not in _robots:
        rp = urllib.robotparser.RobotFileParser()
        try:
            rp.parse(get(host + "/robots.txt").splitlines())
        except urllib.error.HTTPError as e:
            if e.code in REFUSED:
                raise Refused("refuses automatic checks")
            rp.parse([])
        _robots[host] = rp
    return _robots[host].can_fetch(UA, url)


def get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-GB"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def fetch(url):
    try:
        if not allowed(url):
            raise Refused("its rules do not allow automatic checks of this page")
        return get(url)
    except urllib.error.HTTPError as e:
        if e.code in REFUSED:
            raise Refused("refuses automatic checks")
        if e.code in (404, 410):
            raise LookupError("no longer has a page for this model")
        raise


# ---- is it exactly this machine? ----

def squash(s):
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


def is_model(m, *texts, gtins=()):
    """The exact model: its number (with or without the colour letters at the end), and no other model number next to it."""
    if any(g and re.sub(r"\D", "", str(g)).lstrip("0") == str(m["ean"]).lstrip("0") for g in gtins if m.get("ean")):
        return True
    base = m["model"].split()[0].upper()                                   # WEK365 of "WEK365 WCS"
    text = " ".join(str(t or "") for t in texts).upper()
    numbers = set(re.findall(r"\b(W[A-Z]{2})[ -]?(\d{3})(?=\D|$)", text))
    names = {a + b for a, b in numbers}
    return base in names and names == {base}


# ---- a shop's product page ----

def nodes(x):
    """Every object in the page's structured data, however it is nested."""
    if isinstance(x, list):
        for y in x:
            yield from nodes(y)
    elif isinstance(x, dict):
        yield x
        for k in ("@graph", "mainEntity", "hasVariant", "itemListElement", "item"):
            if k in x:
                yield from nodes(x[k])


def kind(x, name):
    t = x.get("@type")
    return name.lower() in [str(v).lower() for v in (t if isinstance(t, list) else [t])]      # some shops write "product"


def money(v):
    try:
        return round(float(str(v).replace(",", "").replace("£", "").strip()), 2)
    except (TypeError, ValueError):
        return None


def text_of(page):
    page = re.sub(r"<(script|style|noscript|nav|header|footer)\b.*?</\1>", " ", page, flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page))).strip()


def offers_of(p):
    o = p.get("offers")
    for x in o if isinstance(o, list) else [o]:
        if isinstance(x, dict):
            if isinstance(x.get("offers"), (list, dict)):                  # an AggregateOffer with the offers inside
                yield from offers_of(x)
            else:
                yield x


def shop_offer(m, shop, page):
    """The shop's own price for exactly this model. -> {price, delivery, extras, name, stock} or raises LookupError(why not)"""
    found, why = [], None
    if not listed(m, page):
        raise LookupError("does not list this model now")
    for block in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            data = json.loads(html.unescape(block) if "&quot;" in block else block.strip(), strict=False)
        except ValueError:
            continue
        for p in nodes(data):
            if not kind(p, "Product"):
                continue
            ids = [p.get(k) for k in ("gtin13", "gtin", "gtin14", "gtin12", "gtin8", "ean")]
            if not is_model(m, p.get("name"), p.get("sku"), p.get("mpn"), p.get("model") if isinstance(p.get("model"), str) else "", gtins=ids):
                why = why or "its page is for another model"
                continue
            for o in offers_of(p):
                price = money(o.get("price") if o.get("price") is not None else (o.get("priceSpecification") or {}).get("price") if isinstance(o.get("priceSpecification"), dict) else None)
                state, stock = str(o.get("itemCondition") or ""), str(o.get("availability") or "").rsplit("/", 1)[-1].lower()
                seller = o.get("seller") or {}
                seller = seller.get("name") if isinstance(seller, dict) else None
                if NOT_NEW.search(str(p.get("name"))) or re.search(r"Refurbished|Used|Damaged", state):
                    why = "only has it graded or refurbished"
                elif str(o.get("priceCurrency") or "GBP").upper() != "GBP" or price is None:
                    why = "shows no price in pounds"
                elif not m["plausible"][0] <= price <= m["plausible"][1]:
                    why = "shows a price that cannot be right (£%s)" % price
                elif seller and not same_shop(seller, shop["retailer"]):
                    why = "only has it from a marketplace seller"
                elif stock not in ("instock", "limitedavailability", "onlineonly"):
                    why = "has it out of stock at %s" % pounds(price) if stock in ("outofstock", "soldout", "discontinued", "backorder", "preorder") else "does not say whether it is in stock"
                else:
                    found.append({"price": price, "delivery": delivery_of(o, shop), "name": html.unescape(html.unescape(str(p.get("name"))))[:90]})
    if not found:
        raise LookupError(why or "shows no price that can be read")
    best = min(found, key=lambda o: o["price"])
    best["extras"] = (extras_of(page, m) or list(shop.get("extras") or [])) + ([shop["note"]] if shop.get("note") else [])   # else what its services page said
    return best


def listed(m, page):
    """Whether the page names this model at all (a shop that stopped selling it often sends you to its whole range)."""
    return bool(re.search(r"%s[ -]?%s(?!\d)" % re.match(r"([A-Z]+)(\d+)", m["model"].upper()).groups(), page, re.I))


def range_page(m, shop, page):
    """A shop where no page for this model was found: its page with the whole range tells whether it sells it by now."""
    if listed(m, page):
        raise Refused("seems to sell it now, but the price could not be read; open the link")
    if not re.search(r"\bmiele\b.{0,60}\bW[A-Z]{2}[ -]?\d{3}", page, re.I | re.S):
        raise Refused("its range page could not be read")
    raise LookupError("does not list this model")


def same_shop(a, b):
    a, b = squash(a), squash(b.replace(" UK", ""))
    return a in b or b in a


def delivery_of(o, shop):
    """Delivery in pounds from the page itself, else what the shop's delivery page said when it was looked up, else None."""
    d = o.get("shippingDetails")
    for x in d if isinstance(d, list) else [d]:
        rate = x.get("shippingRate") if isinstance(x, dict) else None
        v = money(rate.get("value")) if isinstance(rate, dict) else None
        if v is not None:
            return v
    return shop.get("delivery")


def extras_of(page, m):
    """What comes with it: installation, removal, a longer guarantee, a code. Only from this machine's own part of the page,
    so without the menus and without the other machines a shop shows below it."""
    t = text_of(page)
    at = [x.start() for x in re.finditer(re.escape(m["model"].split()[0]), t, re.I)]
    end = next((x.start() for x in OTHERS.finditer(t) if at and x.start() > at[0]), len(t))
    near = " ".join(t[i:min(i + 2500, end)] for i in [a for a in at if a < end][-4:])
    out = [words for rx, words in EXTRAS if rx.search(near)]
    for (rx, words), (_, free) in zip(COSTS, EXTRAS):
        cost = rx.search(near)
        if cost and free not in out:
            out.append(words % float(cost.group(1)))
    years = [int(y) for y in WARRANTY.findall(near) if 2 < int(y) <= 15]     # two years is Miele's standard
    if years:
        out.append("%d-year guarantee mentioned" % max(years))
    codes = [c for c in VOUCHER.findall(near) if not re.search(r"\d{5}", c) and c not in ("POST", "POSTCODE", "CODE")]
    if codes:
        out.append("voucher code %s" % codes[0])
    return out


# ---- PriceSpy: many shops on one page ----

def pricespy_offers(m, shop, page):
    """New, in-stock offers for exactly this model; no marketplaces. The link is PriceSpy's page, which leads to the shop."""
    u, out = page.replace('\\"', '"'), []
    for x in re.finditer(r'"clickoutUrl":"(https://pricespy\.co\.uk/go-to-shop/[^"]+)","price":\{"amount":([\d.]+)', u):
        seg = u[x.start():x.start() + 3000]
        name = re.search(r'"name":"(.*?)","condition":"(\w+)"', seg)
        seller = re.search(r'"shop":\{"name":"(.*?)"', seg)
        stock = re.search(r'"stockStatus":"(\w+)"', seg)
        ship = re.search(r'"shipping":\{"nodes":\[\{"price":\{"amount":([\d.]+)', seg)
        price = money(x.group(2))
        if not (name and seller and stock) or name.group(2).lower() != "new" or stock.group(1).lower() not in ("instock", "in_stock"):
            continue
        title = html.unescape(name.group(1))
        if not is_model(m, title) or NOT_NEW.search(title) or re.search(m["marketplaces"], seller.group(1), re.I):
            continue
        if not m["plausible"][0] <= price <= m["plausible"][1]:
            continue
        out.append({"price": price, "delivery": money(ship.group(1)) if ship else None, "name": title[:90], "extras": [],
                    "retailer": seller.group(1) + " (on PriceSpy)", "link": shop["url"]})
    if not out:
        raise LookupError("lists no new one in stock")
    return out


def pricespy_from(m, shop, page):
    """PriceSpy's overview only says "from £851": no shop, stock or delivery. So it is a hint to look, never a price that counts."""
    for x in re.finditer(r'href="/product\.php\?p=%d"' % shop["product"], page):
        row = re.split(r'href="/product\.php\?p=(?!%d")' % shop["product"], page[x.end():x.end() + 3500])[0]
        row = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", row)))
        price = re.search(r"from £\s?([\d,]+\.\d\d)", row)
        if price and is_model(m, row[:price.start()]):
            v = money(price.group(1))
            if v and m["plausible"][0] <= v <= m["plausible"][1]:
                return {"retailer": shop["retailer"], "price": v, "link": "https://pricespy.co.uk/product.php?p=%d" % shop["product"]}
    raise LookupError("does not list this model")


# ---- one model at all shops ----

def total(o):
    return round(o["price"] + (o.get("delivery") or 0), 2)


def check(m, wait=1.0, read=fetch):
    offers, unchecked, absent = [], [], []
    m["hint"] = None                                                       # filled in from an overview page
    for shop in m["shops"]:
        name = shop["retailer"]
        if not shop.get("url"):
            (unchecked if shop.get("unchecked") else absent).append({"retailer": name, "why": shop.get("why", "has no page for this model")})
            continue
        try:
            page = read(shop["url"])
            if shop.get("type") == "overview":
                if not any("(on PriceSpy)" in o["retailer"] for o in offers):
                    m["hint"] = pricespy_from(m, shop, page)
                continue
            if shop.get("type") == "range":
                range_page(m, shop, page)
            got = pricespy_offers(m, shop, page) if shop.get("type") == "pricespy" else [shop_offer(m, shop, page)]
            offers += [dict({"retailer": name, "link": shop["url"]}, **o) for o in got]
        except Refused as e:
            if shop.get("type") != "overview":                             # only a hint; its product page has its own line
                unchecked.append({"retailer": name, "why": str(e), "link": shop["url"]})
        except LookupError as e:
            absent.append({"retailer": name, "why": str(e), "link": shop["url"]})
        except Exception as e:
            unchecked.append({"retailer": name, "why": "did not answer (%s)" % type(e).__name__, "link": shop["url"]})
        time.sleep(wait)
    # The same shop directly and through PriceSpy is one shop: its own page counts
    own = {squash(o["retailer"]) for o in offers if "(on PriceSpy)" not in o["retailer"]}
    offers = [o for o in offers if "(on PriceSpy)" not in o["retailer"] or squash(o["retailer"].replace("(on PriceSpy)", "")) not in own]
    return sorted(offers, key=total), unchecked, absent


# ---- words ----

pounds = lambda v: "£{:,.2f}".format(v)


def against(price, base):
    d = round(price - base, 2)
    if abs(d) < 0.01:
        return "the same as the baseline of %s" % pounds(base)
    return "%s (%.1f%%) %s the baseline of %s" % (pounds(abs(d)), abs(d) / base * 100, "below" if d < 0 else "above", pounds(base))


def delivery_words(o):
    d = o.get("delivery")
    return "delivery not shown, so it may be extra" if d is None else "free delivery" if d == 0 else "including %s delivery" % pounds(d)


def hint_words(m):
    h = m.get("hint")
    return ["%s shows it from %s, but not which shop, whether it is new and in stock, or the delivery cost. Check: %s" % (h["retailer"], pounds(h["price"]), h["link"])] if h else []


def first_choice(m, offers, unchecked, absent):
    """How it stands at the shop you would rather buy from. -> (words or None, in stock: True, False or None when not known)"""
    shop = next((s["retailer"] for s in m["shops"] if s.get("preferred")), None)
    if not shop:
        return None, None
    o = next((o for o in offers if o["retailer"] == shop), None)
    if o:
        return "%s, your first choice: %s, in stock, %s" % (shop, pounds(total(o)), delivery_words(o)), True
    for rows, state in ((absent, False), (unchecked, None)):
        for x in rows:
            if x["retailer"] == shop:
                return "%s, your first choice: %s" % (shop, x["why"] if state is False else "could not be checked"), state
    return None, None


def missing_words(unchecked, absent):
    out = []
    if unchecked:
        out.append("Could NOT check: " + "; ".join("%s (%s)" % (u["retailer"], u["why"]) for u in unchecked) + ".")
    if absent:
        out.append("Nothing to compare: " + "; ".join("%s (%s)" % (u["retailer"], u["why"]) for u in absent) + ".")
    return out


def message(m, o, why, when, unchecked, absent):
    lines = [why, "Model: %s" % m["name"], "Price: %s, %s" % (pounds(total(o)), delivery_words(o)), "Shop: %s" % o["retailer"], "Link: %s" % o["link"],
             "Checked: %s" % when.strftime("%-d %b %Y, %H:%M"), "Compared: %s" % against(total(o), m["baseline"])]
    if o.get("extras"):
        lines.append("Extras: " + ", ".join(o["extras"]))
    first = first_choice(m, [], unchecked, absent)[0] if o["retailer"] not in [s["retailer"] for s in m["shops"] if s.get("preferred")] else None
    if first or m.get("first"):
        lines.append(first or m["first"])
    return "\n".join(lines + hint_words(m) + missing_words(unchecked, absent))


# ---- what is due ----

def alerts(m, offers, old, when, unchecked, absent):
    """-> (messages [(title, body, link)], the price that has been told, or None)"""
    out, told, best = [], old.get("told"), offers[0] if offers else None
    if best and total(best) <= m["alert"] + 0.001:
        if told is None or total(best) < told - 0.01:
            out.append(("%s: %s, your alert price" % (m["short"], pounds(total(best))),
                        message(m, best, "At or below your alert price of %s." % pounds(m["alert"]), when, unchecked, absent), best["link"]))
            told = total(best)
    elif best and not any((old.get("shops") or {}).get(u["retailer"], m["alert"] + 1) <= m["alert"] + 0.001 for u in unchecked):
        told = None                                                        # above it again (and not just unreadable today): the next time counts again
    pref = next((o for o in offers if any(s.get("preferred") and s["retailer"] == o["retailer"] for s in m["shops"])), None)
    if pref and old.get("first_in") is False and not (out and pref is best):
        out.append(("%s: back in stock at %s, %s" % (m["short"], pref["retailer"], pounds(total(pref))),
                    message(m, pref, "Back in stock at %s, your first choice." % pref["retailer"], when, unchecked, absent), pref["link"]))
    before, seen = old.get("shops") or {}, old.get("seen") or {}
    for o in offers:
        was, last = before.get(o["retailer"]), seen.get(o["retailer"]) or old.get("checked", "")[:10]   # the day this shop last gave a price
        recent = bool(last) and (when.date() - date.fromisoformat(last)).days <= MOVE_GAP
        if recent and was and total(o) <= was * (1 - DROP) + 0.001 and not any(o["link"] == x[2] for x in out):
            out.append(("%s: down %.0f%% at %s" % (m["short"], (1 - total(o) / was) * 100, o["retailer"]),
                        message(m, o, "Dropped from %s to %s since %s." % (pounds(was), pounds(total(o)), date.fromisoformat(last).strftime("%-d %b")), when, unchecked, absent), o["link"]))
    return out, told


def hint_alert(m, offers, old, when):
    """A price in an overview at or below the alert price: worth a look, and said to be unconfirmed. -> (messages, told)"""
    h, told = m.get("hint"), old.get("hint_told")
    if not h:
        return [], told
    if h["price"] > m["alert"] or (offers and total(offers[0]) <= h["price"]):
        return [], None if h["price"] > m["alert"] else told
    if told is not None and h["price"] >= told - 0.01:
        return [], told
    body = ["NOT confirmed. " + hint_words(m)[0], "Model: %s" % m["name"], "Checked: %s" % when.strftime("%-d %b %Y, %H:%M"),
            "Compared: %s. Your alert price is %s." % (against(h["price"], m["baseline"]), pounds(m["alert"]))]
    if offers:
        body.append("Lowest confirmed: %s at %s: %s" % (pounds(total(offers[0])), offers[0]["retailer"], offers[0]["link"]))
    return [("%s: maybe from %s, please check" % (m["short"], pounds(h["price"])), "\n".join(body), h["link"])], h["price"]


def trend(history, today):
    """The lowest price now against a week ago, in words."""
    days = sorted(history)
    if not days:
        return "no price yet"
    past = [d for d in days if d <= (today - timedelta(days=6)).isoformat()]
    if not past:
        return "first week of checks"
    d = round(history[days[-1]] - history[past[-1]], 2)
    return "unchanged this week" if abs(d) < 0.01 else "%s %s this week" % ("down" if d < 0 else "up", pounds(abs(d)))


def summary(results, when):
    parts = []
    for m, r in results:
        b = r.get("cheapest")
        lines = [m["name"]]
        if b:
            lines += ["Lowest now: %s at %s, %s" % (pounds(total(b)), b["retailer"], delivery_words(b)), b["link"],
                      "%s; %s. Alert at %s." % (against(total(b), m["baseline"]).capitalize(), trend(r["history"], when.date()), pounds(m["alert"]))]
            if b.get("extras"):
                lines.append("Extras: " + ", ".join(b["extras"]))
            if r.get("first"):
                lines.append(r["first"])
        else:
            lines.append("No shop could give a price today." + (" Last: %s at %s on %s." % (pounds(r["last"]["price"]), r["last"]["retailer"], date.fromisoformat(r["last"]["date"]).strftime("%-d %b")) if r.get("last") else ""))
        parts.append("\n".join(lines + hint_words(m) + missing_words(r["unchecked"], r["absent"])))
    return SUMMARY, "\n\n".join(parts) + "\n\nChecked: " + when.strftime("%-d %b %Y, %H:%M")


def summary_due(last, today):
    """On Sunday; or on the next day there is a check, when Sunday had none."""
    if last and date.fromisoformat(last) >= today - timedelta(days=(today.weekday() + 1) % 7):
        return False                                                       # already sent since this Sunday
    return today.weekday() == 6 or (bool(last) and (today - date.fromisoformat(last)).days > 7)


def for_page(m, r, when):
    """The same shape as the other items of the price watch, so that the page and the morning message show it."""
    b, hist = r.get("cheapest"), r["history"]
    offer = lambda o: {"retailer": o["retailer"], "price": total(o), "was": None, "delivery": delivery_words(o), "link": o["link"], "detail": o["name"]}
    more = [against(total(b), m["baseline"])] if b else []
    if r.get("first"):
        more.append(r["first"])
    if b and b.get("extras"):
        more.append(", ".join(b["extras"]))
    if m.get("hint"):
        more.append("%s shows from %s, not confirmed" % (m["hint"]["retailer"], pounds(m["hint"]["price"])))
    if r["unchecked"]:
        more.append("couldn't check " + ", ".join(u["retailer"] for u in r["unchecked"]))
    more.append("checked " + when.strftime("%-d %b %Y"))
    others = ["%s %s" % (o["retailer"], pounds(total(o))) for o in r["offers"][1:6]]
    out = {"id": m["id"], "name": m["name"], "rule": "below", "goal": "Alert at %s or less" % pounds(m["alert"]).replace(".00", ""), "target": m["alert"], "regular": None,
           "best": offer(b) if b else None, "hits": [offer(b)] if b and total(b) <= m["alert"] + 0.001 else [], "blocked": [],
           "errors": [u["retailer"] for u in r["unchecked"]], "checked": r["checked"], "more": " · ".join(more),
           "link": (b or {}).get("link") or next((s["url"] for s in m["shops"] if s.get("url")), ""), "history": hist, "last": r.get("last"),
           "note": " ".join((["Also: " + "; ".join(others) + "."] if others else []) + missing_words(r["unchecked"], r["absent"]) + ["Only new machines, in stock, sold by the shop itself. Checked once a day."])}
    if hist:
        low = min(hist, key=lambda d: (hist[d], d))
        out["low"], out["low_date"] = hist[low], low
        past = [d for d in hist if d <= (when.date() - timedelta(days=7)).isoformat()]
        if past and when.date().isoformat() in hist:
            out["week_change"] = round(hist[when.date().isoformat()] - hist[past[-1]], 2)
    return out


# ---- sending ----

def tell(title, body, link, tags="label"):
    """To the phone (the private notification of the morning report). -> True when it went out"""
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return False
    import notify
    try:
        notify.send(topic, title, body, link, tags)
        return True
    except Exception as e:
        print("couldn't send to the phone:", type(e).__name__, e)
        return False


def open_issue(messages, urgent):
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        print("no GITHUB_TOKEN; would open an issue:", messages[0][0])
        return
    title, body = messages[0][0], "\n\n".join("**%s**\n\n%s" % (t, b) for t, b, _ in messages)
    if os.environ.get("PRIVATE_PASSPHRASE", "").strip():
        title = "Price alert: see your page" if urgent else "Weekly price summary: see your page"
        body = "The details, with links, are in the price watch on [your page](%s)." % PAGE
    req = urllib.request.Request("https://api.github.com/repos/%s/issues" % repo, method="POST",
                                 data=json.dumps({"title": title, "body": body, "labels": ["price-alert"]}).encode(),
                                 headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        print("opened issue", json.load(r).get("number"))


def run(cfg, old, when, read=fetch, wait=1.0):
    """-> (the new state, the messages). Sends nothing itself."""
    today, results, messages = when.date().isoformat(), [], []
    state = {"checked": when.isoformat(timespec="minutes"), "summary": old.get("summary"), "models": {}}
    for m in cfg["models"]:
        m = dict({"marketplaces": cfg["marketplaces"], "plausible": cfg["plausible"]}, **m)
        prev = (old.get("models") or {}).get(m["id"], {})
        offers, unchecked, absent = check(m, wait, read)
        m["first"], first_in = first_choice(m, offers, unchecked, absent)
        new, told = alerts(m, offers, prev, when, unchecked, absent)
        maybe, hint_told = hint_alert(m, offers, prev, when)
        messages += new + maybe
        hist = dict(prev.get("history") or {})
        if offers:
            hist[today] = min(total(offers[0]), hist.get(today, total(offers[0])))
        shops = {s: p for s, p in (prev.get("shops") or {}).items() if any(u["retailer"] == s for u in unchecked)}   # not seen today: the old price stays
        seen = {s: (prev.get("seen") or {}).get(s) or prev.get("checked", today)[:10] for s in shops}
        shops.update({o["retailer"]: total(o) for o in offers})
        seen.update({o["retailer"]: today for o in offers})
        r = {"checked": state["checked"], "cheapest": offers[0] if offers else None, "offers": offers, "unchecked": unchecked, "absent": absent,
             "told": told, "hint": m["hint"], "hint_told": hint_told, "first": m["first"], "first_in": prev.get("first_in") if first_in is None else first_in, "history": dict(sorted(hist.items())[-400:]), "shops": shops, "seen": seen,
             "last": {"price": total(offers[0]), "retailer": offers[0]["retailer"], "link": offers[0]["link"], "date": today} if offers else prev.get("last")}
        # The alerts of the last week stay on the page, with their links: the GitHub message only says to look there
        week = (when.date() - timedelta(days=6)).isoformat()
        r["messages"] = [x for x in prev.get("messages") or [] if x["date"] >= week] + [{"date": today, "title": t, "text": b, "link": l} for t, b, l in new + maybe]
        r["page"] = dict(for_page(m, r, when), alerts=r["messages"])
        state["models"][m["id"]] = r
        results.append((m, r))
        print(m["short"], "|", "lowest %s at %s" % (pounds(total(offers[0])), offers[0]["retailer"]) if offers else "no price", "| offers", len(offers),
              "| couldn't check:", ", ".join(u["retailer"] for u in unchecked) or "none", "| nothing at:", ", ".join(a["retailer"] for a in absent) or "none", "| hint:", pounds(m["hint"]["price"]) if m["hint"] else "none")
    if summary_due(old.get("summary"), when.date()):
        messages.append(summary(results, when) + (results[0][1]["page"]["link"],))
        state["summary"] = today
    elif not old.get("summary"):
        state["summary"] = (when.date() - timedelta(days=(when.date().weekday() + 1) % 7)).isoformat()    # the first one comes on the next Sunday
    return state, messages


def main():
    cfg = json.load(open(CONFIG, encoding="utf-8"))
    try:
        old = json.load(open(STATE, encoding="utf-8"))
    except Exception:
        old = {}
    when = datetime.now(timezone.utc).astimezone(UK)
    state, messages = run(cfg, old, when)
    if "--dry" in sys.argv:
        for title, body, link in messages:
            print("\n---", title, "\n" + body)
        return
    unsent = [x for x in messages if not tell(*x)]
    if unsent:
        # Without the phone notification there is still GitHub's; issues are public, so in private mode it only says where to look
        try:
            open_issue(unsent, any(x in unsent for x in messages if not x[0].startswith(SUMMARY)))
        except Exception as e:
            print("couldn't open an issue:", type(e).__name__, e)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()

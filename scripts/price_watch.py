"""Daily price watch for the items in watchlist.json.

Writes price_watch.json (shown in section 4 of the report) and opens a GitHub issue
("Price alert: ...") when an item hits its target, so GitHub notifies the owner.
Only reads pages that allow automated access; a shop that blocks it is reported, never worked around.
"""
import html
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

UA = "my-news-price-watch/1.0 (personal price alert; github.com/LShen67/my-news)"
NOW = datetime.now(timezone.utc)


def fetch(url, timeout=40):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def delivery_text(amount):
    if amount is None:
        return "delivery: see checkout"
    return "free delivery" if amount == 0 else "+£%.2f delivery" % amount


# ---- sources: each returns a list of offers {retailer, price, was, delivery, link, detail} ----

def src_pricespy(s):
    """Offers listed on a PriceSpy product page (new, in stock, matching the product)."""
    u = fetch(s["url"]).replace('\\"', '"')
    offers = {}
    for m in re.finditer(r'"clickoutUrl":"(https://pricespy\.co\.uk/go-to-shop/[^"]+)","price":\{"amount":([\d.]+)', u):
        seg = u[m.start():m.start() + 3000]
        name = re.search(r'"name":"(.*?)","condition":"(\w+)"', seg)
        shop = re.search(r'"shop":\{"name":"(.*?)"', seg)
        stock = re.search(r'"stockStatus":"(\w+)"', seg)
        ship = re.search(r'"shipping":\{"nodes":\[\{"price":\{"amount":([\d.]+)', seg)
        if not (name and shop):
            continue
        title = html.unescape(name.group(1).encode().decode("unicode_escape", "ignore") if "\\u" in name.group(1) else name.group(1))
        if name.group(2).lower() != s.get("condition", "New").lower():
            continue
        if stock and stock.group(1).lower() not in ("instock", "in_stock"):
            continue
        if any(x in title.lower() for x in s.get("exclude", [])):
            continue
        offers[m.group(1)] = {"retailer": shop.group(1), "price": float(m.group(2)), "was": None,
                              "delivery": delivery_text(float(ship.group(1)) if ship else None),
                              "link": m.group(1), "detail": title[:90]}
    return list(offers.values())


def src_shopify_collection(s):
    """Products in a Shopify collection (public products.json), skipping excluded names."""
    d = json.loads(fetch(s["url"].rstrip("/") + "/products.json?limit=250"))
    out = []
    for p in d.get("products", []):
        name = (p["title"] + " " + p["handle"]).lower()
        if s.get("must") and not any(k in name for k in s["must"]):
            continue
        if any(k in name for k in s.get("exclude", [])):
            continue
        avail = [v for v in p["variants"] if v.get("available")]
        if not avail:
            continue
        v = min(avail, key=lambda v: float(v["price"]))
        was = float(v["compare_at_price"]) if v.get("compare_at_price") else None
        base = s["url"].split("/collections/")[0]
        out.append({"retailer": s["retailer"], "price": float(v["price"]), "was": was if was and was > float(v["price"]) else None,
                    "delivery": delivery_text(None), "link": base + "/products/" + p["handle"], "detail": p["title"]})
    return out


def src_shopify_product(s):
    """One Shopify product; the cheapest in-stock variant in the wanted size."""
    p = json.loads(fetch(s["url"] + ".js"))
    size = s.get("size")
    vs = [v for v in p["variants"] if v.get("available") and (not size or size in [o.strip() for o in v["title"].split("/")])]
    if not vs:
        return [{"retailer": s["retailer"], "price": None, "was": None, "delivery": "",
                 "link": s["url"], "detail": "size %s out of stock" % size}]
    v = min(vs, key=lambda v: v["price"])
    price, was = v["price"] / 100.0, (v.get("compare_at_price") or 0) / 100.0
    return [{"retailer": s["retailer"], "price": price, "was": was if was > price else None,
             "delivery": delivery_text(None), "link": s["url"] + "?variant=%s" % v["id"],
             "detail": "%s (%s)" % (p["title"], v["title"])}]


def src_page_price(s):
    """A product page's own price (JSON-LD or price fields); a block is reported as such."""
    page = fetch(s["url"])
    title = re.search(r"<title>(.*?)</title>", page, re.S)
    number = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"   # 1299.00 or 1,299.00
    prices = [float(x.replace(",", "")) for x in re.findall(r'"price"\s*:\s*"?' + number, page)]
    if not prices:
        prices = [float(x.replace(",", "")) for x in re.findall(r"£\s?([\d,]+\.\d\d)", page)]
    if not prices:
        raise RuntimeError("no price on page")
    was = re.findall(r'(?:was|original|list|compareAt)[Pp]rice"?\s*:\s*"?' + number, page)
    price = prices[0]
    was = float(was[0].replace(",", "")) if was else None
    was = was if was and was > price else None
    return [{"retailer": s["retailer"], "price": price, "was": was, "delivery": delivery_text(None),
             "link": s["url"], "detail": html.unescape(title.group(1).strip()) if title else ""}]


def text_of(page):
    page = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page))).strip()


def src_offer_posts(s):
    """New offer posts on a site's offers page (e.g. Paultons Park's 'Offers & competitions'): each post whose title
    looks like a deal is an offer with a promo_key, so it alerts once, the first day it appears."""
    page = fetch(s["url"])
    out = []
    for m in re.finditer(r"<h[23][^>]*>(.*?)</h[23]>", page, re.S):
        title = text_of(m.group(1))
        if not title or not re.search(s.get("promo_words", r"discount|offer|save|deal|cheap|% off|half price|voucher|sale|free"), title, re.I):
            continue
        near = page[max(0, m.start() - 600):m.end() + 600]
        links = re.findall(r'href="(https?://[^"]*?/blog/[^"#?]+)"', near)
        out.append({"retailer": s["retailer"], "price": None, "was": None, "delivery": "", "detail": title,
                    "link": links[0] if links else s["url"], "promo_key": title.lower()})
    if not out:
        raise RuntimeError("no offer posts found")
    return out


def src_merlin_passes(s):
    """Merlin Annual Pass tiers and yearly prices from the buy page; a tier is on promotion when it's below its usual
    price (s["regular"]) or the page shows a 'was' price. detail gives the cost for the whole family."""
    t = text_of(fetch(s["url"]))
    out = []
    for m in re.finditer(r"\b(Essential|Gold|Platinum|Silver|Bronze|Discovery|Explorer|Premium)\b[A-Z0-9 &!+]{0,40}?£([\d,]+(?:\.\d\d)?) per year", t):
        tier, price = m.group(1), float(m.group(2).replace(",", ""))
        near = t[max(0, m.start() - 120):m.end() + 120]
        was = re.search(r"(?:was|Was|RRP|usually)\s*£([\d,]+)", near)
        regular = (s.get("regular") or {}).get(tier)
        was = float(was.group(1).replace(",", "")) if was else (regular if regular and price < regular - 0.01 else None)
        n = int(s.get("people", 1))
        out.append({"retailer": "Merlin Annual Pass · " + tier, "price": price, "was": was if was and was > price else None,
                    "delivery": "per person a year", "link": s["url"],
                    "detail": "%s for %d people: £%s%s" % (tier, n, "{:,.0f}".format(price * n),
                                                            " (usually £%s)" % "{:,.0f}".format(regular * n) if regular and price < regular - 0.01 else "")})
    if not out:
        raise RuntimeError("no pass prices found")
    return out


AI_TRACKER = "https://aiagents.org.uk/uk-ai-price-tracker/"
AI_PROMO = re.compile(r"\b\d{1,2}\s*%\s*off\b|\bfree for (?:\d+|one|two|three|six) (?:month|week)s?\b|"
                      r"\b(?:\d+|one|two|three|six) months? (?:free|for £0|for \$0)\b|\bfirst (?:month|\d+ months) (?:free|for [£$]\d)|"
                      r"\btry (?:it )?(?:free|for £0)\b|\bfree trial\b|£\s?0(?:\.00)? for\b|\bhalf price\b|\bsave \d+\s*%", re.I)


TRACKER_ROWS = []   # the tracker's rows, read once per run and shared by all the AI subscriptions
TRACKER_DOWN = []   # why it couldn't be read, so the other subscriptions don't wait for it again


def ai_tracker_row(ids):
    """The plan's row in the UK AI price tracker's CSV (aiagents.org.uk): UK price, as published (with any offer),
    and the date it was checked."""
    import csv, io
    if TRACKER_DOWN:
        raise RuntimeError("tracker unavailable this run (%s)" % TRACKER_DOWN[0])
    for attempt in (1, 2):
        if TRACKER_ROWS:
            break
        try:
            page = fetch(AI_TRACKER, timeout=12)
            csv_url = re.search(r'https://aiagents\.org\.uk/wp-content/uploads/[^"\']+\.csv', page)
            TRACKER_ROWS.extend(csv.DictReader(io.StringIO(fetch(
                csv_url.group(0) if csv_url else "https://aiagents.org.uk/wp-content/uploads/2026/10/uk-ai-price-tracker.csv", timeout=12))))
        except Exception as e:
            if attempt == 2:
                TRACKER_DOWN.append(type(e).__name__)
                raise
            time.sleep(3)
    return next((r for r in TRACKER_ROWS if r.get("figure_id") in ids), None)


def src_ai_plan(s):
    """An AI subscription: its UK price from the UK AI price tracker (alerts when it's below the usual price, or the
    published price mentions an offer), and offer wording on the provider's own pricing page (checked daily; the page
    shows US prices to these servers, so a US price below its usual one also counts). Offer wording found the first
    time is noted quietly; a new one alerts once."""
    out = []
    try:
        r = ai_tracker_row(s["tracker_ids"])
        if r:
            price = float(r["value"])
            pub = r.get("price_as_published") or ""
            out.append({"retailer": "UK price (tracker)", "price": price, "was": s["regular"] if price < s["regular"] - 0.01 else None,
                        "delivery": "a month", "link": AI_TRACKER,
                        "detail": "%s · checked %s" % (pub, r.get("date_checked", ""))})
            if AI_PROMO.search(pub) or re.search(r"(?i)\boffer\b|\bfirst \d+ months\b", pub):
                out.append({"retailer": "UK price (tracker)", "price": None, "was": None, "delivery": "", "link": AI_TRACKER,
                            "detail": "Offer: " + pub, "promo_key": "tracker:" + pub.lower()})
    except Exception as e:
        print("  AI tracker failed:", type(e).__name__, e)
    page = fetch(s["url"])
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S))))
    if s.get("plan_name"):   # only the text around this plan, so offers on other plans don't count
        i = text.find(s["plan_name"])
        text = text[max(0, i - 300):i + 1500] if i >= 0 else text
    for m in AI_PROMO.finditer(text):
        phrase = text[max(0, m.start() - 60):m.end() + 60].strip()
        if re.search(r"(?i)after any trial period|batch|MTok|\bAPI\b|per seat", phrase):
            continue   # standing terms, developer API or team pricing: not an offer on the personal plan
        out.append({"retailer": s["provider"], "price": None, "was": None, "delivery": "", "link": s["url"],
                    "detail": "On %s's page: …%s…" % (s["provider"], phrase), "promo_key": "page:" + m.group(0).lower()})
    for pat, usual, label in s.get("us_prices", []):   # e.g. Claude Pro monthly $20 in the page's own plan data
        m = re.search(pat, page)
        if m and float(m.group(1)) < usual - 0.01:
            out.append({"retailer": s["provider"], "price": None, "was": None, "delivery": "", "link": s["url"],
                        "detail": "%s: US price now $%s (usually $%g); the UK price may follow" % (label, m.group(1), usual),
                        "promo_key": "usprice:%s:%s" % (label, m.group(1))})
    m = re.search(s["gbp_price"], text) if s.get("gbp_price") else None
    if m:   # a UK price on the provider's own page (Google shows £ to every visitor)
        price = float(m.group(1))
        out.append({"retailer": s["provider"], "price": price, "was": s["regular"] if price < s["regular"] - 0.01 else None,
                    "delivery": "a month", "link": s["url"], "detail": "%s's own UK page" % s["provider"]})
    if not out:
        raise RuntimeError("no price or offer found")
    return out


SOURCES = {"pricespy": src_pricespy, "shopify_collection": src_shopify_collection,
           "shopify_product": src_shopify_product, "page_price": src_page_price,
           "offer_posts": src_offer_posts, "merlin_passes": src_merlin_passes, "ai_plan": src_ai_plan}


def hit(item, o):
    if o.get("price") is None:
        return False
    if item["rule"] == "below":
        return o["price"] < item["target"]
    # promotion: marked down by the shop, or cheaper than the usual price
    return bool(o.get("was")) or (item.get("regular") and o["price"] < item["regular"] - 0.01)


def open_issue(title, body):
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        print("  (no GITHUB_TOKEN; would open issue)", title)
        return
    if os.environ.get("PRIVATE_PASSPHRASE", "").strip():   # private mode: issues are public, so say only that there is one
        title, body = "Price alert: see your page", "The details are in the private part of your page."
    req = urllib.request.Request("https://api.github.com/repos/%s/issues" % repo, method="POST",
                                 data=json.dumps({"title": title, "body": body, "labels": ["price-alert"]}).encode(),
                                 headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        print("  opened issue", json.load(r).get("number"))


def main():
    cfg = json.load(open("watchlist.json", encoding="utf-8"))
    try:
        old = {i["id"]: i for i in json.load(open("price_watch.json", encoding="utf-8")).get("items", [])}
    except Exception:
        old = {}
    out = []
    for item in cfg["items"]:
        offers, blocked, errors, t0 = [], [], [], time.time()
        silent, origin = set(), {}   # the sources that didn't answer, and which one each offer came from
        for s in item["sources"]:
            src = "%s|%s" % (s["type"], s.get("url", ""))
            silent.add(src)
            try:
                got = SOURCES[s["type"]](s)
                offers += got
                origin.update((id(o), src) for o in got)
                silent.discard(src)
            except urllib.error.HTTPError as e:
                if e.code in (401, 403, 429):
                    blocked.append(s.get("retailer") or "the shop")
                else:
                    errors.append("%s: HTTP %s" % (s.get("retailer", s["type"]), e.code))
            except Exception as e:
                errors.append("%s: %s" % (s.get("retailer", s["type"]), type(e).__name__))
        priced = sorted([o for o in offers if o.get("price") is not None], key=lambda o: o["price"])
        best = priced[0] if priced else (offers[0] if offers else None)
        hits = [o for o in priced if hit(item, o)]
        prev = old.get(item["id"], {})
        keys = [o["promo_key"] for o in offers if o.get("promo_key")]
        seen_keys = prev.get("seen_keys")
        new_posts = [o for o in offers if o.get("promo_key") and seen_keys is not None and o["promo_key"] not in seen_keys]
        res = {"id": item["id"], "name": item["name"], "rule": item["rule"], "target": item.get("target"),
               "regular": item.get("regular"), "note": item.get("note"), "link": item["sources"][0]["url"], "best": best, "hits": hits[:3],
               "blocked": blocked, "errors": errors, "checked": NOW.isoformat(timespec="minutes"),
               "alerted_price": prev.get("alerted_price"), "alerted_at": prev.get("alerted_at"),
               "offers": [{"detail": o["detail"], "link": o["link"]} for o in offers if o.get("promo_key")][:6] or None,
               "seen_keys": sorted(set(seen_keys or []) | set(keys)) if keys else seen_keys}
        if new_posts:   # a new offer post: alert once for it
            res["hits"] = new_posts[:3] + hits[:3]
            lines = ["**%s**: new offer%s on the site." % (item["name"], "s" if len(new_posts) > 1 else ""), ""]
            lines += ["- [%s](%s)" % (o["detail"], o["link"]) for o in new_posts]
            lines += ["", "Checked %s UTC by the daily price watch (my-news)." % NOW.strftime("%d %b %Y %H:%M")]
            try:
                open_issue("Price alert: %s, %s" % (item["name"].split(" (")[0], new_posts[0]["detail"]), "\n".join(lines))
            except Exception as e:
                print("  couldn't open issue:", type(e).__name__, e)
        if hits:
            h = hits[0]
            # alert once per deal: again only if the price falls further
            if res["alerted_price"] is None or h["price"] < res["alerted_price"] - 0.01:
                lines = ["**%s** hit your target%s." % (item["name"], " (below £%s)" % item["target"] if item["rule"] == "below" else " (on promotion)"), ""]
                for o in hits[:3]:
                    lines.append("- **%s**: £%.2f%s, %s. [Open](%s)%s" % (
                        o["retailer"], o["price"], " (was £%.2f)" % o["was"] if o.get("was") else "",
                        o["delivery"], o["link"], " - " + o["detail"] if o.get("detail") else ""))
                if item.get("note"):
                    lines += ["", item["note"]]
                lines += ["", "Checked %s UTC by the daily price watch (my-news)." % NOW.strftime("%d %b %Y %H:%M")]
                try:
                    open_issue("Price alert: %s £%.2f at %s" % (item["name"].split(" (")[0], h["price"], h["retailer"]), "\n".join(lines))
                    res["alerted_price"], res["alerted_at"] = h["price"], origin.get(id(h))
                except Exception as e:
                    print("  couldn't open issue:", type(e).__name__, e)
        elif (prev["alerted_at"] not in silent) if prev.get("alerted_at") else not silent:
            res["alerted_price"] = res["alerted_at"] = None  # the shop with the deal answered, and it is over: the next one alerts again
        print(item["id"], "->", best and best.get("price"), best and best.get("retailer"), "| hits:", len(hits), "| blocked:", blocked, "| errors:", errors, "| %.0fs" % (time.time() - t0))
        # Daily best-price history (90 days): lowest seen and the trend over the last week
        hist = dict(prev.get("history") or {})
        today = NOW.date().isoformat()
        if priced:
            p_now = priced[0]["price"]
            hist[today] = min(p_now, hist.get(today, p_now))
        hist = dict(sorted(hist.items())[-90:])
        res["history"] = hist
        # The last price seen, with its date, so a failed check shows that instead of no price at all
        if priced:
            res["last"] = {"price": priced[0]["price"], "retailer": priced[0]["retailer"], "link": priced[0]["link"], "date": today}
        elif prev.get("last"):
            res["last"] = prev["last"]
        elif hist:
            res["last"] = {"price": hist[max(hist)], "retailer": None, "link": item["sources"][0]["url"], "date": max(hist)}
        if hist:
            low_date = min(hist, key=lambda d: (hist[d], d))
            res["low"], res["low_date"] = hist[low_date], low_date
            week_ago = [d for d in hist if d <= (NOW.date() - timedelta(days=7)).isoformat()]
            if week_ago and today in hist:
                res["week_change"] = round(hist[today] - hist[week_ago[-1]], 2)
        out.append(res)
    with open("price_watch.json", "w", encoding="utf-8") as f:
        json.dump({"updated": NOW.isoformat(timespec="minutes"), "items": out}, f, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()

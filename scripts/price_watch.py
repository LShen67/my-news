"""Daily price watch for the items in watchlist.json.

Writes price_watch.json (shown in section 4 of the report) and opens a GitHub issue
("Price alert: ...") when an item hits its target, so GitHub notifies the owner.
Only reads pages that allow automated access; a shop that blocks it is reported, never worked around.
"""
import html
import json
import os
import re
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
    d = json.loads(fetch(s["url"].rstrip("/") + "/products.json?limit=100"))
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
    prices = [float(x) for x in re.findall(r'"price"\s*:\s*"?(\d+(?:\.\d+)?)', page)]
    if not prices:
        prices = [float(x.replace(",", "")) for x in re.findall(r"£\s?([\d,]+\.\d\d)", page)]
    if not prices:
        raise RuntimeError("no price on page")
    was = re.findall(r'(?:was|original|list|compareAt)[Pp]rice"?\s*:\s*"?(\d+(?:\.\d+)?)', page)
    price = prices[0]
    was = float(was[0]) if was and float(was[0]) > price else None
    return [{"retailer": s["retailer"], "price": price, "was": was, "delivery": delivery_text(None),
             "link": s["url"], "detail": html.unescape(title.group(1).strip()) if title else ""}]


SOURCES = {"pricespy": src_pricespy, "shopify_collection": src_shopify_collection,
           "shopify_product": src_shopify_product, "page_price": src_page_price}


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
        offers, blocked, errors = [], [], []
        for s in item["sources"]:
            try:
                offers += SOURCES[s["type"]](s)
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
        res = {"id": item["id"], "name": item["name"], "rule": item["rule"], "target": item.get("target"),
               "regular": item.get("regular"), "note": item.get("note"), "link": item["sources"][0]["url"], "best": best, "hits": hits[:3],
               "blocked": blocked, "errors": errors, "checked": NOW.isoformat(timespec="minutes"),
               "alerted_price": prev.get("alerted_price")}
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
                    res["alerted_price"] = h["price"]
                except Exception as e:
                    print("  couldn't open issue:", type(e).__name__, e)
        else:
            res["alerted_price"] = None  # back above target: the next deal alerts again
        print(item["id"], "->", best and best.get("price"), best and best.get("retailer"), "| hits:", len(hits), "| blocked:", blocked, "| errors:", errors)
        # Daily best-price history (90 days): lowest seen and the trend over the last week
        hist = dict(prev.get("history") or {})
        today = NOW.date().isoformat()
        if priced:
            p_now = priced[0]["price"]
            hist[today] = min(p_now, hist.get(today, p_now))
        hist = dict(sorted(hist.items())[-90:])
        res["history"] = hist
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

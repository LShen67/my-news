#!/usr/bin/env python3
"""Update prices.json for the report's ETF & fund table (runs every 12 hours).

- Exchange-listed ETFs/ETCs: Alpha Vantage (needs ALPHAVANTAGE_API_KEY), delayed quotes.
- Funds (OEICs/unit trusts): the latest daily price from the fund's public FT Markets page.
- Anything else: the price entered by hand in prices_config.json.
If a source fails, the last good price is kept and marked as not refreshed.
"""
import html
import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

UA = "my-news/1.0 (personal report, twice daily)"


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=40) as r:
        return r.read().decode("utf-8", "replace")


def alphavantage(symbol):
    key = os.environ.get("ALPHAVANTAGE_API_KEY")
    if not key:
        raise RuntimeError("no key")
    q = json.loads(fetch("https://www.alphavantage.co/query?" + urllib.parse.urlencode(
        {"function": "GLOBAL_QUOTE", "symbol": symbol, "apikey": key}))).get("Global Quote") or {}
    if not q.get("05. price"):
        raise RuntimeError("no quote")
    return float(q["05. price"]), float(q["10. change percent"].rstrip("%")), q.get("07. latest trading day")


def ft_fund(symbol):
    page = fetch("https://markets.ft.com/data/funds/tearsheet/summary?s=" + urllib.parse.quote(symbol, safe=":"))
    m = re.search(r'Price \((\w+)\)</span><span class="mod-ui-data-list__value">([\d,\.]+)</span>', page)
    if not m:
        raise RuntimeError("no price on page")
    unit, price = m.group(1), float(m.group(2).replace(",", ""))
    c = re.search(r"Today.s Change</span><span class=\"mod-ui-data-list__value\">.*?([-\d\.]+)%", page, re.S)
    d = re.search(r"as of ([A-Z][a-z]{2} \d{1,2} \d{4})", page)
    date = datetime.strptime(d.group(1), "%b %d %Y").date().isoformat() if d else None
    return price, unit, float(c.group(1)) if c else None, date


def main():
    cfg = json.load(open("prices_config.json", encoding="utf-8"))
    old = {}
    if os.path.exists("prices.json"):
        old = {r["code"]: r for r in json.load(open("prices.json", encoding="utf-8")).get("rows", [])}
    rows = []
    for h in cfg["holdings"]:
        row = {"code": h["code"], "name": h["name"], "source": h["source"]}
        try:
            if h["source"] == "alphavantage":
                price, pct, date = alphavantage(h["symbol"])
                pence = price if h.get("unit") == "GBX" else price * 100
                row.update(price_p=round(pence, 2), change_pct=round(pct, 2), date=date, fresh=True)
                time.sleep(13)  # free tier: about 5 requests a minute
            elif h["source"] == "ft_fund":
                price, unit, pct, date = ft_fund(h["symbol"])
                pence = price if unit == "GBX" else price * 100
                row.update(price_p=round(pence, 2), change_pct=pct, date=date, fresh=True)
                time.sleep(3)
            elif h["source"] == "estimate":
                # Start from the real price you gave; move it by the proxy share class's daily % change.
                prev = old.get(h["code"], {})
                if prev.get("base_price_p") == h["base_price_p"] and prev.get("applied_date"):
                    est, applied = prev["price_p"], prev["applied_date"]
                else:  # first run, or you sent a new real price: reset
                    est, applied = h["base_price_p"], h["base_proxy_date"]
                _, _, pct, date = ft_fund(h["proxy"])
                if date and date > applied and pct is not None:
                    est, applied = est * (1 + pct / 100), date
                row.update(price_p=round(est, 2), change_pct=pct if applied == date else None, date=applied,
                           fresh=True, base_price_p=h["base_price_p"], applied_date=applied,
                           note="estimate from %s, real price %.2fp on %s" % (h["proxy_name"], h["base_price_p"], h["base_date"]))
                time.sleep(3)
            else:
                row.update(price_p=h["price_p"], change_pct=None, date=h["as_of"], fresh=True)
        except Exception as e:
            print("Couldn't refresh", h["code"], "-", type(e).__name__, e)
            prev = old.get(h["code"], {})
            row.update(price_p=prev.get("price_p"), change_pct=prev.get("change_pct"), date=prev.get("date"), fresh=False)
        rows.append(row)
        print(row)
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="minutes"), "rows": rows}

    # Portfolio weights and day change. Unit counts come from the PORTFOLIO_UNITS secret and are
    # never written to the repository; only % weights and the overall % change are published.
    try:
        units = json.loads(os.environ.get("PORTFOLIO_UNITS") or "{}")
    except ValueError:
        units = {}
        print("PORTFOLIO_UNITS is not valid JSON")
    if units:
        vals = {r["code"]: units[r["code"]] * r["price_p"] / 100
                for r in rows if r["code"] in units and r.get("price_p")}
        total = sum(vals.values())
        if total:
            before = sum(v / (1 + (next(r for r in rows if r["code"] == c).get("change_pct") or 0) / 100)
                         for c, v in vals.items())
            for r in rows:
                if r["code"] in vals:
                    r["weight"] = round(vals[r["code"]] / total * 100, 2)
            out["portfolio_change_pct"] = round((total / before - 1) * 100, 2)
            out["portfolio_holdings"] = len(vals)
            print("Portfolio day change %.2f%% across %d holdings" % (out["portfolio_change_pct"], len(vals)))
    with open("prices.json", "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)


if __name__ == "__main__":
    main()

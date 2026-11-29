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


def ft_performance(path):
    """Trailing total returns (1 month, 3 months, 1 year) from the holding's FT Markets performance page."""
    kind, symbol = path.split("/", 1)
    page = fetch("https://markets.ft.com/data/%s/tearsheet/performance?s=%s" % (kind, urllib.parse.quote(symbol, safe=":")))
    seg = page[page.find("Trailing total returns"):][:6000]
    rows = [[html.unescape(re.sub("<[^>]+>", "", c)).strip() for c in re.findall(r"(?s)<t[dh][^>]*>(.*?)</t[dh]>", r)]
            for r in re.findall(r"(?s)<tr[^>]*>(.*?)</tr>", seg)]
    if len(rows) < 2:
        raise RuntimeError("no performance table")
    head, vals = rows[0], rows[1]
    out = {}
    for label, key in (("1 month", "1m"), ("3 months", "3m"), ("1 year", "1y")):
        if label in head:
            v = vals[head.index(label)].replace("%", "").replace("+", "")
            try:
                out[key] = float(v)
            except ValueError:
                pass
    return out


def ft_sectors(path):
    """Sector weightings (% of net assets) from the holding's FT Markets holdings page; {} if not published."""
    kind, symbol = path.split("/", 1)
    page = fetch("https://markets.ft.com/data/%s/tearsheet/holdings?s=%s" % (kind, urllib.parse.quote(symbol, safe=":")))
    i = page.find('id="sectors-panel"')
    tb = re.search(r"(?s)<tbody>(.*?)</tbody>", page[i:i + 20000]) if i >= 0 else None
    if not tb:
        return {}
    out = {}
    for r in re.findall(r"(?s)<tr[^>]*>(.*?)</tr>", tb.group(1)):
        cells = [html.unescape(re.sub("<[^>]+>", "", c)).strip() for c in re.findall(r"(?s)<td[^>]*>(.*?)</td>", r)]
        if len(cells) > 1:
            try:
                out[cells[0]] = float(cells[1].replace("%", "").replace(",", ""))
            except ValueError:
                pass
    return out if sum(out.values()) > 50 else {}  # empty/placeholder tables mean "not published"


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
        base = (cfg.get("baseline") or {}).get("prices_p", {}).get(h["code"])
        if base and row.get("price_p"):
            row["since"] = round((row["price_p"] / base - 1) * 100, 2)  # cumulative change since tracking began
        row["region"] = h.get("region")
        if h.get("lookthrough"):
            row["lookthrough"] = h["lookthrough"]
        prev_sec = old.get(h["code"], {}).get("sectors")
        if h.get("ft") and not h.get("asset") and (datetime.now(timezone.utc).hour < 12 or not prev_sec or os.environ.get("FORCE_PERF")):
            try:
                row["sectors"] = ft_sectors(h["ft"]) or prev_sec
                time.sleep(3)
            except Exception as e:
                print("Couldn't get sectors for", h["code"], "-", type(e).__name__)
                row["sectors"] = prev_sec
        else:
            row["sectors"] = prev_sec
        if h.get("asset"):
            row["asset"] = h["asset"]
        prev_perf = old.get(h["code"], {}).get("perf")
        if h.get("ft") and (datetime.now(timezone.utc).hour < 12 or not prev_perf or os.environ.get("FORCE_PERF")):
            try:
                row["perf"] = ft_performance(h["ft"])
                time.sleep(3)
            except Exception as e:
                print("Couldn't get performance for", h["code"], "-", type(e).__name__)
                row["perf"] = prev_perf
        else:
            row["perf"] = prev_perf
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
            # Portfolio by region and by sector (weights only, no £)
            reg, sec = {}, {}
            by_code = {r["code"]: r for r in rows}

            def add_region(name, w, v, r):
                g = reg.setdefault(name, {"weight": 0.0, "v": 0.0, "before": 0.0, "before_1y": 0.0, "has_1y": True})
                g["weight"] += w
                g["v"] += v
                g["before"] += v / (1 + (r.get("change_pct") or 0) / 100)
                y = (r.get("perf") or {}).get("1y")
                if y is None:
                    g["has_1y"] = False
                else:
                    g["before_1y"] += v / (1 + y / 100)

            def add_sectors(sectors, w):
                tot_s = sum(sectors.values())
                for name, pct in sectors.items():
                    sec[name] = sec.get(name, 0) + w * pct / tot_s

            for r in rows:
                if r["code"] not in vals:
                    continue
                w = vals[r["code"]] / total * 100
                lt = r.get("lookthrough")
                if lt:
                    # Split a fund-of-funds by its underlying holdings (from its factsheet)
                    share = sum(lt["regions"].values())
                    for name, pct in lt["regions"].items():
                        part = pct / share
                        add_region(name, w * part, vals[r["code"]] * part, r)
                        proxy = by_code.get(lt.get("sector_proxies", {}).get(name, ""), {})
                        if proxy.get("sectors"):
                            add_sectors(proxy["sectors"], w * part)  # sector mix of a similar index fund
                        else:
                            sec[name if name == "Cash" else "Not broken down"] = sec.get(name if name == "Cash" else "Not broken down", 0) + w * part
                    continue
                add_region(r.get("region") or "Other", w, vals[r["code"]], r)
                if r.get("asset") or not r.get("sectors"):
                    sec[r.get("asset") or "Not broken down"] = sec.get(r.get("asset") or "Not broken down", 0) + w
                else:
                    add_sectors(r["sectors"], w)
            out["regions"] = sorted([{"name": k, "weight": round(g["weight"], 2),
                                      "day": round((g["v"] / g["before"] - 1) * 100, 2),
                                      "1y": round((g["v"] / g["before_1y"] - 1) * 100, 2) if g["has_1y"] else None}
                                     for k, g in reg.items()], key=lambda x: -x["weight"])
            out["sectors"] = sorted([{"name": k, "weight": round(v, 2)} for k, v in sec.items()], key=lambda x: -x["weight"])
            bases = (cfg.get("baseline") or {}).get("prices_p", {})
            if all(c in bases for c in vals):
                base_total = sum(units[c] * bases[c] / 100 for c in vals)
                out["portfolio_since"] = round((total / base_total - 1) * 100, 2)
                out["since_date"] = cfg["baseline"]["date"]
            for key in ("1m", "3m", "1y"):  # same units held throughout (ignores buys/sells)
                parts = [(v, (next(r for r in rows if r["code"] == c).get("perf") or {}).get(key)) for c, v in vals.items()]
                if all(p is not None for _, p in parts):
                    out["portfolio_" + key] = round((total / sum(v / (1 + p / 100) for v, p in parts) - 1) * 100, 2)
            out["portfolio_holdings"] = len(vals)
            print("Portfolio day change %.2f%% across %d holdings" % (out["portfolio_change_pct"], len(vals)))
    with open("prices.json", "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)


if __name__ == "__main__":
    main()

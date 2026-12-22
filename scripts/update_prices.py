#!/usr/bin/env python3
"""Update prices.json for the report's ETF & fund table (runs at 05:00 and 17:00 UTC).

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
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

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


def ft_fund(symbol, kind="funds"):
    page = fetch("https://markets.ft.com/data/%s/tearsheet/summary?s=" % kind + urllib.parse.quote(symbol, safe=":"))
    m = re.search(r'Price \((\w+)\)</span><span class="mod-ui-data-list__value">([\d,\.]+)</span>', page)
    if not m:
        raise RuntimeError("no price on page")
    unit, price = m.group(1), float(m.group(2).replace(",", ""))
    c = re.search(r"Today.s Change</span><span class=\"mod-ui-data-list__value\">.*?([-\d\.]+)%", page, re.S)
    d = re.search(r"as of ([A-Z][a-z]{2} \d{1,2} \d{4})", page)
    date = datetime.strptime(d.group(1), "%b %d %Y").date().isoformat() if d else None
    return price, unit, float(c.group(1)) if c else None, date


def ft_performance(path):
    """Trailing total returns (3 months, 1 year) from the holding's FT Markets performance page."""
    kind, symbol = path.split("/", 1)
    page = fetch("https://markets.ft.com/data/%s/tearsheet/performance?s=%s" % (kind, urllib.parse.quote(symbol, safe=":")))
    seg = page[page.find("Trailing total returns"):][:6000]
    rows = [[html.unescape(re.sub("<[^>]+>", "", c)).strip() for c in re.findall(r"(?s)<t[dh][^>]*>(.*?)</t[dh]>", r)]
            for r in re.findall(r"(?s)<tr[^>]*>(.*?)</tr>", seg)]
    if len(rows) < 2:
        raise RuntimeError("no performance table")
    head, vals = rows[0], rows[1]
    out = {}
    for label, key in (("3 months", "3m"), ("1 year", "1y")):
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


def ft_history(path):
    """Daily closes for about the last month from FT Markets' historical prices page: {"2026-12-21": 142.16, ...}"""
    kind, symbol = path.split("/", 1)
    page = fetch("https://markets.ft.com/data/%s/tearsheet/historical?s=%s" % (kind, urllib.parse.quote(symbol, safe=":")))
    out = {}
    for r in re.findall(r"(?s)<tr[^>]*>(.*?)</tr>", page):
        d = re.search(r"([A-Z][a-z]+day, [A-Z][a-z]+ \d{1,2}, \d{4})", r)
        cells = [re.sub("<[^>]+>", "", c).strip().replace(",", "") for c in re.findall(r"(?s)<td[^>]*>(.*?)</td>", r)]
        if d and len(cells) >= 5:
            try:
                out[datetime.strptime(d.group(1), "%A, %B %d, %Y").date().isoformat()] = float(cells[4])
            except ValueError:
                pass
    if len(out) < 2:
        raise RuntimeError("no price history")
    return out


def last_full_day(dates, now=None):
    """The latest day in dates whose London close is in (FT is about 20 minutes behind the 16:35 closing auction)."""
    now = now or datetime.now(ZoneInfo("Europe/London"))
    today = now.date().isoformat()
    done = [d for d in dates if d < today or (d == today and (now.hour, now.minute) >= (16, 55))]
    return max(done) if done else None


def same_day_moves(parts, series, bench):
    """The portfolio's change on each day, with everything measured from one London close to the next.

    Funds are priced at midday, before New York opens, so their own daily change belongs partly to the day before and
    can't be set against a tracker's close-to-close change. Each holding's day is therefore read from its "timing"
    ETF (the same market, dividends reinvested); bond funds, which hardly move, use their own prices.
    parts: [(value now, timing path or None)]; a small holding without one counts as unchanged.
    Returns {date: % change}; empty if over 3% of the value has no usable history.
    """
    last = last_full_day(series.get(bench) or {})
    if not last:
        return {}
    days = [d for d in sorted(series[bench]) if d <= last]
    total = sum(v for v, _ in parts)

    def at(path, d):   # the close on d, or the one before it if that market was shut
        s = series[path]
        past = [x for x in s if x <= d]
        return s[max(past)] if past else None

    ok = [(v, p) for v, p in parts if p and series.get(p) and at(p, days[0]) and (last in series[p] or p.startswith("funds/"))]
    flat = total - sum(v for v, _ in ok)
    if not total or flat > 0.03 * total:
        return {}
    level = [flat + sum(v * at(p, d) / at(p, last) for v, p in ok) for d in days]
    return {d: round((b / a - 1) * 100, 2) for d, a, b in zip(days[1:], level, level[1:])}


def watchlist(cfg, old_out):
    """Individual shares (FT Markets) and £ exchange rates (ECB reference rates via Frankfurter), each with its daily change."""
    prev = {r["code"]: r for r in old_out.get("watch", [])}
    watch = []
    for w in cfg.get("watch", []):
        try:
            price, cur, pct, date = ft_fund(w["ft"], "equities")
            watch.append({"code": w["code"], "name": w["name"], "price": price, "currency": cur,
                          "change_pct": pct, "date": date, "fresh": True})
        except Exception as e:  # keep the last known price rather than an empty row
            print("Couldn't get", w["code"], "-", type(e).__name__)
            if w["code"] in prev:
                watch.append(dict(prev[w["code"]], fresh=False))
        time.sleep(3)
    fx = []
    codes = [f["code"] for f in cfg.get("fx", [])]
    if codes:
        try:
            start = (datetime.now(timezone.utc) - timedelta(days=10)).date().isoformat()
            d = json.loads(fetch("https://api.frankfurter.dev/v1/%s..?base=GBP&symbols=%s" % (start, ",".join(codes))))
            days = sorted(d["rates"])
            for f in cfg["fx"]:
                now, before = d["rates"][days[-1]][f["code"]], d["rates"][days[-2]][f["code"]]
                fx.append({"code": f["code"], "label": f["label"], "symbol": f["symbol"], "rate": now,
                           "change_pct": round((now / before - 1) * 100, 2), "date": days[-1], "fresh": True})
        except Exception as e:
            print("Couldn't get exchange rates -", type(e).__name__)
            fx = [dict(x, fresh=False) for x in old_out.get("fx", [])]
    return watch, fx


def main():
    cfg = json.load(open("prices_config.json", encoding="utf-8"))
    old, old_out = {}, {}
    if os.path.exists("prices.json"):
        old_out = json.load(open("prices.json", encoding="utf-8"))
        old = {r["code"]: r for r in old_out.get("rows", [])}
    rows = []
    for h in cfg["holdings"]:
        row = {"code": h["code"], "name": h["name"], "source": h["source"], "account": h.get("account", "Pension")}
        try:
            if h["source"] == "alphavantage":
                price, pct, date = alphavantage(h["symbol"])
                if h.get("unit") == "GBX":
                    pence = price
                elif h.get("unit") == "GBP":
                    pence = price * 100
                else:  # work out pence vs pounds from the price you gave
                    ref = h.get("ref_p") or price * 100
                    pence = price if abs(price - ref) < abs(price * 100 - ref) else price * 100
                row.update(price_p=round(pence, 2), change_pct=round(pct, 2), date=date, fresh=True)
                time.sleep(13)  # free tier: about 5 requests a minute
            elif h["source"] in ("ft_fund", "ft_etf"):
                price, unit, pct, date = ft_fund(h["symbol"], "etfs" if h["source"] == "ft_etf" else "funds")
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
    out["watch"], out["fx"] = watchlist(cfg, old_out)
    out["indices"] = []
    prev_idx = {x["code"]: x for x in old_out.get("indices", [])}
    for ix in cfg.get("indices", []):  # market levels (FT Markets, delayed)
        try:
            kind, sym = ix["ft"].split("/", 1)
            level, cur, pct, date = ft_fund(sym, kind)
            out["indices"].append({"code": ix["code"], "name": ix["name"], "level": level, "change_pct": pct, "date": date, "fresh": True})
        except Exception as e:
            print("Couldn't get", ix["code"], "-", type(e).__name__)
            if ix["code"] in prev_idx:
                out["indices"].append(dict(prev_idx[ix["code"]], fresh=False))
        time.sleep(2)
    bm = cfg.get("benchmark")
    if bm:  # a global tracker to compare the portfolio with
        try:
            kind, sym = bm["ft"].split("/", 1)
            price, cur, pct, date = ft_fund(sym, kind)
            perf = ft_performance(bm["ft"])
            out["benchmark"] = {"name": bm["name"], "day": None, "3m": perf.get("3m"), "1y": perf.get("1y"), "date": date}
            if bm.get("base_p"):   # the same stretch as the portfolio's "since" column
                out["benchmark"]["since"] = round((price * (1 if cur == "GBX" else 100) / bm["base_p"] - 1) * 100, 2)
        except Exception as e:
            print("Couldn't get benchmark -", type(e).__name__)
            if old_out.get("benchmark"):
                out["benchmark"] = old_out["benchmark"]

    # Daily closes for the "Day" column: the tracker, and the ETF that times each holding
    series = {}
    for path in sorted({h["timing"] for h in cfg["holdings"] if h.get("timing")} | ({bm["ft"]} if bm else set())):
        for attempt in range(2):
            try:
                series[path] = ft_history(path)
                break
            except Exception as e:
                print("Couldn't get price history", path, "-", type(e).__name__)
                time.sleep(3)
        time.sleep(1)
    timing = {h["code"]: h.get("timing") for h in cfg["holdings"]}
    for h, r in zip(cfg["holdings"], rows):
        # An ETF that pays its dividends out: count them in "since" (as 3M and 1Y do) by using the version of the
        # same ETF that reinvests them, from its close on the day tracking began
        if h.get("timing_base"):
            closes = series.get(h["timing"]) or {}
            last = last_full_day(closes)
            if last:
                r["since"] = round((closes[last] / h["timing_base"] - 1) * 100, 2)
            elif old.get(h["code"], {}).get("since") is not None:
                r["since"] = old[h["code"]]["since"]

    # Unit counts come from secrets and are never written to the repository; only % figures are published.
    units = {}
    for env in cfg.get("units_env", ["PORTFOLIO_UNITS"]):
        try:
            units.update(json.loads(os.environ.get(env) or "{}"))
        except ValueError:
            print(env, "is not valid JSON")
    liquidity = {a["name"]: a.get("liquidity", "") for a in cfg.get("accounts", [])}
    for r in rows:
        r["liquidity"] = liquidity.get(r["account"], "")
    mine = [r for r in rows if r["code"] in units and r.get("price_p")]
    vals = {r["code"]: units[r["code"]] * r["price_p"] / 100 for r in mine}
    total = sum(vals.values())
    if total:
        by_code = {r["code"]: r for r in rows}
        bases = (cfg.get("baseline") or {}).get("prices_p", {})
        for r in mine:
            r["weight"] = round(vals[r["code"]] / total * 100, 2)  # share of the whole portfolio

        moves = same_day_moves([(vals[r["code"]], timing.get(r["code"])) for r in mine], series, bm["ft"]) if bm else {}
        day_date = max(moves) if moves else None
        if moves:
            out["day_date"] = day_date
        if out.get("benchmark"):
            out["benchmark"]["day"] = same_day_moves([(1, bm["ft"])], series, bm["ft"]).get(day_date) if moves else None

        def day_of(parts):
            """The change on day_date of [(value, holding)]; None (shown blank) rather than a mix of different days."""
            return same_day_moves([(v, timing.get(r["code"])) for v, r in parts], series, bm["ft"]).get(day_date) if moves else None

        def summarise(name, group):
            v = sum(vals[r["code"]] for r in group)
            if not v:
                return None

            def change(get):
                parts = [(vals[r["code"]], get(r)) for r in group]
                missing = sum(x for x, p in parts if p is None)
                if missing > 0.03 * v:  # too much without data to give a fair figure
                    return None
                have = [(x, p) for x, p in parts if p is not None]  # tiny holdings without data are left out
                hv = sum(x for x, _ in have)
                return round((hv / sum(x / (1 + p / 100) for x, p in have) - 1) * 100, 2)

            res = {"name": name, "holdings": len(group), "weight": round(v / total * 100, 2), "day": day_of([(vals[r["code"]], r) for r in group])}
            for key in ("3m", "1y"):  # same units held throughout (ignores buys/sells)
                res[key] = change(lambda r, k=key: (r.get("perf") or {}).get(k))
            if all(r["code"] in bases for r in group):
                res["since"] = change(lambda r: r.get("since"))
            return res

        groups = [summarise("Whole portfolio", mine)]
        for liq in ("Liquid", "Long-term"):
            groups.append(summarise(liq, [r for r in mine if r["liquidity"] == liq]))
        for a in cfg.get("accounts", []):
            groups.append(summarise(a["name"], [r for r in mine if r["account"] == a["name"]]))
        out["groups"] = [g for g in groups if g]
        # Daily whole-portfolio change by market date, for the Sunday "week in review" (no £ values)
        try:
            hist = json.load(open("pf_history.json", encoding="utf-8")) if os.path.exists("pf_history.json") else {}
            hist.update(moves)   # every day FT still lists, so a missed run leaves no gap
            hist = dict(sorted(hist.items())[-60:])
            with open("pf_history.json", "w", encoding="utf-8") as f:
                json.dump(hist, f, indent=1)
        except Exception as e:
            print("pf_history failed:", type(e).__name__)
        out["since_date"] = cfg["baseline"]["date"]

        # Whole portfolio by region and by sector, with each slice's Day / 3M / 1Y / since change.
        # A slice's change is the value-weighted change of the holdings (or parts of holdings) in it.
        PERIODS = {"3m": lambda r: (r.get("perf") or {}).get("3m"),
                   "1y": lambda r: (r.get("perf") or {}).get("1y"),
                   "since": lambda r: r.get("since")}
        reg, sec = {}, {}

        def add(buckets, name, v, r):
            b = buckets.setdefault(name, {"v": 0.0, "parts": []})
            b["v"] += v
            b["parts"].append((v, r))

        def add_sectors(sectors, v, r):
            tot_s = sum(sectors.values())
            for name, pct in sectors.items():
                add(sec, name, v * pct / tot_s, r)

        for r in mine:
            v = vals[r["code"]]
            lt = r.get("lookthrough")
            if lt:  # split a fund-of-funds by its underlying holdings (from its factsheet)
                share = sum(lt["regions"].values())
                for name, pct in lt["regions"].items():
                    part = v * pct / share
                    add(reg, name, part, r)
                    proxy = by_code.get(lt.get("sector_proxies", {}).get(name, ""), {})
                    if proxy.get("sectors"):
                        add_sectors(proxy["sectors"], part, r)  # sector mix of a similar index fund
                    else:
                        add(sec, "Cash" if name == "Cash" else "Not broken down", part, r)
                continue
            add(reg, r.get("region") or "Other", v, r)
            if r.get("asset") or not r.get("sectors"):
                add(sec, r.get("asset") or "Not broken down", v, r)
            else:
                add_sectors(r["sectors"], v, r)

        def table(buckets):
            out_rows = []
            for name, b in buckets.items():
                row = {"name": name, "weight": round(b["v"] / total * 100, 2), "day": day_of(b["parts"])}
                for key, get in PERIODS.items():
                    have = [(x, get(r)) for x, r in b["parts"] if get(r) is not None]
                    hv = sum(x for x, _ in have)
                    if b["v"] - hv > 0.03 * b["v"] or not hv:
                        row[key] = None
                    else:
                        row[key] = round((hv / sum(x / (1 + p / 100) for x, p in have) - 1) * 100, 2)
                out_rows.append(row)
            return sorted(out_rows, key=lambda x: -x["weight"])

        out["regions"] = table(reg)
        groups_cfg = cfg.get("sector_groups")
        if groups_cfg:  # condense the fund sectors into a few broad groups
            lookup = {n: g for g, names in groups_cfg.items() for n in names}
            merged = {}
            for name, b in sec.items():
                m = merged.setdefault(lookup.get(name, list(groups_cfg)[-1]), {"v": 0.0, "parts": []})
                m["v"] += b["v"]
                m["parts"] += b["parts"]
            sec = merged
        out["sectors"] = table(sec)
        print("Whole portfolio: %s%% on %s across %d holdings" % (out["groups"][0]["day"], day_date, len(mine)))
    with open("prices.json", "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)


if __name__ == "__main__":
    main()

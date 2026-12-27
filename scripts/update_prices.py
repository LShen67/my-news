#!/usr/bin/env python3
"""Update prices.json for the report's ETF & fund table (runs at 05:00 and 17:00 UTC).

- Exchange-listed ETFs/ETCs: Alpha Vantage (needs ALPHAVANTAGE_API_KEY), delayed quotes.
- Funds (OEICs/unit trusts): the latest daily price from the fund's public FT Markets page.
- Anything else: the price entered by hand in prices_config.json.
If a source fails, the last good price is kept and marked as not refreshed.
"""
import html
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UA = "my-news/1.0 (personal report, twice daily)"

# The FTSE All-World's own monthly factsheet, which lists every country's weight
INDEX_FACTSHEET = "https://research.ftserussell.com/Analytics/FactSheets/Home/DownloadSingleIssue?issueName=AWORLDS&isManual=False"
# Each market the index is made of, with an ETF that follows that part of it (dividends reinvested)
INDEX_MARKETS = {"US & Canada": "etfs/VNRG:LSE:GBP", "Europe ex UK": "etfs/VERG:LSE:GBP", "United Kingdom": "etfs/VUKG:LSE:GBP",
                 "Japan": "etfs/VJPB:LSE:GBP", "Asia Pacific ex Japan": "etfs/VDPG:LSE:GBP", "Emerging markets": "etfs/VFEG:LSE:GBP"}
MARKET_COUNTRIES = {  # names as in the factsheet, without spaces; Israel is in none of the ETFs (about 0.3%)
    "US & Canada": "USA Canada", "United Kingdom": "UK", "Japan": "Japan",
    "Asia Pacific ex Japan": "Australia HongKong Korea NewZealand Singapore",
    "Europe ex UK": "Austria Belgium Belgium/Luxembourg Denmark Finland France Germany Greece Iceland Ireland Italy Luxembourg Netherlands "
                    "Norway Poland Portugal Spain Sweden Switzerland",
    "Emerging markets": "Brazil Chile China Colombia CzechRep. Egypt Hungary India Indonesia Kuwait Malaysia Mexico Pakistan Philippines Qatar "
                        "Romania SaudiArabia SouthAfrica Taiwan Thailand Turkiye UAE Vietnam",
    "Israel": "Israel"}
# The currency each country's shares move with (euro countries are the ones not listed)
CURRENCY = dict(p.split(":") for p in (
    "USA:USD Canada:CAD UK:GBP Japan:JPY Australia:AUD HongKong:HKD Korea:KRW NewZealand:NZD Singapore:SGD Denmark:DKK Iceland:ISK Norway:NOK "
    "Poland:PLN Sweden:SEK Switzerland:CHF Brazil:BRL Chile:CLP China:CNY Colombia:COP CzechRep.:CZK Egypt:EGP Hungary:HUF India:INR "
    "Indonesia:IDR Kuwait:KWD Malaysia:MYR Mexico:MXN Pakistan:PKR Philippines:PHP Qatar:QAR Romania:RON SaudiArabia:SAR SouthAfrica:ZAR "
    "Taiwan:TWD Thailand:THB Turkiye:TRY UAE:AED Vietnam:VND Israel:ILS").split())
FX_RATES = "https://api.frankfurter.dev/v2/rates?date=%s&base=GBP&quotes=%s"   # central banks' daily reference rates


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
    d = re.search(r"As of ([A-Z][a-z]{2} \d{1,2} \d{4})", re.sub("<[^>]+>", "", page[page.find("Trailing total returns"):]))
    if d:   # the day these returns run to
        out["asof"] = datetime.strptime(d.group(1), "%b %d %Y").date().isoformat()
    return out


def performance(path, prev):
    """ft_performance, fetched in the morning or when the figures held are over 4 days old; else, or if FT fails, prev."""
    now = datetime.now(timezone.utc)
    old = not prev or (prev.get("asof") or "") < (now.date() - timedelta(days=4)).isoformat()
    if now.hour >= 12 and not old and not os.environ.get("FORCE_PERF"):
        return prev
    for attempt in range(2):
        try:
            got = ft_performance(path)
            time.sleep(3)
            return got
        except Exception as e:
            print("Couldn't get performance for", path, "-", type(e).__name__)
            time.sleep(5)
    return prev


def index_weights(prev):
    """What share of the All-World each market is, from the index factsheet: {"date": ..., "weights": {market: %}}."""
    month_end = (datetime.now(timezone.utc).date().replace(day=1) - timedelta(days=1)).isoformat()
    if prev and prev["date"] >= month_end and "countries" in prev:
        return prev
    try:
        from pypdf import PdfReader
        with urllib.request.urlopen(urllib.request.Request(INDEX_FACTSHEET, headers={"User-Agent": UA}), timeout=60) as r:
            text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(r.read())).pages)
        return read_index_weights(text)
    except Exception as e:
        print("Couldn't get the index's country weights -", type(e).__name__, e)
        return prev


def read_index_weights(text):
    date = re.search(r"[Dd]ata as at: ?(\d{1,2} [A-Z][a-z]+ \d{4})", text)
    market = {c: m for m, names in MARKET_COUNTRIES.items() for c in names.split()}
    weights, countries, total = {}, {}, 0.0
    for line in text[text.index("Country/Market Breakdown"):].split("\n"):
        # "Country  companies  market value  weight"; the PDF can put stray spaces inside words and numbers
        row = re.match(r"^\s*([^\d]+?)\s+\d.*?\s(\d{1,2})\s?\.\s?(\d)\s?(\d)\s*$", line)
        country = re.sub(r"\s", "", row.group(1) if row else line)
        if country.startswith("Totals"):   # the end of the countries; other tables follow
            break
        if not row:
            continue
        w = float("%s.%s%s" % row.groups()[1:])
        total += w
        if country not in market and w >= 0.1:
            raise RuntimeError("unknown country " + country)
        m = market.get(country, "Emerging markets")
        weights[m] = weights.get(m, 0) + w
        if country in market:
            countries[country] = w
    if not date or abs(total - 100) > 0.5:
        raise RuntimeError("the countries add up to %.1f%%" % total)
    return {"date": datetime.strptime(date.group(1), "%d %B %Y").date().isoformat(), "weights": {m: round(w, 2) for m, w in weights.items()},
            "countries": countries}


def why_gap(regions, whole, bench, index, market_perf):
    """Why the portfolio's 3M and 1Y returns differ from the All-World's, in percentage points.

    For each market: (your weight - the index's weight) x (that market's return - the index's return), with weights as
    they were at the start of the period. What is left is "funds": your funds doing better or worse than their market.
    """
    names = {"United States": "US & Canada", "Gold": "Gold"}
    names.update({m: m for m in INDEX_MARKETS})
    mine = {}
    for r in regions:
        mine.setdefault(names.get(r["name"], "Bonds, property & cash"), []).append(r)
    order = sorted(index["weights"], key=lambda m: -index["weights"][m])
    rows = {m: {"name": m, "you": round(sum(r["weight"] for r in mine.get(m, [])), 2), "index": index["weights"].get(m, 0)}
            for m in [m for m in order if m in INDEX_MARKETS] + [m for m in ("Gold", "Bonds, property & cash") if m in mine]}
    total, funds = {}, {}
    for key in ("3m", "1y"):
        b, p = bench.get(key), whole.get(key)
        ret = {m: (market_perf.get(m) or {}).get(key) for m in INDEX_MARKETS}
        if b is None or p is None or None in ret.values():
            continue   # shown blank
        start_i = {m: index["weights"].get(m, 0) / (1 + ret[m] / 100) for m in INDEX_MARKETS}
        start_p, own = {}, {}
        for m, rs in mine.items():
            have = [r for r in rs if r.get(key) is not None]
            start_p[m] = sum(r["weight"] / (1 + r[key] / 100) for r in have)
            own[m] = (sum(r["weight"] for r in have) / start_p[m] - 1) * 100 if have else b
        ti, tp = sum(start_i.values()), sum(start_p.values())
        for m, row in rows.items():
            row[key] = round((start_p.get(m, 0) / tp - start_i.get(m, 0) / ti) * (ret.get(m, own.get(m, b)) - b), 2)
        total[key] = round(p - b, 2)
        funds[key] = round(total[key] - sum(row[key] for row in rows.values()), 2)
    return {"index_date": index["date"], "rows": list(rows.values()), "funds": funds, "total": total} if total else None


def fx_rates(date):
    """What £1 bought in each currency on a day: {"USD": 1.28, ...}."""
    codes = sorted(set(CURRENCY.values()) - {"GBP"} | {"EUR"})
    got = {x["quote"]: x["rate"] for x in json.loads(fetch(FX_RATES % (date, ",".join(codes))))}
    if not {"USD", "EUR", "JPY"} <= set(got):
        raise RuntimeError("no rates for " + date)
    return dict(got, GBP=1.0)


def market_fx(before, after, countries):
    """How much each market's currencies gained against the pound, in %, by the index's country weights."""
    out = {"United States": (before["USD"] / after["USD"] - 1) * 100}
    out["Gold"] = out["United States"]   # gold is priced in dollars
    for m in INDEX_MARKETS:
        parts = []
        for c in MARKET_COUNTRIES[m].split():
            cur = CURRENCY.get(c, "EUR")
            if c in countries and cur in before and cur in after:
                parts.append((countries[c], before[cur] / after[cur] - 1))
        out[m] = sum(w * g for w, g in parts) / sum(w for w, _ in parts) * 100 if parts else 0.0
    return out


def split_pound(parts):
    """parts: [(value now, return in pounds %, its currencies' gain against the pound %)] ->
    (what the markets did in their own currencies, what exchange rates added), in % and percentage points."""
    start = [(v / (1 + r / 100), r, f) for v, r, f in parts]
    total = sum(s for s, _, _ in start)
    whole = sum(v for v, _, _ in parts) / total - 1
    local = sum(s * (1 + r / 100) / (1 + f / 100) for s, r, f in start) / total - 1
    return round(local * 100, 2), round((whole - local) * 100, 2)


def months_before(date, n):
    y, m, d = (int(x) for x in date.split("-"))
    y, m = (y, m - n) if m > n else (y - (n - m) // 12 - 1, (m - n - 1) % 12 + 1)
    while True:   # 31 May less 3 months is the end of February
        try:
            return datetime(y, m, d).date().isoformat()
        except ValueError:
            d -= 1


def pound_effect(regions, whole, bench, index, market_perf, since_from, day_date):
    """How much of the 3M, 1Y and since-tracking returns came from markets, and how much from the pound moving.
    Bonds, property and cash count as being in pounds (the bond funds are hedged)."""
    asof, out = bench.get("asof"), {}
    spans = {"3m": (months_before(asof, 3), asof), "1y": (months_before(asof, 12), asof)} if asof else {}
    if day_date and day_date > since_from:
        spans["since"] = (since_from, day_date)
    seen = {}
    for key, (a, b) in spans.items():
        for d in (a, b):
            if d not in seen:
                seen[d] = fx_rates(d)
        fx = market_fx(seen[a], seen[b], index["countries"])
        have = [(r["weight"], r[key], fx.get(r["name"], 0.0)) for r in regions if r.get(key) is not None]
        if whole.get(key) is None or not have:
            continue
        pound = split_pound(have)[1]
        row = {"from": a, "to": b, "total": whole[key], "fx": pound, "markets": round(whole[key] - pound, 2),
               "usd": round((seen[b]["USD"] / seen[a]["USD"] - 1) * 100, 2)}
        if key != "since" and all((market_perf.get(m) or {}).get(key) is not None for m in INDEX_MARKETS):
            row["index_fx"] = split_pound([(index["weights"].get(m, 0), market_perf[m][key], fx[m]) for m in INDEX_MARKETS])[1]
        out[key] = row
    return out or None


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
        row["perf"] = performance(h["ft"], prev_perf) if h.get("ft") else prev_perf
        rows.append(row)
        print(row)
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="minutes"), "rows": rows}
    if old_out.get("track"):
        out["track"] = old_out["track"]   # the chart's past days stay, also when the units can't be read this time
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
            out["benchmark"] = {"name": bm["name"], "day": None, "3m": perf.get("3m"), "1y": perf.get("1y"), "date": date, "asof": perf.get("asof")}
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
        bm_moves = same_day_moves([(1, bm["ft"])], series, bm["ft"]) if moves else {}
        if out.get("benchmark"):
            out["benchmark"]["day"] = bm_moves.get(day_date)
            if moves and bm.get("base_p"):   # to the same close as the portfolio's "since" column
                close = series[bm["ft"]][day_date] * (1 if bm["ft"].endswith("GBX") else 100)
                out["benchmark"]["since"] = round((close / bm["base_p"] - 1) * 100, 2)
        # Both day by day, for the chart. Days already kept stay as they were, so buying or selling doesn't rewrite them.
        track = dict(old_out.get("track") or {})
        for d in moves:
            if d in bm_moves and (d not in track or d == day_date):
                track[d] = [moves[d], bm_moves[d]]
        out["track"] = dict(sorted(track.items()))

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
            hist.update({d: v for d, v in moves.items() if d not in hist or d == day_date})   # a missed run leaves no gap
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
        if out.get("benchmark"):   # why the portfolio and the All-World differ, market by market
            out["index_weights"] = index_weights(old_out.get("index_weights"))
            kept = old_out.get("market_perf") or {}
            out["market_perf"] = {m: performance(path, kept.get(m)) for m, path in INDEX_MARKETS.items()}
            if out["index_weights"]:
                out["gap"] = why_gap(out["regions"], out["groups"][0], out["benchmark"], out["index_weights"], out["market_perf"])
                try:
                    out["pound"] = pound_effect(out["regions"], out["groups"][0], out["benchmark"], out["index_weights"],
                                                out["market_perf"], out["since_date"], day_date)
                    if out["pound"] and cfg.get("pound_note"):
                        out["pound"]["note"] = cfg["pound_note"]
                except Exception as e:
                    print("Couldn't work out the pound's effect -", type(e).__name__, e)
                    out["pound"] = old_out.get("pound")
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

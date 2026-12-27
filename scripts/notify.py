"""Morning push notification to your phone via ntfy (https://ntfy.sh).

Needs the NTFY_TOPIC repository secret: the private topic name you subscribe to in the ntfy app.
Sends, in this order: any Met Office weather warning for central London; closures, strikes and late starts at your Tube
stations today and tomorrow; the day's top stories; reminders for the Coming up dates; on Fridays, this weekend's picks for the kids; price-watch hits; a cheaper energy
deal; pension offers; a new Morgan Housel quote; air quality when it isn't low; a new running best; nearby house sales and
homes newly for sale; the monthly home-value update (%, no £); the portfolio's last daily change (%, no £); and anything
that couldn't be loaded or checked. Each part is built on its own, so one that fails is named instead of stopping the rest.

  python scripts/notify.py                   the morning notification
  python scripts/notify.py --failed <url>    a short note that an update failed (the workflow sends it, once a day)
"""
import json
import os
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import weather_warnings

UK = ZoneInfo("Europe/London")
PAGE = "https://lshen67.github.io/my-news/index.html"   # the address the installed app answers to


def blocks(r, kind=None):
    return [b for sec in r["sections"] for b in sec["blocks"] if kind is None or b.get("type") == kind]


def current(r, kind, today=None):
    """The boxes read today. One kept from an earlier day (its source is down) would be told again as news."""
    today = (today or datetime.now(UK).date()).isoformat()
    return [b for b in blocks(r, kind) if not b.get("kept_from") or datetime.fromisoformat(b["kept_from"]).astimezone(UK).date().isoformat() >= today]


def listed(names):
    names = list(names)
    return names[0] if len(names) == 1 else "%s and %s" % (", ".join(names[:-1]), names[-1])


def last_alert(today):
    """The day of the previous morning alert (before today), from the build's own record."""
    try:
        last = date.fromisoformat(json.load(open("run_state_morning.json", encoding="utf-8"))["morning"][:10])
    except Exception:
        last = today - timedelta(days=1)
    return min(last, today - timedelta(days=1))


def weekend(r, today=None, last=None):
    """Fridays: this weekend's picks for the kids (on Saturday instead, if Friday's alert didn't go)."""
    today = today or datetime.now(UK).date()
    last = last_alert(today) if last is None else last
    if not (today.weekday() == 4 or (today.weekday() == 5 and last < today - timedelta(days=1))):
        return []
    for b in blocks(r, "weekend"):
        bits = []
        for p in (b.get("picks") or [])[:3]:
            more = [p["when"] if p["kind"] == "Show" and p["when"] != "check times" else "", p["cost"].split(" at ")[0] if p["kind"] == "Show" else p.get("where", "")]
            bits.append(p["title"] + (" (%s)" % ", ".join(m for m in more if m) if any(more) else ""))
        if bits:
            return ["🎈 This weekend with the kids: " + "; ".join(bits)]
    return []


def date_reminders(items, today=None, last=None):
    """Lines for the "Coming up" dates due a reminder: each has the days before it to mention it (e.g. 7, 1 and 0).
    `last` is the day of the previous alert, so a reminder that fell on a missed morning is sent with the next one."""
    today = today or datetime.now(UK).date()
    last = last_alert(today) if last is None else min(last, today - timedelta(days=1))
    out = []
    for x in items:
        d = date.fromisoformat(x["date"])
        left = (d - today).days
        if left < 0 or not any(last < d - timedelta(days=k) <= today for k in x.get("remind", [7, 1, 0])):
            continue
        when = ("today" if left == 0 else "tomorrow" if left == 1 else "in %d days, %s" % (left, d.strftime("%-d %b")))
        out.append("📅 %s %s%s%s" % (x["title"], when, " at " + x["time"] if x.get("time") else "",
                                     " (%s)" % x["note"] if x.get("note") else ""))
    return out


def tube_lines(r, today=None):
    """Closures, strikes and late starts at your Tube stations, today and tomorrow (the Tube box's own data)."""
    today = today or datetime.now(UK).date()
    groups = {}   # (day, order, what, why, hours) -> stations, so stations with the same news share a line
    for b in current(r, "tfl_stations", today):
        for row in b.get("rows", []):
            if row.get("today") in ("strike", "reduced service") or re.match(r"no .*trains$", row.get("today") or ""):   # already in force when the page was built
                to = row.get("today_to") or ""
                until = " until %s" % (to[11:16] if to[:10] == today.isoformat() else date.fromisoformat(to[:10]).strftime("%a %-d %b")) \
                    if to and (to[:10] > today.isoformat() or to[11:16] < "22:00") else ""
                groups.setdefault((0, 0, row["today"], row.get("today_why", ""), until), []).append(row["name"])
            for n in row.get("next", []):
                for k in (0, 1):
                    d = (today + timedelta(days=k)).isoformat()
                    if not n["from"][:10] <= d <= (n.get("to") or n["from"])[:10]:
                        continue
                    if n.get("first"):
                        groups.setdefault((k, 1, "late", n.get("why", ""), ""), []).append((row["name"], n["first"], n["usual"]))
                    elif "delays" not in n["what"]:
                        hours = (" from %s" % n["from"][11:16] if n["from"][:10] == d and n["from"][11:16] > "06:00" else "") + \
                                (" until %s" % n["to"][11:16] if (n.get("to") or "")[:10] == d and n["to"][11:16] < "22:00" else "")
                        groups.setdefault((k, 0, n["what"], n.get("why", ""), hours), []).append(row["name"])
    out = []
    for (k, _, what, why, hours), who in sorted(groups.items(), key=lambda g: g[0][:2]):
        day = ("Today", "Tomorrow")[k] + (" (%s)" % why if why else "")
        if what == "late":
            usual = min(u for _, _, u in who)
            out.append("🚇 %s: late start. First trains %s (usually about %s)" % (day, ", ".join("%s %s" % (s, f) for s, f, _ in who), usual))
        else:
            out.append("🚇 %s: %s%s at %s" % (day, "Tube strike" if what == "strike" else what, hours, listed(who)))
    return out


def headlines(r, items):
    bf = r.get("briefing") or {}
    if bf.get("bullets"):  # "Today in 60 seconds"
        return ["• " + b for b in bf["bullets"]]
    top = [i for i in items if i.get("new")][:3] or items[:3]
    return ["• " + ("NEW: " if i.get("new") else "") + i["title"] for i in top]


def price_hits(r):
    out = []
    for b in blocks(r, "watchlist"):
        for w in b.get("items", []):
            if w.get("hits"):
                h = w["hits"][0]
                if h.get("price") is None:   # a new offer post (no single price)
                    out.append("🏷 New offer: %s, %s" % (w["name"].split(" (")[0], h.get("detail", "")))
                else:
                    out.append("🏷 Price alert: %s £%.2f at %s" % (w["name"].split(" (")[0], h["price"], h["retailer"]))
    return out


def money(r):
    out = []
    for b in blocks(r, "energy_deals"):  # a cheaper energy deal than your current tariff (after exit fees)
        if b.get("alert"):
            out.append("⚡ Energy deal: %s saves about £%d a year" % (b["alert"]["label"], b["alert"]["net"]))
    for b in current(r, "pension_deals"):  # a new SIPP transfer cashback offer
        for o in b.get("offers", []):
            if o.get("new") and o.get("top", 0) >= b.get("alert_min", 500):
                out.append("🏦 Pension deal: %s, %s (ends %s)" % (o["provider"], o["headline"], o.get("deadline") or "?"))
    return out


def housel(r):
    for b in current(r, "housel"):  # the key line of a new post of his, on its first day
        q = next((q for q in b.get("quotes", []) if q.get("new")), None)
        if q:
            return ["💬 New from Morgan Housel: “%s”" % q["text"]]


def air(r):
    for b in blocks(r, "air_quality"):  # near you only, and only worth a line when it isn't Low
        loc = b.get("local") or {}
        if loc.get("band") and not loc["band"].lower().startswith("low"):
            return ["🌫 Air near you: %s (%s)" % (loc["band"], loc.get("site", ""))]


def running(r):
    return ["🏃 New running best: %s" % ", ".join(b["new_best"]) for b in current(r, "run_bests") if b.get("new_best")]


def homes(r):
    out, today, yesterday = [], date.today().isoformat(), (date.today() - timedelta(days=1)).isoformat()
    for b in blocks(r, "sales"):  # sales found yesterday, so each one is sent once
        for u in b.get("items", []):
            if u.get("found") == yesterday:
                out.append("🏠 Sold near %s: %s £%s" % (u["place"].split(",")[0], u["address"].split(",")[0], "{:,}".format(u["price"])))
    for b in blocks(r, "listings"):  # homes newly on the market (first seen today; checked once each morning)
        for x in b.get("listings", []):
            if x.get("found") == today:
                out.append("🏡 For sale, %s: %s, %s £%s" % (x["place"], x["title"], (x.get("qualifier") or "asking").lower(), "{:,}".format(x["price"])))
            elif x.get("price_changed") == today and x.get("was"):
                out.append("💷 Price %s, %s: %s, was £%s now £%s" % ("cut" if x["was"] > x["price"] else "rise", x["place"], x["title"],
                                                                   "{:,}".format(x["was"]), "{:,}".format(x["price"])))
    for b in blocks(r, "home_values"):  # the new monthly index, on the day it arrives
        vals = ["%s %+.1f%%" % (h["label"], h["pct"]) for h in b.get("rows", []) if "pct" in h]
        if b.get("updated") == today and vals:
            out.append("🏠 Home values (%s index): %s" % (b["rows"][0].get("as_of", ""), ", ".join(vals)))
    return out


def portfolio():
    p = json.load(open("prices.json", encoding="utf-8"))
    if not p.get("groups") or p["groups"][0].get("day") is None:   # no close to compare with
        return []
    return ["Portfolio last day: %+.1f%%" % p["groups"][0]["day"]]


def problems(r, now=None):
    """What couldn't be loaded or checked: boxes that failed, and prices with no check today."""
    now = now or datetime.now(UK)
    out = []
    failed = [b["name"] for b in blocks(r) if b.get("error")]
    if failed:
        out.append("🔧 Couldn't load today: %s" % ", ".join(failed))
    old = [b["name"] for b in blocks(r) if b.get("kept_from") and (now - datetime.fromisoformat(b["kept_from"])).total_seconds() > 24 * 3600]
    if old:
        out.append("🔧 Not refreshed for over a day: %s" % ", ".join(old))
    for b in blocks(r, "watchlist"):
        seen = b.get("updated") and datetime.fromisoformat(b["updated"])
        if seen and (now - seen).total_seconds() > 30 * 3600:
            out.append("🔧 Prices not checked since %s" % seen.astimezone(UK).strftime("%a %-d %b"))
            continue
        stuck = []
        for w in b.get("items", []):
            last = w.get("last") or {}
            if (w.get("best") or {}).get("price") or not (last.get("price") or w.get("errors") or w.get("blocked")):
                continue   # checked fine, or an item with no price to check (offers only)
            days = (now.date() - date.fromisoformat(last["date"])).days if last.get("date") else 0
            stuck.append(w["name"].split(" (")[0].split(",")[0] + (" (%d days)" % days if days > 1 else ""))
        if stuck:
            out.append("🔧 Couldn't check the price of: %s" % ", ".join(stuck))
    return out


def build(r):
    """All the lines, and the names of the parts that failed while being built."""
    items = []
    for sec in r["sections"]:
        if sec.get("screen") or any(b.get("type") in ("watchlist", "prices", "etfs", "manual_prices") for b in sec["blocks"]):
            continue  # by content, not section number: not Price, Money, or sections with their own tab (Health, Kids, Career)
        items += [i for b in sec["blocks"] for i in b.get("items") or [] if i.get("title")]
    lines, crashed = [], []
    wx = r.get("weather") or {}
    here = (wx["latitude"], wx["longitude"]) if wx.get("latitude") is not None else None
    for name, part in (("weather warnings", lambda: weather_warnings.lines(at=here)), ("Tube", lambda: tube_lines(r)),
                       ("top stories", lambda: headlines(r, items)), ("Coming up", lambda: date_reminders(r.get("coming_up") or [])),
                       ("weekend picks", lambda: weekend(r)),
                       ("price alerts", lambda: price_hits(r)), ("energy and pension", lambda: money(r)),
                       ("Morgan Housel", lambda: housel(r)), ("air quality", lambda: air(r)), ("running", lambda: running(r)),
                       ("homes", lambda: homes(r)), ("portfolio", portfolio), ("checks", lambda: problems(r))):
        try:
            lines += part() or []
        except Exception as e:
            print("Alert part failed:", name, "-", type(e).__name__, e)
            crashed.append(name)
    if crashed:
        lines.append("🔧 Part of this alert couldn't be built: %s" % ", ".join(crashed))
    return lines, items


def send(topic, title, body, click, tags, actions=""):
    headers = {"Title": title.encode("utf-8"), "Click": click, "Tags": tags}
    if actions:
        headers["Actions"] = actions
    req = urllib.request.Request("https://ntfy.sh/" + topic, data=body.encode("utf-8"), method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        print("ntfy:", resp.status)


def main():
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        print("No NTFY_TOPIC secret; skipping notification")
        return
    if sys.argv[1:2] == ["--failed"]:
        url = sys.argv[2] if len(sys.argv) > 2 else PAGE
        send(topic, "My news: an update failed", "The page is still showing the last good copy. Tap for the run log.", url, "warning")
        return
    r = json.load(open("report.json", encoding="utf-8"))
    lines, items = build(r)
    new_count = sum(1 for i in items if i.get("new"))
    today = datetime.now(UK).date().isoformat()
    listen = next((x for x in r.get("coming_up") or [] if x.get("listen") and x.get("link") and x["date"] == today), None)
    send(topic, "Today's report: %d new stor%s" % (new_count, "y" if new_count == 1 else "ies"), "\n".join(lines), PAGE, "newspaper",
         "view, Listen on BBC Sport, %s" % listen["link"] if listen else "")   # a match today: a button to listen


if __name__ == "__main__":
    main()

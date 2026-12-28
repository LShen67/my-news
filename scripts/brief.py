"""The morning brief at the top of My News: at most five lines on what is different from yesterday. No AI.

Each build notes a few facts (rates, prices, the portfolio's last move in %, ...). The last ones noted on an earlier day
are what today is compared with, so the brief stays right all day and a build that is late or repeated tells nothing twice.
It holds private things, so split_report.py seals it with the private boxes.
"""
import json
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import notify

UK = ZoneInfo("Europe/London")
MOST = 5


def short(name):
    return name.split(" (")[0].split(",")[0].strip()


def pounds(v):
    return "£{:,.0f}".format(v) if float(v).is_integer() else "£{:,.2f}".format(v)


def facts_of(r, prices=None):
    """What today is compared with tomorrow. Only what was really read: a box kept from an earlier day says nothing new."""
    out = {}
    for b in notify.blocks(r, "swap"):
        if b.get("rate") is not None:
            out["swap"] = [b["rate"], b.get("date"), b.get("years")]
    for b in notify.blocks(r, "economy"):
        out.setdefault("economy", {}).update({x["name"]: [x["value"], x.get("when"), x.get("unit") or ""] for x in b.get("rows") or [] if not x.get("kept")})
    for b in notify.blocks(r, "bestbuys"):
        top = next((x for x in b.get("savings", []) if x.get("group") == "easy" and x.get("rate") is not None), None)
        if top:
            out["savings"] = [top["rate"], top["bank"]]
        if (b.get("mortgage") or {}).get("rate") is not None:
            out["mortgage"] = [b["mortgage"]["rate"], b["mortgage"].get("provider") or ""]
    for b in notify.blocks(r, "watchlist"):
        for w in b.get("items", []):
            best = w.get("best") or {}
            if best.get("price"):
                out.setdefault("prices", {})[w["name"]] = [best["price"], best.get("retailer") or ""]
            if w.get("hits"):
                h = w["hits"][0]
                out.setdefault("hits", {})[w["name"]] = [h.get("price"), h.get("retailer") or h.get("detail") or ""]
                if w.get("rule", "below") != "below":
                    out.setdefault("offers", []).append(w["name"])   # watched for an offer: there is no alert price
            elif best.get("price"):
                out.setdefault("hits", {})[w["name"]] = None   # checked, and over: the next one is news again
    for b in notify.blocks(r, "energy_deals"):
        if not b.get("error"):
            out["energy"] = [b["alert"]["label"], int(b["alert"]["net"] // 25)] if b.get("alert") else None   # in steps of £25, as its own alert
    g = ((prices or {}).get("groups") or [{}])[0]
    if g.get("day") is not None:
        out["portfolio"] = [g["day"], prices.get("day_date") or max([str(x.get("date") or "") for x in prices.get("rows") or []] or [""])]   # and the day it is about
    return out


def carried(old, new):
    """What is known after this build: new laid over old, item by item, so what could not be read now is not forgotten."""
    out = dict(old, **new)
    for k in ("economy", "prices", "hits"):
        if k in old or k in new:
            out[k] = dict(old.get(k) or {}, **(new.get(k) or {}))
    return out


def changes(now, was):
    """[(how much it matters, screen, line)] for the facts that moved. A fact that wasn't there before is not a change."""
    out = []
    for name, hit in (now.get("hits") or {}).items():
        if hit and (was.get("hits") or {}).get(name) != hit:
            price, shop = hit
            why = "on offer" if name in (now.get("offers") or []) else "at or below your alert price"
            out.append((1, "money", "🏷 %s: %s" % (short(name), "%s at %s, %s" % (pounds(price), shop, why) if price else "new offer, " + shop)))
    for name, (price, shop) in (now.get("prices") or {}).items():
        old = (was.get("prices") or {}).get(name)
        if old and not (now.get("hits") or {}).get(name) and old[0] - price >= max(1, old[0] * 0.02):
            out.append((3, "money", "🏷 %s is cheaper: %s at %s (was %s)" % (short(name), pounds(price), shop, pounds(old[0]))))
    a, b = now.get("savings"), was.get("savings")
    if a and b and abs(a[0] - b[0]) > 0.001:
        out.append((2, "money", "🏦 Best easy-access savings rate %s to %.2f%% (%s; was %.2f%%)" % ("up" if a[0] > b[0] else "down", a[0], a[1], b[0])))
    a, b = now.get("mortgage"), was.get("mortgage")
    if a and b and abs(a[0] - b[0]) > 0.001:
        out.append((3, "money", "🏠 Cheapest 5-year fix %s to %.2f%% (was %.2f%%)" % ("up" if a[0] > b[0] else "down", a[0], b[0])))   # the fee and the loan are in the box
    a, b = now.get("swap"), was.get("swap")
    if a and b and a[2] == b[2] and a[1] != b[1] and abs(a[0] - b[0]) >= 0.03:
        out.append((3, "news", "📉 %g-year swap rate %s to %.2f%% (was %.2f%%)" % (a[2], "up" if a[0] > b[0] else "down", a[0], b[0])))
    for name, (value, when, unit) in (now.get("economy") or {}).items():
        old = (was.get("economy") or {}).get(name)
        if old and old[1] != when:
            show = lambda v: "£%gbn" % v if unit == "bn" else "%g%%" % v
            out.append((2, "news", "🇬🇧 %s: %s%s (%s)" % (name, show(value), "" if old[0] == value else ", was " + show(old[0]), when)))
    a, b = now.get("portfolio"), was.get("portfolio")
    if a and (not b or a[1] != b[1]) and abs(a[0]) >= 0.05:   # the same day's figure, corrected later, is not news
        out.append((2 if abs(a[0]) >= 1 else 4, "money", "📈 Portfolio: %+.1f%% on the last trading day" % a[0]))
    return out


def today_lines(r, today):
    """What the phone alert would say as well: each is news on its own day only."""
    def part(rank, screen, lines):
        return [(rank, screen, x) for x in lines or []]
    out = []
    for rank, screen, make in (
            (0, "news", lambda: notify.tube_lines(r, today)[:2]),
            (0, "news", lambda: ["📅 Today: %s%s" % (x["title"], " at " + x["time"] if x.get("time") else "") for x in r.get("coming_up") or [] if x["date"] == today.isoformat()][:2]),
            (1, "money", lambda: notify.money(r)),
            (2, "news", lambda: notify.homes(r)[:2]),
            (3, "health", lambda: notify.running(r)),
            (3, "health", lambda: notify.air(r)),
            (4, "news", lambda: notify.housel(r))):
        try:
            out += part(rank, screen, make())
        except Exception as e:   # one part that fails must not take the others with it
            print("Brief part failed:", type(e).__name__)
    return out


def sleep_line(r, today):
    for b in notify.blocks(r, "sleep"):
        if b.get("date") == today.isoformat() and not b.get("stale") and b.get("sleep_s"):
            s = b["sleep_s"]
            return [(5, "health", "😴 You slept %d h %02d min%s" % (s // 3600, s % 3600 // 60, ", score %d" % b["score"] if b.get("score") else ""))]
    return []


def new_stories(r):
    n = sum(1 for sec in r["sections"] if not sec.get("screen") for b in sec["blocks"] for i in b.get("items") or [] if i.get("new") and i.get("title"))
    return [(6, "news", "📰 %d new stor%s" % (n, "y" if n == 1 else "ies"))] if n else []


def make(r, before, prices=None, now=None):
    """before: the brief of the last report ({} if there was none). -> {"date", "lines", "facts", "ref", "since"}"""
    today = (now or datetime.now(UK)).astimezone(UK).date()
    before = before if isinstance(before, dict) else {}
    # the newest facts from before today
    if before.get("date") and before["date"] < today.isoformat():
        ref, since = before.get("facts") or {}, before["date"]
    else:
        ref, since = before.get("ref") or {}, before.get("since")
    facts = carried(before.get("facts") or {}, facts_of(r, prices))   # with this morning's, if a source has failed since
    told, deal = ref.get("energy"), facts.get("energy")
    known = told and deal and told[0] == deal[0] and deal[1] <= told[1]   # the same energy deal as yesterday, no better
    lines = [x for x in today_lines(r, today) if not (known and x[2].startswith("⚡"))] + (changes(facts, ref) if since else []) + sleep_line(r, today) + new_stories(r)
    lines.sort(key=lambda x: x[0])   # stable: equal ones keep the order above
    return {"date": today.isoformat(), "lines": [{"screen": s, "text": t} for _, s, t in lines[:MOST]], "more": max(0, len(lines) - MOST),
            "facts": facts, "ref": ref, "since": since}


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

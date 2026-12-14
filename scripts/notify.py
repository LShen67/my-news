"""Morning push notification to your phone via ntfy (https://ntfy.sh).

Needs the NTFY_TOPIC repository secret: the private topic name you subscribe to in the ntfy app.
Sends the day's AI briefing (or, without one, the top 3 stories, NEW first), any price-watch hits, nearby house sales, homes newly for sale on Maunsel Street and in Nottingham One, the monthly home-value update (%, no £) and the portfolio's last daily change (%, no £).
"""
import json
import os
import urllib.request

topic = os.environ.get("NTFY_TOPIC", "").strip()
if not topic:
    print("No NTFY_TOPIC secret; skipping notification")
    raise SystemExit(0)

r = json.load(open("report.json", encoding="utf-8"))
items = []
for sec in r["sections"]:
    if sec["name"].startswith(("4.", "5.")) or sec.get("screen"):  # not price watch, money or the C-suite reading list
        continue
    for b in sec["blocks"]:
        for i in b.get("items") or []:
            if i.get("title"):
                items.append(i)
bf = r.get("briefing") or {}
if bf.get("bullets"):  # the day's AI briefing, when there is one
    lines = ["• " + b for b in bf["bullets"]]
else:
    top = [i for i in items if i.get("new")][:3] or items[:3]
    lines = ["• " + ("NEW: " if i.get("new") else "") + i["title"] for i in top]

for sec in r["sections"]:
    for b in sec["blocks"]:
        if b.get("type") == "watchlist":
            for w in b.get("items", []):
                if w.get("hits"):
                    h = w["hits"][0]
                    lines.append("🏷 Price alert: %s £%.2f at %s" % (w["name"].split(" (")[0], h["price"], h["retailer"]))
from datetime import date, timedelta
yesterday = (date.today() - timedelta(days=1)).isoformat()
for sec in r["sections"]:
    for b in sec["blocks"]:
        if b.get("type") == "sales":  # sales found yesterday, so each one is sent once
            for u in b.get("items", []):
                if u.get("found") == yesterday:
                    lines.append("🏠 Sold near %s: %s £{:,}".format(u["price"]) % (u["place"].split(",")[0], u["address"].split(",")[0]))
        if b.get("type") == "listings":  # homes newly on the market (first seen today; checked once each morning)
            for x in b.get("listings", []):
                if x.get("found") == date.today().isoformat():
                    lines.append("🏡 For sale, %s: %s, %s £%s" % (x["place"], x["title"], (x.get("qualifier") or "asking").lower(), "{:,}".format(x["price"])))
                elif x.get("price_changed") == date.today().isoformat() and x.get("was"):
                    lines.append("💷 Price %s, %s: %s, was £%s now £%s" % ("cut" if x["was"] > x["price"] else "rise", x["place"], x["title"], "{:,}".format(x["was"]), "{:,}".format(x["price"])))
        if b.get("type") == "home_values" and b.get("updated") == date.today().isoformat():  # new monthly index
            vals = ["%s %+.1f%%" % (h["label"], h["pct"]) for h in b.get("rows", []) if "pct" in h]
            if vals:
                lines.append("🏠 Home values (%s index): %s" % (b["rows"][0].get("as_of", ""), ", ".join(vals)))
try:
    p = json.load(open("prices.json", encoding="utf-8"))
    d = p["groups"][0]["day"]
    lines.append("Portfolio last day: %+.1f%%" % d)
except Exception:
    pass
new_count = sum(1 for i in items if i.get("new"))
title = "Today's report: %d new stor%s" % (new_count, "y" if new_count == 1 else "ies")
req = urllib.request.Request("https://ntfy.sh/" + topic, data="\n".join(lines).encode("utf-8"), method="POST",
                             headers={"Title": title.encode("utf-8"), "Click": "https://lshen67.github.io/my-news/",
                                      "Tags": "newspaper"})
with urllib.request.urlopen(req, timeout=30) as resp:
    print("ntfy:", resp.status)

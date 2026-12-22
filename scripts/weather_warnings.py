"""Met Office weather warnings for the place the weather card shows, for the morning phone notification (scripts/notify.py).

Source: MeteoAlarm (EUMETNET), which carries the Met Office's own warnings with the exact area they cover. Free to use with
credit (terms like CC BY 4.0: https://meteoalarm.org/en/live/page/terms-and-conditions): name the Met Office, give the time
of issue, link to meteoalarm.org, and never show a copy more than 10 minutes old. So this is read at the moment the
notification is sent and never saved to the page, which only links to the Met Office's live warnings.
(The Met Office's own RSS feed is not used: its robots.txt asks automated tools to keep out of /public/data/.)
"""
import json
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

FEED = "https://feeds.meteoalarm.org/api/v1/warnings/feeds-united-kingdom"
UA = "my-news/1.0 (personal news page; github.com/LShen67/my-news)"
AT = None                 # (latitude, longitude): set from the report's "weather" place, the same point as the weather card
NEAR = 0.09, 0.145        # about 10 km north-south and east-west: a warning that reaches any of these points counts
UK = ZoneInfo("Europe/London")


def inside(lat, lon, polygon):
    """Is the point in a CAP polygon ("lat,lon lat,lon ...")? Counts the edges crossed going east."""
    pts = [tuple(float(v) for v in p.split(",")) for p in polygon.split()]
    hit = False
    for (a, b), (c, d) in zip(pts, pts[1:] + pts[:1]):
        if (a > lat) != (c > lat) and lon < (d - b) * (lat - a) / (c - a) + b:
            hit = not hit
    return hit


def covers_london(info):
    spots = [(AT[0] + y * NEAR[0], AT[1] + x * NEAR[1]) for y, x in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1))]
    for area in info.get("area") or []:
        polygons = area.get("polygon") or []
        polygons = [polygons] if isinstance(polygons, str) else polygons
        if any(inside(lat, lon, p) for p in polygons for lat, lon in spots):
            return True
        if not polygons and "London" in (area.get("areaDesc") or ""):
            return True
    return False


def warnings_for_london(feed, now=None):
    """Lines for the warnings in force today or tomorrow (amber and red: however far ahead), worst first."""
    now = now or datetime.now(timezone.utc)
    tomorrow = now.astimezone(UK).date() + timedelta(days=1)
    latest = {}   # an update has the same id with a higher version: keep only the newest
    for w in feed.get("warnings") or []:
        a = w.get("alert") or {}
        key = (a.get("identifier") or w.get("uuid") or "").split(".v")[0]
        if key not in latest or a.get("sent", "") > latest[key].get("sent", ""):
            latest[key] = a
    found = []
    for a in latest.values():
        if a.get("status", "Actual") != "Actual" or a.get("msgType") == "Cancel":
            continue
        info = next((i for i in a.get("info") or [] if (i.get("language") or "en").lower().startswith("en")), None)
        if not info or not covers_london(info):
            continue
        start = datetime.fromisoformat(info.get("onset") or info.get("effective") or a["sent"]).astimezone(UK)
        end = datetime.fromisoformat(info["expires"]).astimezone(UK)
        level = next((p["value"] for p in info.get("parameter") or [] if p.get("valueName") == "awareness_level"), "2")
        rank = int(level.strip()[0])   # 2 yellow, 3 orange (the Met Office's amber), 4 red
        if end <= now or (rank < 3 and start.date() > tomorrow):
            continue
        issued = datetime.fromisoformat(a["sent"]).astimezone(UK)
        until = end.strftime("%H:%M") if end.date() == start.date() else end.strftime("%a %-d %b %H:%M")
        found.append((-rank, start, "⚠️ Met Office %s: %s to %s. %s (issued %s; latest at meteoalarm.org)" % (
            info["event"][:1].lower() + info["event"][1:], start.strftime("%a %-d %b %H:%M"), until,
            (info.get("headline") or "").strip().rstrip("."), issued.strftime("%a %-d %b %H:%M"))))
    return [line for _, _, line in sorted(found)]


def lines(now=None, at=None):
    """Read the feed now; if it can't be read, say so rather than let silence look like "no warnings"."""
    global AT
    AT = at or AT
    if not AT:
        return []   # no place to check for
    try:
        req = urllib.request.Request(FEED, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            return warnings_for_london(json.load(r), now)
    except Exception as e:
        print("Weather warnings failed:", type(e).__name__, e)
        return ["⚠️ Couldn't check weather warnings this morning: see meteoalarm.org"]


if __name__ == "__main__":
    print("\n".join(lines(at=(51.5072, -0.1276))) or "No Met Office warnings for central London")

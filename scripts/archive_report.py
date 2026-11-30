"""Keep each UK day's report in archive/YYYY-MM-DD.json (14 days), for "Yesterday's news", search and the Sunday recap.

The news refreshes every hour, so a story shown in the morning can drop out by the evening. Each run merges
the new report into that day's archive: every box keeps all the stories it showed at any point that day
(stories that later dropped out are kept at the end of the box, marked "earlier": true).
"""
import json
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


def merge(old, new):
    """New report, plus any story the same box showed earlier today that is no longer in it."""
    old_blocks = {}
    for sec in old.get("sections", []):
        for b in sec.get("blocks", []):
            old_blocks[(sec["name"], b.get("name"))] = b
    for sec in new.get("sections", []):
        for b in sec.get("blocks", []):
            prev = old_blocks.get((sec["name"], b.get("name")))
            if not prev or "items" not in b or not isinstance(b.get("items"), list):
                continue
            links = set(i.get("link") for i in b["items"])
            titles = set(i.get("title") for i in b["items"])
            for i in prev.get("items") or []:
                if i.get("link") in links or i.get("title") in titles:
                    continue
                i = dict(i, earlier=True)
                b["items"].append(i)
                links.add(i.get("link"))
                titles.add(i.get("title"))
    return new


def main():
    today = datetime.now(timezone.utc).astimezone(ZoneInfo("Europe/London")).date()
    os.makedirs("archive", exist_ok=True)
    path = "archive/%s.json" % today.isoformat()
    report = json.load(open("report.json", encoding="utf-8"))
    if os.path.exists(path):
        try:
            report = merge(json.load(open(path, encoding="utf-8")), report)
        except Exception as e:  # a damaged archive file is simply replaced
            print("Couldn't merge with today's archive:", type(e).__name__)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1, ensure_ascii=False)
    keep = (today - timedelta(days=14)).isoformat()
    dates = []
    for name in sorted(os.listdir("archive")):
        if name.endswith(".json") and name != "index.json":
            if name[:10] < keep:
                os.remove(os.path.join("archive", name))
            else:
                dates.append(name[:10])
    with open("archive/index.json", "w", encoding="utf-8") as f:
        json.dump({"dates": dates}, f)
    print("archive:", dates)


if __name__ == "__main__":
    main()

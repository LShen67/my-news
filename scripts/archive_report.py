"""Keep a copy of each UK day's last report in archive/YYYY-MM-DD.json (14 days), for the "Yesterday's news" link."""
import json
import os
import shutil
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

today = datetime.now(timezone.utc).astimezone(ZoneInfo("Europe/London")).date()
os.makedirs("archive", exist_ok=True)
shutil.copyfile("report.json", "archive/%s.json" % today.isoformat())
keep = (today - timedelta(days=14)).isoformat()
dates = []
for f in sorted(os.listdir("archive")):
    if f.endswith(".json") and f != "index.json":
        if f[:10] < keep:
            os.remove(os.path.join("archive", f))
        else:
            dates.append(f[:10])
with open("archive/index.json", "w", encoding="utf-8") as f:
    json.dump({"dates": dates}, f)
print("archive:", dates)

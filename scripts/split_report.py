#!/usr/bin/env python3
"""Private mode: keep the private sections out of the report anyone can read.

  python scripts/split_report.py join    after `vault.py unseal`: put report.json back together, so the build can
                                         use what the private boxes said last time
  python scripts/split_report.py split   before `vault.py seal`: move the private sections (and private dates) out
                                         of report.json into report.private.json, which is sealed with the rest

Does nothing without the PRIVATE_PASSPHRASE secret: report.json then holds everything, as it always did.
The page puts the two parts together again on a device that has been unlocked.
"""
import glob
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

PUBLIC, PRIVATE = "report.json", "report.private.json"
DAYS, DAY_FILES = "days/", "private/days/"    # past days' private part: one encrypted file a day, for "Yesterday's news"
KEEP_DAYS = 14                               # as archive_report.py
TOP = ("coming_up", "weather", "pictures", "brief")   # top-level parts that are private
STUB = ("name", "screen", "subtabs", "time_filter", "private")   # what a private section keeps in the public report


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save(path, data):
    with open(path, "w", encoding="utf-8") as f:
        if path == PUBLIC or path.startswith("archive/"):
            json.dump(data, f, indent=1, ensure_ascii=False)
        else:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))


def private_names():
    """The private sections' names without their numbers, which have changed over time (for older archived days)."""
    names = [s["name"] for s in load("report_config.json")["sections"] if s.get("private")]
    return set(re.sub(r"^\d+\.\s*", "", n) for n in names) | {"Sleep"}


def split_report(report, day=None):
    """(public part, private part). The public part keeps each private section's name and place, with no boxes."""
    names = private_names()
    priv = {"updated": report.get("updated"), "sections": {}, "top": {}}
    pub = dict(report)
    hidden = set()
    pub["sections"] = []
    for i, sec in enumerate(report.get("sections", [])):
        if sec.get("private") or re.sub(r"^\d+\.\s*", "", sec.get("name", "")) in names:
            sec = dict(sec, private=True)
            priv["sections"][str(i)] = sec
            hidden.update(b.get("name") for b in sec["blocks"])
            pub["sections"].append(dict({k: sec[k] for k in STUB if k in sec}, blocks=[]))
        else:
            pub["sections"].append(sec)
    for k in TOP:
        if k in pub:
            priv["top"][k] = pub.pop(k)
    kept = pub.get("kept") or []            # boxes showing earlier stories: private box names stay private
    priv["top"]["kept"] = [n for n in kept if n in hidden]
    pub["kept"] = [n for n in kept if n not in hidden]
    recap = pub.get("recap")
    if isinstance(recap, dict) and any(k.startswith("portfolio") for k in recap):   # the week's portfolio figure
        priv["top"]["recap"] = {k: v for k, v in recap.items() if k.startswith("portfolio")}
        pub["recap"] = {k: v for k, v in recap.items() if not k.startswith("portfolio")}
    pub["private"] = {"file": DAY_FILES + day + ".json.enc" if day else "private/report.enc"}
    return pub, priv


def uk_date(iso):
    return datetime.fromisoformat(iso).astimezone(ZoneInfo("Europe/London")).date().isoformat()


def join_report(pub, priv):
    """The whole report again, from its two parts."""
    out = dict(pub)
    out.pop("private", None)
    out["sections"] = [priv.get("sections", {}).get(str(i), sec) for i, sec in enumerate(pub.get("sections", []))]
    top = dict(priv.get("top") or {})
    out["kept"] = (out.get("kept") or []) + (top.pop("kept", None) or [])
    if top.get("recap") and isinstance(out.get("recap"), dict):
        out["recap"] = dict(out["recap"], **top.pop("recap"))
    top.pop("recap", None)
    out.update(top)
    return out


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if not os.environ.get("PRIVATE_PASSPHRASE", "").strip():
        print("Private mode is off: report.json holds everything.")
        return
    today = datetime.now(timezone.utc).astimezone(ZoneInfo("Europe/London")).date()
    if mode == "join":
        if os.path.exists(PUBLIC) and os.path.exists(PRIVATE):
            pub, priv = load(PUBLIC), load(PRIVATE)
            if "private" in pub:   # otherwise it is already whole
                save(PUBLIC, join_report(pub, priv))
                print("report.json put back together for this run.")
            last = uk_date(priv["updated"])
            if last < today.isoformat() and not os.path.exists(DAY_FILES + last + ".json.enc"):
                os.makedirs(DAYS, exist_ok=True)   # the first run of a new day: keep yesterday's private part
                save(DAYS + last + ".json", priv)
        return
    if mode == "split":
        pub, priv = split_report(load(PUBLIC))
        save(PUBLIC, pub)
        save(PRIVATE, priv)
        n = 0
        for path in sorted(glob.glob("archive/20*.json")):   # past days: the public part stays readable
            day, date = load(path), os.path.basename(path)[:10]
            if "private" in day:
                continue
            pub, priv = split_report(day, date)
            save(path, pub)
            if date < today.isoformat():   # a day from before private mode: its private part is sealed too
                os.makedirs(DAYS, exist_ok=True)
                save(DAYS + date + ".json", priv)
            n += 1
        for path in glob.glob(DAY_FILES + "20*.enc"):
            if os.path.basename(path)[:10] < (today - timedelta(days=KEEP_DAYS)).isoformat():
                os.remove(path)
        print("Split: %d private sections sealed; %d archived days trimmed to their public part." % (len(priv["sections"]), n))


if __name__ == "__main__":
    main()

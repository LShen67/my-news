#!/usr/bin/env python3
"""Collect the latest headlines from the RSS feeds in feeds.json into news.json."""
import html
import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "my-news/1.0 (personal headline reader)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def clean(text, limit=None):
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()
    if limit and len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0] + "…"
    return text


def source_name(url):
    return "BBC" if "bbc" in url else "Guardian" if "guardian" in url else url.split("/")[2]


def items(url):
    root = ET.fromstring(fetch(url))
    for it in root.iter("item"):
        title = clean(it.findtext("title"))
        link = (it.findtext("link") or "").strip()
        when = it.findtext("pubDate")
        try:
            dt = parsedate_to_datetime(when).astimezone(timezone.utc) if when else None
        except (TypeError, ValueError):
            dt = None
        if title and link:
            yield {"title": title, "link": link, "summary": clean(it.findtext("description"), 160),
                   "source": source_name(url), "time": dt.isoformat() if dt else None}


def main():
    cfg = json.load(open("feeds.json", encoding="utf-8"))
    now = datetime.now(timezone.utc)
    seen_links, seen_titles, out = set(), set(), []
    for sec in cfg["sections"]:
        cutoff = now - timedelta(hours=sec.get("max_age_hours", cfg.get("max_age_hours", 48)))
        found = []
        for url in sec["feeds"]:
            try:
                found.extend(items(url))
            except Exception as e:  # one broken feed shouldn't stop the rest
                print("Feed failed:", url, type(e).__name__)
        found = [f for f in found if not f["time"] or datetime.fromisoformat(f["time"]) >= cutoff]
        found.sort(key=lambda f: f["time"] or "", reverse=True)
        picked = []
        for f in found:
            key = f["link"].split("?")[0]
            tkey = f["title"].lower()
            if key in seen_links or tkey in seen_titles:
                continue  # same story already shown in an earlier section
            seen_links.add(key); seen_titles.add(tkey)
            picked.append(f)
            if len(picked) >= sec.get("per_section", cfg.get("per_section", 5)):
                break
        out.append({"name": sec["name"], "items": picked})
        print(sec["name"], len(picked))
    with open("news.json", "w", encoding="utf-8") as f:
        json.dump({"updated": now.isoformat(timespec="minutes"), "sections": out}, f, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()

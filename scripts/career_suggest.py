"""Once a week: suggest 1-2 new Career pieces you might keep (the "⭐ Suggested this week" box).

Candidates are the last 14 days of the Career feeds (the "New this week" box's feeds, with the same
filters), minus anything already a lesson or suggested before. Claude (or Gemini if Claude is
unavailable) picks the most useful one or two for a UK consumer-credit executive moving into a
C-suite or board role, and writes a one-line "why" and a Reflect question from the item's own text only.
Each link is checked before it's saved. In the app you tap Keep (it joins your lessons) or Dismiss.

Writes suggestions.json; runs on every build but does its work once per ISO week (up to 4 tries).
"""
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
import build_report as B  # noqa: E402  (feeds, filters and the honest user agent)

FILE = "suggestions.json"
AREAS = ["Get there", "First year", "Boardroom", "🎧 Podcasts"]
INSTRUCTIONS = (
    "You pick reading and listening for one person: a UK consumer-credit executive moving into a C-suite or board role. "
    "They like direct, short, practical material (bullets, clear advice) in the style of executive recruiter Deepali Vyas. "
    "From the numbered candidates, choose the 1 or 2 most useful for that person (fewer is fine; skip weak or off-topic ones). "
    "For each, write: why = one plain sentence of at most 20 words saying what the piece covers, using ONLY facts in its title and summary "
    "(no invented numbers, names or claims); check = one short Reflect question (at most 15 words) the person can ask themselves; "
    "area = one of: " + ", ".join(AREAS) + " (Get there = landing or being promoted into the role; First year = the first months, presence, influence; "
    "Boardroom = boards, governance, duties, regulators; 🎧 Podcasts = audio episodes). "
    'Answer with JSON only: {"picks": [{"n": <candidate number>, "area": "...", "why": "...", "check": "..."}]}'
)


def week_id(t):
    y, w, _ = t.isocalendar()
    return "%d-W%02d" % (y, w)


def load():
    try:
        return json.load(open(FILE, encoding="utf-8"))
    except Exception:
        return {}


def candidates(cfg, seen):
    sec = [s for s in cfg["sections"] if s.get("screen") == "board"][0]
    box = [b for b in sec["blocks"] if b["name"] == "🆕 New this week"][0]
    lessons = {st["link"] for b in sec["blocks"] for st in b.get("steps", [])}
    feed = dict(box, max_age_days=14, limit=40, max_per_source=6)
    items = B.block_feed(feed)["items"]
    return [i for i in items if i["link"] not in lessons and i["link"] not in seen]


def ask_model(text):
    import claude_backup
    if claude_backup.available():
        try:
            out = claude_backup._ask(INSTRUCTIONS, text)
            if out:
                return out, claude_backup.MODEL
        except Exception as e:
            print("Claude failed:", type(e).__name__, str(e)[:200])
    import summarise as S
    if S.KEY:
        for m in S.pick_models()[:3]:
            try:
                data = S.call("POST", "/models/%s:generateContent" % m, {
                    "systemInstruction": {"parts": [{"text": INSTRUCTIONS}]},
                    "contents": [{"role": "user", "parts": [{"text": text}]}],
                    "generationConfig": {"maxOutputTokens": 4096, "temperature": 0.2}}, timeout=90)
                out = "".join(p.get("text", "") for p in data["candidates"][0]["content"].get("parts", []))
                if out:
                    return out, m
            except Exception as e:  # 402 = the Gemini account needs billing; 429 = quota for now
                print("  %s failed: %s %s" % (m, type(e).__name__, getattr(e, "code", "")))
    import github_models
    if github_models.available():
        out, m = github_models.ask(INSTRUCTIONS, text)
        if out:
            return out, m
    return None, None


def link_ok(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": B.UA})
        with urllib.request.urlopen(req, timeout=25) as r:
            return 200 <= r.status < 400
    except Exception as e:
        print("  link check failed:", url, type(e).__name__)
        return False


def main():
    now = datetime.now(timezone.utc)
    wk = week_id(now)
    state = load()
    if state.get("week") == wk and (state.get("items") or state.get("tries", 0) >= 4) and "--force" not in sys.argv:
        print("Career suggestions: already done for", wk)
        return
    cfg = json.load(open("report_config.json", encoding="utf-8"))
    history = state.get("history", [])
    cands = candidates(cfg, set(history))[:25]
    tries = state.get("tries", 0) + 1 if state.get("week") == wk else 1
    out = {"week": wk, "made": now.isoformat(timespec="minutes"), "items": [], "history": history[-200:], "tries": tries}
    if not cands:
        print("Career suggestions: no new candidates")
        json.dump(out, open(FILE, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
        return
    text = "\n".join("%d. [%s] %s | %s | %s" % (k + 1, i["source"], i["title"], i.get("summary", "")[:300],
                                                  ("%d min" % i["mins"]) if i.get("mins") else "")
                     for k, i in enumerate(cands))
    answer, by = ask_model("Candidates:\n" + text)
    picks = []
    if answer:
        m = re.search(r"\{.*\}", answer, re.S)
        try:
            picks = json.loads(m.group(0)).get("picks", []) if m else []
        except ValueError:
            picks = []
    for p in picks[:2]:
        try:
            i = cands[int(p["n"]) - 1]
        except (KeyError, ValueError, IndexError, TypeError):
            continue
        area = p.get("area") if p.get("area") in AREAS else "Get there"
        why, check = str(p.get("why", "")).strip()[:180], str(p.get("check", "")).strip()[:140]
        if not why or not link_ok(i["link"]):
            continue
        pod = bool(i.get("pocketcasts")) or i["source"] in ("HBR IdeaCast", "Coaching for Leaders", "Inside the Strategy Room")
        item = {"title": i["title"], "link": i["link"], "source": i["source"], "kind": "Podcast" if pod else "Article",
                "why": why, "check": check, "area": area, "time": i.get("time")}
        if i.get("mins"):
            item["length"] = ("%d min" if pod else "~%d min read") % i["mins"]
        if i.get("pocketcasts"):
            item["pocketcasts"] = i["pocketcasts"]
        out["items"].append(item)
        out["history"].append(i["link"])
    out["by"] = by
    print("Career suggestions for %s by %s: %s" % (wk, by, [x["title"] for x in out["items"]] or "none"))
    json.dump(out, open(FILE, "w", encoding="utf-8"), indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()

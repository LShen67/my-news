#!/usr/bin/env python3
"""Write the daily "Today in 60 seconds" AI briefing for the report, using the Google Gemini API.

One request a day (all of today's headlines at once), so it stays well inside the free quota.
Needs the GEMINI_API_KEY repository secret (from Google AI Studio); Claude is the backup if the
ANTHROPIC_API_KEY secret has credit. The briefing is based only on the headlines collected.
Saved to briefing.json so the hourly rebuilds keep showing it all day.
Set the optional GEMINI_MODEL variable to pin a model; otherwise the newest Flash model is used.
"""
import html
import json
import os
import re
import time
import urllib.error
import urllib.request

import claude_backup
import github_models

API = "https://generativelanguage.googleapis.com/v1beta"
KEY = os.environ.get("GEMINI_API_KEY", "")
INSTRUCTIONS = (
    "You write very short news briefings for a busy reader in London who works in UK consumer "
    "lending. You are given the headlines (and sometimes a snippet) collected for one topic. "
    "Write 2 to 4 bullet points, each one plain sentence of at most 30 words, covering what "
    "matters most and, where it's clear, why it matters. Use only the information given: do not "
    "add facts, numbers or context that aren't in the headlines. If the headlines are thin or "
    "unrelated, say so in one bullet. Plain text only: start each bullet with '- ', no headings, "
    "no bold, no introduction."
)


def call(method, path, body=None, timeout=45):
    req = urllib.request.Request(API + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"x-goog-api-key": KEY, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def pick_models():
    """Flash models that support generateContent, newest first (GEMINI_MODEL, if set, goes first)."""
    pinned = [os.environ["GEMINI_MODEL"]] if os.environ.get("GEMINI_MODEL") else []
    names, token = [], None
    while True:
        page = call("GET", "/models?pageSize=100" + ("&pageToken=" + token if token else ""))
        for m in page.get("models", []):
            name = m["name"].split("/")[-1]
            if ("generateContent" in m.get("supportedGenerationMethods", [])
                    and re.fullmatch(r"gemini-\d+(\.\d+)?-flash(-lite)?", name)):
                names.append(name)
        token = page.get("nextPageToken")
        if not token:
            break
    names.sort(key=lambda n: tuple(int(x) for x in re.search(r"\d+(?:\.\d+)?", n).group().split(".")), reverse=True)
    flash = [n for n in names if not n.endswith("-lite")]
    lite = [n for n in names if n.endswith("-lite")]  # lighter models: often less busy, used as a fallback
    return pinned + [n for n in flash[:3] + lite[:2] + flash[3:] + lite[2:] if n not in pinned]


def headline_lines(items):
    lines = []
    for i in items:
        line = "- %s%s (%s)" % ("[%s] " % i["tag"] if i.get("tag") else "", i["title"], i.get("source", ""))
        if i.get("summary"):
            line += ": " + i["summary"]
        lines.append(line)
    return lines


def briefing(model, topic, items):
    lines = []
    for i in items:
        line = "- %s%s (%s)" % ("[%s] " % i["tag"] if i.get("tag") else "", i["title"], i.get("source", ""))
        if i.get("summary"):
            line += ": " + i["summary"]
        lines.append(line)
    data = call("POST", "/models/%s:generateContent" % model, {
        "systemInstruction": {"parts": [{"text": INSTRUCTIONS}]},
        "contents": [{"role": "user", "parts": [{"text": "Topic: %s\n\nHeadlines:\n%s" % (topic, "\n".join(lines))}]}],
        "generationConfig": {"maxOutputTokens": 2048, "temperature": 0.3},
    })
    cands = data.get("candidates") or []
    if not cands:
        return None  # blocked or empty
    text = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []))
    bullets = [l.strip()[2:].strip() for l in text.splitlines() if l.strip()[:2] in ("- ", "* ")]
    return bullets or None


def top_headlines(report, n=5):
    """No AI available: the day's top headlines, ranked by how many outlets carried each story (report order breaks ties)."""
    items = []
    for sec in report["sections"]:
        if sec.get("screen"):
            continue
        for b in sec["blocks"]:
            if b.get("type") in ("feed", "search", "companies"):
                items += [i for i in b.get("items") or [] if i.get("title")]
    items.sort(key=lambda i: (-(i.get("outlets") or 1), 0 if i.get("new") else 1))
    out, seen = [], set()
    for i in items:
        if i["title"] in seen:
            continue
        seen.add(i["title"])
        out.append("%s (%s)" % (i["title"], i["source"]) if i.get("source") else i["title"])
        if len(out) >= n:
            break
    return out


def summarise(models, topic, items, fn=None):
    """Try each model in turn; retry briefly when Google is busy (429/503) or slow."""
    fn = fn or briefing
    for model in models:
        for attempt in range(2):
            try:
                return model, fn(model, topic, items)
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 503, 504):
                    print("  %s busy (%d), attempt %d" % (model, e.code, attempt + 1))
                    time.sleep(5 * (attempt + 1))
                    continue
                print("  %s error %d: %s" % (model, e.code, e.read()[:200]))
                break  # other errors: try the next model
            except Exception as e:  # timeouts, network problems
                print("  %s failed: %s" % (model, type(e).__name__))
                time.sleep(5 * (attempt + 1))
    return None, None



def with_backup(state, gemini_fn, claude_fn):
    """Use Gemini while it works; after it fails (busy, out of quota), switch to Claude for the rest of the run."""
    if not state["gemini_dead"]:
        model, result = gemini_fn()
        if model:
            state["fails"] = 0
            return model, result
        state["fails"] += 1
        if state["fails"] >= 2:
            state["gemini_dead"] = True
            print("  Gemini keeps failing; switching to Claude" if claude_backup.available() else "  Gemini keeps failing")
    if claude_backup.available():
        try:
            return claude_backup.MODEL, claude_fn()
        except Exception as e:
            print("  Claude failed:", type(e).__name__, str(e)[:200])
    return None, None


DAILY_INSTRUCTIONS = (
    "You write a 60-second morning briefing for a busy reader in London who works in UK consumer lending "
    "(and follows AI, Westminster local news, Formula 1 and Fulham). You are given today's headlines, grouped by "
    "topic. Write exactly 5 bullet points: the most important or useful things today, most important first, "
    "each one plain sentence of at most 28 words, ending with the outlet in brackets, e.g. (FCA). Prefer news that "
    "matters for consumer credit, regulation and AI; include at most one hobby item. Use only the information "
    "given: do not add facts or numbers that aren't in the headlines. Plain text only: start each bullet with '- '."
)


def daily_text(report):
    lines = []
    for sec in report["sections"]:
        if sec.get("screen"):  # the C-suite reading list is not news
            continue
        for b in sec["blocks"]:
            its = [i for i in (b.get("items") or []) if i.get("title")]
            if not its:
                continue
            lines.append("\n[%s / %s]" % (sec["name"], b["name"]))
            lines += headline_lines(its)
    return "\n".join(lines)


def daily_gemini(model, _topic, text):
    data = call("POST", "/models/%s:generateContent" % model, {
        "systemInstruction": {"parts": [{"text": DAILY_INSTRUCTIONS}]},
        "contents": [{"role": "user", "parts": [{"text": "Today's headlines:\n" + text}]}],
        # newer models "think" before answering and that counts towards the limit, so leave plenty of room
        "generationConfig": {"maxOutputTokens": 8192, "temperature": 0.3},
    }, timeout=120)  # one long answer: give it time
    cands = data.get("candidates") or []
    if not cands:
        return None
    out = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []))
    bullets = [l.strip()[2:].strip() for l in out.splitlines() if l.strip()[:2] in ("- ", "* ")]
    bullets = [b for b in bullets if b.rstrip().endswith((")", ").", ")."))]  # drop a bullet that was cut off
    if cands[0].get("finishReason") == "MAX_TOKENS":
        print("  briefing hit the length limit; keeping %d complete bullets" % len(bullets))
    return bullets[:5] or None


ARTICLE_INSTRUCTIONS = (
    "Summarise one news story for a busy reader in London who works in UK consumer lending. "
    "Write 2 or 3 bullet points, each one plain sentence of at most 30 words: what happened, "
    "the key numbers or names, and why it matters if that is clear. Use only the article text "
    "or search results you are given; do not guess. If you cannot find the story, reply with "
    "exactly: NOT FOUND. Plain text only: start each bullet with '- ', no headings, no bold."
)
CACHE = "summaries_cache.json"
MAX_NEW = 60  # most new story summaries per run


def article_text(url):
    """Readable paragraphs from a publisher's page (direct links only), or ''."""
    if "news.google.com" in url:
        return ""
    req = urllib.request.Request(url, headers={"User-Agent": "my-news/1.0 (personal report)"})
    try:
        page = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
    except Exception:
        return ""
    paras = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", p))).strip()
             for p in re.findall(r"(?s)<p[^>]*>(.*?)</p>", page)]
    text = " ".join(p for p in paras if len(p) > 40)
    return text[:8000]


def article_summary(model, _title, item):
    """Summarise one story: from its page when we can read it, otherwise via Google Search grounding."""
    text = article_text(item["link"])
    if text:
        body = {"contents": [{"role": "user", "parts": [{"text": "Headline: %s\nSource: %s\n\nArticle text:\n%s"
                                                          % (item["title"], item.get("source", ""), text)}]}]}
    else:
        body = {"contents": [{"role": "user", "parts": [{"text":
                    "Find this news story with Google Search and summarise it.\nHeadline: %s\nSource: %s\nPublished: %s"
                    % (item["title"], item.get("source", ""), (item.get("time") or "")[:10])}]}],
                "tools": [{"google_search": {}}]}
    body["systemInstruction"] = {"parts": [{"text": ARTICLE_INSTRUCTIONS}]}
    body["generationConfig"] = {"maxOutputTokens": 2048, "temperature": 0.2}
    data = call("POST", "/models/%s:generateContent" % model, body)
    cands = data.get("candidates") or []
    if not cands:
        return None
    out = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []))
    if "NOT FOUND" in out:
        return None
    bullets = [l.strip()[2:].strip() for l in out.splitlines() if l.strip()[:2] in ("- ", "* ")]
    return {"bullets": bullets, "via": "article" if text else "search"} if bullets else None


def setup():
    """Pick a Gemini model that answers now; otherwise plan to use Claude. Returns (state, models) or None."""
    state = {"gemini_dead": True, "fails": 0}
    models = []
    if KEY:
        try:
            models = pick_models()
            print("Gemini models to try:", ", ".join(models[:4]))
        except Exception as e:
            print("Couldn't list Gemini models:", getattr(e, "code", type(e).__name__))
        for m in models:  # find one model that answers right now, then use only that one
            try:
                call("POST", "/models/%s:generateContent" % m,
                     {"contents": [{"role": "user", "parts": [{"text": "Reply OK"}]}],
                      "generationConfig": {"maxOutputTokens": 50}})
                models = [m]
                state["gemini_dead"] = False
                print("Using", m)
                break
            except Exception as e:
                print("  %s not available now (%s)" % (m, getattr(e, "code", type(e).__name__)))
    if state["gemini_dead"]:
        if claude_backup.available():
            print("Gemini unavailable; using Claude (%s)" % claude_backup.MODEL)
        elif github_models.available():
            print("Gemini and Claude unavailable; using GitHub Models")
        else:
            print("No Gemini model is answering, no Claude key and no GitHub token.")
            return None
    return state, models


def story_summary(state, models, item):
    """One story's summary (Gemini, or Claude as backup). Returns (model, result)."""
    model, result = with_backup(
        state,
        lambda: summarise(models, item["title"], item, fn=article_summary),
        lambda: claude_backup.article(ARTICLE_INSTRUCTIONS, item, article_text(item["link"])))
    if not result and github_models.available():
        text = article_text(item["link"])
        if text:
            out, gh_model = github_models.ask(ARTICLE_INSTRUCTIONS, "Headline: %s\nSource: %s\n\nArticle text:\n%s"
                                              % (item["title"], item.get("source", ""), text))
            bl = claude_backup.bullets_from(out)
            if bl:
                model, result = gh_model, {"bullets": bl, "via": "article"}
    if result:
        result["by"] = model
    return model, result


def main():
    # Story summaries are made on demand (see summarise_one.py); set AUTO_STORY_SUMMARIES=1 to make them all daily.
    auto_stories = os.environ.get("AUTO_STORY_SUMMARIES") == "1"
    report = json.load(open("report.json", encoding="utf-8"))
    used = set()
    # One "Today in 60 seconds" briefing from all of today's headlines (one request instead of one per box)
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    text = daily_text(report)
    bullets, model, failed = None, None, False
    if KEY:
        try:
            models = pick_models()[:5]
            print("Gemini models to try:", ", ".join(models))
            # The newest models are often the busiest: try each once and move on quickly when one is busy
            for m in models:
                try:
                    bullets = daily_gemini(m, "today", text)
                    if bullets:
                        model = m
                        break
                except urllib.error.HTTPError as e:
                    print("  %s not available (%d)" % (m, e.code))
                    time.sleep(5)
                except Exception as e:
                    print("  %s failed: %s" % (m, type(e).__name__))
        except Exception as e:
            print("Gemini briefing failed:", type(e).__name__)
    if not bullets and claude_backup.available():
        try:
            bullets = claude_backup.bullets_from(claude_backup._ask(DAILY_INSTRUCTIONS, "Today's headlines:\n" + text))
            model = claude_backup.MODEL if bullets else None
        except Exception as e:
            print("Claude briefing failed:", type(e).__name__, str(e)[:200])
    if not bullets and github_models.available():
        out, gh_model = github_models.ask(DAILY_INSTRUCTIONS, "Today's headlines:\n" + text)
        bullets = claude_backup.bullets_from(out)
        model = gh_model if bullets else None
    if not bullets:  # no AI service worked: the day's top headlines instead, and a later run retries the AI
        bullets = top_headlines(report)
        model = "headlines"
        failed = bool(bullets)
        if bullets:
            print("AI unavailable: top-headlines briefing (a later run will try the AI again)")
    if bullets:
        today = datetime.now(timezone.utc).astimezone(ZoneInfo("Europe/London")).date().isoformat()
        bf = {"date": today, "bullets": bullets[:5], "by": model, "made": report["updated"]}
        with open("briefing.json", "w", encoding="utf-8") as f:
            json.dump(bf, f, indent=1, ensure_ascii=False)
        report["briefing"] = bf
        if model != "headlines":
            used.add(model)
            print("Daily briefing:", len(bullets), "bullets (%s)" % model)
    else:
        print("No daily briefing this run (AI services unavailable); a later run will try again")
        failed = True
    state, models, can_call = {"gemini_dead": True, "fails": 0}, [], False  # story summaries stay on demand

    # Per-story summaries, cached by link so each story is only summarised once
    cache = json.load(open(CACHE, encoding="utf-8")) if os.path.exists(CACHE) else {}
    done = new = 0
    for sec in report["sections"]:
        for b in sec["blocks"]:
            if b.get("type") not in ("feed", "search", "companies"):
                continue
            for item in b.get("items") or []:
                key = item["link"]
                if auto_stories and can_call and key not in cache and new < MAX_NEW:
                    gemini_before = not state["gemini_dead"]
                    model, result = story_summary(state, models, item)
                    if model:  # only remember real answers, so busy days are retried tomorrow
                        cache[key] = {"result": result, "date": report["updated"][:10]}
                        used.add(model)
                        new += 1
                    if gemini_before:
                        time.sleep(7)  # stay well inside Gemini's free-tier per-minute limits
                res = cache.get(key, {}).get("result")
                if res:
                    item["ai"] = res["bullets"]
                    item["ai_via"] = res["via"]
                    item["ai_by"] = res.get("by", "")
                    done += 1
    keep = set(i["link"] for sec in report["sections"] for b in sec["blocks"] for i in (b.get("items") or []) if "link" in i)
    cache = {k: v for k, v in cache.items() if k in keep}  # forget stories no longer shown
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=1, ensure_ascii=False)
    print("Story summaries: %d shown, %d newly made" % (done, new))
    report["_briefing_failed"] = failed
    report["ai_model"] = ", ".join(sorted(used))
    failed = report.pop("_briefing_failed", False)
    with open("report.json", "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1, ensure_ascii=False)
    return failed


if __name__ == "__main__":
    try:
        failed = main()
    except Exception as e:  # never stop the report being published
        print("AI summaries skipped:", type(e).__name__, e)
        failed = True
    # exit code 3 tells the workflow to try the briefing again on a later run
    raise SystemExit(3 if failed else 0)

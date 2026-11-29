#!/usr/bin/env python3
"""Add a short AI summary to each news box in report.json, using the Google Gemini API.

Needs the GEMINI_API_KEY repository secret (from Google AI Studio). Without it, the report
is left as is. The summary is based only on the headlines and snippets collected for that box.
Set the optional GEMINI_MODEL variable to pin a model; otherwise the newest Flash model is used.
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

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


def call(method, path, body=None):
    req = urllib.request.Request(API + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"x-goog-api-key": KEY, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=90) as r:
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
                    and re.fullmatch(r"gemini-\d+(\.\d+)?-flash", name)):
                names.append(name)
        token = page.get("nextPageToken")
        if not token:
            break
    names.sort(key=lambda n: tuple(int(x) for x in re.search(r"\d+(?:\.\d+)?", n).group().split(".")), reverse=True)
    return pinned + [n for n in names if n not in pinned]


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


def summarise(models, topic, items):
    """Try each model in turn; retry briefly when Google is busy (429/503) or slow."""
    for model in models:
        for attempt in range(3):
            try:
                return model, briefing(model, topic, items)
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


def main():
    if not KEY:
        print("No GEMINI_API_KEY secret set; skipping AI summaries.")
        return
    models = pick_models()
    print("Models to try:", ", ".join(models[:4]))
    report = json.load(open("report.json", encoding="utf-8"))
    used = set()
    for sec in report["sections"]:
        for b in sec["blocks"]:
            items = b.get("items") or []
            if b.get("type") in ("feed", "search", "companies") and items:
                model, bullets = summarise(models, b["name"], items)
                if bullets:
                    b["ai_summary"] = bullets
                    used.add(model)
                    models = [model] + [m for m in models if m != model]  # stick with what works
                print(b["name"], "->", len(bullets or []), "bullets", "(%s)" % model if model else "")
    report["ai_model"] = ", ".join(sorted(used))
    with open("report.json", "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # never stop the report being published
        print("AI summaries skipped:", type(e).__name__, e)

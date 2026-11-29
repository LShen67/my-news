#!/usr/bin/env python3
"""Add a short AI summary to each news box in report.json, using the Google Gemini API.

Needs the GEMINI_API_KEY repository secret (from Google AI Studio). Without it, the report
is left as is. The summary is based only on the headlines and snippets collected for that box.
Set the optional GEMINI_MODEL variable to pin a model; otherwise the newest Flash model is used.
"""
import json
import os
import re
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


def pick_model():
    """Newest stable Flash model that supports generateContent (unless GEMINI_MODEL is set)."""
    if os.environ.get("GEMINI_MODEL"):
        return os.environ["GEMINI_MODEL"]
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
    if not names:
        raise SystemExit("No Gemini Flash model found for this key.")
    return max(names, key=lambda n: tuple(int(x) for x in re.search(r"\d+(?:\.\d+)?", n).group().split(".")))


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


def main():
    if not KEY:
        print("No GEMINI_API_KEY secret set; skipping AI summaries.")
        return
    model = pick_model()
    print("Using", model)
    report = json.load(open("report.json", encoding="utf-8"))
    for sec in report["sections"]:
        for b in sec["blocks"]:
            items = b.get("items") or []
            if b.get("type") in ("feed", "search", "companies") and items:
                try:
                    b["ai_summary"] = briefing(model, b["name"], items)
                except urllib.error.HTTPError as e:
                    print("Gemini error on", b["name"], e.code, e.read()[:200])
                except urllib.error.URLError as e:
                    print("Network error on", b["name"], e.reason)
                print(b["name"], "->", len(b.get("ai_summary") or []), "bullets")
    report["ai_model"] = model
    with open("report.json", "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()

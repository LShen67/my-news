#!/usr/bin/env python3
"""Add a short AI summary to each news box in report.json, using the Claude API.

Needs the ANTHROPIC_API_KEY repository secret. Without it, the report is left as is.
The summary is based only on the headlines and snippets collected for that box.
"""
import json
import os
import sys

import anthropic

MODEL = "claude-opus-5-5"
SYSTEM = (
    "You write very short news briefings for a busy reader in London who works in UK consumer "
    "lending. You are given the headlines (and sometimes a snippet) collected for one topic. "
    "Write 2 to 4 bullet points, each one plain sentence of at most 30 words, covering what "
    "matters most and, where it's clear, why it matters. Use only the information given: do not "
    "add facts, numbers or context that aren't in the headlines. If the headlines are thin or "
    "unrelated, say so in one bullet. Plain text only: start each bullet with '- ', no headings, "
    "no bold, no introduction."
)


def briefing(client, topic, items):
    lines = []
    for i in items:
        line = "- %s (%s)" % (i["title"], i.get("source", ""))
        if i.get("tag"):
            line = "- [%s] %s (%s)" % (i["tag"], i["title"], i.get("source", ""))
        if i.get("summary"):
            line += ": " + i["summary"]
        lines.append(line)
    response = client.beta.messages.create(
        model=MODEL,
        max_tokens=4000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # if the model declines, the API retries on a fallback model
        output_config={"effort": "low"},
        system=SYSTEM,
        messages=[{"role": "user", "content": "Topic: %s\n\nHeadlines:\n%s" % (topic, "\n".join(lines))}],
    )
    if response.stop_reason == "refusal":
        return None
    text = "".join(b.text for b in response.content if b.type == "text")
    bullets = [l.strip()[2:].strip() for l in text.splitlines() if l.strip().startswith("- ")]
    return bullets or None


def main():
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("No ANTHROPIC_API_KEY secret set; skipping AI summaries.")
        return
    client = anthropic.Anthropic()
    report = json.load(open("report.json", encoding="utf-8"))
    for sec in report["sections"]:
        for b in sec["blocks"]:
            items = b.get("items") or []
            if b.get("type") in ("feed", "search", "companies") and items:
                try:
                    b["ai_summary"] = briefing(client, b["name"], items)
                except anthropic.RateLimitError:
                    print("Rate limited on", b["name"])
                except anthropic.APIStatusError as e:
                    print("API error on", b["name"], e.status_code, e.message)
                except anthropic.APIConnectionError:
                    print("Network error on", b["name"])
                print(b["name"], "->", len(b.get("ai_summary") or []), "bullets")
    with open("report.json", "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    sys.exit(main())

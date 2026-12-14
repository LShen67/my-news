#!/usr/bin/env python3
"""Summarise one story on request.

Triggered when the repository owner opens a GitHub issue from the report's "AI summary" button.
Finds the story by its link, writes the summary into summaries_cache.json and report.json,
replies on the issue with the summary and closes it.
"""
import json
import os
import re
import urllib.request

import summarise as S

REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GITHUB_TOKEN"]
EVENT = json.load(open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8"))


def github(method, path, body=None):
    req = urllib.request.Request("https://api.github.com/repos/%s%s" % (REPO, path), method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bearer " + TOKEN, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def reply(text, close=True):
    n = EVENT["issue"]["number"]
    github("POST", "/issues/%d/comments" % n, {"body": text})
    if close:
        github("PATCH", "/issues/%d" % n, {"state": "closed", "state_reason": "completed"})


def main():
    body = EVENT["issue"].get("body") or ""
    m = re.search(r"https?://\S+", body)
    if not m:
        reply("I couldn't find a story link in this request.")
        return
    link = m.group(0).strip()
    report = json.load(open("report.json", encoding="utf-8"))
    item = next((i for sec in report["sections"] for b in sec["blocks"] for i in (b.get("items") or [])
                 if i.get("link") == link), None)
    if item is None:
        title = re.sub(r"^Summarise:\s*", "", EVENT["issue"]["title"]).strip()
        item = {"title": title, "link": link, "source": ""}

    cache = json.load(open(S.CACHE, encoding="utf-8")) if os.path.exists(S.CACHE) else {}
    result = (cache.get(link) or {}).get("result")
    if not result:
        ready = S.setup()
        if ready is None:
            reply("Sorry, no AI service is available right now. Reopen this issue later to try again.", close=False)
            return
        model, result = S.story_summary(ready[0], ready[1], item)
        if not model:
            reply("Sorry, the AI services didn't answer. Reopen this issue later to try again.", close=False)
            return
        cache[link] = {"result": result, "date": report["updated"][:10]}
        with open(S.CACHE, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=1, ensure_ascii=False)

    if not result:
        reply("The AI couldn't find or read this story, so there's no summary.\n\n%s" % link)
        return
    item["ai"], item["ai_via"], item["ai_by"] = result["bullets"], result["via"], result.get("by", "")
    with open("report.json", "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1, ensure_ascii=False)
    by = result.get("by", "")
    who = "Claude" if "claude" in by else "Gemini" if "gemini" in by else ("%s (GitHub Models)" % by.split("/")[-1]) if by else "AI"
    reply("**%s**\n\n%s\n\n_AI summary by %s, %s. Check the article before relying on it._\n\n%s\n\nIt will also show on the report in a minute or two."
          % (item["title"], "\n".join("- " + b for b in result["bullets"]), who,
             "from the article" if result["via"] == "article" else "from a web search for this story", link))


if __name__ == "__main__":
    main()

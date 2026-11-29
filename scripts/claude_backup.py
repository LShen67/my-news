"""Claude API backup for the AI summaries, used when Gemini is unavailable or out of quota.

Needs the ANTHROPIC_API_KEY repository secret; without it, available() is False.
"""
import os

MODEL = "claude-opus-5-5"
_client = None


def available():
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def _get_client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic()
    return _client


def _ask(system, user_text, search=False):
    """One request with refusal fallback; optional web search for stories we can't open."""
    params = dict(
        model=MODEL,
        max_tokens=4000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # if the model declines, the API retries on a fallback model
        output_config={"effort": "low"},
        system=system,
    )
    if search:
        params["tools"] = [{"type": "web_search_20260209", "name": "web_search", "max_uses": 2}]
    messages = [{"role": "user", "content": user_text}]
    for _ in range(3):  # a server-tool turn can pause; continue it
        response = _get_client().beta.messages.create(messages=messages, **params)
        if response.stop_reason != "pause_turn":
            break
        messages = messages + [{"role": "assistant", "content": response.content}]
    if response.stop_reason == "refusal":
        return None
    return "".join(b.text for b in response.content if b.type == "text")


def bullets_from(text):
    if not text or "NOT FOUND" in text:
        return None
    out = [l.strip()[2:].strip() for l in text.splitlines() if l.strip()[:2] in ("- ", "* ")]
    return out or None


def briefing(system, topic, lines):
    return bullets_from(_ask(system, "Topic: %s\n\nHeadlines:\n%s" % (topic, "\n".join(lines))))


def article(system, item, text):
    if text:
        prompt = "Headline: %s\nSource: %s\n\nArticle text:\n%s" % (item["title"], item.get("source", ""), text)
        b = bullets_from(_ask(system, prompt))
        return {"bullets": b, "via": "article"} if b else None
    prompt = ("Find this news story with web search and summarise it.\nHeadline: %s\nSource: %s\nPublished: %s"
              % (item["title"], item.get("source", ""), (item.get("time") or "")[:10]))
    b = bullets_from(_ask(system, prompt, search=True))
    return {"bullets": b, "via": "search"} if b else None

"""Free AI through GitHub Models, used when Gemini and Claude are unavailable.

GitHub gives personal accounts a free, rate-limited inference tier. Inside GitHub Actions the
workflow's own GITHUB_TOKEN works once the workflow asks for the `models: read` permission,
so there is no key to store and nothing to pay.
https://docs.github.com/en/github-models/use-github-models/prototyping-with-ai-models
"""
import json
import os
import time
import urllib.error
import urllib.request

ENDPOINT = "https://models.github.ai/inference/chat/completions"
CATALOG = "https://models.github.ai/catalog/models"
PREFER = ["openai/gpt-4.1-mini", "openai/gpt-4o-mini", "openai/gpt-4.1-nano", "meta/", "mistral-ai/"]
_models = None


def available():
    return bool(os.environ.get("GITHUB_TOKEN"))


def _headers():
    return {"Authorization": "Bearer " + os.environ.get("GITHUB_TOKEN", ""),
            "Accept": "application/vnd.github+json", "Content-Type": "application/json"}


def _read_json(r, what):
    raw = r.read()
    try:
        return json.loads(raw)
    except ValueError:
        print("  GitHub Models %s: HTTP %s %s, body %r" % (what, getattr(r, "status", "?"), r.headers.get("Content-Type"), raw[:300]))
        return None


def pick_models():
    """Model ids to try, best-known small models first (from the live catalog, so renames don't break us)."""
    global _models
    if _models is not None:
        return _models
    ids = []
    try:
        req = urllib.request.Request(CATALOG, headers=_headers())
        with urllib.request.urlopen(req, timeout=30) as r:
            ids = [m.get("id", "") for m in _read_json(r, "catalog") or []]
    except Exception as e:
        print("  GitHub Models catalog failed: %s %s" % (type(e).__name__, getattr(e, "code", "")))
    out = [p for p in PREFER if not p.endswith("/") and (not ids or p in ids)]
    for p in PREFER:  # a publisher prefix like "meta/": their first small instruct model in the catalog
        if p.endswith("/"):
            out += [i for i in ids if i.startswith(p) and ("mini" in i or "8b" in i.lower() or "small" in i.lower())][:1]
    _models = out[:4] or ["openai/gpt-4.1-mini"]
    return _models


def ask(system, user_text, max_tokens=2048):
    """One answer as (text, model_id), or (None, None). Tries each model; waits once per model on a rate limit."""
    if not available():
        return None, None
    for model in pick_models():
        for attempt in range(2):
            body = {"model": model, "temperature": 0.3, "max_tokens": max_tokens,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user_text}]}
            req = urllib.request.Request(ENDPOINT, data=json.dumps(body).encode(), method="POST", headers=_headers())
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    data = _read_json(r, model) or {}
                out = (data.get("choices") or [{}])[0].get("message", {}).get("content")
                if out:
                    return out, model
                break
            except urllib.error.HTTPError as e:
                print("  GitHub Models %s error %d: %s" % (model, e.code, e.read()[:160]))
                if e.code == 429 and attempt == 0:
                    time.sleep(20)
                    continue
                break  # 401/403: no models permission; 404: renamed model; try the next
            except Exception as e:
                print("  GitHub Models %s failed: %s" % (model, type(e).__name__))
                break
    return None, None

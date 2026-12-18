#!/usr/bin/env python3
"""Build report.json for the consumer credit market report from report_config.json.

Sources: publishers' RSS feeds (FCA, BBC Sport), Google News search RSS, the Bank of
England OIS spot curve (1.5-year rate) and the Family board's Land Registry sales file.
"""
import base64
import gzip
import html
import io
import json
import math
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

UA = "my-news/1.0 (personal report)"
NOW = datetime.now(timezone.utc)


def fetch(url, timeout=40, headers=None):
    req = urllib.request.Request(url, headers=dict({"User-Agent": UA}, **(headers or {})))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def clean(text, limit=None):
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()
    if limit and len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0] + "…"
    return text


def parse_date(text):
    """RSS dates: the standard 'Fri, 27 Nov 2026 09:34:00 GMT', the FCA's 'Friday, November 27, 2026 - 09:34' (UK time),
    or McKinsey's date only, 'Mon, 07 Dec 2026' (taken as midday UTC)."""
    text = (text or "").strip()
    try:
        return parsedate_to_datetime(text).astimezone(timezone.utc)
    except Exception:
        pass
    try:
        from zoneinfo import ZoneInfo
        local = datetime.strptime(text, "%A, %B %d, %Y - %H:%M").replace(tzinfo=ZoneInfo("Europe/London"))
        return local.astimezone(timezone.utc)
    except Exception:
        pass
    try:
        return datetime.strptime(text, "%a, %d %b %Y").replace(hour=12, tzinfo=timezone.utc)
    except Exception:
        return None


def rss(url):
    root = ET.fromstring(fetch(url))
    channel = clean(root.findtext("channel/title") or "")
    out = []
    for it in root.iter("item"):
        title = clean(it.findtext("title"))
        link = (it.findtext("link") or "").strip()
        src = it.find("source")
        source = clean(src.text) if src is not None and src.text else source_name(url, channel)
        if source and title.endswith(" - " + source):
            title = title[: -len(source) - 3]
        if source and title.lower().startswith(source.lower() + ":"):  # e.g. "The Elite Edge: ..." from The Elite Edge
            title = title[len(source) + 1:].strip()
        dt = parse_date(it.findtext("pubDate"))
        if title and link:
            item = {"title": title, "link": link, "source": source,
                    "summary": clean(it.findtext("description"), 180) if "news.google" not in url else "",
                    "time": dt.isoformat() if dt else None}
            mins = item_minutes(it)
            if mins:
                item["mins"] = mins
            out.append(item)
    return out


def item_minutes(it):
    """Minutes to listen (a podcast's itunes:duration) or to read (full text in the feed, at 230 words a minute)."""
    d = (it.findtext("{http://www.itunes.com/dtds/podcast-1.0.dtd}duration") or "").strip()
    if d:
        try:
            parts = [int(float(x)) for x in d.split(":")]
            secs = parts[0] if len(parts) == 1 else sum(v * 60 ** (len(parts) - 1 - k) for k, v in enumerate(parts))
            return max(1, round(secs / 60))
        except ValueError:
            pass
    body = it.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or ""
    words = len(re.sub(r"<[^>]+>", " ", body).split())
    return max(1, math.ceil(words / 230)) if words >= 150 else None


NAMES = {"bbc.co.uk/sport": "BBC Sport", "bbci.co.uk/sport": "BBC Sport", "bbci.co.uk/news": "BBC News",
         "fca.org.uk": "FCA", "bankofengland": "Bank of England", "moneysavingexpert": "MoneySavingExpert",
         "autosport": "Autosport", "motorsport.com": "Motorsport.com", "theguardian": "The Guardian",
         "skysports": "Sky Sports", "mylondon": "MyLondon", "standard.co.uk": "Evening Standard",
         "nottinghampost": "Nottingham Post", "landlordtoday": "Landlord Today", "propertyindustryeye": "Property Industry Eye", "football.london": "football.london",
         "FRCH6787238462": "In Depth", "captivate.fm/secondincommand": "Second in Command", "FS9665566819": "Fintech Insider"}


def source_name(url, channel=""):
    for k, v in NAMES.items():
        if k in url:
            return v
    return channel[:40]


# Google News searches are cached for a few hours (the report refreshes hourly) so Google is asked far less often,
# and when Google refuses, the last saved results (up to 2 days old) are used instead of an empty box.
GOOGLE_CACHE_FILE = "google_cache.json"
GOOGLE_FRESH_HOURS = 3
GOOGLE_KEEP_HOURS = 48
try:
    GCACHE = json.load(open(GOOGLE_CACHE_FILE, encoding="utf-8"))
except Exception:
    GCACHE = {}
GOOGLE_FAILS = 0     # failures in a row this run; after 3, stop asking Google until the next run
FETCH_FAILS = [0]    # all failed fetches this run (used to keep the last good stories for a box)


def google(q, days=None):
    global GOOGLE_FAILS
    key = "%s|%s" % (q, days)
    hit = GCACHE.get(key)
    age = (NOW - datetime.fromisoformat(hit["at"])).total_seconds() / 3600 if hit else None
    if hit and age < GOOGLE_FRESH_HOURS:
        return [dict(i) for i in hit["items"]]
    if GOOGLE_FAILS >= 3:  # Google is refusing this run: don't keep knocking
        FETCH_FAILS[0] += 1
        if hit and age < GOOGLE_KEEP_HOURS:
            return [dict(i) for i in hit["items"]]
        raise RuntimeError("Google News unavailable this run")
    time.sleep(2)  # be gentle with Google News
    full = "%s when:%dd" % (q, days) if days else q  # ask Google News for recent stories only
    try:
        items = rss("https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": full, "hl": "en-GB", "gl": "GB", "ceid": "GB:en"}))
    except Exception:
        GOOGLE_FAILS += 1
        FETCH_FAILS[0] += 1
        if hit and age < GOOGLE_KEEP_HOURS:
            print("  Google refused; using saved results for", q)
            return [dict(i) for i in hit["items"]]
        raise
    GOOGLE_FAILS = 0
    GCACHE[key] = {"at": NOW.isoformat(timespec="minutes"), "items": items}
    return [dict(i) for i in items]


def save_google_cache():
    keep = {k: v for k, v in GCACHE.items()
            if (NOW - datetime.fromisoformat(v["at"])).total_seconds() / 3600 < GOOGLE_KEEP_HOURS}
    with open(GOOGLE_CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(keep, f, ensure_ascii=False, separators=(",", ":"))


def last_good_blocks():
    """Each box's stories from today's (and yesterday's) archive, to fall back on when a source fails."""
    from zoneinfo import ZoneInfo
    today = NOW.astimezone(ZoneInfo("Europe/London")).date()
    out = {}
    for d in (today, today - timedelta(days=1)):
        try:
            rep = json.load(open("archive/%s.json" % d.isoformat(), encoding="utf-8"))
        except Exception:
            continue
        for sec in rep.get("sections", []):
            for b in sec.get("blocks", []):
                if b.get("items") and b.get("name") not in out:
                    out[b["name"]] = [dict((k, v) for k, v in i.items() if k not in ("earlier", "new")) for i in b["items"]]
    return out


# How much we trust each outlet (1.0 = official / major newsroom, 0.6 = established trade or local press,
# 0.3 = unknown, 0.1 = aggregators and low-quality sites). Used when choosing which stories to show.
TRUST = {
    1.0: ["fca", "financial conduct authority", "bank of england", "bbc", "reuters", "financial times", "ft.com",
          "the guardian", "guardian", "the times", "sky news", "sky sports", "bloomberg", "the economist",
          "evening standard", "moneysavingexpert", "which?", "the telegraph", "telegraph", "autosport",
          "motorsport.com", "formula 1", "formula1.com", "the independent", "independent", "itv", "uk finance",
          "financial ombudsman", "fitch", "moody", "s&p global"],
    0.6: ["credit connect", "altfi", "finextra", "ff news", "open banking expo", "moneyfacts", "this is money",
          "the intermediary", "businesscloud", "financial it", "mylondon", "my london", "nottingham post",
          "landlord today", "property industry eye", "investing.com", "yahoo finance", "city a.m.", "city am",
          "sifted", "techcrunch", "football.london", "my nottingham news", "mortgage strategy", "fintech times",
          "the banker", "thebanker.com", "uktn", "proactive investors", "morningstar", "the fitzrovia news",
          "london evening standard", "global regulation tomorrow", "lexology", "tlt", "lewis silkin"],
    0.1: ["wisevoter", "dealroom", "tracxn", "kalkine", "pulse", "sportsgambler", "ceo economy", "journalarta",
          "rus tourism", "oninvest", "traders union", "global banking & finance review", "howl.link", "theradar",
          "simply wall st", "marketbeat", "tradingview", "quiver", "around prague", "懂球帝"],
}


def trust(source):
    s = (source or "").lower()
    for score in (0.1, 1.0, 0.6):  # check low-quality first so e.g. "pulse" isn't mistaken
        if any(name in s for name in TRUST[score]):
            return score
    return 0.3


STOPWORDS = set("with from that this have will into over after amid about more than what when their they them your "
                "just been were also could would should says said year years week first last make makes new news".split())
SHOWN = []  # headline word-sets of stories already placed in the report, so no story appears twice


def headline_words(title):
    """Distinctive words of a headline: lower case, no possessive 's, no plural s, no common filler words."""
    t = re.sub(r"['\u2019]s\b", "", title.lower())
    out = set()
    for w in re.findall(r"[a-z0-9]+", t):
        if len(w) <= 3 or w in STOPWORDS:
            continue
        if w.endswith("s") and len(w) > 4 and not w.endswith("ss"):
            w = w[:-1]
        out.add(w)
    return out


def same_story(a, b):
    """Two headlines tell the same story if they share most of their distinctive words."""
    if not a or not b:
        return False
    shared = len(a & b)
    return shared / float(len(a | b)) >= 0.4 or (shared >= 4 and shared / float(min(len(a), len(b))) >= 0.6)


# Not news: stock-exchange filings, ratings notices, auto-generated market pages and listing/index pages
JUNK_TITLE = re.compile(
    r"holding\(s\) in company|major holdings|holdings notification|notification of major|"
    r"director(?:s'?|/pdmr)? share (?:purchase|purchases|dealing|sale)|\bpdmr\b|transaction in own shares|"
    r"treasury shares|total voting rights|form 8\.3|block listing|result of (?:the )?agm|net asset value|"
    r"assigns? (?:final |provisional |expected )?ratings|ratings? to [^.]* notes|presale|price target|stock forecast|"
    r"\blatest\b[^|]*\bnews\b\s*$|\bnews\b\s*[-\u2013\u2014]\s*latest|"
    r"\bshare price\s*:|\bshares? (?:price )?(?:up|down|rises?|falls?) [\d.]+%|\bstock price (?:today|prediction)", re.I)
JUNK_SOURCES = ("tradingview", "tipranks", "traders union", "marketbeat", "simply wall st", "stocktitan", "marketscreener", "kalkine", "24/7 wall st", "journalarta")


# Stories that are clearly about another country (UK-only boxes): US regulators, US local TV, other markets
NON_UK_TITLE = re.compile(
    r"\b(?:u\.s\.|americans?|cfpb|federal reserve|the fed|class[- ]action|attorneys? general|irs|"
    r"canada|canadian|australia|australian|india|indian|nigeria|nigerian|kenya|south africa|philippines|singapore)\b", re.I)
US_TV_SOURCE = re.compile(r"^[KW][A-Z]{2,3}(?:[- ]?(?:TV|DT))?\s?\d{0,2}$")  # e.g. WHAS11, KTLA 5, WSB-TV


def not_uk(i):
    return bool(NON_UK_TITLE.search(i.get("title") or "")) or bool(US_TV_SOURCE.match((i.get("source") or "").strip()))


def about_person(title, name):
    """'Monzo cofounder leaves Anthropic' is about a person, not the company: drop founder / former-staff stories."""
    n = re.escape(name.split(" (")[0].lower())
    return bool(re.search(r"\b%s\s+(?:co-?founders?|founders?)\b|\b(?:former|ex-)\s*%s\b" % (n, n), title.lower()))


def is_junk(i):
    return bool(JUNK_TITLE.search(i.get("title") or "")) or any(x in (i.get("source") or "").lower() for x in JUNK_SOURCES)


def fresh_first(ranked, fresh_days=7):
    """Stories from the last week first; older ones only fill the gaps, and are marked as older."""
    cut = NOW - timedelta(days=fresh_days)
    fresh = [i for i in ranked if datetime.fromisoformat(i["time"]) >= cut]
    older = [dict(i, older=True) for i in ranked if datetime.fromisoformat(i["time"]) < cut]
    return fresh + older


def recent(items, days, keywords=None):
    """Group near-duplicate stories, then rank by trust, popularity, relevance and freshness.

    - Popularity: how many outlets carried the same story (bigger cluster = more popular).
    - Trust: the outlet's score above; each cluster is shown via its most trusted outlet.
    - Relevance: how many of the box's keywords appear in the headline.
    """
    cutoff = NOW - timedelta(days=days)
    keep = [i for i in items if i["time"] and datetime.fromisoformat(i["time"]) >= cutoff and not is_junk(i)]
    keep.sort(key=lambda i: i["time"], reverse=True)
    keep = [i for i in keep if not any(same_story(headline_words(i["title"]), w) for w in SHOWN)]  # already in an earlier box
    clusters = []
    for i in keep:
        words = headline_words(i["title"])
        for c in clusters:  # same story from another outlet?
            if any(same_story(words, w) for w in c["words"]):
                c["items"].append(i)
                c["words"].append(words)
                c["sources"].add((i.get("source") or "").lower())
                break
        else:
            clusters.append({"words": [words], "items": [i], "sources": {(i.get("source") or "").lower()}})
    kw = [k.lower() for k in (keywords or [])]
    ranked = []
    for c in clusters:
        best = max(c["items"], key=lambda i: (trust(i.get("source")), i["time"]))
        age = (NOW - datetime.fromisoformat(best["time"])).total_seconds() / 86400.0
        hits = sum(1 for k in kw if k in best["title"].lower())
        score = (3.0 * trust(best.get("source"))
                 + 1.5 * min(len(c["sources"]) - 1, 3)
                 + 1.0 * min(hits, 3)
                 + 1.0 * max(0.0, 1 - age / max(days, 1)))
        best = dict(best)
        best["outlets"] = len(c["sources"])
        ranked.append((score, best))
    ranked.sort(key=lambda x: x[0], reverse=True)
    return [b for _, b in ranked]


def cap_per_source(items, limit, per_source):
    """Pick the newest stories, but no more than per_source from any one outlet."""
    out, count = [], {}
    for i in items:
        k = (i.get("source") or "").lower()
        if count.get(k, 0) >= per_source:
            continue
        count[k] = count.get(k, 0) + 1
        out.append(i)
        if len(out) >= limit:
            break
    return out


def youtube_candidates(y):
    """Matching videos from an official YouTube channel's public feed (last y['days'] days), best first:
    the main match ("must", e.g. race highlights), then optional other good videos ("also_must"), newest first.
    The page shows the first one you haven't watched yet."""
    xml = fetch("https://www.youtube.com/feeds/videos.xml?channel_id=" + y["channel"]).decode("utf-8", "replace")
    cutoff = NOW - timedelta(days=y.get("days", 6))
    found = []
    for e in re.findall(r"(?s)<entry>(.*?)</entry>", xml):
        title = html.unescape(re.search(r"<title>(.*?)</title>", e, re.S).group(1)).strip()
        low = title.lower()
        when = datetime.fromisoformat(re.search(r"<published>(.*?)</published>", e).group(1))
        vid = re.search(r"<yt:videoId>(.*?)</yt:videoId>", e).group(1)
        if when < cutoff or any(x in low for x in y.get("exclude", [])) or not all(m in low for m in y.get("must_all", [])):
            continue
        if any(m in low for m in y["must"]):
            rank = 0
        elif any(m in low for m in y.get("also_must", [])):
            rank = 2
        else:
            continue
        rank += 1 if any(x in low for x in y.get("prefer_not", [])) else 0
        found.append((rank, -when.timestamp(), {"title": title, "link": "https://www.youtube.com/watch?v=" + vid,
                                                "time": when.isoformat(), "channel": y["channel_name"]}))
    found.sort(key=lambda f: (f[0], f[1]))
    return [f[2] for f in found]


def youtube_highlight(y):
    """Best matching video (kept for compatibility)."""
    c = youtube_candidates(y)
    return c[0] if c else None


PC_EPISODES = {}


def pocketcasts_episode(podcast_uuid, title):
    """The pca.st link for an episode (opens it in the Pocket Casts app), found by title in Pocket Casts' episode list."""
    norm = lambda t: re.sub(r"[^a-z0-9]+", " ", re.sub(r"^\s*\d+\s*[:.]\s*", "", (t or "").lower())).strip()  # "812: Title" = "Title"
    if podcast_uuid not in PC_EPISODES:
        try:
            raw = fetch("https://podcast-api.pocketcasts.com/podcast/full/" + podcast_uuid, timeout=30)
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            data = json.loads(raw)
            PC_EPISODES[podcast_uuid] = {norm(e["title"]): e["uuid"] for e in (data.get("podcast") or data).get("episodes", [])}
        except Exception as e:
            print("  Pocket Casts lookup failed:", type(e).__name__)
            PC_EPISODES[podcast_uuid] = {}
    uuid = PC_EPISODES[podcast_uuid].get(norm(title))
    return "https://pca.st/episode/" + uuid if uuid else None


def block_feed(b):
    items = []
    for f in b["feeds"]:
        opts = f if isinstance(f, dict) else {}  # a feed can carry its own filters: {"url", "must", "title_topic"}
        f = opts.get("url", f)
        try:
            got = rss(f)
        except Exception as e:  # one broken feed shouldn't empty the box
            print("  feed failed:", f, type(e).__name__)
            continue
        if opts.get("must"):
            got = [i for i in got if any(k in (i["title"] + " " + i["summary"] + " " + i["source"]).lower() for k in opts["must"])]
        if opts.get("title_topic"):
            got = [i for i in got if any(k in i["title"].lower() for k in opts["title_topic"])]
        if b.get("keywords"):
            got = [i for i in got if any(k in (i["title"] + " " + i["summary"]).lower() for k in b["keywords"])]
        if b.get("feed_must"):
            got = [i for i in got if any(k in (i["title"] + " " + i["summary"] + " " + i["source"]).lower() for k in b["feed_must"])]
        items += got
    for q in b.get("also_search", []):
        try:
            found = keep_relevant(google(q, b["max_age_days"]), b.get("title_must"))
        except Exception as e:
            print("  search failed:", q, type(e).__name__)
            continue
        if b.get("title_any"):
            found = [i for i in found if any(k in i["title"].lower() for k in b["title_any"])]
        if b.get("title_or_source_must"):
            found = [i for i in found if any(k in (i["title"] + " " + i["source"]).lower() for k in b["title_or_source_must"])]
        if b.get("keywords") and b.get("search_uses_keywords"):
            found = [i for i in found if any(k in i["title"].lower() for k in b["keywords"])]
        items += found
    if b.get("exclude"):
        items = [i for i in items if not any(x in i["title"].lower() for x in b["exclude"])]
    if b.get("uk_only"):
        items = [i for i in items if not not_uk(i)]
    if b.get("title_words"):  # whole words, e.g. "AI" but not "said"
        items = [i for i in items if any(re.search(r"\b%s\b" % re.escape(w), i["title"].lower()) for w in b["title_words"])]
    if b.get("title_topic"):
        items = [i for i in items if any(k in i["title"].lower() for k in b["title_topic"])]
    ranked = fresh_first(recent(items, b["max_age_days"], b.get("rank_keywords") or b.get("keywords")), b.get("fresh_days", 7))
    if b.get("prefer_sources"):  # favourite outlets first, in the order listed (e.g. The Elite Edge, then Level Up)
        pref = [x.lower() for x in b["prefer_sources"]]
        ranked.sort(key=lambda i: next((k for k, x in enumerate(pref) if x in (i.get("source") or "").lower()), len(pref)))
    out = {"items": cap_per_source(ranked, b["limit"], b.get("max_per_source", 99))}
    if b.get("pocketcasts"):  # podcast feeds: a link that opens the episode in the Pocket Casts app
        for i in out["items"]:
            show = b["pocketcasts"].get(i.get("source"))
            if show:
                i["pocketcasts"] = pocketcasts_episode(show["uuid"], i["title"]) or show["show"]  # the show, if the episode isn't found
    if b.get("next"):
        try:
            out["next"] = next_event(b["next"])
        except Exception as e:
            print("  next event failed:", type(e).__name__)
        try:
            out["standing"] = standing(b["next"])
        except Exception as e:
            print("  standings failed:", type(e).__name__)
        try:
            out["last"] = last_result(b["next"])
        except Exception as e:
            print("  last result failed:", type(e).__name__)
    if b.get("youtube"):  # one channel, or a list in order of preference: up to 5 candidates, best first
        vids, seen = [], set()
        for y in (b["youtube"] if isinstance(b["youtube"], list) else [b["youtube"]]):
            try:
                for v in youtube_candidates(y):
                    if v["link"] not in seen:
                        seen.add(v["link"])
                        vids.append(v)
            except Exception as e:
                print("  YouTube feed failed:", y.get("channel_name"), type(e).__name__)
        if vids:
            out["videos"] = vids[:5]
            out["video"] = vids[0]
    return out


def keep_relevant(items, must=None, exclude=None, must_cs=None):
    if must:
        items = [i for i in items if any(m in i["title"].lower() for m in must)]
    if must_cs:  # case-sensitive, e.g. the company "Abound" but not the word "abound"
        items = [i for i in items if any(re.search(r"\b%s\b" % re.escape(m), i["title"]) for m in must_cs)]
    if exclude:
        items = [i for i in items if not any(x in i["title"].lower() for x in exclude)]
    return items


def block_search(b):
    items = keep_relevant(google(b["q"], b["max_age_days"]), b.get("title_must"), b.get("exclude"))
    if b.get("title_any"):
        items = [i for i in items if any(k in i["title"].lower() for k in b["title_any"])]
    if b.get("title_or_source_must"):
        items = [i for i in items if any(k in (i["title"] + " " + i["source"]).lower() for k in b["title_or_source_must"])]
    return {"items": cap_per_source(fresh_first(recent(items, b["max_age_days"], b.get("rank_keywords") or b.get("title_any")),
                                                b.get("fresh_days", 7)), b["limit"], b.get("max_per_source", 99))}


def block_companies(b):
    items = []
    for c in b["companies"]:
        try:
            raw = google(c["q"], b["max_age_days"])
        except Exception as e:  # one company's search failing shouldn't empty the box
            print("  search failed:", c["name"], type(e).__name__)
            continue
        found = keep_relevant(raw, c.get("title_must"),
                              (c.get("exclude") or []) + b.get("exclude_all", []), c.get("title_must_cs"))
        found = [i for i in found if not any(x in i["source"].lower() for x in b.get("exclude_sources", []))]
        if b.get("uk_only"):
            found = [i for i in found if not not_uk(i)]
        found = [i for i in found if not about_person(i["title"], c["name"])]
        if c.get("title_any"):
            found = [i for i in found if any(re.search(r"\b%s\b" % re.escape(k), i["title"].lower()) for k in c["title_any"])]
        ranked = recent(found, b["max_age_days"], (c.get("title_must") or []) + (c.get("title_must_cs") or []) + b.get("rank_keywords", []))
        for i in fresh_first(ranked, b.get("fresh_days", 7))[: c.get("max", b["per_company"])]:
            i["tag"] = c["name"]
            items.append(i)
            SHOWN.append(headline_words(i["title"]))
    # Companies marked "priority": 2 (added later) only fill places left after the original list
    prio = {c["name"]: c.get("priority", 1) for c in b["companies"]}
    items.sort(key=lambda i: prio.get(i.get("tag"), 1))  # stable: keeps the list order within each priority
    if b.get("limit"):
        items = items[: b["limit"]]
    return {"items": items, "note": "No news in the last %d days for: %s" % (
        b["max_age_days"], ", ".join(c["name"] for c in b["companies"] if c.get("priority", 1) == 1
                                      and not any(i["tag"] == c["name"] for i in items)) or "none")}


def block_swap(b):
    """The swap rate at "years" (default 2; 1.5 now) from the Bank of England's UK OIS (SONIA) spot curve (0.5-year steps)."""
    term = float(b.get("years", 2))
    import openpyxl
    z = zipfile.ZipFile(io.BytesIO(fetch(
        "https://www.bankofengland.co.uk/-/media/boe/files/statistics/yield-curves/latest-yield-curve-data.zip", 90)))
    name = [n for n in z.namelist() if n.startswith("OIS daily")][0]
    ws = openpyxl.load_workbook(io.BytesIO(z.read(name)), read_only=True, data_only=True)["4. spot curve"]
    rows = list(ws.iter_rows(values_only=True))
    years = next(r for r in rows if r and r[0] == "years:")
    col = [i for i, v in enumerate(years) if isinstance(v, (int, float)) and abs(v - term) < 1e-6][0]
    pts = [(r[0].date().isoformat(), float(r[col])) for r in rows
           if r and isinstance(r[0], datetime) and isinstance(r[col], (int, float))]
    pts.sort()
    last = pts[-1]
    prev = pts[-2] if len(pts) > 1 else None
    first = pts[0]
    return {"rate": round(last[1], 3), "date": last[0],
            "change_day_bp": round((last[1] - prev[1]) * 100, 1) if prev else None,
            "change_month_bp": round((last[1] - first[1]) * 100, 1), "month_start": first[0],
            "years": term, "source": "Bank of England UK OIS (SONIA) spot curve, %g-year point" % term,
            "link": "https://www.bankofengland.co.uk/statistics/yield-curves"}


def block_sales(b):
    data = json.loads(fetch(b["url"]))
    cutoff = (NOW - timedelta(days=b["days"])).date().isoformat()
    ups = [u for u in data.get("updates", []) if u["found"] >= cutoff]
    ups.sort(key=lambda u: u["found"], reverse=True)
    return {"items": ups, "checked": data.get("checked")}


HOME_FILE = "home_values.json"  # public: labels and % changes only (no addresses, no £)
HPI_PAGE = "https://www.gov.uk/government/statistical-data-sets/uk-house-price-index-data-downloads-"
MONTH_SLUGS = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
               "october", "november", "december"]


def hpi_release():
    """Newest UK House Price Index release on GOV.UK: (page url, csv url of average prices by property type)."""
    y, m = NOW.year, NOW.month
    for _ in range(5):
        page = HPI_PAGE + "%s-%d" % (MONTH_SLUGS[m - 1], y)
        try:
            data = fetch(page.replace("www.gov.uk/", "www.gov.uk/api/content/")).decode("utf-8", "replace")
            urls = re.findall(r'https://[^"\\]+?Average-prices-Property-Type-\d{4}-\d{2}\.csv', data)
            if urls:
                return page, urls[0]
        except Exception:
            pass
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    raise RuntimeError("No UK HPI release found on GOV.UK")


PPD_SPARQL = "https://landregistry.data.gov.uk/landregistry/query"


def ppd_sales(district, ptype, prefix=""):
    """Every sale of one property type in a local authority (optionally one postcode area, e.g. "NG1 "),
    from HM Land Registry Price Paid Data (Open Government Licence), via its public SPARQL service."""
    rows, off = [], 0
    pc_filter = 'FILTER(STRSTARTS(?pc, "%s"))' % prefix if prefix else ""
    while True:
        q = ("PREFIX lrppi: <http://landregistry.data.gov.uk/def/ppi/>\nPREFIX lrcommon: <http://landregistry.data.gov.uk/def/common/>\n"
             "SELECT ?date ?amount ?paon ?saon ?street ?pc ?new ?cat WHERE { ?tx lrppi:propertyAddress ?a ; "
             "lrppi:propertyType lrcommon:%s ; lrppi:pricePaid ?amount ; lrppi:transactionDate ?date ; lrppi:newBuild ?new ; "
             'lrppi:transactionCategory ?cat . ?a lrcommon:district "%s" ; lrcommon:postcode ?pc . %s '
             "OPTIONAL { ?a lrcommon:paon ?paon } OPTIONAL { ?a lrcommon:saon ?saon } OPTIONAL { ?a lrcommon:street ?street } } "
             "ORDER BY ?tx LIMIT 5000 OFFSET %d") % (ptype, district, pc_filter, off)
        data = json.loads(fetch(PPD_SPARQL + "?" + urllib.parse.urlencode({"query": q}), timeout=300,
                                headers={"Accept": "application/sparql-results+json"}))
        page = [{k: v["value"] for k, v in r.items()} for r in data["results"]["bindings"]]
        rows += page
        if len(page) < 5000:
            return rows
        off += 5000
        time.sleep(2)


def resale_index(sales):
    """Yearly repeat-sales index from homes that sold twice, resale to resale (the Bailey-Muth-Nourse method behind
    Case-Shiller): log(second price / first price) = level[second year] - level[first year], fitted by least squares.
    Returns ({year: log level}, number of pairs). Pairs whose first sale was a new build are left out (new-build premium)."""
    homes = {}
    for r in sales:
        if not r.get("cat", "").endswith("standardPricePaidTransaction"):
            continue
        key = tuple(r.get(k, "").strip().upper() for k in ("saon", "paon", "street", "pc"))
        homes.setdefault(key, []).append((r["date"][:10], float(r["amount"]), r.get("new") == "true"))
    pairs = []
    for ss in homes.values():
        ss.sort()
        for (d0, p0, new0), (d1, p1, _) in zip(ss, ss[1:]):
            yrs = int(d1[:4]) - int(d0[:4]) + (int(d1[5:7]) - int(d0[5:7])) / 12.0
            if not new0 and 0.5 <= yrs <= 25 and p0 >= 20000 and 0.33 <= p1 / p0 <= 5 and d0[:4] != d1[:4]:
                pairs.append((d0[:4], d1[:4], math.log(p1 / p0)))
    years = sorted({y for a, b, _ in pairs for y in (a, b)})
    if len(years) < 2:
        return {}, 0
    col = {y: i - 1 for i, y in enumerate(years)}  # the first year is the base (level 0)
    k = len(years) - 1
    A = [[0.0] * k for _ in range(k)]
    v = [0.0] * k
    for a, b, g in pairs:
        x = {}
        if col[b] >= 0:
            x[col[b]] = 1.0
        if col[a] >= 0:
            x[col[a]] = x.get(col[a], 0.0) - 1.0
        for i, xi in x.items():
            v[i] += xi * g
            for j, xj in x.items():
                A[i][j] += xi * xj
    for i in range(k):  # Gaussian elimination with partial pivoting
        piv = max(range(i, k), key=lambda r: abs(A[r][i]))
        A[i], A[piv], v[i], v[piv] = A[piv], A[i], v[piv], v[i]
        for r in range(k):
            if r != i and A[i][i]:
                f = A[r][i] / A[i][i]
                A[r] = [a - f * c for a, c in zip(A[r], A[i])]
                v[r] -= f * v[i]
    level = {years[0]: 0.0}
    for y, i in col.items():
        if i >= 0:
            level[y] = v[i] / A[i][i]
    return level, len(pairs)


def block_home_values(b):
    """Estimated change in value of the family's homes since purchase (labels and percentages only).

    The homes are in the HOME_VALUES secret, never in this public repo, e.g.
    [{"label": "London home", "month": "2026-03", "region": "City of Westminster", "type": "Terraced"},
     {"label": "Nottingham flat", "month": "2017-05", "region": "City of Nottingham", "type": "Flat",
      "comps": [{"label": "same-floor flat", "month": "2021-06", "rel": 1.0595}]}]
    month = purchase month; type = Detached, Semi_Detached, Terraced or Flat; a comp's rel = its sale price / the purchase price.
    How each home is estimated is in report_config.json ("methods", by label), chosen by testing on homes that sold twice:
      "blend": several UK House Price Index series averaged (geometric mean), optionally smoothed over 3 months;
      "local": a repeat-sales index from Land Registry resales in the home's postcode area, up to the last full year,
               then the home's official index for the months since.
    Without a method a home follows the official index for its area and type. "typical_error" (%) gives the likely range.
    The data is downloaded only when a new monthly UK HPI release appears.
    """
    import csv
    import hashlib
    raw = os.environ.get("HOME_VALUES", "").strip()
    if not raw:
        return {"error": "Add the HOME_VALUES secret to show home values."}
    homes = json.loads(raw)
    methods = b.get("methods", {})
    cfg = hashlib.sha256((raw + json.dumps(methods, sort_keys=True)).encode()).hexdigest()[:12]
    try:
        cache = json.load(open(HOME_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    today = NOW.date().isoformat()
    if cache.get("cfg") == cfg and cache.get("checked") == today:
        return cache
    page, url = hpi_release()
    if cache.get("cfg") != cfg or cache.get("csv") != url:
        wanted = {(h["region"], h["type"]) for h in homes}
        for m in methods.values():
            wanted |= {(x["region"], x["type"]) for x in m.get("blend", [])}
        series = {}
        for row in csv.DictReader(io.StringIO(fetch(url, timeout=180).decode("utf-8-sig"))):
            for region, typ in wanted:
                if row["Region_Name"] == region and row.get(typ + "_Index"):
                    series.setdefault((region, typ), {})[row["Date"][:7]] = float(row[typ + "_Index"])
        type_name = {"Flat": "flats", "Terraced": "terraced houses", "Semi_Detached": "semi-detached houses", "Detached": "detached houses"}
        rows, retry = [], False
        prev = {r.get("label"): r for r in cache.get("rows", []) if r.get("range")}   # last good estimates, if the data is down
        for h in homes:
            sr = series.get((h["region"], h["type"]))
            if not sr or h["month"] not in sr:
                rows.append({"label": h["label"], "error": "No index for this area or month"})
                continue
            m = methods.get(h["label"], {})
            last = max(sr)
            ago = "%d-%s" % (int(last[:4]) - 1, last[5:])
            area = "%s, %s" % (h["region"].replace("City of ", ""), type_name.get(h["type"], h["type"]))
            official = "%s %s" % (h["region"].replace("City of ", ""), type_name.get(h["type"], h["type"]))   # e.g. "Nottingham flats"
            how = "moved with the official %s index" % official
            annual_of = None   # set when the 12-month figure comes from a different index than the estimate
            applied = False    # True when the home's tested method could be used (else the official index, with no range)
            growth = lambda month, rel=1.0: rel * sr[last] / sr[month] - 1   # default: the home's own official index
            annual = sr[last] / sr[ago] - 1 if ago in sr else None
            if m.get("blend"):
                parts = []
                for x in m["blend"]:
                    s1 = series[(x["region"], x["type"])]
                    if x.get("smooth"):
                        ks = sorted(s1)
                        s1 = {k2: sum(s1[j] for j in ks[max(0, i - x["smooth"] + 1):i + 1]) / len(ks[max(0, i - x["smooth"] + 1):i + 1])
                              for i, k2 in enumerate(ks)}
                    parts.append(s1)
                bl = {k2: math.exp(sum(math.log(p[k2]) for p in parts) / len(parts)) for k2 in parts[0] if all(k2 in p for p in parts)}
                growth = lambda month, rel=1.0, bl=bl: rel * bl[last] / bl[month] - 1
                annual = bl[last] / bl[ago] - 1 if ago in bl else None
                how = "moved with " + m.get("how", "a blend of house price indices")
                area, applied = m.get("area", area), True
            elif m.get("local"):
                lo = m["local"]
                full = str(int(last[:4]) - 1)   # the last full year; the official index covers the months since
                try:
                    level, n = resale_index(ppd_sales(lo["district"], lo["ptype"], lo.get("postcode_prefix", "")))
                except Exception as e:
                    print("  Land Registry sales unavailable:", type(e).__name__, e)
                    level, n, retry = {}, 0, True
                    if h["label"] in prev:   # keep last month's estimate rather than a less accurate one; retried tomorrow
                        rows.append(prev[h["label"]])
                        continue
                months_full = [sr[k2] for k2 in sr if k2.startswith(full)]
                if full in level and h["month"][:4] in level and len(months_full) == 12 and h["month"][:4] < full:
                    base = sum(months_full) / 12.0
                    growth = lambda month, rel=1.0, level=level, base=base, full=full: (
                        rel * math.exp(level[full] - level[month[:4]]) * sr[last] / base - 1 if month[:4] in level else rel * sr[last] / sr[month] - 1)
                    how = ("moved with an index built from %s resales of %s in HM Land Registry's Price Paid Data to %s, "
                           "then the official %s index since") % ("{:,}".format(n), m.get("area", "nearby homes"), full, official)
                    area, annual_of, applied = m.get("area", area), official, True
            pct = growth(h["month"])
            r = {"label": h["label"], "pct": round(pct * 100, 1), "annual": round(annual * 100, 1) if annual is not None else None,
                 "area": area, "how": how, "annual_of": annual_of,
                 "as_of": datetime.strptime(last, "%Y-%m").strftime("%b %Y")}
            if applied and m.get("typical_error"):
                e = m["typical_error"] / 100.0
                r["range"] = [round(((1 + pct) * (1 - e) - 1) * 100), round(((1 + pct) * (1 + e) - 1) * 100)]
            comps = [c for c in h.get("comps", []) if c["month"] in sr]
            if comps:
                r["comps"] = [{"label": c["label"], "pct": round(growth(c["month"], c["rel"]) * 100, 1)} for c in comps]
            rows.append(r)
        cache = {"cfg": cfg, "csv": "" if retry else url, "link": page, "rows": rows, "updated": today,
                 "ppd": "https://www.gov.uk/guidance/about-the-price-paid-data"}
    cache["checked"] = today
    with open(HOME_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=1)
    return cache


LISTINGS_FILE = "listings.json"   # public: homes for sale (public listing data) and when each was first seen
LISTINGS_UA = "my-news-listings/1.0 (personal daily check of two places)"   # identifies this program uniquely
_ROBOTS = {}


def robots_allowed(url, agent):
    """Robots Exclusion Protocol check, with * and $ wildcards: the longest matching rule wins, Allow wins a tie.
    Uses the group for this agent if robots.txt names it, otherwise the * group."""
    p = urllib.parse.urlsplit(url)
    site = p.scheme + "://" + p.netloc
    if site not in _ROBOTS:
        groups, last_ua = [], False
        for line in fetch(site + "/robots.txt", headers={"User-Agent": agent}).decode("utf-8", "replace").splitlines():
            line = line.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            k, v = (x.strip() for x in line.split(":", 1))
            if k.lower() == "user-agent":
                if not last_ua:
                    groups.append({"agents": [], "rules": []})
                groups[-1]["agents"].append(v.lower())
                last_ua = True
                continue
            last_ua = False
            if k.lower() in ("allow", "disallow") and groups:
                groups[-1]["rules"].append((k.lower() == "allow", v))
        _ROBOTS[site] = groups
    token = agent.split("/")[0].lower()
    groups = _ROBOTS[site]
    mine = [g for g in groups if any(a != "*" and a in token for a in g["agents"])] or [g for g in groups if "*" in g["agents"]]
    path = (p.path or "/") + ("?" + p.query if p.query else "")
    best = None
    for g in mine:
        for allow, rule in g["rules"]:
            if not rule:
                continue
            rx = "^" + re.escape(rule).replace(r"\*", ".*")
            if rx.endswith(r"\$"):
                rx = rx[:-2] + "$"
            if re.match(rx, path) and (best is None or len(rule) > best[0] or (len(rule) == best[0] and allow)):
                best = (len(rule), allow)
    return best is None or best[1]


def otm_state(url):
    """The data behind an OnTheMarket page (only if its robots.txt allows the page)."""
    if not robots_allowed(url, LISTINGS_UA):
        raise RuntimeError("robots.txt does not allow " + url)
    page = fetch(url, timeout=60, headers={"User-Agent": LISTINGS_UA}).decode("utf-8", "replace")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if not m:
        raise RuntimeError("no listing data on " + url)
    return json.loads(m.group(1))["props"]["pageProps"]["initialReduxState"]


def carry_price_history(listings, old_listings, today):
    """Remember a tracked listing's earlier price: "was" (the price when we first saw it) and "price_changed" (date)."""
    prev = {}
    for old in old_listings:
        for i in old.get("ids", []):
            prev[i] = old
    for x in listings:
        old = next((prev[i] for i in x["ids"] if i in prev), None)
        if not old or not x.get("price") or not old.get("price"):
            continue
        if x["price"] != old["price"]:
            was = old.get("was") or old["price"]
            if was != x["price"]:   # back to the original price: drop the note
                x["was"] = was
                x["price_changed"] = today
        elif old.get("was") and old["was"] != x["price"]:
            x["was"] = old["was"]
            x["price_changed"] = old.get("price_changed")
    return listings


def block_listings(b):
    """Homes for sale in chosen places, from OnTheMarket, checked once a day.

    OnTheMarket's terms (3.3) allow an automated program that identifies itself in its User Agent and follows
    robots.txt; Rightmove and Zoopla don't allow automated access, so homes listed only there won't appear.
    Each search in report_config.json: place, url (an OnTheMarket search page), match (text that must appear in the
    address or the listing), optional min_beds, and also_check (address text that sends us to the listing page to
    look for the match, e.g. the street a building is on). A home listed by two agents (same place, price and floor
    area) is shown once. Listings that disappear are kept under "no longer listed" for 30 days.
    """
    try:
        cache = json.load(open(LISTINGS_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    today = NOW.date().isoformat()
    if cache.get("checked") == today:
        return cache
    first_run = not cache
    seen = cache.get("seen", {})   # listing id -> date first seen
    items, failed = [], []
    for s in b["searches"]:
        try:
            results = otm_state(s["url"])["results"]["list"]
        except Exception as e:
            print("  listings failed:", s["place"], type(e).__name__, e)
            failed.append(s["place"])
            continue
        uniq = {}
        for it in results:   # the top result can appear twice (as a highlighted listing)
            uniq.setdefault(str(it["id"]), it)
        for lid, it in uniq.items():
            addr = it.get("address") or ""
            if s.get("min_beds") and (it.get("bedrooms") or 0) < s["min_beds"]:
                continue
            if s["match"].lower() not in addr.lower() and not (s.get("also_check") and s["also_check"].lower() in addr.lower()):
                continue
            time.sleep(2)
            try:
                d = otm_state("https://www.onthemarket.com" + it["details-url"])
            except Exception as e:
                print("  listing page failed:", lid, type(e).__name__, e)
                d = {}
            prop = d.get("property") or {}
            status = ((d.get("metadata") or {}).get("dataLayer") or {}).get("status") or ""
            text = " ".join([addr, it.get("property-title") or "", re.sub(r"<[^>]+>", " ", prop.get("description") or "")])
            if s["match"].lower() not in text.lower() or status == "retracted":
                continue
            sqft = None
            for f in it.get("features") or []:
                m = re.search(r"([\d,]+)\s*sq\.?\s*ft", f)
                if m:
                    sqft = int(m.group(1).replace(",", ""))
            if not sqft and prop.get("minimumAreaSqM"):
                sqft = int(round(prop["minimumAreaSqM"] * 10.7639))
            price = int(re.sub(r"[^\d]", "", it.get("price") or "") or 0)
            beds = it.get("bedrooms")
            kind = (prop.get("humanisedPropertyType") or it.get("humanised-property-type") or "home").lower()
            items.append({"place": s["place"], "id": lid, "link": "https://www.onthemarket.com" + it["details-url"],
                          "title": ("%s-bed %s" % (beds, kind)) if beds else kind.capitalize(),
                          "price": price, "qualifier": it.get("price-qualifier") or "", "sqft": sqft,
                          "per_sqft": int(round(price / sqft)) if price and sqft else None,
                          "agents": [((it.get("agent") or {}).get("name") or "").split(" - ")[0]],
                          "epc": (prop.get("epc") or {}).get("rating"), "status": status,
                          "top_floor": bool(re.search(r"penthouse|top[- ]floor", text, re.I)),
                          "found": seen.get(lid, "" if first_run else today), "ids": [lid]})
    if failed and not items and cache.get("listings"):   # couldn't check today: keep the last list, try again next run
        cache["error"] = "OnTheMarket couldn't be checked just now; this is the last list."
        return cache
    items += [x for x in cache.get("listings", []) if x["place"] in failed]   # a search that failed keeps its last results
    merged = []
    for it in items:   # one home listed by two agents: same place and price, floor area within 2% (sq ft vs m² rounding)
        m = next((m for m in merged if m["place"] == it["place"] and m["price"] == it["price"] and
                  (m["sqft"] == it["sqft"] or (m["sqft"] and it["sqft"] and abs(m["sqft"] - it["sqft"]) <= 0.02 * m["sqft"]))), None)
        if m:
            m["agents"] += [a for a in it["agents"] if a not in m["agents"]]
            m["ids"] += [i for i in it["ids"] if i not in m["ids"]]
            m["found"] = min(m["found"], it["found"])
            m["top_floor"] = m["top_floor"] or it["top_floor"]
        else:
            merged.append(it)
    listings = carry_price_history(sorted(merged, key=lambda x: (x["place"], x["price"])), cache.get("listings", []), today)
    now_ids = {i for x in listings for i in x["ids"]}
    cut = (NOW - timedelta(days=30)).date().isoformat()
    gone = [g for g in cache.get("gone", []) if g["gone"] >= cut and not set(g["ids"]) & now_ids]
    for old in cache.get("listings", []):
        if old["place"] not in failed and not set(old["ids"]) & now_ids and all(g["ids"] != old["ids"] for g in gone):
            gone.append(dict(old, gone=today))
    keep = now_ids | {i for g in gone for i in g["ids"]}
    seen = {i: d for i, d in seen.items() if i in keep}
    for x in listings:
        for i in x["ids"]:
            seen.setdefault(i, x["found"])
    cache = {"checked": today, "listings": listings, "gone": gone, "seen": seen, "source": "https://www.onthemarket.com/",
             "places": [x["place"] for x in b["searches"]]}
    with open(LISTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=1)
    return cache


def block_price(b):
    """Read the price from the product page if the shop allows it; never work around a block."""
    try:
        page = fetch(b["url"]).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return {"status": "blocked", "code": e.code, "link": b["url"]}
    prices = re.findall(r'"price"\s*:\s*"?(\d+(?:\.\d+)?)', page)
    was = re.findall(r'(?:was|original|list)[Pp]rice"?\s*:\s*"?(\d+(?:\.\d+)?)', page)
    return {"status": "ok", "price": float(prices[0]) if prices else None,
            "was": float(was[0]) if was else None, "link": b["url"]}


def block_etfs(b):
    """Latest London price per unit (GBP) and day change, from Alpha Vantage (free key, ~25 requests/day)."""
    key = os.environ.get("ALPHAVANTAGE_API_KEY")
    if not key:
        return {"error": "Add the ALPHAVANTAGE_API_KEY secret to show ETF prices."}
    rows = []
    for t in b["tickers"]:
        url = "https://www.alphavantage.co/query?" + urllib.parse.urlencode(
            {"function": "GLOBAL_QUOTE", "symbol": t["t"] + ".LON", "apikey": key})
        try:
            q = json.loads(fetch(url)).get("Global Quote") or {}
        except Exception as e:
            print("  quote failed:", t["t"], type(e).__name__)
            q = {}
        price = q.get("05. price")
        rows.append({"ticker": t["t"], "name": t["name"],
                     "price": round(float(price), 2) if price else None,
                     "change": round(float(q["09. change"]), 3) if q.get("09. change") else None,
                     "change_pct": q.get("10. change percent", "").rstrip("%") or None,
                     "date": q.get("07. latest trading day")})
        time.sleep(13)  # free tier allows about 5 requests a minute
    return {"rows": rows, "source": "Alpha Vantage (delayed)", "link": "https://www.alphavantage.co/"}


def block_manual_prices(b):
    """Prices typed in by hand (funds with no free price feed)."""
    return {"funds": b["funds"], "as_of": b["as_of"], "note": b.get("note", "")}


def block_watchlist(b):
    """Today's results from scripts/price_watch.py (run just before this script)."""
    return json.load(open("price_watch.json", encoding="utf-8"))


def money_and_credit():
    """Consumer credit from the Bank of England's latest monthly Money and Credit release (net borrowing and annual growth)."""
    months = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
              "october", "november", "december"]
    y, m = NOW.year, NOW.month
    for _ in range(4):  # newest release first; the page for a month that isn't out yet says "Page not found"
        url = "https://www.bankofengland.co.uk/statistics/money-and-credit/%d/%s-%d" % (y, months[m - 1], y)
        try:
            page = fetch(url).decode("utf-8", "replace")
        except Exception:
            page = ""
        if "<title>Money and Credit" in page:
            text = clean(re.sub(r"(?s)<script.*?</script>|<style.*?</style>", "", page))
            rows = []
            g = re.search(r"(?i)annual growth rate for all consumer credit[^.]*?(-?[\d.]+)%(?:[^.]*?from (-?[\d.]+)%)?", text)
            if g:
                rows.append({"name": "Consumer credit growth", "value": float(g.group(1)),
                             "prev": float(g.group(2)) if g.group(2) else float(g.group(1)),
                             "when": "%s %d, annual" % (months[m - 1].title()[:3], y), "link": url})
            nb = re.search(r"(?i)net borrowing of consumer credit by individuals[^.]*?\u00a3(-?[\d.]+) billion(?:[^.]*?from \u00a3(-?[\d.]+) billion)?", text)
            if nb:
                rows.append({"name": "Consumer credit borrowing", "value": float(nb.group(1)),
                             "prev": float(nb.group(2)) if nb.group(2) else None, "unit": "bn",
                             "when": "%s %d, net, seasonally adjusted" % (months[m - 1].title()[:3], y), "link": url})
            if rows:
                return rows
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return []


def block_economy(b):
    """Bank Rate (Bank of England), CPI inflation and unemployment (ONS), each with the previous figure."""
    out = {"rows": []}
    try:
        csv = fetch("https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp?csv.x=yes&Datefrom=01/Jan/2023"
                    "&Dateto=now&SeriesCodes=IUDBEDR&CSVF=TN&UsingCodes=Y&VPD=Y&VFD=N").decode("utf-8", "replace")
        rows = [l.split(",") for l in csv.strip().splitlines()[1:] if "," in l]
        vals = [(datetime.strptime(d.strip(), "%d %b %Y").date(), float(v)) for d, v in rows]
        now = vals[-1][1]
        last = next(((d, v) for d, v in reversed(vals) if v != now), None)
        changed = next(d for d, v in vals if d > last[0]) if last else None
        out["rows"].append({"name": "Bank Rate", "value": now, "prev": last[1] if last else None,
                            "when": "since " + changed.strftime("%-d %b %Y") if changed else "",
                            "link": "https://www.bankofengland.co.uk/monetary-policy/the-interest-rate-bank-rate"})
    except Exception as e:
        print("  Bank Rate failed:", type(e).__name__)
    try:
        out["rows"] += money_and_credit()
    except Exception as e:
        print("  Money and Credit failed:", type(e).__name__)
    for name, path, link in (
            ("CPI inflation", "economy/inflationandpriceindices/timeseries/d7g7/mm23/data",
             "https://www.ons.gov.uk/economy/inflationandpriceindices"),
            ("Unemployment", "employmentandlabourmarket/peoplenotinwork/unemployment/timeseries/mgsx/lms/data",
             "https://www.ons.gov.uk/employmentandlabourmarket/peoplenotinwork/unemployment")):
        try:
            m = json.loads(fetch("https://www.ons.gov.uk/" + path))["months"]
            out["rows"].append({"name": name, "value": float(m[-1]["value"]), "prev": float(m[-2]["value"]),
                                "when": m[-1]["label"].title(), "link": link})
        except Exception as e:
            print("  %s failed: %s" % (name, type(e).__name__))
    if not out["rows"]:
        raise RuntimeError("no economy data")
    return out


def claude_release_notes(url, days):
    """Feature headlines from Claude's official release notes page (newest first)."""
    page = fetch(url).decode("utf-8", "replace")
    page = re.sub(r"(?s)<script.*?</script>|<style.*?</style>", "", page)
    parts = re.split(r"(?s)<h3[^>]*>(.*?)</h3>", page)
    out, cutoff = [], NOW - timedelta(days=days)
    txt = lambda h: clean(h)
    for k in range(1, len(parts) - 1, 2):
        try:
            when = datetime.strptime(txt(parts[k]), "%B %d, %Y").replace(hour=12, tzinfo=timezone.utc)
        except ValueError:
            continue
        if when < cutoff:
            break
        body = parts[k + 1]
        paras = [txt(x) for x in re.findall(r"(?s)<p[^>]*>(.*?)</p>", body)]
        heads = [txt(x) for x in re.findall(r"(?s)<(?:h4|b|strong)[^>]*>(.*?)</(?:h4|b|strong)>", body)]
        for h in heads:
            if h in paras:  # a feature title (sub-headings that are only link labels are skipped)
                i = paras.index(h)
                desc = paras[i + 1] if i + 1 < len(paras) else ""
                out.append({"title": h, "link": url, "source": "Claude release notes", "summary": clean(desc, 180),
                            "time": when.isoformat(), "outlets": 1})
    return out


def block_claude(b):
    """What's new in Claude (official release notes, plus news coverage); optionally a popular official video
    ("videos" in the box's settings; Claude videos now go in Learn Claude's "New to try" instead)."""
    items = []
    try:
        items += claude_release_notes(b["release_notes"], b.get("max_age_days", 14))[: b.get("max_release_notes", 2)]
    except Exception as e:
        print("  release notes failed:", type(e).__name__)
    news = []
    for q in b.get("also_search", []):
        try:
            found = keep_relevant(google(q, b.get("max_age_days", 14)), b.get("title_must"), b.get("exclude"))
            if b.get("news_topic"):  # product news (launches, features), not company finance
                found = [i for i in found if any(re.search(r"\b%s" % re.escape(k), i["title"].lower()) for k in b["news_topic"])]
            news += found
        except Exception as e:
            print("  search failed:", q, type(e).__name__)
    items += cap_per_source(fresh_first(recent(news, b.get("max_age_days", 14), b.get("rank_keywords")), b.get("fresh_days", 7)),
                            b.get("max_news", 2), 1)
    out = {"items": items}
    cands = []
    for ch in b.get("videos", []):  # most-viewed recent videos on the official channels that are about Claude
        try:
            xml = fetch("https://www.youtube.com/feeds/videos.xml?channel_id=" + ch["channel"]).decode("utf-8", "replace")
        except Exception as e:
            print("  YouTube feed failed:", ch["channel_name"], type(e).__name__)
            continue
        for e in re.findall(r"(?s)<entry>(.*?)</entry>", xml):
            title = html.unescape(re.search(r"(?s)<title>(.*?)</title>", e).group(1)).strip()
            when = datetime.fromisoformat(re.search(r"<published>(.*?)</published>", e).group(1))
            views = re.search(r'views="(\d+)"', e)
            low = title.lower()
            if when < NOW - timedelta(days=b.get("video_days", 45)) or "claude" not in low:
                continue
            if any(x in low for x in b.get("video_exclude", [])):
                continue
            v = int(views.group(1)) if views else 0
            vid = re.search(r"<yt:videoId>(.*?)</yt:videoId>", e).group(1)
            cands.append({"title": title, "link": "https://www.youtube.com/watch?v=" + vid, "time": when.isoformat(),
                          "channel": ch["channel_name"], "views": v})
    cands.sort(key=lambda v: -v["views"])
    if cands:
        out["videos"] = cands[:5]  # the page shows the most-viewed one you haven't watched yet
        out["video"] = cands[0]
    return out


CH_API = "https://api.company-information.service.gov.uk"
CH_SITE = "https://find-and-update.company-information.service.gov.uk"
_CH_DESC = None


def ch_descriptions():
    """Companies House's own wording for each filing type (companieshouse/api-enumerations on GitHub)."""
    global _CH_DESC
    if _CH_DESC is None:
        _CH_DESC = {}
        try:
            text = fetch("https://raw.githubusercontent.com/companieshouse/api-enumerations/master/"
                         "filing_history_descriptions.yml").decode("utf-8", "replace")
            in_desc = False
            for line in text.splitlines():
                if re.match(r"^\S", line):
                    in_desc = line.strip().startswith("description:")
                    continue
                m = re.match(r"""^\s+'?([a-z0-9-]+)'?\s*:\s*"(.*)"\s*$""", line) if in_desc else None
                if m:
                    _CH_DESC[m.group(1)] = m.group(2)
        except Exception as e:
            print("  Companies House descriptions failed:", type(e).__name__)
    return _CH_DESC


def ch_text(f):
    """Readable text for one filing, e.g. 'Appointment of Jane Smith as a director on 1 December 2026'."""
    vals = f.get("description_values") or {}
    tpl = ch_descriptions().get(f.get("description", "")) or vals.get("description") or \
        (f.get("description") or "").replace("-", " ").capitalize()

    def fill(m):
        v = vals.get(m.group(1), "")
        if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            v = datetime.strptime(v, "%Y-%m-%d").strftime("%-d %B %Y")
        return v if isinstance(v, str) else ""
    return re.sub(r"\s+", " ", re.sub(r"\{(\w+)\}", fill, tpl).replace("**", "")).strip(" ,")


def block_companies_house(b):
    """Recent Companies House filings (accounts, directors, charges, capital...) for the lenders you track.

    Needs a free Companies House API key in the COMPANIES_HOUSE_API_KEY secret
    (developer.company-information.service.gov.uk). Each filing links to its PDF on the Companies House website.
    """
    key = os.environ.get("COMPANIES_HOUSE_API_KEY", "").strip()
    if not key:
        return {"items": [], "note": "Waiting for a Companies House API key (the COMPANIES_HOUSE_API_KEY secret)."}
    auth = "Basic " + base64.b64encode((key + ":").encode()).decode()
    cut = (NOW - timedelta(days=b.get("days", 30))).date().isoformat()
    items, failed = [], []
    for c in b["companies"]:
        req = urllib.request.Request(CH_API + "/company/%s/filing-history?items_per_page=25" % c["number"],
                                     headers={"Authorization": auth, "User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.load(r)
        except Exception as e:
            print("  Companies House failed for", c["name"], getattr(e, "code", type(e).__name__))
            failed.append(c["name"])
            continue
        n = 0
        full = c["name"] in b.get("full_detail", [])  # e.g. Intriva and Fluro: every kind of filing, with links
        for f in data.get("items", []):
            if f.get("date", "") < cut or f.get("category") not in b["categories"]:
                continue
            if any(x in ch_text(f).lower() for x in b.get("skip_text", [])):  # routine filings
                continue
            # Everyone else: only people changes (director appointments and resignations), headline only
            if not full and not (f.get("category") == "officers" and f.get("type", "")[:2] in ("AP", "TM")):
                continue
            tid = f.get("transaction_id")
            link = (CH_SITE + "/company/%s/filing-history/%s/document?format=pdf&download=0" % (c["number"], tid) if tid
                    else CH_SITE + "/company/%s/filing-history" % c["number"])
            items.append({"title": ch_text(f), "link": link if full else "", "key": "ch:%s:%s" % (c["number"], tid or f.get("date")),
                          "source": "Companies House · " + c["entity"],
                          "summary": f.get("type", ""), "time": f["date"] + "T12:00:00+00:00", "tag": c["name"], "outlets": 1,
                          "_prio": c.get("priority", 1)})
            n += 1
            if n >= b.get("per_company", 3):
                break
        time.sleep(0.3)
    if failed and len(failed) == len(b["companies"]):
        raise RuntimeError("Companies House API unavailable")
    # Original companies first; companies added later ("priority": 2) only fill the places left, newest first
    limit = b.get("limit", 8)
    first = sorted([i for i in items if i["_prio"] == 1], key=lambda i: i["time"], reverse=True)[:limit]
    rest = sorted([i for i in items if i["_prio"] != 1], key=lambda i: i["time"], reverse=True)[: limit - len(first)]
    items = sorted(first + rest, key=lambda i: i["time"], reverse=True)
    for i in items:
        i.pop("_prio", None)
    return {"items": items,
            "note": "Last %d days: director changes for each company; every filing, with links, for %s." % (
                b.get("days", 30), " and ".join(b.get("full_detail", [])) or "none")}


def block_prices(b):
    """Filled in on the page from prices.json (updated every 12 hours by prices.yml)."""
    return {}


# Learn Claude: a step-by-step list from report_config.json (ticks are saved in the browser), plus
# "New to try": lessons that newly appear on Claude Academy and new videos in Claude's tutorial playlists.
LEARN_FILE = "learn_new.json"  # Academy lessons seen so far (with the day first found) and recent playlist videos
ACADEMY_KIND = {"tutorials": "Tutorial", "courses": "Course", "use-cases": "Use case"}


def top_headlines(report, n=5):
    """The day's top headlines, ranked by how many outlets carried each story (report order breaks ties)."""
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


def block_learn(b):
    keys = ("title", "link", "source", "kind", "length", "video", "why", "tips", "try", "check", "pocketcasts")  # tips: 2-3 short bullets from the lesson  # try: practice prompt; check: a question to ask yourself
    out = {"steps": [{k: s[k] for k in keys if k in s} for s in b["steps"]]}
    if b.get("check_label"):   # label for the check line (default on the page: "Now question it")
        out["check_label"] = b["check_label"]
    if b.get("up_next") is False:  # lessons you dip into (e.g. podcasts): not suggested in the Up next card
        out["up_next"] = False
    if b.get("claude_summary"):  # a "✦ Claude" link on each lesson for a 3-bullet summary, as on news stories
        out["claude_summary"] = True
    return out


def academy_lessons(url):
    """Lessons listed on a Claude Academy page (public pages; its robots.txt allows these)."""
    page = fetch(url, timeout=30).decode("utf-8", "replace")
    out, seen = [], set()
    for m in re.finditer(r'<a\b[^>]*href="/(tutorials|courses|use-cases)/([a-z0-9-]+)"[^>]*>(.*?)</a>', page, re.S):
        link = "https://academy.claude.com/%s/%s" % (m.group(1), m.group(2))
        parts = [p for p in (clean(x) for x in re.split(r"<[^>]+>", m.group(3))) if p and p != "·"]
        if link in seen or not parts:
            continue
        seen.add(link)
        title = parts[0]
        if title.startswith("For ") and m.group(2).startswith("ai-fluency"):  # "For builders" -> "AI Fluency for builders"
            title = "AI Fluency f" + title[1:]
        length = next((p for p in parts if re.fullmatch(r"[\d.]+ (?:min|hr)", p)), "")
        out.append({"link": link, "title": title, "kind": ACADEMY_KIND[m.group(1)], "length": length})
    return out


def yt_videos(feed, source, days, must=None):
    """Videos from a YouTube channel or playlist feed in the last `days` (no Shorts)."""
    xml = fetch("https://www.youtube.com/feeds/videos.xml?" + feed, timeout=30).decode("utf-8", "replace")
    out = []
    for e in re.findall(r"(?s)<entry>(.*?)</entry>", xml):
        vid, title, pub = (re.search(r"<%s>(.*?)</%s>" % (t, t), e) for t in ("yt:videoId", "title", "published"))
        if not (vid and title and pub):
            continue
        when, low = datetime.fromisoformat(pub.group(1)), title.group(1).lower()
        if when < NOW - timedelta(days=days) or "#shorts" in low or (must and must not in low):
            continue
        views = re.search(r'views="(\d+)"', e)
        out.append({"title": clean(title.group(1)), "link": "https://www.youtube.com/watch?v=" + vid.group(1),
                    "kind": "", "source": source, "date": when.date().isoformat(), "video": True,
                    "views": int(views.group(1)) if views else 0})
    return out


def block_learn_new(b):
    """Checked once a day (and again when these settings change). Lessons already on Claude Academy at the
    first check are never shown as new."""
    import hashlib
    from zoneinfo import ZoneInfo
    today = NOW.astimezone(ZoneInfo("Europe/London")).date().isoformat()
    days = b.get("days", 30)
    sig = hashlib.sha256(json.dumps([b.get(k) for k in ("academy", "playlists", "channels", "days")],
                                    sort_keys=True).encode()).hexdigest()[:12]
    try:
        cache = json.load(open(LEARN_FILE, encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    if cache.get("checked") != today or cache.get("sig") != sig:
        seen, first_check, ok = cache.get("seen", {}), not cache.get("seen"), False
        for url in b.get("academy", []):
            try:
                lessons = academy_lessons(url)
            except Exception as e:
                print("  Claude Academy page failed:", url, type(e).__name__, e)
                continue
            ok = ok or bool(lessons)
            for l in lessons:
                if l["link"] not in seen:
                    seen[l["link"]] = {"found": "" if first_check else today, "title": l["title"],
                                       "kind": l["kind"], "length": l["length"]}
        vids, vids_ok = [], False  # playlists first, so a video in one is labelled with its playlist
        feeds = [("playlist_id=" + p["id"], "Claude on YouTube · " + p["name"], None) for p in b.get("playlists", [])] + \
                [("channel_id=" + c["id"], c["name"] + " on YouTube", c.get("must")) for c in b.get("channels", [])]
        for feed, source, must in feeds:
            try:
                vids += yt_videos(feed, source, days, must)
                vids_ok = True
            except Exception as e:
                print("  YouTube feed failed:", source, type(e).__name__, e)
        cache = {"checked": today if ok else cache.get("checked", ""), "sig": sig if ok else cache.get("sig", ""),
                 "seen": seen, "videos": vids if vids_ok else cache.get("videos", [])}
        with open(LEARN_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=1, ensure_ascii=False, sort_keys=True)
    curated = set(s["link"] for sec in json.load(open("report_config.json", encoding="utf-8"))["sections"]
                  for x in sec["blocks"] for s in x.get("steps", []))
    cut = (NOW - timedelta(days=days)).date().isoformat()
    found = [{"title": v["title"], "link": k, "kind": v["kind"], "length": v.get("length", ""),
              "source": "Claude Academy", "date": v["found"]} for k, v in cache.get("seen", {}).items() if v.get("found")]
    # New Academy lessons first (newest first), then the most-watched videos
    found.sort(key=lambda l: l["date"], reverse=True)
    vids = sorted(cache.get("videos", []), key=lambda v: -v.get("views", 0))
    lessons, titles = {}, set()
    for l in found + vids:
        t = l["title"].lower()
        if l["date"] < cut or l["link"] in curated or l["link"] in lessons or t in titles:
            continue  # a video can be in more than one playlist, or uploaded twice
        lessons[l["link"]] = l
        titles.add(t)
    # The page shows the first `max` you haven't ticked; the rest refill the box as you tick or watch them
    return {"lessons": list(lessons.values())[: b.get("pool", 15)], "show": b.get("max", 6), "checked": cache.get("checked", "")}


HANDLERS = {"feed": block_feed, "search": block_search, "companies": block_companies,
            "swap": block_swap, "prices": block_prices, "etfs": block_etfs, "manual_prices": block_manual_prices, "sales": block_sales, "home_values": block_home_values, "listings": block_listings, "price": block_price, "watchlist": block_watchlist, "economy": block_economy, "claude": block_claude, "companies_house": block_companies_house,
            "learn": block_learn, "learn_new": block_learn_new}


def next_event(n):
    """Next F1 race (Jolpica F1 API) or next Premier League match for a team (fixturedownload.com)."""
    if n["type"] == "f1":
        r = json.loads(fetch("https://api.jolpi.ca/ergast/f1/current/next.json"))["MRData"]["RaceTable"]["Races"]
        if not r:
            return None
        r = r[0]
        sessions = []  # for the race-day banner: qualifying, sprint and race times
        for key, label in (("SprintQualifying", "Sprint qualifying"), ("Sprint", "Sprint"), ("Qualifying", "Qualifying")):
            if r.get(key, {}).get("time"):
                sessions.append({"name": label, "time": "%sT%sZ" % (r[key]["date"], r[key]["time"][:5])})
        if r.get("time"):
            sessions.append({"name": "Race", "time": "%sT%sZ" % (r["date"], r["time"][:5])})
        return {"what": r["raceName"], "where": r["Circuit"]["Location"]["locality"], "sessions": sorted(sessions, key=lambda x: x["time"]),
                "time": "%sT%s" % (r["date"], r.get("time", "12:00:00Z")[:5]) + "Z" if r.get("time") else r["date"]}
    season = NOW.year if NOW.month >= 7 else NOW.year - 1
    games = json.loads(fetch("https://fixturedownload.com/feed/json/epl-%d" % season))
    team = n["team"]
    # a match stays "next" until 3 hours after kick-off, so the match-day banner can say it is on now
    upcoming = sorted((g for g in games if team in (g["HomeTeam"], g["AwayTeam"])
                       and datetime.fromisoformat(g["DateUtc"].replace(" ", "T").replace("Z", "+00:00")) > NOW - timedelta(hours=3)),
                      key=lambda g: g["DateUtc"])
    if not upcoming:
        return None
    g = upcoming[0]
    home = g["HomeTeam"] == team
    return {"what": ("%s (H)" if home else "%s (A)") % (g["AwayTeam"] if home else g["HomeTeam"]),
            "home": g["HomeTeam"], "away": g["AwayTeam"], "where": g["Location"], "time": g["DateUtc"].replace(" ", "T")}


def last_result(n):
    """Latest F1 race podium (Jolpica F1 API), or a team's latest Premier League result (fixturedownload.com)."""
    if n["type"] == "f1":
        races = json.loads(fetch("https://api.jolpi.ca/ergast/f1/current/last/results.json"))["MRData"]["RaceTable"]["Races"]
        if not races:
            return None
        r = races[0]
        podium = " ".join("%s. %s" % (x["position"], x["Driver"]["familyName"]) for x in r["Results"][:3])
        return {"text": "Last race: %s – %s" % (r["raceName"], podium), "date": r["date"]}
    season = NOW.year if NOW.month >= 7 else NOW.year - 1
    games = json.loads(fetch("https://fixturedownload.com/feed/json/epl-%d" % season))
    team = n["team"]
    played = sorted((g for g in games if team in (g["HomeTeam"], g["AwayTeam"]) and g.get("HomeTeamScore") is not None),
                    key=lambda g: g["DateUtc"])
    if not played:
        return None
    g = played[-1]
    us, them = (g["HomeTeamScore"], g["AwayTeamScore"]) if g["HomeTeam"] == team else (g["AwayTeamScore"], g["HomeTeamScore"])
    outcome = "Won" if us > them else "Lost" if us < them else "Drew"
    return {"text": "Last: %s %d\u2013%d %s (%s)" % (g["HomeTeam"], g["HomeTeamScore"], g["AwayTeamScore"], g["AwayTeam"], outcome),
            "date": g["DateUtc"][:10]}


def ordinal(n):
    return "%d%s" % (n, "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th"))


def standing(n):
    """F1 drivers' championship top 3 (Jolpica F1 API), or a team's Premier League position worked out from results."""
    if n["type"] == "f1":
        d = json.loads(fetch("https://api.jolpi.ca/ergast/f1/current/driverStandings.json"))["MRData"]["StandingsTable"]
        if not d.get("StandingsLists"):
            return None
        lst = d["StandingsLists"][0]
        top = " · ".join("%s. %s %s" % (x["position"], x["Driver"]["familyName"], x["points"]) for x in lst["DriverStandings"][:3])
        return {"text": "Drivers' standings after round %s: %s" % (lst["round"], top)}
    season = NOW.year if NOW.month >= 7 else NOW.year - 1
    games = json.loads(fetch("https://fixturedownload.com/feed/json/epl-%d" % season))
    table = {}
    for g in games:
        if g.get("HomeTeamScore") is None or g.get("AwayTeamScore") is None:
            continue
        for team, gf, ga in ((g["HomeTeam"], g["HomeTeamScore"], g["AwayTeamScore"]),
                             (g["AwayTeam"], g["AwayTeamScore"], g["HomeTeamScore"])):
            t = table.setdefault(team, {"p": 0, "pts": 0, "gf": 0, "ga": 0})
            t["p"] += 1
            t["gf"] += gf
            t["ga"] += ga
            t["pts"] += 3 if gf > ga else 1 if gf == ga else 0
    order = sorted(table, key=lambda k: (-table[k]["pts"], -(table[k]["gf"] - table[k]["ga"]), -table[k]["gf"], k))
    team = n["team"]
    if team not in table:
        return None
    t = table[team]
    return {"text": "Premier League: %s of %d · %d pts from %d games (goal difference %+d)"
                    % (ordinal(order.index(team) + 1), len(order), t["pts"], t["p"], t["gf"] - t["ga"])}


def todays_tips():
    """One Claude tip and one general AI tip, a different pair each day (tips.json)."""
    try:
        t = json.load(open("tips.json", encoding="utf-8"))
    except Exception:
        return None
    n = (NOW.date() - datetime(2026, 1, 1).date()).days
    return {k: t[k][n % len(t[k])] for k in ("claude", "ai") if t.get(k)}


def weekly_recap():
    """Sundays: the week's biggest stories (most outlets, most days seen) from the daily archive."""
    from zoneinfo import ZoneInfo
    today = NOW.astimezone(ZoneInfo("Europe/London")).date()
    if today.weekday() != 6:
        return None
    clusters = []
    for k in range(1, 8):
        d = (today - timedelta(days=k)).isoformat()
        try:
            rep = json.load(open("archive/%s.json" % d, encoding="utf-8"))
        except Exception:
            continue
        for sec in rep["sections"]:
            if sec["name"].startswith(("4.", "5.")):
                continue
            for b in sec["blocks"]:
                for i in b.get("items") or []:
                    if not i.get("title"):
                        continue
                    w = headline_words(i["title"])
                    for c in clusters:
                        if same_story(w, c["words"]):
                            c["days"].add(d)
                            c["outlets"] = max(c["outlets"], int(i.get("outlets") or 1))
                            break
                    else:
                        clusters.append({"words": w, "item": dict(i, box=b["name"]), "days": {d}, "outlets": int(i.get("outlets") or 1)})
    if not clusters:
        return None
    clusters.sort(key=lambda c: (c["outlets"] + len(c["days"]), c["item"].get("time") or ""), reverse=True)
    out = {"items": [c["item"] for c in clusters[:5]]}
    try:  # portfolio change over the last 7 days, compounded from the daily changes (pf_history.json)
        hist = json.load(open("pf_history.json", encoding="utf-8"))
        days = [v for d, v in hist.items() if d > (today - timedelta(days=7)).isoformat()]
        if days:
            g = 1.0
            for v in days:
                g *= 1 + v / 100.0
            out["portfolio_week"] = round((g - 1) * 100, 2)
            out["portfolio_days"] = len(days)
    except Exception:
        pass
    return out


HISTORY_FILE = "seen_history.json"  # headlines shown on each UK day, to flag stories that are new today


def mark_new(out):
    """Flag stories that did not appear in any report from the previous 3 UK days (same link or same story)."""
    from zoneinfo import ZoneInfo
    today = NOW.astimezone(ZoneInfo("Europe/London")).date()
    try:
        hist = json.load(open(HISTORY_FILE, encoding="utf-8"))
    except Exception:
        hist = {}
    earlier = [d for d in hist if d < today.isoformat() and d >= (today - timedelta(days=3)).isoformat()]
    links = set(l for d in earlier for l in hist[d].get("links", []))
    words = [headline_words(t) for d in earlier for t in hist[d].get("titles", [])]
    shown = {"links": [], "titles": []}
    for sec in out["sections"]:
        for b in sec["blocks"]:
            for i in b.get("items") or []:
                if not i.get("title"):
                    continue
                if earlier and (i.get("source") or "").startswith("Companies House"):
                    i["new"] = (i.get("link") or i.get("key")) not in links  # filings: by link/id (two companies can file the same wording)
                elif earlier:  # nothing to compare with on the very first day
                    w = headline_words(i["title"])
                    i["new"] = i.get("link") not in links and not any(same_story(w, x) for x in words)
                shown["links"].append(i.get("link") or i.get("key"))
                shown["titles"].append(i["title"])
    # Keep every story shown at any point today (the news refreshes hourly), so tomorrow's NEW badges
    # compare with everything you could have seen today, not only the last update
    before = hist.get(today.isoformat(), {"links": [], "titles": []})
    shown["links"] = list(dict.fromkeys(before.get("links", []) + shown["links"]))
    shown["titles"] = list(dict.fromkeys(before.get("titles", []) + shown["titles"]))
    hist[today.isoformat()] = shown
    hist = {d: v for d, v in hist.items() if d >= (today - timedelta(days=7)).isoformat()}
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(hist, f, indent=1, ensure_ascii=False, sort_keys=True)


def main():
    cfg = json.load(open("report_config.json", encoding="utf-8"))
    out = {"title": cfg["title"], "updated": NOW.isoformat(timespec="minutes"), "sections": [], "kept": []}
    good = last_good_blocks()
    for sec in cfg["sections"]:
        s = {"name": sec["name"], "blocks": []}
        if sec.get("screen"):   # its own screen (tab) in the installed app, e.g. "board"
            s["screen"] = sec["screen"]
        if sec.get("time_filter"):  # "I have 5 / 15 / 30 min" buttons (Career)
            s["time_filter"] = sec["time_filter"]
        for b in sec["blocks"]:
            fails_before = FETCH_FAILS[0]
            try:
                data = HANDLERS[b["type"]](b)
            except Exception as e:  # one failing source shouldn't break the report
                print("Failed:", b["name"], type(e).__name__, e)
                data = {"error": "Couldn't load this today."}
            # A source failed and the box came out thinner than before: keep today's earlier stories for it
            old = good.get(b["name"]) or []
            if FETCH_FAILS[0] > fails_before and old and isinstance(data.get("items", []), list) \
                    and len(data.get("items") or []) < len(old):
                cut = NOW - timedelta(days=b.get("max_age_days", 14))
                items = data.get("items") or []
                have = set(i.get("link") for i in items) | set(i.get("title") for i in items)
                for i in old:
                    if len(items) >= len(old):
                        break
                    if (i.get("link") in have or i.get("title") in have or not i.get("time")
                            or datetime.fromisoformat(i["time"]) < cut):
                        continue
                    items.append(i)
                if b.get("type") == "companies":  # keep the original companies first and the box limit
                    prio = {c["name"]: c.get("priority", 1) for c in b["companies"]}
                    items.sort(key=lambda i: prio.get(i.get("tag"), 1))
                    if b.get("limit"):
                        items = items[: b["limit"]]
                data["items"] = items
                data.pop("error", None)
                out["kept"].append(b["name"])
                print("  kept earlier stories for", b["name"], "(a source was unavailable)")
            data.update({"name": b["name"], "type": b["type"]})
            if b.get("tab"):  # short name for the Learn and Career sub-tabs
                data["tab"] = b["tab"]
            if b.get("tab_only"):  # shown only on its sub-tab, not under All (e.g. new episodes, also in New this week)
                data["tab_only"] = True
            if not b.get("tab_only"):  # a box shown only on its own sub-tab doesn't stop later boxes repeating its stories
                SHOWN.extend(headline_words(i["title"]) for i in data.get("items") or [] if i.get("title"))
            s["blocks"].append(data)
            print(b["name"], "->", len(data.get("items", [])) if "items" in data else
                  {k: v for k, v in data.items() if k not in ("name", "type")})
        out["sections"].append(s)
    save_google_cache()
    mark_new(out)
    out["tips"] = todays_tips()
    try:  # "Today in 60 seconds": the day's most-covered headlines (no AI)
        from zoneinfo import ZoneInfo
        bullets = top_headlines(out)
        if bullets:
            out["briefing"] = {"date": NOW.astimezone(ZoneInfo("Europe/London")).date().isoformat(),
                               "bullets": bullets, "by": "headlines", "made": out["updated"]}
    except Exception as e:
        print("Briefing failed:", type(e).__name__, e)
    try:
        out["recap"] = weekly_recap()
    except Exception as e:
        print("Recap failed:", type(e).__name__, e)
    with open("report.json", "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()

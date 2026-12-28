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
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta, timezone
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
        title = re.sub(r"\s+[-\u2013\u2014|]\s*(?:YouTube)?\s*$", "", title)   # "... Product -": the publisher's own title ended in a dash
        dt = parse_date(it.findtext("pubDate"))
        if title and link:
            item = {"title": title, "link": link, "source": source,
                    "summary": clean(it.findtext("description"), 180) if "news.google" not in url else "",
                    "time": dt.isoformat() if dt else None}
            mins = item_minutes(it)
            if mins:
                item["mins"] = mins
            pic = feed_picture(it)
            if pic:
                item["pic"] = pic   # taken out again by gather_pictures()
            out.append(item)
    links = [i["link"] for i in out]
    for i in out:   # a podcast that gives every episode the same page: "read" and "new" go by the link, so tell them apart
        if links.count(i["link"]) > 1 and "#" not in i["link"]:
            i["link"] += "#" + re.sub(r"[^a-z0-9]+", "-", i["title"].lower()).strip("-")[:50]
    return out


def feed_picture(it):
    """The picture a feed gives with a story: {"url", "by"}. The smallest one at least 200 pixels wide, or the only one."""
    found = []
    for el in it.iter():
        tag, url = el.tag.split("}")[-1], el.get("url") or ""
        image = tag == "thumbnail" or (el.get("type") or "").startswith("image") or el.get("medium") == "image" or \
            (tag == "content" and re.search(r"\.(jpe?g|png|webp)(\?|$)", url))
        if tag in ("thumbnail", "content", "enclosure") and image and url.startswith("https://"):
            by = next((c.text for c in el if c.tag.endswith("}credit") and c.text), None)
            found.append((int(el.get("width") or 0) if (el.get("width") or "0").isdigit() else 0, url, by))
    if not found:
        return None
    wide = sorted(f for f in found if f[0] >= 200) or found
    return dict({"url": wide[0][1]}, **({"by": clean(wide[0][2])} if wide[0][2] else {}))


def gather_pictures(out, cfg, before):
    """Pictures for the boxes that ask for them ("pictures": true), as {link: {"url", "by"}}, kept apart from the stories.

    Publishers let their feeds be read for personal use; showing their photos to everyone would need permission. So the
    pictures are part of the private report (scripts/split_report.py) and are left out altogether without private mode.
    Only the address is kept: the reading device loads the photo from the publisher. before = the last report's pictures,
    for stories carried over from an earlier build."""
    wanted, pics = {b["name"] for s in cfg["sections"] for b in s["blocks"] if b.get("pictures")}, {}
    for sec in out["sections"]:
        for b in sec["blocks"]:
            for i in (b.get("items") or []) + (b.get("videos") or []):
                link, pic = i.get("link") or "", i.get("pic")
                video = re.match(r"https://www\.youtube\.com/watch\?v=([\w-]{11})$", link)
                if video:
                    pic = {"url": "https://i.ytimg.com/vi/%s/mqdefault.jpg" % video.group(1)}
                if b.get("name") in wanted and (pic or before.get(link)):
                    pics[link] = pic or before[link]

    def strip(o):   # every copy of a story, wherever it went
        if isinstance(o, dict):
            if "link" in o and "title" in o:
                o.pop("pic", None)
            for v in o.values():
                strip(v)
        elif isinstance(o, list):
            for v in o:
                strip(v)
    strip(out)
    return pics if PRIVATE_MODE else {}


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
GOOGLE_PRIVATE_FILE = "google_cache.private.json"   # private mode: the private sections' searches
GPUBLIC = set()                                     # searches made by public sections in this run
IN_PRIVATE = [False]                                # True while a private section's box is being built (private mode)
GCACHE = {}
for _f in (GOOGLE_CACHE_FILE, GOOGLE_PRIVATE_FILE):
    try:
        GCACHE.update(json.load(open(_f, encoding="utf-8")))
    except Exception:
        pass
# Private mode (scripts/vault.py): with the PRIVATE_PASSPHRASE secret set, the private sections are sealed before
# anything is saved, and nothing about them goes to the job log (which anyone can read) or into public issues.
PRIVATE_MODE = bool(os.environ.get("PRIVATE_PASSPHRASE", "").strip())
PRIVATE_LOG = []     # what the private boxes printed, kept with the private files instead
PRIVATE_CONFIG = "private_config.json"


def load_config():
    """report_config.json with the private sections' boxes and dates filled in from private_config.json. Without that
    file (private mode, outside a job) the private sections simply have no boxes."""
    cfg = json.load(open("report_config.json", encoding="utf-8"))
    try:
        priv = json.load(open(PRIVATE_CONFIG, encoding="utf-8"))
    except (OSError, ValueError):
        priv = {}
    for sec in cfg["sections"]:
        if sec.get("private"):
            sec["blocks"] = ((priv.get("sections") or {}).get(sec["name"]) or {}).get("blocks", [])
        for b in sec["blocks"]:   # settings of a public box that are better kept private
            b.update((priv.get("extra") or {}).get(b["name"], {}))
    for k in ("coming_up", "weather"):
        if k in priv:
            cfg[k] = priv[k]
    return cfg


class hushed:
    """In private mode, whatever a private box prints goes to the private log instead of the public job log."""
    def __init__(self, on):
        self.on = on

    def __enter__(self):
        IN_PRIVATE[0] = self.on
        if self.on:
            self.saved, self.buf = (sys.stdout, sys.stderr), io.StringIO()
            sys.stdout = sys.stderr = self.buf

    def __exit__(self, *exc):
        IN_PRIVATE[0] = False
        if self.on:
            sys.stdout, sys.stderr = self.saved
            PRIVATE_LOG.append(self.buf.getvalue())
        return False


def crashed(kind, value, tb):
    """Private mode: an unexpected crash shows where it happened, not the values involved."""
    while tb.tb_next:
        tb = tb.tb_next
    print("Build stopped:", kind.__name__, "in", tb.tb_frame.f_code.co_name, "line", tb.tb_lineno, file=sys.stderr)


if PRIVATE_MODE:
    sys.excepthook = crashed


def board_file(url, name):
    """A file the family board publishes: readable there while its private mode is off, else inside its encrypted
    bundle (the two repositories share one passphrase)."""
    try:
        return json.loads(fetch(url))
    except urllib.error.HTTPError as e:
        if e.code != 404 or not PRIVATE_MODE:
            raise
    import vault
    env = json.loads(fetch(url.rsplit("/", 1)[0] + "/private/board.enc"))
    return json.loads(json.loads(vault.decrypt(env, pw=os.environ["PRIVATE_PASSPHRASE"].strip()))[name])


GOOGLE_FAILS = 0     # failures in a row this run; after 3, stop asking Google until the next run
FETCH_FAILS = [0]    # all failed fetches this run (used to keep the last good stories for a box)


def google(q, days=None):
    global GOOGLE_FAILS
    key = "%s|%s" % (q, days)
    hit = GCACHE.get(key)
    if not IN_PRIVATE[0]:
        GPUBLIC.add(key)
    age = (NOW - datetime.fromisoformat(hit["at"])).total_seconds() / 3600 if hit else None
    if hit and age < GOOGLE_FRESH_HOURS:
        return [dict(i) for i in hit["items"]]
    if GOOGLE_FAILS >= 3:  # Google is refusing this run: don't keep knocking
        if hit and age < GOOGLE_KEEP_HOURS:
            return [dict(i) for i in hit["items"]]
        FETCH_FAILS[0] += 1   # with saved results nothing is missing
        raise RuntimeError("Google News unavailable this run")
    time.sleep(2)  # be gentle with Google News
    full = "%s when:%dd" % (q, days) if days else q  # ask Google News for recent stories only
    try:
        items = rss("https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": full, "hl": "en-GB", "gl": "GB", "ceid": "GB:en"}))
    except Exception:
        GOOGLE_FAILS += 1
        if hit and age < GOOGLE_KEEP_HOURS:
            print("  Google refused; using saved results for", q)
            return [dict(i) for i in hit["items"]]
        FETCH_FAILS[0] += 1
        raise
    GOOGLE_FAILS = 0
    GCACHE[key] = {"at": NOW.isoformat(timespec="minutes"), "items": items}
    return [dict(i) for i in items]


def save_google_cache():
    keep = {k: v for k, v in GCACHE.items()
            if (NOW - datetime.fromisoformat(v["at"])).total_seconds() / 3600 < GOOGLE_KEEP_HOURS}
    if PRIVATE_MODE:   # anything no public section asked for in this run counts as private
        with open(GOOGLE_PRIVATE_FILE, "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in keep.items() if k not in GPUBLIC}, f, ensure_ascii=False, separators=(",", ":"))
        keep = {k: v for k, v in keep.items() if k in GPUBLIC}
    with open(GOOGLE_CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(keep, f, ensure_ascii=False, separators=(",", ":"))


PREVIOUS = {}   # each box of the last report by its name, and when it was made: {name: (box, time)}
KEEP_BOX_HOURS = {"air_quality": 6, "tfl_stations": 12, "weekend": 24}   # how old a box may get when its source is down (others: 3 days)


def remember_previous():
    try:
        rep = json.load(open("report.json", encoding="utf-8"))
    except Exception:
        return
    for sec in rep.get("sections", []):
        for b in sec.get("blocks", []):
            if b.get("name") and not b.get("error"):
                PREVIOUS[b["name"]] = (b, b.get("kept_from") or rep["updated"])


def previous_block(kind):
    """The last report's box of this type ({} if there is none)."""
    old = next((b for b, _ in PREVIOUS.values() if b.get("type") == kind), {})
    return {k: v for k, v in old.items() if k != "kept_from"}


def kept_box(b):
    """What this box said last time, marked with when that was; None if that is too long ago."""
    old, at = PREVIOUS.get(b["name"]) or (None, None)
    if not old or old.get("type") != b["type"]:
        return None
    read = datetime.fromisoformat(at)
    if (NOW - read).total_seconds() / 3600 > KEEP_BOX_HOURS.get(b["type"], 72):
        return None
    if b["type"] == "tfl_stations" and read.astimezone(uk_now().tzinfo).date() < uk_now().date():
        return None   # "no trains today" was about yesterday
    return dict(old, kept_from=at)


def last_good_blocks():
    """Each box's stories from today's (and yesterday's) archive, to fall back on when a source fails."""
    from zoneinfo import ZoneInfo
    today = NOW.astimezone(ZoneInfo("Europe/London")).date()
    out = {}
    paths = ["archive/%s.json" % d.isoformat() for d in (today, today - timedelta(days=1))]
    for path in paths + (["report.json"] if PRIVATE_MODE else []):   # archives then hold only the public sections
        try:
            rep = json.load(open(path, encoding="utf-8"))
        except Exception:
            continue
        for sec in rep.get("sections", []):
            for b in sec.get("blocks", []):
                if b.get("items") and b.get("name") not in out:
                    out[b["name"]] = [dict((k, v) for k, v in i.items() if k not in ("earlier", "new"))
                                      for i in b["items"] if not i.get("earlier")]   # not those that had dropped out by the last build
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
    t = re.sub(r"(?<=\d),(?=\d)", "", re.sub(r"['\u2019]s\b", "", title.lower()))   # £781,000 is one word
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
    r"\bshare price\s*:|\bshares? (?:price )?(?:up|down|rises?|falls?) [\d.]+%|\bstock price (?:today|prediction|and data|forecast)|"
    r"stolen credit cards?: [\d,]+ recovered", re.I)
JUNK_SOURCES = ("tradingview", "tipranks", "traders union", "marketbeat", "simply wall st", "stocktitan", "marketscreener", "kalkine", "24/7 wall st", "journalarta", "howl.link")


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
            FETCH_FAILS[0] += 1
            continue
        if opts.get("must"):
            got = [i for i in got if any(k in (i["title"] + " " + i["summary"] + " " + i["source"]).lower() for k in opts["must"])]
        if opts.get("title_topic"):
            got = [dict(i, own_topic=True) for i in got if any(k in i["title"].lower() for k in opts["title_topic"])]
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
        items = [i for i in items if i.get("own_topic") or any(k in i["title"].lower() for k in b["title_topic"])]
    for i in items:
        i.pop("own_topic", None)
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
    items, failed, start = [], [], len(SHOWN)
    for c in b["companies"]:
        try:
            raw = google(c["q"], b["max_age_days"])
        except Exception as e:  # one company's search failing shouldn't empty the box
            print("  search failed:", c["name"], type(e).__name__)
            failed.append(c["name"])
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
    SHOWN[start:] = [headline_words(i["title"]) for i in items]   # a story cut by the limit may still be shown by a later box
    return {"items": items, "note": companies_note(b, items, failed), "failed": failed}


def companies_note(b, items, failed=()):
    """Which companies have no news; one whose search failed is not said to have none."""
    quiet = [c["name"] for c in b["companies"] if c.get("priority", 1) == 1 and c["name"] not in failed and not any(i.get("tag") == c["name"] for i in items)]
    return "No news in the last %d days for: %s" % (b["max_age_days"], ", ".join(quiet) or "none")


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
    old = previous_block("swap")
    if not prev and old.get("rate") and old.get("years") == term:   # the file starts afresh each month: compare with the last close shown
        if old["date"] < last[0]:
            prev = first = (old["date"], old["rate"])
        elif old["date"] == last[0] and old.get("change_day_bp") is not None:
            return old
    return {"rate": round(last[1], 3), "date": last[0],
            "change_day_bp": round((last[1] - prev[1]) * 100, 1) if prev else None,
            "change_month_bp": round((last[1] - first[1]) * 100, 1), "month_start": first[0],
            "years": term, "source": "Bank of England UK OIS (SONIA) spot curve, %g-year point" % term,
            "link": "https://www.bankofengland.co.uk/statistics/yield-curves"}


SALES_FILE = "sales_history.json"
LR_SPARQL = "https://landregistry.data.gov.uk/landregistry/query"
LR_SELECT = """PREFIX lrppi: <http://landregistry.data.gov.uk/def/ppi/>
PREFIX lrcommon: <http://landregistry.data.gov.uk/def/common/>
SELECT ?tx ?date ?amount ?paon ?saon ?street ?pc WHERE {
  %s
  ?tx lrppi:propertyAddress ?a ; lrppi:pricePaid ?amount ; lrppi:transactionDate ?date .
  OPTIONAL { ?a lrcommon:paon ?paon } OPTIONAL { ?a lrcommon:saon ?saon } OPTIONAL { ?a lrcommon:street ?street }
  OPTIONAL { ?a lrcommon:postcode ?pc }
  FILTER(?date >= "%s"^^<http://www.w3.org/2001/XMLSchema#date>)
} ORDER BY DESC(?date) LIMIT 100"""


def match_listings(sales):
    """Pair each sale with the OnTheMarket listing it most likely came from (same place, listed before it completed,
    gone or still showing within 9 months of completion, sold for 75-105% of the asking price; the closest price wins),
    and add that listing's asking price, photos and floor plan. Only listings seen since the box began can match."""
    try:
        arch = json.load(open(LISTINGS_FILE, encoding="utf-8")).get("archive") or {}
    except Exception:
        return
    for u in sales:
        place = u["place"].split(",")[0]
        best = None
        for a in arch.values():
            if a["place"] != place or not a.get("price") or a["first_seen"] > u["sold"]:
                continue
            last = datetime.strptime(a["last_seen"], "%Y-%m-%d").date()
            if (datetime.strptime(u["sold"], "%Y-%m-%d").date() - last).days > 270:
                continue
            ratio = u["price"] / float(a["price"])
            if 0.75 <= ratio <= 1.05 and (best is None or abs(1 - ratio) < abs(1 - best[0])):
                best = (ratio, a)
        if best:
            a = best[1]
            u.update({"asking": a["price"], "asking_qualifier": a.get("qualifier") or "", "listed": a["first_seen"],
                      "listing": a["link"], "photo": a.get("photo"), "photos": a.get("photos"), "floorplan": a.get("floorplan")})


def own_home_months():
    """Purchase months of the family's own homes (from the private HOME_VALUES secret): sales in those months are
    never shown, so the page can't reveal a home's address or price."""
    try:
        return {h["month"][:7] for h in json.loads(os.environ.get("HOME_VALUES", "") or "[]") if h.get("month")}
    except Exception:
        return set()


def block_sales(b):
    """Sold prices on the watched streets (HM Land Registry Price Paid Data, OGL v3.0) for the last b["days"] days,
    straight from Land Registry. Rooms and floor area, and the flats' size check, come from Family-board's
    daily check (b["url"]). Sales in the month one of the family's homes was bought are left out."""
    today = NOW.date().isoformat()
    cutoff = (NOW - timedelta(days=b["days"])).date().isoformat()
    hidden = own_home_months()
    if not hidden:
        raise RuntimeError("HOME_VALUES secret missing: sold prices are not shown without it")
    try:
        cache = json.load(open(SALES_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    conf = json.dumps(b, sort_keys=True) + "|v2"
    try:
        board = board_file(b["url"], "sales.json")
    except Exception as e:   # what it told us before is in the cache
        print("  Family-board's sales failed:", type(e).__name__)
        board = {}
    passed = set(cache.get("passed") or [])          # flat sales that met the size check
    details = dict(cache.get("details") or {})       # rooms, floor area and found date, kept once Family-board drops them
    for u in board.get("updates", []):
        if u.get("tx"):
            passed.add(u["tx"])
            details[u["tx"]] = {k: u[k] for k in ("rooms", "area", "found", "sold") if u.get(k)}
    skipped = set(board.get("skipped") or [])
    if cache.get("date") == today and cache.get("conf") == conf and cache.get("items") is not None:
        items = cache["items"]
    else:
        items = []
        for w in b["places"]:
            q = LR_SELECT % (w["match"], cutoff)
            rows = json.loads(fetch(LR_SPARQL + "?" + urllib.parse.urlencode({"query": q}), timeout=120,
                                    headers={"Accept": "application/sparql-results+json"}))["results"]["bindings"]
            for row in rows:
                r = {k: v["value"] for k, v in row.items()}
                if w.get("sized") and (r["tx"] in skipped or r["tx"] not in passed):
                    continue   # size not checked, or too small
                main = " ".join(x.title() for x in (r.get("paon", ""), r.get("street", "")) if x)
                addr = (r["saon"].title() + ", " + main) if r.get("saon") else main
                d = details.get(r["tx"], {})
                u = {"place": w["name"], "address": addr, "price": int(float(r["amount"])), "sold": r["date"][:10],
                     "found": d.get("found") or r["date"][:10], "tx": r["tx"]}
                if r.get("pc"):   # Rightmove's page for the postcode lists each sale, with photos and floor plans where kept
                    u["rightmove"] = "https://www.rightmove.co.uk/house-prices/%s.html" % r["pc"].lower().replace(" ", "-")
                for k in ("rooms", "area"):
                    if d.get(k):
                        u[k] = d[k]
                items.append(u)
    keep = [u for u in items if u["sold"][:7] not in hidden]
    match_listings(keep)
    shown = [{k: v for k, v in u.items() if k != "tx"} for u in keep]
    shown.sort(key=lambda u: u["sold"], reverse=True)
    ok = lambda d: (d.get("sold") or "")[:7] not in hidden   # never keep anything about a sale in an own-home month
    with open(SALES_FILE, "w", encoding="utf-8") as f:   # public: only what the page shows, plus size-checked ids
        json.dump({"date": today, "conf": conf, "items": keep,
                   "passed": sorted(t for t in passed if ok(details.get(t, {}))),
                   "details": {t: d for t, d in details.items() if ok(d) and d.get("sold", "") >= cutoff}},
                  f, ensure_ascii=False, indent=1)
    return {"items": shown, "checked": today, "days": b["days"]}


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
        except urllib.error.HTTPError as e:   # that month isn't out yet; any other trouble must not pass for it
            if e.code not in (404, 410):
                raise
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


def pooled_home_value(own, comps, readings, m, since, last, today):
    """A home's headline when website estimates are known: the average of two views of what it is worth.

      its own history: the purchase price moved with the tested index (own), averaged with any comparable sales (comps);
      the websites:    the latest reading from each property website (rel = its estimate / the purchase price, so no £ is
                       kept anywhere), moved on with the index since the month it was read.

    The two views are averaged in logs, the websites with weight pool["sites_weight"] (default a half). That share fades
    from 12 to 36 months after the reading, so an estimate nobody refreshes drifts back to the home's own history.
    own, comps and each reading are growth factors against the purchase price (1.02 = up 2%).
    Returns None without usable readings, else {"pct", "error", "sites", "read", "weight"}; error is the typical miss (%)
    from the two views' own typical misses and how far they rest on the same sales records (pool["overlap"])."""
    pool = m.get("pool") or {}
    latest = {}
    for x in readings:   # the newest reading from each website
        if x.get("source") and x.get("rel") and re.fullmatch(r"20\d\d-\d\d", x.get("month") or "") and x["month"] <= today[:7]:
            if x["source"] not in latest or x["month"] > latest[x["source"]]["month"]:
                latest[x["source"]] = x
    if not latest:
        return None
    hist = [own] + list(comps)
    a = sum(math.log(v) for v in hist) / len(hist)
    b = sum(math.log(x["rel"] * since(x["month"])) for x in latest.values()) / len(latest)
    read = max(x["month"] for x in latest.values())
    age = (int(today[:4]) - int(read[:4])) * 12 + int(today[5:7]) - int(read[5:7])
    w = float(pool.get("sites_weight", 0.5)) * min(1.0, max(0.0, (36 - age) / 24.0))
    ea = float(m.get("typical_error_with_comps", m.get("typical_error", 10)) if comps else m.get("typical_error", 10))
    eb, rho = float(pool.get("site_error", 10)), float(pool.get("overlap", 0.5))
    err = math.sqrt(((1 - w) * ea) ** 2 + (w * eb) ** 2 + 2 * rho * (1 - w) * w * ea * eb)
    return {"pct": math.exp((1 - w) * a + w * b) - 1, "error": err, "sites": sorted(latest), "read": read, "weight": w}


def block_home_values(b):
    """Estimated change in value of the family's homes since purchase (labels and percentages only).

    The homes are in the HOME_VALUES secret, never in this public repo. A made-up example of its shape:
    [{"label": "First home", "month": "2020-01", "region": "City of Bristol", "type": "Terraced",
      "estimates": [{"source": "Rightmove", "month": "2026-12", "rel": 1.02}, {"source": "Zoopla", "month": "2026-12", "rel": 0.97}]},
     {"label": "Second home", "month": "2015-06", "region": "City of York", "type": "Flat",
      "comps": [{"label": "Based on a similar flat sold in 2022", "month": "2022-03", "rel": 1.1}]}]
    month = purchase month; type = Detached, Semi_Detached, Terraced or Flat. Everything about money is a share of the
    purchase price, so no £ is kept: a comp's rel = its sale price / the purchase price; an estimate's rel = a property
    website's estimate / the purchase price, with the month it was read. With estimates, the headline is the average of
    the home's own history and the websites: see pooled_home_value().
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
    if cache.get("cfg") == cfg and cache.get("checked") == today and cache.get("csv"):
        return cache   # done for today (an empty "csv" means Land Registry didn't answer: try again on the next build)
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
            official = "%s %s" % (h["region"].replace("City of ", ""), type_name.get(h["type"], h["type"]))   # e.g. "York flats"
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
            # Website estimates, read by hand and kept in the secret as shares of the purchase price: the second view
            idx = bl if m.get("blend") else sr
            pooled = pooled_home_value(1 + pct, [1 + growth(c["month"], c["rel"]) for c in comps], h.get("estimates") or [], m,
                                       lambda month, idx=idx: idx[last] / idx[month] if month in idx else 1.0, last, today)
            if pooled and pooled["weight"] > 0:
                r["pct"], e = round(pooled["pct"] * 100, 1), pooled["error"] / 100.0
                r["range"] = [round(((1 + pooled["pct"]) * (1 - e) - 1) * 100), round(((1 + pooled["pct"]) * (1 + e) - 1) * 100)]
                names = " and ".join(pooled["sites"]) if len(pooled["sites"]) < 3 else ", ".join(pooled["sites"][:-1]) + " and " + pooled["sites"][-1]
                r["how"] = "%s%s, then averaged with the %s estimate%s read in %s" % (
                    how, ", averaged with the comparable sale%s" % ("s" if len(comps) > 1 else "") if comps else "", names,
                    "s" if len(pooled["sites"]) > 1 else "", datetime.strptime(pooled["read"], "%Y-%m").strftime("%b %Y"))
                r["sites"] = {"names": pooled["sites"], "read": pooled["read"], "share": round(pooled["weight"], 2)}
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
    if cache.get("checked") == today and cache.get("v") == 2:   # v2: photos, floor plan and the listing archive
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
                had = next((x for x in cache.get("listings", []) if lid in x["ids"]), None)
                if had:
                    items.append(dict(had, ids=[lid], agents=list(had["agents"])))
                    continue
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
            imgs = [x for x in prop.get("images") or [] if x.get("largeUrl")]
            fps = [x for x in (prop.get("floorplans") or []) + (prop.get("externalFloorplans") or []) if isinstance(x, dict)]
            fp = next((x.get("largeUrl") or x.get("original") or x.get("url") for x in fps if x.get("largeUrl") or x.get("original") or x.get("url")), None)
            items.append({"place": s["place"], "id": lid, "link": "https://www.onthemarket.com" + it["details-url"],
                          "photo": imgs[0]["largeUrl"] if imgs else None, "photos": len(imgs), "floorplan": fp, "beds": beds,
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
    archive = cache.get("archive") or {}
    for x in listings:
        a = archive.get(x["ids"][0], {})
        archive[x["ids"][0]] = {"place": x["place"], "title": x["title"], "price": x["price"], "qualifier": x["qualifier"],
                                "link": x["link"], "photo": x.get("photo") or a.get("photo"), "photos": x.get("photos") or a.get("photos"),
                                "floorplan": x.get("floorplan") or a.get("floorplan"), "beds": x.get("beds"), "sqft": x.get("sqft"),
                                "first_seen": a.get("first_seen") or x.get("found") or today, "last_seen": today}
    old_cut = (NOW - timedelta(days=400)).date().isoformat()
    archive = {k: v for k, v in archive.items() if v["last_seen"] >= old_cut}
    cache = {"checked": today, "listings": listings, "gone": gone, "seen": seen, "source": "https://www.onthemarket.com/",
             "places": [x["place"] for x in b["searches"]], "archive": archive, "v": 2}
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
    """Today's results from scripts/price_watch.py and scripts/appliance_watch.py (run just before this script)."""
    out = json.load(open("price_watch.json", encoding="utf-8"))
    try:
        extra = [r["page"] for r in json.load(open("appliance_prices.json", encoding="utf-8"))["models"].values()]
    except Exception:   # not set up, or no check yet
        extra = []
    return dict(out, items=extra + out.get("items", []))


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
    at = next((t for b, t in PREVIOUS.values() if b.get("type") == "economy"), "")[:10]
    have = {r["name"]: r for r in out["rows"]}
    before = []
    for r in previous_block("economy").get("rows") or []:   # for 3 days, and the page says since when
        r = r if r["name"] in have else dict(r, kept=r.get("kept") or at)
        if r["name"] in have or r["kept"] >= (NOW - timedelta(days=3)).date().isoformat():
            before.append(r)
    if any(r["name"] not in have for r in before):
        order = [r["name"] for r in before]
        out["rows"] = [have.get(r["name"], r) for r in before] + [r for r in out["rows"] if r["name"] not in order]
    return out


def claude_release_notes(url, days):
    """What's new in Claude, from its official changelog (newest first), each with its own link."""
    from urllib.parse import urljoin
    page = fetch(url).decode("utf-8", "replace")
    out, dated, cutoff = [], 0, NOW - timedelta(days=days)
    for post in re.findall(r"(?s)<article\b.*?</article>", page):
        day = re.search(r'(?s)<span[^>]*postDate[^>]*>(.*?)</span>', post)
        head = re.search(r'(?s)<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', post)
        try:
            when = datetime.strptime(clean(day.group(1)), "%b %d, %Y").replace(hour=12, tzinfo=timezone.utc)
        except (AttributeError, ValueError):
            continue
        if not head:
            continue
        dated += 1
        if when >= cutoff:
            desc = re.search(r"(?s)<p[^>]*>(.*?)</p>", post)
            out.append({"title": clean(head.group(2)), "link": urljoin(url, html.unescape(head.group(1))), "source": "Claude release notes",
                        "summary": clean(desc.group(1), 180) if desc else "", "time": when.isoformat(), "outlets": 1})
    if not dated:   # the page has changed: say so in the log rather than look like "nothing new"
        raise RuntimeError("no dated entries on the changelog page")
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
            FETCH_FAILS[0] += 1
            failed.append(c["name"])
            continue
        n = 0
        full = c["name"] in b.get("full_detail", [])  # every kind of filing, with links
        for f in data.get("items", []):
            if f.get("date", "") < cut or f.get("category") not in b["categories"]:
                continue
            if any(x in ch_text(f).lower() for x in b.get("skip_text", [])):  # routine filings
                continue
            # Everyone else: only people changes (director appointments and resignations), headline only
            if not full and not (f.get("category") == "officers" and re.match(r"(LL)?(AP|TM)", f.get("type") or "")):   # LLAP, LLTM: an LLP's members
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
            "note": "Last %d days: director changes for each company, and every filing for a few." % b.get("days", 30)}


def block_prices(b):
    """Filled in on the page from prices.json (updated every 12 hours by prices.yml)."""
    return {}


# Learn Claude: a step-by-step list from report_config.json (ticks are saved in the browser), plus
# "New to try": lessons that newly appear on Claude Academy and new videos in Claude's tutorial playlists.
LEARN_FILE = "learn_new.json"  # Academy lessons seen so far (with the day first found) and recent playlist videos
ACADEMY_KIND = {"tutorials": "Tutorial", "courses": "Course", "use-cases": "Use case"}


# Words that don't show two headlines are about the same event (they turn up in many unrelated ones)
COMMON_WORDS = set("london street england britain british market share price stock financial finance".split())
NOT_NAMES = COMMON_WORDS | set("bank credit card first today government house property school children group".split())


def word_stem(w):
    for suf in ("ing", "ed", "e"):   # fines / fined / fining -> fin
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            w = w[:-len(suf)]
    return w


def same_event(a, b):
    """Looser than same_story, for the short "Today in 60 seconds" list only: two headlines cover the same event if
    they share three telling words (fines = fined) and one of them is a name, e.g. Equifax."""
    if same_story(headline_words(a), headline_words(b)):
        return True
    words, names = [], []
    for t in (a, b):
        t = re.sub(r"(?i)\bopen banking\b", " ", t)
        words.append(set(word_stem(w) for w in headline_words(t) - COMMON_WORDS))
        caps = headline_words(" ".join(re.findall(r"\b[A-Z][A-Za-z0-9&'\u2019]+", t)))
        names.append(set(word_stem(w) for w in caps - NOT_NAMES))
    shared = words[0] & words[1]
    return len(shared) >= 3 and bool(shared & names[0] & names[1])


def top_headlines(report, n=5):
    """The day's top headlines, ranked by how many outlets carried each story (report order breaks ties), one per event."""
    items = []
    for sec in report["sections"]:
        if sec.get("screen") or (PRIVATE_MODE and sec.get("private")):   # "Today in 60 seconds" is public: no private boxes in it
            continue
        for b in sec["blocks"]:
            if b.get("type") in ("feed", "search", "companies"):
                items += [i for i in b.get("items") or [] if i.get("title") and not i.get("older")]
    items.sort(key=lambda i: (-(i.get("outlets") or 1), 0 if i.get("new") else 1))
    out, seen = [], []
    for i in items:
        if any(same_event(i["title"], t) for t in seen):
            continue
        seen.append(i["title"])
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
    again = cache.get("failed") and cache.get("tried", "") < (NOW - timedelta(hours=2)).isoformat()   # a feed that didn't answer is asked again
    if cache.get("checked") != today or cache.get("sig") != sig or again:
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
        vids, missed = [], []  # playlists first, so a video in one is labelled with its playlist
        feeds = [("playlist_id=" + p["id"], "Claude on YouTube · " + p["name"], None) for p in b.get("playlists", [])] + \
                [("channel_id=" + c["id"], c["name"] + " on YouTube", c.get("must")) for c in b.get("channels", [])]
        for feed, source, must in feeds:
            try:
                vids += yt_videos(feed, source, days, must)
            except Exception as e:
                missed.append(source)
                vids += [v for v in cache.get("videos", []) if v.get("source") == source]   # what it had last time
                print("  YouTube feed failed:", source, type(e).__name__, e)
        cache = {"checked": today if ok else cache.get("checked", ""), "sig": sig if ok else cache.get("sig", ""),
                 "seen": seen, "videos": vids, "failed": missed, "tried": NOW.isoformat()}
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


KIDS_UA = "my-news-kids/1.0 (personal weekly check of family events)"
MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


def kids_page(url):
    """A venue page as plain-text lines, only if the venue's robots.txt allows it."""
    if not robots_allowed(url, KIDS_UA):
        raise RuntimeError("robots.txt does not allow " + url)
    return fetch(url, timeout=40, headers={"User-Agent": KIDS_UA}).decode("utf-8", "replace")


def text_lines(page):
    page = re.sub(r"<(script|style|nav|header|footer)\b.*?</\1>", " ", page, flags=re.S)
    return [x for x in (clean(t) for t in re.split(r"<[^>]+>", page)) if x]


def date_span(text):
    """First and last date in text like "Sat 19 – Sun 20 Dec 2026" or "15th - 19th February 2027" (ISO dates)."""
    found = []
    for m in re.finditer(r"(\d{1,2})(?:st|nd|rd|th)?(?:\s+([A-Za-z]{3})[a-z]*)?(?:\s+(20\d\d))?", text):
        found.append([int(m.group(1)), (m.group(2) or "").lower()[:3], m.group(3)])
    found = [f for f in found if f[0] <= 31 and (f[1] in MONTHS or f[2] or f[1] == "")]
    if not any(f[1] in MONTHS for f in found):
        return None, None
    for i in range(len(found) - 2, -1, -1):   # "19 – 20 Dec 2026": the first day takes the later month and year
        found[i][1] = found[i][1] if found[i][1] in MONTHS else found[i + 1][1]
        found[i][2] = found[i][2] or found[i + 1][2]
    out = []
    for d, mon, y in found:
        if mon in MONTHS:
            y = int(y) if y else NOW.year + (1 if MONTHS[mon] < NOW.month - 1 else 0)
            try:
                out.append(datetime(y, MONTHS[mon], d).date().isoformat())
            except ValueError:
                pass
    if out and out[0] > out[-1]:   # "19 December – 3 January 2027" starts the year before
        out[0] = "%d%s" % (int(out[0][:4]) - 1, out[0][4:])
    return (out[0], out[-1]) if out else (None, None)


def kids_tate(v):
    """Tate Britain's free family activities (its What's on list, families filter)."""
    page = kids_page(v["url"])
    out = []
    for m in re.finditer(r'<a[^>]+href="(/whats-on/tate-(?:britain|modern)/[^"]+)"[^>]*>(.*?)</a>', page, re.S):
        parts = [x for x in (clean(t) for t in re.split(r"<[^>]+>", m.group(2))) if x]
        if len(parts) < 4:
            continue
        kind, title, blurb = parts[0], parts[1], parts[2]
        rest = [x for x in parts[3:] if x not in ("Tate Britain", "Tate Modern")]
        out.append({"title": title, "what": blurb, "when": rest[0] if rest else "", "cost": rest[-1] if len(rest) > 1 else "",
                    "link": "https://www.tate.org.uk" + m.group(1), "kind": kind})
    return out


def kids_abbey(v):
    """Westminster Abbey's upcoming family events (Learning, Families page)."""
    L = text_lines(kids_page(v["url"]))
    if "Upcoming family events" not in L:
        return []
    L = L[L.index("Upcoming family events") + 1:]
    out = []
    while L and L[0] != "Visiting the Abbey" and len(L) >= 5:
        title, when, times, place, cost = L[:5]
        start, end = date_span(when)
        out.append({"title": title, "when": when + (" · " + times if times and times != "Times vary" else ""), "cost": cost.split(". ")[0],
                    "note": cost.split(". ", 1)[1] if ". " in cost else "", "start": start, "end": end, "link": v["url"]})
        L = L[6:] if len(L) > 5 and L[5] == "Family" else L[5:]
    return out


def kids_smith_square(v):
    """Sinfonia Smith Square's family concerts at St John's Smith Square."""
    page = kids_page(v["url"])
    out, seen = [], set()
    for m in re.finditer(r'<a href="(https://www\.sinfoniasmithsq\.org\.uk/event/[^"#]+)" class="card-link">(.*?)</a>', page, re.S):
        link = m.group(1).rstrip("/") + "/"
        parts = [x for x in (clean(t) for t in re.split(r"<[^>]+>", m.group(2))) if x]
        if link in seen or len(parts) < 3:
            continue
        seen.add(link)
        title, when = parts[1], parts[2]
        start, end = date_span(when)
        out.append({"title": title, "when": when, "start": start, "end": end, "link": link})
    return out


def kids_guard(v):
    """Changing the Guard at Buckingham Palace in the next week, from the Household Division's schedule (guard changes only)."""
    page = kids_page(v["url"])
    if "BUCKINGHAM PALACE" not in page:   # e.g. a "checking your browser" page instead of the schedule
        raise RuntimeError("schedule not on the page")
    out = []
    for month in re.finditer(r"(January|February|March|April|May|June|July|August|September|October|November|December) (20\d\d)", page):
        start = month.end()
        nxt = re.search(r"(January|February|March|April|May|June|July|August|September|October|November|December) 20\d\d", page[start:])
        chunk = page[start:start + nxt.start()] if nxt else page[start:]
        if "BUCKINGHAM PALACE" not in chunk:
            continue
        table = chunk[chunk.index("BUCKINGHAM PALACE"):]
        table = table[:table.find("</table>")]
        for row in re.findall(r"<tr>(.*?)</tr>", table, re.S):
            cells = [clean(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
            if len(cells) < 5 or not re.match(r"\w{3} \d", cells[0]):
                continue
            d = re.search(r"(\d{1,2})", cells[0]).group(1)
            cells[0] = re.sub(r"(\d+) ?(st|nd|rd|th)\b", r"\1", cells[0])
            iso = datetime(int(month.group(2)), MONTHS[month.group(1)[:3].lower()], int(d)).date().isoformat()
            if "guard change" not in cells[2].lower():
                continue
            out.append({"title": "Changing the Guard, Buckingham Palace", "when": "%s %s" % (cells[0], cells[3]),
                        "what": "With the " + cells[4] if cells[4] and "no music" not in cells[4].lower() else "No band",
                        "start": iso, "end": iso, "cost": "Free", "link": v["url"]})
    seen, uniq = set(), []
    for e in out:
        if e["start"] not in seen:
            seen.add(e["start"])
            uniq.append(e)
    today = NOW.date().isoformat()
    week = (NOW + timedelta(days=7)).date().isoformat()
    return [e for e in uniq if today <= e["start"] <= week][:v.get("limit", 3)]


KIDS_SOURCES = {"tate": kids_tate, "abbey": kids_abbey, "smith_square": kids_smith_square, "guard": kids_guard}


def block_kids(b):
    """Family things to do within walking distance: dated events from venues that allow automated checks
    (robots.txt checked first), plus a fixed list of regular things (in the config, each with its source)."""
    today = NOW.date().isoformat()
    horizon = (NOW + timedelta(days=b.get("days_ahead", 70))).date().isoformat()
    events, failed, kept = [], [], []
    try:   # the earlier answer, for a venue whose site doesn't answer properly this time
        prev = [x for s in json.load(open("report.json", encoding="utf-8"))["sections"] for x in s["blocks"]
                if x.get("type") == "kids" and x.get("part", "") == b.get("part", "")][0]
    except Exception:
        prev = {}
    for v in b.get("venues", []):
        got = None
        for attempt in (1, 2):
            try:
                got = KIDS_SOURCES[v["source"]](v)
                break
            except Exception as e:
                print("kids source failed (try %d):" % attempt, v["name"], e, file=sys.stderr)
                time.sleep(3)
        if got is None:
            got = [dict(e) for e in (prev.get("events") or []) + (prev.get("ongoing") or []) if e.get("venue") == v["name"]]
            if not got and v["name"] not in (prev.get("kept") or []):
                failed.append(v["name"])
                continue
            kept.append(v["name"])
        for e in got:
            if e.get("end") and e["end"] < today:
                continue
            if e.get("start") and e["start"] > horizon:
                continue
            e.update({"venue": v["name"], "walk_min": v["walk_min"]})
            e.setdefault("ages", v.get("ages", ""))
            events.append(e)
    dated = sorted([e for e in events if e.get("start")], key=lambda e: (max(e["start"], today), e["walk_min"]))
    ongoing = [e for e in events if not e.get("start")]
    return {"events": dated, "ongoing": ongoing, "regular": b.get("regular", []), "failed": failed, "show_regular": b.get("show_regular", 6),
            "part": b.get("part", ""), "kept": kept}   # kept: venues shown from the earlier answer


def uk_now():
    from zoneinfo import ZoneInfo
    return NOW.astimezone(ZoneInfo("Europe/London"))


def weekend_days(today=None):
    """The Saturday and Sunday to plan for: the coming weekend, or what is left of it once it has started."""
    now = uk_now()
    if not today and now.weekday() == 6 and now.hour >= 17:   # Sunday evening: the next one
        today = now.date() + timedelta(days=1)
    today = today or now.date()
    if today.weekday() == 6:
        return [today]
    sat = today + timedelta(days=5 - today.weekday())
    return [sat, sat + timedelta(days=1)]


def weekend_picks(report, limit=6):
    """"This weekend": the best few things for the coming Saturday and Sunday, chosen from the Kids boxes already in the
    report (shows, museum events, things nearby). One of each kind first, then the next best. No AI: fixed rules."""
    days = weekend_days()
    iso = [d.isoformat() for d in days]
    first, last, now = iso[0], iso[-1], uk_now().strftime("%Y-%m-%dT%H:%M")
    dow = lambda t: datetime.strptime(t[:10], "%Y-%m-%d").strftime("%a")
    trip = lambda x: "%d min walk" % (x.get("travel_min") or x["walk_min"]) if x.get("how", "walk") == "walk" else \
        "%d min by %s" % (x["travel_min"], x["how"].lower().replace(" + ", " and "))
    shows, museums, nearby, anyday = [], [], [], []
    for b in (x for s in report["sections"] for x in s["blocks"]):
        if b.get("type") == "shows":
            for x in b.get("shows") or []:
                if x.get("sold_out") or (x.get("start") or "") > last or (x.get("end") or "9999") < first:
                    continue
                sellers = [p for p in x.get("prices") or [] if p.get("low")]
                times = sorted({t for t in (x.get("wk") or []) + (x.get("next") or []) +
                                [d["at"] for p in sellers for d in p.get("dates") or []] if t[:10] in iso and t > now})
                if not times and x.get("next"):
                    continue   # it lists its performances and has none on these days
                by_day = {}
                for t in times:
                    by_day.setdefault(dow(t), []).append(t[11:16])
                price = min([p["low"] for p in sellers] + ([x["from"]] if x.get("from") else []), default=None)
                best = min(sellers, key=lambda p: p["low"]) if sellers else None
                shows.append(((0 if x.get("fit") == "both" else 1, 0 if times else 1, 1 if x.get("long_run") else 0,
                               price if price is not None else 999, x.get("travel_min") or x["walk_min"]),
                              {"kind": "Show", "title": x["title"], "where": x["venue"], "travel": trip(x),
                               "when": " · ".join("%s %s" % (d, ", ".join(ts)) for d, ts in by_day.items()) or "check times",
                               "times": times,   # the page drops those that have started by the time you look
                               "cost": ("from £%s%s" % (("%.2f" % price).replace(".00", ""), " at " + best["seller"] if best and best["low"] == price else ""))
                               if price is not None else "",
                               "link": best["url"] if best and best["low"] == price and best.get("url") else x["link"],
                               "fit": x.get("fit", ""), "key": "kids:show:" + x["title"]}))
        elif b.get("type") == "museums":
            for e in b.get("events") or []:
                on_day = e.get("start") and first <= e["start"] <= last
                runs = (e.get("start") or "") <= last and (e.get("end") or "") >= first and not on_day
                if on_day or runs:
                    # on these days first, then things to do before exhibitions, then what ends soonest, then the nearest
                    museums.append(((0 if on_day else 1, 1 if "exhibition" in (e.get("kind") or "").lower() else 0, e.get("end") or "9999",
                                     e.get("travel_min") or e.get("walk_min") or 99),
                                    {"kind": "Museum", "title": e["title"], "where": e.get("venue", ""), "travel": trip(e), "when": e.get("when", ""),
                                     "cost": e.get("cost") or e.get("kind") or "", "link": e["link"],
                                     "key": "kids:museum:%s|%s|%s" % (e.get("venue", ""), e["title"], e.get("start") or "")}))
        elif b.get("type") == "kids":
            for e in b.get("events") or []:
                if e.get("start") and e["start"] <= last and (e.get("end") or e["start"]) >= first:
                    nearby.append(((e["walk_min"],), {"kind": "Nearby", "title": e["title"], "where": e.get("venue", ""),
                                                      "travel": "%d min walk" % e["walk_min"], "when": e.get("when", ""), "cost": e.get("cost", ""),
                                                      "link": e["link"], "key": "kids:%s|%s|%s" % (e.get("venue", ""), e["title"], e["start"])}))
            for g in b.get("regular") or []:
                if not re.search(r"Mon\w*\s*[–-]\s*Fri|weekdays", g.get("when", ""), re.I):
                    anyday.append(((g.get("walk_min", 99),), {"kind": "Any day", "title": g["name"], "where": "", "travel": "%d min walk" % g["walk_min"]
                                                             if g.get("walk_min") else "", "when": g.get("when", ""), "cost": g.get("cost", ""),
                                                             "link": g["link"], "key": "kids:" + g["name"]}))
    ranked = [[p for _, p in sorted(group, key=lambda g: g[0])] for group in (shows, nearby, museums)]
    picks = [g.pop(0) for g in ranked if g]             # the best of each kind
    while any(ranked) and len(picks) < limit:          # then the next best, a kind at a time
        picks += [g.pop(0) for g in ranked if g][:limit - len(picks)]
    picks += [p for _, p in sorted(anyday, key=lambda g: g[0])][:max(0, 3 - len(picks))]   # any-day ideas only to fill a thin weekend
    return {"days": iso, "picks": picks}


SHOWS_FILE = "shows.json"   # public: theatre venues' locations and each show's lowest price and next performances (refreshed daily)
SHOWS_UA = "my-news-shows/1.0 (personal daily check of family shows)"
OLT = "https://officiallondontheatre.com"
AGE_TAX = {"under-4s": (0, 3), "4-7-years": (4, 7), "8-12-years": (8, 12), "13-years-over": (13, 99)}


def show_ages(text, slugs):
    """(youngest, oldest) a show suits, from its age guidance ("3+", "3-7 years", "All ages"), else Official London Theatre's age ranges."""
    t = (text or "").split("|")[0].lower()
    if "all ages" in t:
        return 0, 99
    m = re.search(r"(\d+)\s*(?:-|–|to)\s*(\d+)\s*(?:years|yrs|y)?", t)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"(\d+)\s*\+", t)
    if m:
        return int(m.group(1)), 99
    m = re.search(r"(?:under|below)(?: the age of)? (\d+)s?(?: \([^)]*\))? (?:will not|cannot|are not|won't)", (text or "").lower())
    if m:
        return int(m.group(1)), 99
    spans = [AGE_TAX[x] for x in slugs if x in AGE_TAX]
    return (min(a for a, _ in spans), max(b for _, b in spans)) if spans else (None, None)


def show_venue(vid, cache):
    """A venue's name and location (postcode from its Official London Theatre page, located with postcodes.io); cached."""
    key = str(vid)
    if key in cache:
        return cache[key]
    v = json.loads(fetch("%s/wp-json/wp/v2/venue/%s?_fields=id,link,title" % (OLT, vid), headers={"User-Agent": SHOWS_UA}))
    page = fetch(v["link"], headers={"User-Agent": SHOWS_UA}).decode("utf-8", "replace")
    pc = re.search(r'"postalCode":\s*"([^"]+)"', page)
    out = {"name": html.unescape(v["title"]["rendered"]), "link": v["link"], "postcode": pc.group(1) if pc else None}
    if out["postcode"]:
        code = out["postcode"].replace(" ", "")
        for path in ("postcodes/" + code, "terminated_postcodes/" + code, "outcodes/" + out["postcode"].split()[0]):
            try:
                r = json.loads(fetch("https://api.postcodes.io/" + path, headers={"User-Agent": SHOWS_UA}))["result"]
                out.update({"lat": r["latitude"], "lon": r["longitude"], "approx": path.startswith("outcodes")})
                break
            except Exception:
                continue
    cache[key] = out
    return out


def show_details(link, title=""):
    """Lowest ticket price and upcoming performance times from a show page's event data: only the show's own
    performances (the page also carries other shows it recommends, with their prices and dates)."""
    if not robots_allowed(link, SHOWS_UA):
        return {}
    page = fetch(link, headers={"User-Agent": SHOWS_UA}).decode("utf-8", "replace")
    norm = lambda t: re.sub(r"[^a-z0-9]+", "", html.unescape(html.unescape(t or "")).lower())
    want, now = norm(title), NOW.strftime("%Y-%m-%dT%H:%M")
    prices, times = [], set()
    for o in ld_objects(page):
        off = o.get("offers") or {}
        off = off[0] if isinstance(off, list) and off else off if isinstance(off, dict) else {}
        own = (o.get("url") or off.get("url") or "").rstrip("/") == link.rstrip("/") or (want and norm(o.get("name")) == want)
        if not own or o.get("@type") not in ("TheaterEvent", "Event", "Product"):
            continue
        try:
            pr = float(off.get("lowPrice") or off.get("price") or 0)
        except (TypeError, ValueError):
            pr = 0
        if pr > 0:
            prices.append(pr)
        t = str(o.get("startDate") or "")[:16]
        if o.get("@type") != "Product" and re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d", t) and t >= now \
                and "/show/" not in (o.get("url") or off.get("url") or ""):
            times.add(t)   # a dated performance (links to an event, not to a show page)
    days = weekend_days()   # and on a Sunday the next weekend too: from the evening on, that is the one to plan
    wk = {(d + timedelta(days=k)).isoformat() for d in days for k in ((0, 6, 7) if len(days) == 1 else (0,))}
    return {"from": min(prices) if prices else None, "next": sorted(times)[:3], "wk": sorted(t for t in times if t[:10] in wk)[:16]}


def smith_square_shows(x, ages, today):
    """Sinfonia Smith Square's family concerts as shows: age guidance, price and sold-out from each event page."""
    out = []
    for e in kids_smith_square(x):
        if e.get("end") and e["end"] < today:
            continue
        page = kids_page(e["link"])
        L = text_lines(page)
        guide = " ".join(l for l in L if re.search(r"\baged? \d", l, re.I))
        spans = [(int(m.group(1)), int(m.group(2))) for m in re.finditer(r"aged? (\d+)\s*(?:-|–|to)\s*(\d+)", guide)]
        lo, hi = (min(a for a, _ in spans), max(z for _, z in spans)) if spans else (None, None)
        price = next((i for i, l in enumerate(L) if re.fullmatch(r"£[\d.]+(?:\s*[-–]\s*£[\d.]+)?", l)), None)
        low = float(re.search(r"[\d.]+", L[price]).group(0)) if price is not None else None
        top = page.split('"Price"')[0].split(">Price<")[0]   # the event's own status, above its price (not other events' cards)
        sold = bool(re.search(r">\s*Sold out\s*<", top))
        dur = next((L[i + 1] for i, l in enumerate(L[:-1]) if l == "Duration"), "")
        fits = [a for a in ages if lo is not None and lo <= a <= hi]
        fit = ("both" if len(fits) == len(ages) and len(ages) > 1 else "older" if fits and fits[-1] == ages[-1] else "younger") if fits \
            else ("unknown" if lo is None else None)
        if fit is None:
            continue
        out.append({"title": e["title"], "link": e["link"], "venue": x["name"], "walk_min": x["walk_min"], "travel_min": x["walk_min"],
                    "how": "walk", "start": e["start"],
                    "end": e["end"], "min_age": lo, "max_age": hi, "fit": fit, "from": low, "next": [], "duration": dur,
                    "offer": "", "kind": "Live concert", "sold_out": sold, "when": e.get("when", "")})
    return out


def block_shows(b):
    """Family shows in London within an hour by any transport (or a walk), from Official London Theatre (the Society of London Theatre's
    site; its robots.txt allows this). Shows and prices are refreshed once a day."""
    today = NOW.date().isoformat()
    try:
        cache = json.load(open(SHOWS_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    cache = cache if isinstance(cache, dict) else {}
    ages = sorted(int(x) for x in b.get("ages", []))   # the children's ages (report_config.json): groups shows by who they suit
    conf = json.dumps(b, sort_keys=True) + "|v6"   # rebuilt the same day if the box's settings (or this code's version) change
    if cache.get("date") == today and cache.get("block") and cache.get("conf") == conf:
        return cache["block"]
    venues, details = cache.get("venues", {}), {}
    ah = {"User-Agent": SHOWS_UA}
    tax = {t["id"]: t["slug"] for t in json.loads(fetch(OLT + "/wp-json/wp/v2/age_range?per_page=50&_fields=id,slug", headers=ah))}
    genres = ",".join(str(g) for g in b.get("genres", [58354, 29927, 60147]))
    shows = json.loads(fetch(OLT + "/wp-json/wp/v2/show?per_page=100&genre=%s&_fields=id,link,title,age_range,acf" % genres, timeout=60, headers=ah))
    horizon = (NOW + timedelta(days=b.get("days_ahead", 120))).date().isoformat()
    lat0, lon0 = b["from"]
    out = []
    for sh in shows:
        a = sh.get("acf") or {}
        iso = lambda d: "%s-%s-%s" % (d[:4], d[4:6], d[6:8]) if d and len(d) == 8 else None
        start = iso(a.get("show_previews_from")) or iso(a.get("show_opening_night"))
        end = iso(a.get("show_closing_night")) or iso(a.get("show_booking_until"))
        if (end and end < today) or (start and start > horizon) or a.get("show_mothballed"):
            continue
        lo, hi = show_ages(a.get("show_age_suitability"), [tax.get(x) for x in sh.get("age_range", [])])
        if lo is None or lo >= 13:
            continue
        fits = [x for x in ages if lo <= x <= hi] if ages else []
        if (ages and not fits) or (not ages and lo > b.get("max_min_age", 8)):
            continue
        vids = a.get("show_linked_venue") or []
        if not vids:
            continue
        try:
            v = show_venue(vids[0], venues)
        except Exception as e:
            print("venue lookup failed:", vids[0], e, file=sys.stderr)
            continue
        if "lat" not in v:
            continue
        walk = walk_minutes(b["from"], v["lat"], v["lon"])
        trip = v.get("trip")
        if walk > b.get("walk_ok", 25) and trip_old(trip):
            try:   # quickest trip by any transport (TfL), checked once a month per venue
                trip = dict(tfl_trip(b["from"], v["lat"], v["lon"]), checked=today)
                v["trip"] = trip
            except Exception as e:
                print("TfL journey failed:", v["name"], e, file=sys.stderr)
        travel = min([walk] + ([trip["min"]] if trip and walk > b.get("walk_ok", 25) else []))
        if travel > b.get("max_travel", 60):
            continue
        how = "walk" if travel == walk else " + ".join(trip["modes"]) or "walk"
        try:
            d = show_details(sh["link"], sh["title"]["rendered"])
        except Exception as e:
            print("show page failed:", sh["link"], e, file=sys.stderr)
            d = {}
        fit = ("both" if len(fits) == len(ages) and len(ages) > 1 else "older" if fits and fits[-1] == ages[-1] else "younger") if fits else ""
        out.append({"title": html.unescape(sh["title"]["rendered"]), "link": sh["link"], "venue": v["name"], "walk_min": walk,
                    "travel_min": travel, "how": how,
                    "start": start, "end": end, "ages": clean((a.get("show_age_suitability") or "").split("|")[0], 40),
                    "min_age": lo, "max_age": hi, "fit": fit, "from": d.get("from"), "next": d.get("next", []), "wk": d.get("wk", []),
                    "duration": a.get("show_duration_label") or "", "offer": clean(a.get("show_special_offer_text") or "", 120)})
    for x in b.get("extra", []):   # family concerts from venues Official London Theatre doesn't list
        try:
            out.extend(smith_square_shows(x, ages, today))
        except Exception as e:
            print("extra shows failed:", x.get("name"), e, file=sys.stderr)
    if b.get("todaytix", True):
        try:
            ticket_prices(out, int(b.get("tickets", 4)))
        except Exception as e:
            print("Ticket prices failed:", type(e).__name__, e, file=sys.stderr)
        try:
            new_year_sale(out)
        except Exception as e:
            print("Sale page failed:", type(e).__name__, e, file=sys.stderr)
    cut = (NOW - timedelta(days=b.get("long_run_days", 365))).date().isoformat()
    for x in out:   # running over a year (Wicked, The Lion King…): folded under "Always on" so the list shows what's new
        x["long_run"] = bool(x.get("start") and x["start"] < cut)
    order = {"both": 0, "older": 1, "younger": 2, "unknown": 3, "": 4}
    out.sort(key=lambda x: (order[x["fit"]], 0 if ages else x["min_age"], max(x["start"] or today, today), x.get("travel_min", x["walk_min"])))
    block = {"shows": out, "max_travel": b.get("max_travel", 60), "source": OLT + "/family-friendly-shows/", "grouped": bool(ages)}
    with open(SHOWS_FILE, "w", encoding="utf-8") as f:
        json.dump({"date": today, "conf": conf, "venues": venues, "block": block}, f, ensure_ascii=False, indent=1)
    return block


TT = "https://www.todaytix.com"   # TodayTix: public show pages as Markdown, as its agent guide (todaytix.com/llms.txt) asks


def tt_norm(t):
    t = html.unescape(t).lower().replace("’", "").replace("'", "").replace("&", "and")
    return re.sub(r"[^a-z0-9]+", "-", re.sub(r"^disney-?s\s+", "", t)).strip("-")


def tt_venue_words(v):
    stop = {"theatre", "the", "london", "centre", "hall", "music", "at", "of", "and", "s", "royal", "new"}
    return {w for w in re.findall(r"[a-z0-9]+", html.unescape(v or "").lower().replace("’", "").replace("'", "")) if w not in stop}


def tt_page(url):
    md = fetch(url, timeout=40, headers={"Accept": "text/markdown", "User-Agent": SHOWS_UA}).decode("utf-8", "replace")
    venue = re.search(r"^- Venue: (?:\[([^\]]+)\]|([^,\n]+))", md, re.M)
    low = re.search(r"Tickets from £([\d.,]+)", md)
    perfs = []
    for m in re.finditer(r"^\| (\w{3}, \w{3} \d{1,2}, \d{4}) \| (\d{1,2}:\d\d [AP]M) \| £([\d.,]+) \| \[[^\]]*\]\((\S+)\) \|", md, re.M):
        try:
            when = datetime.strptime(m.group(1) + " " + m.group(2), "%a, %b %d, %Y %I:%M %p")
        except ValueError:
            continue
        perfs.append({"at": when.strftime("%Y-%m-%dT%H:%M"), "price": float(m.group(3).replace(",", "")), "link": m.group(4)})
    head = md.split("## Next performances")[0]
    offer = next((clean(l.strip("-* "), 120) for l in head.splitlines() if re.search(r"(?i)\b(save|offer|discount|% off|half price)\b", l)
                  and "Performance prices are per ticket" not in l), "")
    return {"venue": (venue.group(1) or venue.group(2) or "").strip() if venue else "", "from": float(low.group(1).replace(",", "")) if low else None,
            "perfs": perfs, "offer": offer}


def ld_objects(page):
    """Every JSON-LD object in a page (schema.org data the site publishes for search engines)."""
    out = []
    for m in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', page, re.S):
        try:
            d = json.loads(m)
        except Exception:
            continue
        for o in (d if isinstance(d, list) else [d]):
            if isinstance(o, dict):
                out += [o] + [x for x in o.get("@graph", []) if isinstance(x, dict)]
    return out


def ld_seller_page(url):
    """A seller's show page that lists its next performances as schema.org TheaterEvents with a price each
    (London Box Office, SeatPlan, ATG Tickets)."""
    page = fetch(url, timeout=40, headers={"User-Agent": SHOWS_UA}).decode("utf-8", "replace")
    venue, perfs, low = "", [], None
    for o in ld_objects(page):
        off = o.get("offers") or {}
        off = off[0] if isinstance(off, list) and off else off if isinstance(off, dict) else {}
        price = off.get("lowPrice") or off.get("price")
        if o.get("@type") == "Product" and price:
            low = float(price)
        if o.get("@type") != "TheaterEvent":
            continue
        venue = venue or ((o.get("location") or {}).get("name") or "")
        if not price or re.search(r"SoldOut|OutOfStock", str(off.get("availability") or "")):
            continue
        perfs.append({"at": str(o.get("startDate") or "")[:16], "price": float(price), "link": off.get("url") or url})
    return {"venue": venue, "from": low, "perfs": perfs, "offer": ""}


def ltd_page(url):
    """London Theatre Direct: the show's lowest price and venue from the page's own analytics data (no dates)."""
    page = fetch(url, timeout=40, headers={"User-Agent": SHOWS_UA}).decode("utf-8", "replace")
    m = re.search(r'"product":\{"id":\d+,"name":"[^"]*","category":"[^"]*","minPrice":([\d.]+),"venue":\{"name":"([^"]*)"', page)
    if not m:
        return {"venue": "", "from": None, "perfs": [], "offer": ""}
    offer = "sale price" if re.search(r'"hasOffer":true', page) else ""
    return {"venue": json.loads('"%s"' % m.group(2)), "from": float(m.group(1)), "perfs": [], "offer": offer}


# Ticket sellers checked for each show. Each has a public sitemap of show pages (robots.txt allows them) and prices in
# the page itself. fees: what the seller says about its prices; order = who wins a tie (fee-inclusive sellers first).
TICKET_SELLERS = [
    {"name": "TodayTix", "sitemap": TT + "/todaytix.com-sitemap.xml", "url": r"https://www\.todaytix\.com/london/shows/\d+-([^/<]+)",
     "page": tt_page, "fees": "included", "newest_first": True},
    {"name": "SeatPlan", "sitemap": "https://seatplan.com/production-sitemap.xml", "url": r"https://seatplan\.com/london/([^/<]+)-tickets/",
     "page": ld_seller_page, "fees": "included"},
    {"name": "London Box Office", "sitemap": "https://www.londonboxoffice.co.uk/events-sitemap.xml",
     "url": r"https://www\.londonboxoffice\.co\.uk/([^/<]+)-tickets", "page": ld_seller_page, "fees": "check"},
    {"name": "London Theatre Direct", "sitemap": "https://www.londontheatredirect.com/events-sitemap.xml",
     "url": r"https://www\.londontheatredirect\.com/[a-z-]+/([^/<]+)-tickets", "page": ltd_page, "fees": "check"},
    {"name": "ATG Tickets", "sitemap": "https://www.atgtickets.com/sitemap.xml", "url": r"https://www\.atgtickets\.com/shows/([^/<]+)/([^/<]+)/",
     "page": ld_seller_page, "fees": "check", "venue_in_url": True},
]


# TopCashback rates for the ticket sellers. TopCashback blocks automated requests (even its robots.txt), so the rates
# come from Scrimpr, a cashback comparison site that checks each site's own listing daily and allows automated reading.
CASHBACK_PAGES = {"London Theatre Direct": "https://scrimpr.co.uk/cashback/london-theatre-direct/",
                  "SeatPlan": "https://scrimpr.co.uk/cashback/seatplan/", "ATG Tickets": "https://scrimpr.co.uk/cashback/atg-tickets/"}


def topcashback_rates():
    """{seller: {"lo", "hi", "plus", "url"}}: TopCashback's cashback range for each seller (Plus-member rate when
    Scrimpr marks it so), from Scrimpr's daily-checked comparison page."""
    out = {}
    for seller, url in CASHBACK_PAGES.items():
        try:
            page = fetch(url, timeout=40, headers={"User-Agent": SHOWS_UA}).decode("utf-8", "replace")
        except Exception as e:
            print("  cashback page failed:", seller, type(e).__name__, file=sys.stderr)
            continue
        t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " | ", re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S))))
        t = re.sub(r"(\s*\|\s*)+", " | ", t)
        m = re.search(r"\| TopCashback \| Cashback site \|(.*?)\| Go to site", t)
        if not m:
            continue
        row = m.group(1)
        rng = re.search(r"([\d.]+)% to ([\d.]+)%", row) or re.search(r"([\d.]+)% on every order", row)
        if not rng:
            continue
        lo = float(rng.group(1))
        hi = float(rng.group(2)) if rng.lastindex and rng.lastindex >= 2 else lo
        out[seller] = {"lo": lo, "hi": hi, "plus": "Plus member rate" in row, "url": url}
    return out


def ticket_prices(shows, tickets):
    """Each show's lowest per-ticket price at each seller (matched on title and venue), with the cheapest dates the
    seller lists among its next performances and a link. x["prices"] holds every seller found, cheapest first;
    x["todaytix"] is kept for older pages. Only public show pages are read, once a day."""
    now = NOW.strftime("%Y-%m-%dT%H:%M")
    try:
        cashback = topcashback_rates()
    except Exception as e:
        print("  cashback rates failed:", type(e).__name__, e, file=sys.stderr)
        cashback = {}
    for sel in TICKET_SELLERS:   # each seller's sitemap, once
        sel["slugs"] = {}
        try:
            sm = fetch(sel["sitemap"], timeout=60, headers={"User-Agent": SHOWS_UA}).decode("utf-8", "replace")
        except Exception as e:
            print("  sitemap failed:", sel["name"], type(e).__name__, file=sys.stderr)
            continue
        for m in re.finditer(r"<loc>(" + sel["url"] + r")</loc>", sm):
            sel["slugs"].setdefault(m.group(2), []).append((m.group(1), m.group(3) if sel.get("venue_in_url") else ""))
    for x in shows:
        if x.get("kind"):   # concerts from other venues: not sold by these sellers
            continue
        full = re.sub(r"[^a-z0-9]+", "-", html.unescape(x["title"]).lower().replace("’", "").replace("'", "").replace("&", "and")).strip("-")
        names = {tt_norm(x["title"]), full}
        want = tt_venue_words(x.get("venue"))
        found = []
        for sel in TICKET_SELLERS:
            cands = []
            for sl, us in sel["slugs"].items():
                exact = sl in names
                if exact or any(sl.startswith(n + "-") or (len(sl) > 8 and n.startswith(sl + "-")) for n in names):
                    for u, vslug in us:
                        if sel.get("venue_in_url") and not (want & set(vslug.split("-"))):
                            continue   # ATG lists every venue of a tour: only this show's theatre
                        cands.append((not exact, len(sl), u))
            if sel.get("newest_first"):
                cands.sort(key=lambda c: -int(re.search(r"/(\d+)-", c[2]).group(1)))
            else:
                cands.sort()
            for _, _, u in cands[:3]:
                time.sleep(0.5)
                try:
                    pg = sel["page"](u)
                except Exception as e:
                    print("  %s page failed: %s %s" % (sel["name"], u, type(e).__name__), file=sys.stderr)
                    continue
                if want and not (want & tt_venue_words(pg["venue"])):
                    continue   # same name, different production
                perfs = [q for q in pg["perfs"] if q["at"] >= now and q["price"] > 0]
                if not perfs and not pg["from"]:
                    continue   # nothing on sale there
                low = min([q["price"] for q in perfs] or [pg["from"]])
                cheap = [q for q in perfs if abs(q["price"] - low) < 0.005]
                # links for the family: TodayTix's seating plan (qt=) and London Box Office's day search (/yyyy/mm/dd/n)
                qt = lambda link: re.sub(r"(/\d{4}/\d\d/\d\d/)\d+$", r"\g<1>%d" % tickets,
                                         re.sub(r"([?&])qt=\d+", r"\g<1>qt=%d" % tickets, link))
                found.append({"seller": sel["name"], "url": u, "low": low, "for": tickets, "listed": len(perfs), "n_low": len(cheap),
                              "standing": bool(re.search(r"\bglobe\b", (x.get("venue") or "").lower())) and low <= 10,
                              "dates": [{"at": q["at"], "link": qt(q["link"])} for q in cheap[:3]], "offer": pg["offer"],
                              "fees": sel["fees"]})
                break
        if found:
            order = {sel["name"]: i for i, sel in enumerate(TICKET_SELLERS)}
            found.sort(key=lambda f: (f["low"], order[f["seller"]]))
            for f in found:
                cb = cashback.get(f["seller"])
                if cb:   # what TopCashback pays back: at least lo%, up to hi% depending on what you buy
                    f["cashback"] = dict(cb, back_lo=round(f["low"] * f["for"] * cb["lo"] / 100, 2),
                                         back_hi=round(f["low"] * f["for"] * cb["hi"] / 100, 2))
            x["prices"] = found
            tt = next((f for f in found if f["seller"] == "TodayTix"), None)
            if tt:
                x["todaytix"] = tt


def new_year_sale(shows):
    """Marks shows that Official London Theatre lists in its sale (the New Year Sale): the card's own text, e.g.
    'On sale 5 January 10am' before it opens, or its sale price once it has."""
    url = OLT + "/sale/"
    page = fetch(url, timeout=40, headers={"User-Agent": SHOWS_UA}).decode("utf-8", "replace")
    title = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
    name = clean(title.group(1)) if title else "Sale"
    cards = {}
    for m in re.finditer(r'<article class="shows-grid-item.*?</article>', page, re.S):
        href = re.search(r'href="(%s/show/[^"]+)"' % re.escape(OLT), m.group(0))
        note = re.search(r'class="shows-grid-item__details-price[^"]*"[^>]*>(.*?)</p>', m.group(0), re.S)
        if href:
            cards[href.group(1).rstrip("/")] = clean(note.group(1)) if note else ""
    for x in shows:
        k = (x.get("link") or "").rstrip("/")
        if k in cards:
            x["sale"] = {"name": name, "note": cards[k], "url": url}


def after_cashback(ps):
    """The seller that is cheapest once TopCashback's lowest rate is taken off, when that isn't simply the cheapest
    price: {"seller", "each"} or None."""
    if not ps:
        return None
    net = lambda p: p["low"] * (1 - ((p.get("cashback") or {}).get("lo", 0)) / 100)
    best = min(ps, key=net)
    if best is ps[0] or net(best) > net(ps[0]) - 0.25:
        return None
    return {"seller": best["seller"], "each": round(net(best), 2), "low": best["low"]}


def still_on(p, now):
    """A seller's price without the performances that have started; None if the price was only for those."""
    dates = [d for d in p.get("dates") or [] if d["at"] > now]
    gone = len(p.get("dates") or []) - len(dates)
    left = (p.get("n_low") or 0) - gone
    return None if gone and left < 1 else dict(p, dates=dates, n_low=max(left, 0))


def block_ticket_deals(b):
    """The kids' shows with a price at any ticket seller (from today's Shows box, shows.json): the cheapest seller, the
    price for the family, the saving against Official London Theatre's own lowest price, the cheapest dates, what the
    other sellers charge, and any sale the show is joining. Shows good for both children first, then biggest saving."""
    saved = json.load(open(SHOWS_FILE, encoding="utf-8"))
    shows, now = (saved.get("block") or {}).get("shows") or [], uk_now().strftime("%Y-%m-%dT%H:%M")
    rows = []
    for x in shows:
        if (x.get("end") or "9999") < now[:10]:
            continue
        ps = x.get("prices") or ([dict(x["todaytix"], seller="TodayTix", fees="included")] if x.get("todaytix") else [])
        ps = [p for p in (still_on(p, now) for p in ps) if p]
        if not ps:
            continue
        t = ps[0]
        saving = round(x["from"] - t["low"], 2) if x.get("from") and x["from"] > t["low"] + 0.5 else 0
        rows.append({"title": x["title"], "venue": x.get("venue", ""), "fit": x.get("fit", ""), "seller": t["seller"], "low": t["low"],
                     "for": t["for"], "total": round(t["low"] * t["for"], 2), "saving": saving, "saving_total": round(saving * t["for"], 2),
                     "dates": t["dates"], "n_low": t["n_low"], "url": t["url"], "fees": t.get("fees", ""), "standing": t.get("standing", False),
                     "others": [{"seller": o["seller"], "low": o["low"], "cashback": o.get("cashback")} for o in ps[1:]], "olt": x.get("from"),
                     "cashback": t.get("cashback"), "after_cb": after_cashback(ps),
                     "sale": x.get("sale"), "end": x.get("end"), "ages": x.get("ages", "")})
    order = {"both": 0, "older": 1, "younger": 2}   # shows that suit both children first
    rows.sort(key=lambda r: (order.get(r["fit"], 3), bool(r["olt"] and r["olt"] < r["low"] - 0.5), -r["saving"], r["total"]))
    out = {"rows": rows, "tickets": rows[0]["for"] if rows else int(b.get("tickets", 4)),
           "sellers": [sel["name"] for sel in TICKET_SELLERS]}
    if saved.get("date") and saved["date"] < NOW.date().isoformat():   # the shows couldn't be read today
        out["kept_from"] = saved["date"] + "T06:30+00:00"
    return out


MUSEUMS_FILE = "museums.json"   # public: museums' Art Pass offers and locations, and family events (refreshed daily)
FAMILY_WORDS = re.compile(r"\b(famil(y|ies)|kids?|child(ren)?|toddlers?|under[- ]?\d+s?|half[- ]term|play|young (people|explorers)|ages? \d)", re.I)


def walk_minutes(frm, lat, lon):
    """Walking time from frm (lat, lon): straight line x 1.3 for streets, at 4.5 km/h."""
    lat0, lon0 = frm
    km = 6371 * math.acos(min(1, math.sin(math.radians(lat0)) * math.sin(math.radians(lat)) +
                              math.cos(math.radians(lat0)) * math.cos(math.radians(lat)) * math.cos(math.radians(lon - lon0))))
    return int(round(km * 1.3 / 4.5 * 60))


def locate_postcode(pc):
    code = pc.replace(" ", "")
    for path in ("postcodes/" + code, "terminated_postcodes/" + code, "outcodes/" + pc.split()[0]):
        try:
            r = json.loads(fetch("https://api.postcodes.io/" + path, headers={"User-Agent": KIDS_UA}))["result"]
            return r["latitude"], r["longitude"]
        except Exception:
            continue
    return None


def artfund_venue(slug, cache):
    """A museum's National Art Pass offer, whether entry is free for everyone, and its location, from its Art Fund page."""
    url = "https://www.artfund.org/explore/museums-and-galleries/" + slug
    page = fetch(url, headers={"User-Agent": KIDS_UA}).decode("utf-8", "replace")
    x = clean(re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S))
    name = re.search(r"<title>(.*?)(?: - Art Fund)?</title>", page, re.S)
    name = clean(name.group(1)) if name else slug
    offer = re.search(r"National Art Pass offers available at (.+?) ((?:Free entry|\d+% off|£\d+ off).*?) Individual", x)
    text = offer.group(2) if offer else ""
    prices = re.search(r"£([\d.]+) £([\d.]+) Standard entry price", text)   # normal adult price, then with the pass
    text = re.split(r" £[\d.]| Standard entry| Expires:", text)[0].strip()
    text = ", ".join(re.findall(r"(?:Free entry|\d+% off(?: [a-z]+)*|£\d+ off(?: [a-z]+)*)", text))   # "50% off exhibitions, 10% off in shop"
    out = {"name": offer.group(1) if offer else name, "offer": text, "free_to_all": "Free to all" in x, "artfund": url,
           "price": float(prices.group(1)) if prices else None, "pass_price": float(prices.group(2)) if prices else None}
    pc = re.findall(r"\b([A-Z]{1,2}\d[A-Z\d]? \d[A-Z]{2})\b", x)
    if pc:
        old = cache.get(slug, {})
        ll = (old.get("lat"), old.get("lon")) if old.get("postcode") == pc[0] and old.get("lat") else locate_postcode(pc[0])
        if ll:
            out.update({"postcode": pc[0], "lat": ll[0], "lon": ll[1]})
    return out


def museum_science(m):
    """Science Museum: what's on for families (one request a day; its robots.txt asks for a 20-second crawl delay)."""
    page = kids_page(m["events_url"])
    out, seen = [], set()
    for a in re.finditer(r'<a[^>]+href="(/see-and-do/[^"#?]+)"[^>]*>(.*?)</a>', page, re.S):
        link = "https://www.sciencemuseum.org.uk" + a.group(1)
        parts = [x for x in (clean(t) for t in re.split(r"<[^>]+>", a.group(2))) if x and x != "Category:"]
        if link in seen or len(parts) < 2 or a.group(1).endswith("/welcome"):
            continue
        seen.add(link)
        when = next((p for p in parts[1:] if re.match(r"(Open|Until|From|Daily|Every|\d{1,2} [A-Z][a-z]+)", p)), "")
        kind = next((p for p in parts[1:] if p in ("Exhibition", "Interactive gallery", "Event", "Show", "Free gallery", "Gallery")), "")
        start, end = date_span(when) if re.search(r"\d", when) else (None, None)
        if when.startswith("Until"):
            start = None
        out.append({"title": parts[0], "when": when, "kind": kind, "start": start, "end": end, "link": link})
    return out


def museum_vam(m):
    """V&A South Kensington events whose listing mentions families or children."""
    out, seen = [], set()
    for page_no in range(1, m.get("pages", 3) + 1):
        url = m["events_url"] + ("" if page_no == 1 else ("&" if "?" in m["events_url"] else "?") + "page=%d" % page_no)
        try:
            page = kids_page(url)
        except Exception:
            if page_no == 1:
                raise   # it didn't answer: not the same as no events
            break
        for a in re.finditer(r'<a[^>]+href="(/event/[^"#]+)"[^>]*>(.*?)</a>', page, re.S):
            parts = [x for x in (clean(t) for t in re.split(r"<[^>]+>", a.group(2))) if x]
            link = "https://www.vam.ac.uk" + a.group(1)
            text = " ".join(parts)
            if link in seen or len(parts) < 4 or "South Kensington" not in text or "Past event" in parts:
                continue
            if "Family friendly" not in parts and not FAMILY_WORDS.search(" ".join(parts[:3])):
                continue
            seen.add(link)
            labels = {"Book soon", "Featured", "New", "Sold out", "Last chance", "Online", "Free", "More info", "Family friendly", "Drop-in"}
            core = [p for p in parts if p not in labels]
            title = next((p for p in core[1:] if not re.search(r"\d{4}|On now|Every ", p)), core[0])
            when = next((p for p in core if re.search(r"\d{4}|On now|Every ", p)), "")
            price = next((p for p in parts if p == "Free" or p.startswith("£")), "")
            start, end = date_span(when)
            if when.startswith("On now"):
                start = None
            out.append({"title": title, "when": when, "cost": price, "start": start, "end": end, "link": link,
                        "kind": core[0] if core[0] != title else ""})
    return out


def museum_cards(m):
    """Event cards on a museum's what's-on page (e.g. Horniman, Young V&A): kind, title, dates, price.
    m["all_family"]: a museum for children, so every event counts; otherwise only ones that mention families or children."""
    from urllib.parse import urljoin
    page = kids_page(m["events_url"])
    labels = {"Featured", "Book now", "Find out more", "More info", "New", "Book soon", "Last chance", "Sold out", "Family friendly"}
    kinds = {"Display", "Event", "Exhibition", "Tours", "Tour", "Workshop", "Drop-in", "Talk", "Performance", "Family", "Families", "Festival"}
    date_rx = re.compile(r"(\d{1,2}(?:st|nd|rd|th)? (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)|Every |Sundays|Saturdays|Weekends|On (now|until)|Daily)", re.I)
    out, seen = [], set()
    for a in re.finditer(r'<a\b[^>]*href="([^"#]+)"[^>]*>(.*?)</a>', page, re.S):
        link = urljoin(m["events_url"], a.group(1))
        if not re.search(m.get("link_rx", r"/(event|events|whats-on)/[^/?]+"), link) or link in seen:
            continue
        parts = [x for x in (clean(t) for t in re.split(r"<[^>]+>", a.group(2))) if x and x not in labels]
        if len(parts) < 2:
            continue
        kind = next((p for p in parts if p in kinds), "")
        cost = next((p for p in parts if p.startswith("Free") or p.startswith("£")), "")
        when = next((p for p in parts if date_rx.search(p) and len(p) < 70), "")
        title = next((p for p in parts if p not in (kind, cost, when) and not date_rx.search(p)), "")
        if not title:
            continue
        text = " ".join(parts)
        if m.get("skip_rx") and re.search(m["skip_rx"], title, re.I):
            continue
        if not m.get("all_family") and not FAMILY_WORDS.search(text):
            continue
        seen.add(link)
        start, end = date_span(when) if re.search(r"\d", when) else (None, None)
        if re.match(r"On (now|until)", when):
            start = None
        out.append({"title": title, "when": when, "kind": kind, "cost": cost.split(",")[0], "start": start, "end": end, "link": link})
    return out


TFL_MODES = {"tube": "Tube", "bus": "bus", "dlr": "DLR", "overground": "Overground", "elizabeth-line": "Elizabeth line",
             "national-rail": "train", "river-bus": "boat", "tram": "tram", "cable-car": "cable car"}


def trip_old(trip):
    """Journey times change little: checked once a month. Those from the week before Christmas 2026 were for Boxing Day."""
    at = (trip or {}).get("checked", "")
    return at < (NOW - timedelta(days=30)).date().isoformat() or "2026-12-19" <= at <= "2026-12-25"


def tfl_trip(frm, lat, lon):
    """Quickest trip by any transport (TfL Journey Planner, Powered by TfL Open Data), leaving next Saturday at 10:00."""
    sat = NOW + timedelta(days=(5 - NOW.weekday()) % 7 or 7)
    while sat.strftime("%m-%d") >= "12-24" or sat.strftime("%m-%d") <= "01-02":   # not Boxing Day's few trains
        sat += timedelta(days=7)
    url = "https://api.tfl.gov.uk/Journey/JourneyResults/%.5f,%.5f/to/%.5f,%.5f?date=%s&time=1000&timeIs=Departing" % (
        frm[0], frm[1], lat, lon, sat.strftime("%Y%m%d"))
    d = json.loads(fetch(url, timeout=40, headers={"User-Agent": KIDS_UA}))
    best = min(d.get("journeys", []), key=lambda j: j["duration"])
    modes = []
    for leg in best["legs"]:
        mname = TFL_MODES.get(leg["mode"]["id"])
        if mname and mname not in modes:
            modes.append(mname)
    return {"min": best["duration"], "modes": modes}


MUSEUM_SOURCES = {"tate": kids_tate, "science": museum_science, "vam": museum_vam, "cards": museum_cards}


def block_museums(b):
    """Museums kids like within walking distance: special family events (from museums whose robots.txt allows a check)
    and each museum's National Art Pass offer (from Art Fund). Refreshed once a day."""
    today = NOW.date().isoformat()
    try:
        cache = json.load(open(MUSEUMS_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    cache = cache if isinstance(cache, dict) else {}
    conf = json.dumps(b, sort_keys=True)
    old = cache.get("block") or {}
    if cache.get("date") == today and old and cache.get("conf") == conf:
        if old.get("failed") and cache.get("tried", "") < (NOW - timedelta(hours=2)).isoformat():
            return retry_museums(b, cache, today)
        return old
    venues, museums, events, failed = cache.get("venues", {}), [], [], []
    horizon = (NOW + timedelta(days=b.get("days_ahead", 70))).date().isoformat()
    for m in b["museums"]:
        try:
            v = artfund_venue(m["artfund"], venues)
            if venues.get(m["artfund"], {}).get("trip") and venues[m["artfund"]].get("postcode") == v.get("postcode"):
                v["trip"] = venues[m["artfund"]]["trip"]
            venues[m["artfund"]] = v
        except Exception as e:
            print("Art Fund page failed:", m["artfund"], e, file=sys.stderr)
            v = venues.get(m["artfund"], {})
        if "lat" not in v:
            continue
        walk = walk_minutes(b["from"], v["lat"], v["lon"])
        trip = v.get("trip")
        if walk > b.get("walk_ok", 25) and trip_old(trip):
            try:   # journey times change little: checked once a month
                trip = dict(tfl_trip(b["from"], v["lat"], v["lon"]), checked=today)
                v["trip"] = trip
            except Exception as e:
                print("TfL journey failed:", m["artfund"], e, file=sys.stderr)
        travel = min([walk] + ([trip["min"]] if trip and walk > b.get("walk_ok", 25) else []))
        if travel > b.get("max_travel", 60):
            continue
        name = m.get("name") or v.get("name")
        how = "walk" if travel == walk else " + ".join(trip["modes"]) or "walk"
        museums.append({"name": name, "walk_min": walk, "travel_min": travel, "how": how, "offer": v.get("offer", ""), "free_to_all": v.get("free_to_all", False),
                        "price": v.get("price"), "pass_price": v.get("pass_price"),
                        "link": m.get("link") or v["artfund"], "artfund": v["artfund"], "events_checked": bool(m.get("source")),
                        "note": m.get("note", "")})
        if not m.get("source"):
            continue
        try:
            got = MUSEUM_SOURCES[m["source"]](dict(m, url=m.get("events_url")))
        except Exception as e:
            print("museum events failed:", name, e, file=sys.stderr)
            failed.append(name)
            got = [e for e in old.get("events") or [] if e.get("venue") == name]
        for e in got:
            if (e.get("end") and e["end"] < today) or (e.get("start") and e["start"] > horizon):
                continue
            e.update({"venue": name, "walk_min": walk, "travel_min": travel, "how": how, "offer": v.get("offer", "")})
            events.append(e)
    sort_events(events, today)
    museums.sort(key=lambda x: x["travel_min"])
    block = {"events": events, "museums": museums, "failed": failed, "max_travel": b.get("max_travel", 60)}
    with open(MUSEUMS_FILE, "w", encoding="utf-8") as f:
        json.dump({"date": today, "conf": conf, "tried": NOW.isoformat(), "venues": venues, "block": block}, f, ensure_ascii=False, indent=1)
    return block


def sort_events(events, today):
    """Upcoming and short-run events first, then long-running exhibitions, then always-on things."""
    soon = (NOW + timedelta(days=14)).date().isoformat()

    def rank(e):
        if (e.get("start") and e["start"] >= today) or (e.get("end") and e["end"] <= soon):
            return 0
        return 1 if (e.get("start") or e.get("end")) else 2
    events.sort(key=lambda e: (rank(e), max(e.get("start") or today, today), e["travel_min"]))


def retry_museums(b, cache, today):
    """Later the same day: only the museums whose events couldn't be read."""
    block, horizon = cache["block"], (NOW + timedelta(days=b.get("days_ahead", 70))).date().isoformat()
    info = {m["name"]: m for m in block["museums"]}
    for m in b["museums"]:
        name = m.get("name") or (cache.get("venues", {}).get(m["artfund"]) or {}).get("name")
        if name not in block["failed"] or name not in info or not m.get("source"):
            continue
        try:
            got = MUSEUM_SOURCES[m["source"]](dict(m, url=m.get("events_url")))
        except Exception as e:
            print("museum events failed again:", name, e, file=sys.stderr)
            continue
        i = info[name]
        block["failed"].remove(name)
        block["events"] = [e for e in block["events"] if e.get("venue") != name]
        for e in got:
            if (e.get("end") and e["end"] < today) or (e.get("start") and e["start"] > horizon):
                continue
            block["events"].append(dict(e, venue=name, walk_min=i["walk_min"], travel_min=i["travel_min"], how=i["how"], offer=i.get("offer", "")))
    sort_events(block["events"], today)
    cache["tried"] = NOW.isoformat()
    with open(MUSEUMS_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1)
    return block


TFL = "https://api.tfl.gov.uk"


def tfl_json(path):
    return json.loads(fetch(TFL + path, timeout=40, headers={"User-Agent": KIDS_UA}))


TUBE_DAYS = {"12-24": "Christmas Eve", "12-25": "Christmas Day", "12-26": "Boxing Day", "12-31": "New Year's Eve", "01-01": "New Year's Day"}


def bank_holidays():
    """England's bank holidays from GOV.UK: {"2026-12-28": "Boxing Day", ...}."""
    d = json.loads(fetch("https://www.gov.uk/bank-holidays.json", timeout=30))
    return {e["date"]: e["title"] for e in d["england-and-wales"]["events"]}


def tube_first_train(stop, targets, day):
    """The first Tube train from a station after 05:00 on a day ("07:50"), from TfL's journey planner, which knows that
    day's timetable: the earliest Tube leg leaving the station on trips a few stops each way. None if there is none."""
    first = None
    for t in targets:
        time.sleep(0.5)   # stay well inside TfL's limit for requests without a key
        try:
            d = tfl_json("/Journey/JourneyResults/%s/to/%s?date=%s&time=0500&timeIs=Departing&mode=tube" % (stop, t, day.strftime("%Y%m%d")))
        except Exception as e:
            print("  first train check failed:", type(e).__name__, file=sys.stderr)
            continue
        for j in d.get("journeys") or []:
            leg = next((l for l in j.get("legs", []) if l["mode"]["id"] == "tube"), None)
            if leg and (leg.get("departurePoint") or {}).get("naptanId") == stop and leg["departureTime"][:10] == day.isoformat():
                first = min(first or "99:99", leg["departureTime"][11:16])
    return first


def tube_late_starts(stations, routes, works, today, days=7, late_min=45):
    """Days in the next week when the first train is much later than usual (e.g. Boxing Day). Only bank holidays, the
    days around Christmas and New Year, and the day after a full closure are checked, each against the same weekday a
    week or two later."""
    try:
        hols = bank_holidays()
    except Exception as e:
        print("  bank holidays failed:", type(e).__name__, file=sys.stderr)
        hols = {}

    def shut(st, d):   # no trains all day on every line at the station
        a, z = d.isoformat() + "T06:00", d.isoformat() + "T22:00"
        return any(w["kind"] in ("Planned Closure", "Service Closed") and st["name"] in w["stations"] and w["from"] <= a
                   and (not w["to"] or w["to"] >= z) and set(st["lines"]) <= set(w.get("ids") or []) for w in works)

    special = lambda d: (d.isoformat() in hols or d.strftime("%m-%d") in ("12-26", "01-01")
                         or any(shut(st, d - timedelta(days=1)) for st in stations))
    mins = lambda t: int(t[:2]) * 60 + int(t[3:])
    out = []
    for n in range(days + 1):
        d = today + timedelta(days=n)
        if not special(d):
            continue
        for st in stations:
            if shut(st, d):
                continue
            targets = []   # three stops each way on each of its lines
            for line in st["lines"]:
                r = next((r for r in routes.get(line, []) if st["id"] in r), None)
                if r:
                    i = r.index(st["id"])
                    targets += [x for x in (r[max(i - 3, 0)], r[min(i + 3, len(r) - 1)]) if x != st["id"] and x not in targets]
            first = tube_first_train(st["id"], targets, d)
            if not first:
                continue
            usual = None
            for k in (7, 14):   # the same weekday, the first one that is an ordinary day
                o = d + timedelta(days=k)
                if not special(o) and not shut(st, o):
                    usual = tube_first_train(st["id"], targets, o)
                    break
            if usual and mins(first) - mins(usual) >= late_min:
                out.append({"date": d.isoformat(), "station": st["name"], "first": first, "usual": usual,
                            "why": TUBE_DAYS.get(d.strftime("%m-%d")) or hols.get(d.isoformat(), "")})
    return out


def tfl_time(s):
    """TfL's times are in UTC ("2027-07-03T03:30:00Z"): the same in UK time, to the minute."""
    from zoneinfo import ZoneInfo
    try:
        d = datetime.fromisoformat((s or "").replace("Z", "+00:00"))
    except ValueError:
        return (s or "")[:16]
    return (d.astimezone(ZoneInfo("Europe/London")) if d.tzinfo else d).strftime("%Y-%m-%dT%H:%M")


def last_day(frm, to):
    """A Tube day ends after midnight: closed "until Monday 01:29" means until the end of Sunday."""
    if to and to > frm and to[11:16] < "05:00" and to[:10] > frm[:10]:
        return (datetime.strptime(to[:10], "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d") + "T23:59"
    return to


def block_tfl_stations(b):
    """Planned works, closures and strikes that affect chosen Tube stations, from TfL's status for the coming weeks
    (Powered by TfL Open Data), plus the latest tube-strike news."""
    stations = b["stations"]
    lines = sorted({l for st in stations for l in st["lines"]})
    today = uk_now().date()
    routes = {}
    for line in lines:   # each route's stations in order, to tell whether a part closure includes our station
        seq = tfl_json("/Line/%s/Route/Sequence/outbound?excludeCrowding=true" % line)
        routes[line] = [r["naptanIds"] for r in seq.get("orderedLineRoutes", [])]

    def hit(line, st, status):
        reason = (status.get("reason") or "")
        if re.search(r"strike|industrial action", reason, re.I):
            return True
        sev = status.get("statusSeverityDescription", "")
        ends = [x.get("naptanId") or x.get("id") for x in ((status.get("disruption") or {}).get("affectedStops") or [])]
        # Named in the text: the station, not the line of the same name ("CENTRAL LINE: ..."). Only when TfL doesn't list the
        # stops itself, as the text also names where replacement buses start and where trains still run
        name = re.escape(st["name"].replace("'", "").replace("\u2019", ""))
        if len(ends) < 2 and line in st["lines"] and re.search(r"\b%s\b(?!\s+lines?\b)" % name, reason.replace("'", "").replace("\u2019", ""), re.I):
            return True
        if sev in ("Planned Closure", "Suspended", "Service Closed") or (not ends and sev not in ("Good Service", "Information")):
            return line in st["lines"]
        if line not in st["lines"] or len(ends) < 2:
            return False
        if st["id"] in ends:
            return True
        for r in routes.get(line, []):   # our station lies between two ends of the closed section
            if st["id"] in r:
                i = r.index(st["id"])
                pos = [r.index(e) for e in ends if e in r]
                if len(pos) >= 2 and min(pos) <= i <= max(pos):
                    return True
        return False

    works, called = {}, {}
    for path in ("/Line/%s/Status?detail=true" % ",".join(lines),
                 "/Line/%s/Status/%s/to/%s?detail=true" % (",".join(lines), today.isoformat(), (today + timedelta(days=b.get("days_ahead", 45))).isoformat())):
        for ln in tfl_json(path):
            for stt in ln.get("lineStatuses", []):
                if stt.get("statusSeverityDescription") in ("Good Service", None):
                    continue
                affected = [st["name"] for st in stations if hit(ln["id"], st, stt)]
                if not affected:
                    continue
                reason = clean(stt.get("reason") or stt.get("statusSeverityDescription"))
                name = ln.get("name") or ln["id"].title()
                # each period on its own: three evening closures are not one that lasts from Tuesday to Friday
                for frm, to in [(tfl_time(p.get("fromDate")), tfl_time(p.get("toDate"))) for p in stt.get("validityPeriods") or []] or [(uk_now().strftime("%Y-%m-%dT%H:%M"), "")]:
                    key = (re.sub(r"^[A-Z &,]+: ", "", reason)[:120], frm, to)
                    w = works.setdefault(key, {"title": re.sub(r"^[A-Z &,]+(?: LINES?)?: ", "", reason), "lines": [], "ids": [], "stations": [],
                                               "kind": stt.get("statusSeverityDescription"), "from": frm, "to": to,
                                               "strike": bool(re.search(r"strike|industrial action", reason, re.I))})
                    if name not in w["lines"]:
                        w["lines"].append(name)
                        w["ids"].append(ln["id"])
                        called[ln["id"]] = re.sub(r"\s+line$", "", name)
                    for a in affected:
                        if a not in w["stations"]:
                            w["stations"].append(a)
    for st in stations:   # station-only problems: entrances, closures (step-free and lift notices are left out below)
        for d in tfl_json("/StopPoint/%s/Disruption" % st["id"]) or []:
            desc = clean(d.get("description") or "")
            if not desc:
                continue
            w = works.setdefault(desc[:120], {"title": re.sub(r"^[A-Z .'&]+: ", "", desc), "lines": [], "stations": [st["name"]],
                                              "kind": d.get("type") or "Station", "from": tfl_time(d.get("fromDate")),
                                              "to": tfl_time(d.get("toDate")), "strike": bool(re.search(r"strike", desc, re.I))})
    out = sorted(works.values(), key=lambda w: (w["from"], w["title"]))
    news = []
    if b.get("news_q"):
        try:
            news = [i for i in google(b["news_q"], b.get("news_days", 14)) if re.search(r"strike|walkout|industrial action", i["title"], re.I)
                    and re.search(r"tube|underground|tfl|rmt|aslef|london", i["title"], re.I) and trust(i.get("source")) >= 0.6]   # known outlets only
            news = cap_per_source(fresh_first(recent(news, b.get("news_days", 14)), 3), b.get("news_limit", 3), 1)
        except Exception as e:
            print("strike news failed:", e, file=sys.stderr)
    what = {"Planned Closure": "no trains", "Part Closure": "no trains", "Service Closed": "no trains", "Suspended": "no trains",
            "Part Suspended": "no trains", "Severe Delays": "severe delays", "Minor Delays": "minor delays", "Reduced Service": "reduced service"}
    now = uk_now().strftime("%Y-%m-%dT%H:%M")
    rows = []

    def trains(st, ws):   # "no trains", or only "no District line trains" when another line still calls there
        shut = {l for w in ws for l in w.get("ids") or []} & set(st["lines"])
        if not shut or shut == set(st["lines"]):
            return "no trains"
        names = [called.get(l) or l.title() for l in st["lines"] if l in shut]
        return "no %s line trains" % (names[0] if len(names) == 1 else "%s or %s" % (", ".join(names[:-1]), names[-1]))

    def past(w):   # over with yesterday's last trains, or only a few hours of the Night Tube: no day without trains
        return bool(w["to"]) and (last_day(w["from"], w["to"])[:10] < today.isoformat()
                                  or (not w["strike"] and w["from"][:10] == w["to"][:10] and w["to"][11:16] <= "05:00"))

    for st in stations:   # the key facts per station: today, then the next closures
        notes = []   # station notices (entrances, exits): trains still run, so they're notes, not the station's status
        for w in out:
            if st["name"] in w["stations"] and not w["lines"] and w["from"] <= now and (not w["to"] or w["to"] >= now):
                t = re.sub(r"^[^:]{2,40}: ", "", w["title"])
                if re.search(r"step.free|\blifts?\b|wheelchair|accessib", t, re.I):
                    continue   # step-free access and lift notices aren't wanted
                t = t.split(". ")[0][:90]
                if t not in notes:
                    notes.append(t)
        mine = [w for w in out if st["name"] in w["stations"] and w["lines"] and not past(w)]
        cur = [w for w in mine if w["from"] <= now and (not w["to"] or w["to"] >= now)]
        kind = lambda w: "strike" if w["strike"] else what.get(w["kind"], w["title"][:60])
        short = lambda w: next((x for x in [w["title"].split(",")[0]] if len(x) < 30 and not re.search(r"\d", x)), "")
        nxt, same = [], {}
        for w in mine:   # the same hours on two lines are one closure
            if w not in cur and (not w["to"] or w["to"] > now):
                same.setdefault((w["from"], w["to"], kind(w)), []).append(w)
        for (frm, to, k), ws in sorted(same.items()):
            nxt.append({"from": frm, "to": last_day(frm, to), "strike": k == "strike", "what": trains(st, ws) if k == "no trains" else k, "why": short(ws[0])})
        rank = ["strike", "no trains", "severe delays", "reduced service", "minor delays"]
        cur.sort(key=lambda w: rank.index(kind(w)) if kind(w) in rank else len(rank))   # the worst of what is on now
        now_kind = kind(cur[0]) if cur else ""
        cur = [w for w in cur if kind(w) == now_kind]
        rows.append({"name": st["name"], "lines": [l.title() for l in st["lines"]],
                     "today": trains(st, cur) if now_kind == "no trains" else now_kind.lower() if now_kind not in what.values() else now_kind,
                     "today_why": short(cur[0]) if cur else "",
                     "today_to": max((last_day(w["from"], w["to"]) for w in cur), default="") if cur else "",
                     "next": sorted([n for n in nxt if n["strike"]] + [n for n in nxt if not n["strike"]][:4], key=lambda n: n["from"]), "notes": notes})
    # Late starts, worked out once a day (the earlier answer is kept in report.json for the day's other builds)
    try:
        prev = next(x for s in json.load(open("report.json", encoding="utf-8"))["sections"] for x in s["blocks"] if x.get("type") == "tfl_stations")
    except Exception:
        prev = {}
    if prev.get("starts_checked") == today.isoformat() and isinstance(prev.get("starts"), list):
        starts = prev["starts"]
    else:
        starts = tube_late_starts(stations, routes, out, today)
        found = {(s["date"], s["station"]) for s in starts}   # keep earlier finds until their day has passed: by then
        starts += [s for s in prev.get("starts") or []        # the closure that prompted the check is no longer listed
                   if s["date"] >= today.isoformat() and (s["date"], s["station"]) not in found]
    for row in rows:
        for s in starts:
            if s["station"] == row["name"] and s["date"] >= today.isoformat():
                at = "%sT%s" % (s["date"], s["first"])
                row["next"].append({"from": at, "to": at, "strike": False, "why": s["why"], "first": s["first"], "usual": s["usual"],
                                    "what": "first train %s, usually %s" % (s["first"], s["usual"])})
        row["next"].sort(key=lambda x: x["from"])
    latest = max(news, key=lambda i: i.get("time") or "") if news else None
    return {"rows": rows, "strikes": len({w["title"] for w in out if w["strike"]}), "days_ahead": b.get("days_ahead", 45),
            "starts": starts, "starts_checked": today.isoformat(),
            "strike_news": {"count": len(news), "time": latest.get("time"), "source": latest.get("source"), "link": latest.get("link")} if latest else None,
            "status_link": "https://tfl.gov.uk/tube-dlr-overground/status/"}


GARMIN = "https://personal.connectapi.garmin.com"   # Garmin Connect Personal API (your own data, personal use)
SLEEP_FILE = "sleep.json"


_GARMIN_TOKEN = {}


def garmin_token(key):
    """Exchange the Personal API key for an access token (valid 24 hours); one per build."""
    if key not in _GARMIN_TOKEN:
        req = urllib.request.Request(GARMIN + "/personalapitoken-service/personal-api/personal-api-key/token", data=b"", method="POST",
                                     headers={"Accept": "*/*", "Authorization": "ApiKey " + key, "User-Agent": UA})
        with urllib.request.urlopen(req, timeout=40) as r:
            _GARMIN_TOKEN[key] = r.read().decode().strip()
    return _GARMIN_TOKEN[key]


def garmin_get(token, path, params=None):
    url = GARMIN + path + ("?" + urllib.parse.urlencode(params) if params else "")
    return json.loads(fetch(url, timeout=40, headers={"Authorization": "Bearer " + token, "Accept": "application/json"}) or b"null")


def sleep_facts(d):
    """The key numbers from Garmin's DailySleepDTO."""
    d = (d or {}).get("dailySleepDTO", d) if isinstance(d, dict) else {}
    if not d or not d.get("sleepTimeSeconds"):
        return None
    sc = (d.get("sleepScores") or {}).get("overall") if isinstance(d.get("sleepScores"), dict) else None
    sc = sc if isinstance(sc, dict) else {"value": sc} if isinstance(sc, (int, float)) else {}
    def t(k):   # Garmin sends these as epoch milliseconds ("Local" ones already in local time) or as ISO text
        v = d.get(k)
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")
        return (v or "")[:16].replace("T", " ") or None
    return {"date": d.get("calendarDate"), "score": sc.get("value"), "quality": (sc.get("qualifierKey") or "").title() or None,
            "sleep_s": d.get("sleepTimeSeconds"), "deep_s": d.get("deepSleepSeconds"), "light_s": d.get("lightSleepSeconds"),
            "rem_s": d.get("remSleepSeconds"), "awake_s": d.get("awakeSleepSeconds"), "awake_count": d.get("awakeCount"),
            "avg_hr": d.get("avgHeartRate"),   # bedtime and wake-up time are left out on purpose: durations only
            "resp": d.get("averageRespirationValue"), "stress": d.get("avgSleepStress"),
            "need_min": (d.get("sleepNeed") or {}).get("actual") if isinstance(d.get("sleepNeed"), dict) else d.get("sleepNeed") if isinstance(d.get("sleepNeed"), (int, float)) else None}


def garmin_hrv(token, today):
    """Overnight HRV for the last two weeks: the latest night's average, 5-minute high, 7-day average, status and
    your balanced range (Garmin's baseline), plus each night's average for the chart."""
    h = (garmin_get(token, "/hrv-service/hrv/daily/%s/%s" % (today - timedelta(days=13), today)) or {}).get("hrvSummaries") or []
    h = sorted((x for x in h if x.get("lastNightAvg")), key=lambda x: x.get("calendarDate") or "")
    if not h:
        return None
    x, base = h[-1], h[-1].get("baseline") or {}
    return {"date": x.get("calendarDate"), "last": x.get("lastNightAvg"), "high5": x.get("lastNight5MinHigh"), "weekly": x.get("weeklyAvg"),
            "status": (x.get("status") or "").title(), "low_upper": base.get("lowUpper"), "bal_low": base.get("balancedLow"),
            "bal_high": base.get("balancedUpper"), "nights": [{"date": n.get("calendarDate"), "avg": n.get("lastNightAvg")} for n in h[-7:]]}


def block_sleep(b):
    """Last night's sleep from Garmin Connect (official Personal API: a key you create at
    connect.garmin.com/app/settings/personalApiToken, kept in the GARMIN_PERSONAL_API_KEY secret)."""
    key = os.environ.get("GARMIN_PERSONAL_API_KEY", "").strip()
    if not key:
        return {"setup": True}
    from zoneinfo import ZoneInfo
    today = NOW.astimezone(ZoneInfo("Europe/London")).date()
    try:
        cache = json.load(open(SLEEP_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    cache = cache if isinstance(cache, dict) else {}
    blk = cache.get("block") or {}
    if cache.get("date") == today.isoformat() and blk.get("score") is not None and (blk.get("hrv") or {}).get("date") == today.isoformat():
        return {k: v for k, v in cache["block"].items() if k not in ("bed", "wake")}   # last night is in: no need to ask Garmin again today
    try:
        token = garmin_token(key)
    except urllib.error.HTTPError as e:
        return garmin_refused(e)
    try:
        hrv = garmin_hrv(token, today)
    except Exception as e:
        print("Garmin HRV failed:", e, file=sys.stderr)
        hrv = None
    raw = garmin_get(token, "/sleep-service/sleep/dailySleep", {"date": today.isoformat()})
    out = sleep_facts(raw)
    if not out:   # not synced yet: show the night before, marked as such, until last night arrives
        before = sleep_facts(garmin_get(token, "/sleep-service/sleep/dailySleep", {"date": (today - timedelta(days=1)).isoformat()}))
        if not before:
            shape = sorted(raw.keys())[:12] if isinstance(raw, dict) else type(raw).__name__
            print("Garmin sleep: nothing for %s or the day before; response fields: %s" % (today, shape), file=sys.stderr)
            return {"pending": True, "date": today.isoformat(), "hrv": hrv}
        before.update({"stale": True, "pending_date": today.isoformat(), "hrv": hrv})
        return before
    out["hrv"] = hrv
    try:
        bb = garmin_get(token, "/wellness-service/wellness/bodyBattery/reports/daily", {"startDate": today.isoformat(), "endDate": today.isoformat()})
        bb = bb[0] if isinstance(bb, list) and bb else bb if isinstance(bb, dict) else {}
        out["bb_charged"] = bb.get("charged")
    except Exception as e:
        print("Garmin Body Battery failed:", e, file=sys.stderr)
    try:   # the 7 nights before, for comparison
        week = garmin_get(token, "/sleep-service/sleep/dailySleepSummariesByDate",
                          {"startDate": (today - timedelta(days=7)).isoformat(), "endDate": (today - timedelta(days=1)).isoformat()})
        nights = [f for f in (sleep_facts(x) for x in (week if isinstance(week, list) else (week or {}).get("dailySleepSummaries", []) or [])) if f]
        if nights:
            out["avg7"] = {"sleep_s": int(sum(n["sleep_s"] for n in nights) / len(nights)),
                           "score": round(sum(n["score"] for n in nights if n["score"]) / max(1, sum(1 for n in nights if n["score"]))),
                           "nights": len(nights)}
    except Exception as e:
        print("Garmin 7-night sleep failed:", e, file=sys.stderr)
    with open(SLEEP_FILE, "w", encoding="utf-8") as f:
        json.dump({"date": today.isoformat(), "block": out}, f, ensure_ascii=False, indent=1)
    return out


WORKOUTS_FILE = "workouts.json"   # each activity's details, fetched once (no GPS positions or routes are kept)


def _first(d, *keys):
    for k in keys:
        if d.get(k) not in (None, ""):
            return d[k]
    return None


WORKOUT_NAMES = {"running": "Run", "trail_running": "Trail run", "track_running": "Track run", "treadmill_running": "Treadmill run",
                 "indoor_running": "Indoor run", "virtual_run": "Indoor run", "lap_swimming": "Swim", "open_water_swimming": "Open-water swim",
                 "strength_training": "Strength", "walking": "Walk", "cycling": "Ride", "indoor_cycling": "Indoor ride", "hiit": "HIIT",
                 "yoga": "Yoga", "indoor_cardio": "Cardio", "elliptical": "Elliptical", "hiking": "Hike"}


def run_kind(type_key):
    t = (type_key or "").lower()
    if "run" not in t:
        return ""
    return "indoor" if any(x in t for x in ("treadmill", "indoor", "virtual")) else "outdoor"


def garmin_refused(e):
    """Only a refusal is about the key. Anything else is Garmin having trouble: raised, so the box keeps its last contents."""
    if e.code not in (400, 401, 403):
        raise e
    return {"error": "Garmin didn't accept the key (HTTP %d): it may have expired. Make a new one and update the secret." % e.code}


def block_workouts(b):
    """Recent workouts from Garmin Connect (official Personal API): more detail for outdoor runs, the basics for indoor runs,
    one line for anything else. Start points, routes and GPS data are never published."""
    key = os.environ.get("GARMIN_PERSONAL_API_KEY", "").strip()
    if not key:
        return {"setup": True}
    from zoneinfo import ZoneInfo
    today = NOW.astimezone(ZoneInfo("Europe/London")).date()
    try:
        token = garmin_token(key)
    except urllib.error.HTTPError as e:
        return garmin_refused(e)
    days = b.get("days", 14)
    acts = garmin_get(token, "/activitylist-service/activities/search/activities",
                      {"start": 0, "limit": 30, "startDate": (today - timedelta(days=days - 1)).isoformat(), "endDate": today.isoformat()})
    acts = acts if isinstance(acts, list) else (acts or {}).get("activities") or []
    try:
        cache = json.load(open(WORKOUTS_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    cache = cache if isinstance(cache, dict) else {}
    items = []
    for a in acts:
        aid = str(a.get("activityId"))
        tkey = ((a.get("activityType") or {}).get("typeKey") or "")
        kind = run_kind(tkey)
        # Named by kind (Garmin's own names include the place) and dated by day only: no time of day, no location
        it = {"id": aid, "name": WORKOUT_NAMES.get(tkey) or tkey.replace("_", " ").capitalize() or "Workout", "type": tkey, "kind": kind,
              "start": str(_first(a, "startTimeLocal") or "")[:10],
              "distance_m": _first(a, "distance"), "duration_s": _first(a, "duration", "elapsedDuration"),
              "moving_s": _first(a, "movingDuration"), "speed": _first(a, "averageSpeed"), "avg_hr": _first(a, "averageHR"),
              "max_hr": _first(a, "maxHR"), "calories": _first(a, "calories"), "elev_gain": _first(a, "elevationGain"),
              "cadence": _first(a, "averageRunningCadenceInStepsPerMinute", "averageRunCadence"),
              "te_aerobic": _first(a, "aerobicTrainingEffect"), "te_anaerobic": _first(a, "anaerobicTrainingEffect")}
        if kind == "outdoor":   # the activity's own summary, once, for anything the list leaves out
            det = cache.get(aid)
            if det is None:
                try:
                    full = garmin_get(token, "/activity-service/activity/%s" % aid) or {}
                    sd = full.get("summaryDTO") or {}
                    det = {"moving_s": sd.get("movingDuration"), "elev_gain": sd.get("elevationGain"), "max_hr": sd.get("maxHR"),
                           "cadence": sd.get("averageRunCadence"), "te_aerobic": sd.get("trainingEffect"),
                           "te_anaerobic": sd.get("anaerobicTrainingEffect"), "stride_m": sd.get("strideLength"),
                           "temp_c": sd.get("averageTemperature")}
                    cache[aid] = det
                except Exception as e:
                    print("Garmin activity details failed:", aid, e, file=sys.stderr)
                    det = {}
            for k, v in (det or {}).items():
                if k != "location" and it.get(k) in (None, "") and v not in (None, ""):
                    it[k] = v
        items.append(it)
    items.sort(key=lambda x: x["start"], reverse=True)
    monday = (today - timedelta(days=today.weekday())).isoformat()
    week = [x for x in items if x["start"][:10] >= monday]
    runs = [x for x in week if x["kind"]]
    keep = {x["id"] for x in items}
    with open(WORKOUTS_FILE, "w", encoding="utf-8") as f:
        json.dump({k: {a: c for a, c in v.items() if a != "location"} for k, v in cache.items() if k in keep}, f, ensure_ascii=False, indent=1)
    return {"workouts": items[: b.get("limit", 8)], "days": days,
            "week": {"runs": len(runs), "run_km": round(sum((x["distance_m"] or 0) for x in runs) / 1000, 1),
                     "count": len(week), "time_s": int(sum((x["duration_s"] or 0) for x in week))}}


HEALTH_FILE = "health.json"


def block_health_status(b):
    """Training and stress from Garmin Connect (Personal API): training readiness and status if Garmin allows them for personal
    keys, VO2 max, fitness age, resting heart rate, Body Battery and stress (yesterday, and the last 7 days). Every 3 hours at most."""
    key = os.environ.get("GARMIN_PERSONAL_API_KEY", "").strip()
    if not key:
        return {"setup": True}
    from zoneinfo import ZoneInfo
    today = NOW.astimezone(ZoneInfo("Europe/London")).date()
    try:
        cache = json.load(open(HEALTH_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    cache = cache if isinstance(cache, dict) else {}
    if cache.get("block") and cache.get("at", "") > (NOW - timedelta(hours=b.get("hours", 3))).isoformat():
        return cache["block"]
    try:
        token = garmin_token(key)
    except urllib.error.HTTPError as e:
        return garmin_refused(e)
    out, missing = {}, []

    def get(path, params=None, label=""):
        try:
            return garmin_get(token, path, params)
        except urllib.error.HTTPError as e:
            print("Garmin %s: HTTP %d" % (label or path, e.code), file=sys.stderr)
            missing.append(label or path)
        except Exception as e:
            print("Garmin %s failed: %s" % (label or path, e), file=sys.stderr)
            missing.append(label or path)
        return None

    # Training readiness and status aren't in the Personal API's documented list: try them, and say so if Garmin refuses
    tr = get("/metrics-service/metrics/trainingreadiness/%s" % today, label="training readiness")
    tr = tr[0] if isinstance(tr, list) and tr else tr if isinstance(tr, dict) else None
    if tr and tr.get("score") is not None:
        out["readiness"] = {"score": tr.get("score"), "level": (tr.get("level") or "").replace("_", " ").title(),
                            "feedback": (tr.get("feedbackShort") or "").replace("_", " ").capitalize()}
    ts = get("/metrics-service/metrics/trainingstatus/aggregated/%s" % today, label="training status")
    if isinstance(ts, dict):
        latest = ((ts.get("mostRecentTrainingStatus") or {}).get("latestTrainingStatusData") or {})
        dev = next(iter(latest.values()), {}) if isinstance(latest, dict) and latest else {}
        if dev:
            load = dev.get("acuteTrainingLoadDTO") or {}
            out["status"] = {"phrase": (dev.get("trainingStatusFeedbackPhrase") or "").split("_")[0].title() or None,
                             "acute_load": load.get("dailyTrainingLoadAcute"), "load_ratio": load.get("dailyAcuteChronicWorkloadRatio")}
    vo = get("/metrics-service/metrics/maxmet/daily/%s/%s" % (today - timedelta(days=60), today), label="VO2 max")
    vo = [x.get("generic") for x in (vo if isinstance(vo, list) else []) if isinstance(x, dict) and x.get("generic")]
    vo = [x for x in vo if x.get("vo2MaxPreciseValue") or x.get("vo2MaxValue")]
    if vo:
        vo.sort(key=lambda x: x.get("calendarDate") or "")
        val = lambda x: x.get("vo2MaxPreciseValue") or x.get("vo2MaxValue")
        out["vo2"] = {"value": round(val(vo[-1]), 1), "date": vo[-1].get("calendarDate"), "change": round(val(vo[-1]) - val(vo[0]), 1),
                      "since": vo[0].get("calendarDate")}
    fa = get("/fitnessage-service/fitnessage/v2/%s" % today, label="fitness age")
    if isinstance(fa, dict) and fa.get("fitnessAge"):
        out["fitness_age"] = {"age": round(fa["fitnessAge"], 1), "achievable": fa.get("achievableFitnessAge")}
    summ = lambda d: (lambda r: r[0] if isinstance(r, list) and r else r if isinstance(r, dict) else {})(
        get("/usersummary-service/usersummary/daily", {"calendarDate": d.isoformat()}, label="daily summary"))
    now_s, yday = summ(today), summ(today - timedelta(days=1))
    out["rhr"] = {"today": now_s.get("restingHeartRate") or yday.get("restingHeartRate"),
                  "avg7": now_s.get("lastSevenDaysAvgRestingHeartRate") or yday.get("lastSevenDaysAvgRestingHeartRate")}
    out["bb"] = {"wake": now_s.get("bodyBatteryAtWakeTime"), "now": now_s.get("bodyBatteryMostRecentValue"),
                 "high": now_s.get("bodyBatteryHighestValue"), "low": now_s.get("bodyBatteryLowestValue")}
    mins = lambda v: int(round((v or 0) / 60))
    out["stress_yday"] = {"avg": yday.get("averageStressLevel"), "qualifier": (yday.get("stressQualifier") or "").replace("_", " ").title(),
                          "rest_min": mins(yday.get("restStressDuration")), "low_min": mins(yday.get("lowStressDuration")),
                          "med_min": mins(yday.get("mediumStressDuration")), "high_min": mins(yday.get("highStressDuration")),
                          "date": (today - timedelta(days=1)).isoformat()} if yday.get("averageStressLevel") not in (None, -1, -2) else None
    st = get("/usersummary-service/stats/stress/daily/%s/%s" % (today - timedelta(days=7), today - timedelta(days=1)), label="stress")
    days7 = []
    for x in (st if isinstance(st, list) else (st or {}).get("values") or []):
        v = x.get("values") if isinstance(x, dict) else None
        lvl = (v.get("overallStressLevel") or v.get("averageStressLevel")) if isinstance(v, dict) else None
        if lvl and lvl > 0:
            days7.append({"date": x.get("calendarDate"), "avg": lvl})
    if not days7 and st:
        print("Garmin stress: unexpected shape:", json.dumps(st)[:300], file=sys.stderr)
    out["stress7"] = sorted(days7, key=lambda x: x["date"] or "")
    out["missing"] = [m for m in missing if m in ("training readiness", "training status")]
    lost = [m for m in missing if m not in out["missing"]]
    old = (cache.get("block") or {}) if cache.get("good", cache.get("at", "")) > (NOW - timedelta(hours=24)).isoformat() else {}
    for label, keys in (("VO2 max", ("vo2",)), ("fitness age", ("fitness_age",)), ("daily summary", ("rhr", "bb", "stress_yday")), ("stress", ("stress7",))):
        for k in keys:
            if label in lost and old.get(k):
                out[k] = old[k]
    if lost and not any(out.get(k) for k in ("vo2", "fitness_age", "stress7")) and not (out.get("rhr") or {}).get("today"):
        raise RuntimeError("Garmin gave no readings")
    with open(HEALTH_FILE, "w", encoding="utf-8") as f:
        json.dump({"at": "" if lost else NOW.isoformat(), "good": cache.get("good", cache.get("at", "")) if lost else NOW.isoformat(), "block": out}, f, ensure_ascii=False, indent=1)
    return out


EON = "https://api.eonnext-kraken.energy/v1/graphql/"   # E.ON Next runs on Kraken; its API takes an account API key
EON_USE_Q = """query Use($n: String!, $from: DateTime!, $to: DateTime!) {
  account(accountNumber: $n) { properties {
    elec: measurements(first: 100, startAt: $from, endAt: $to, timezone: "Europe/London",
      utilityFilters: [{electricityFilters: {readingFrequencyType: DAY_INTERVAL, readingDirection: CONSUMPTION}}]) {
      edges { node { value unit ... on IntervalMeasurementType { startAt endAt }
        metaData { statistics { type label value costInclTax { estimatedAmount costCurrency } } } } } }
    gas: measurements(first: 100, startAt: $from, endAt: $to, timezone: "Europe/London",
      utilityFilters: [{gasFilters: {readingFrequencyType: DAY_INTERVAL}}]) {
      edges { node { value unit ... on IntervalMeasurementType { startAt endAt }
        metaData { statistics { type label value costInclTax { estimatedAmount costCurrency } } } } } }
  } } }"""


def eon_gql(query, variables=None, token=None):
    req = urllib.request.Request(EON, data=json.dumps({"query": query, "variables": variables or {}}).encode(),
                                 headers=dict({"Content-Type": "application/json", "User-Agent": UA}, **({"Authorization": token} if token else {})))
    with urllib.request.urlopen(req, timeout=40) as r:
        d = json.load(r)
    if d.get("errors") and not d.get("data"):
        raise RuntimeError(d["errors"][0].get("message"))
    return d


BRIGHT = "https://api.glowmarkt.com/api/v0-1"
BRIGHT_APP = "b0f1b774-a586-4f72-9edd-27ead8aa7a8d"   # Hildebrand's published applicationId for individual Bright users


def bright_days(user, pw, today, ndays):
    """Daily use (kWh) and cost (pence) from the Bright app's official API (Hildebrand / Glowmarkt, a licensed smart-meter
    data provider): sign in, find your home's resources, then read up to 31 days at day level."""
    req = urllib.request.Request(BRIGHT + "/auth", data=json.dumps({"username": user, "password": pw}).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "applicationId": BRIGHT_APP, "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            tok = json.load(r).get("token")
    except urllib.error.HTTPError as e:
        if e.code not in (400, 401, 403):
            raise   # trouble at Bright, not the login: the box keeps its last figures
        raise RuntimeError("Bright didn't accept the login (HTTP %d)" % e.code)
    h = {"Content-Type": "application/json", "applicationId": BRIGHT_APP, "token": tok}
    get = lambda path: json.loads(fetch(BRIGHT + path, timeout=40, headers=h))
    want = {"electricity.consumption": "elec_kwh", "electricity.consumption.cost": "elec_gbp",
            "gas.consumption": "gas_kwh", "gas.consumption.cost": "gas_gbp"}
    days = {}
    start = today - timedelta(days=min(ndays, 31))
    for ve in get("/virtualentity") or []:
        for res in (get("/virtualentity/%s/resources" % ve["veId"]) or {}).get("resources", []):
            key = want.get(res.get("classifier"))
            if not key:
                continue
            q = "?from=%sT00:00:00&to=%sT23:59:59&period=P1D&offset=0&function=sum" % (start, today - timedelta(days=1))
            for ts, val in (get("/resource/%s/readings%s" % (res["resourceId"], q)) or {}).get("data", []):
                if val is None:
                    continue
                d = datetime.fromtimestamp(ts, timezone.utc).date().isoformat()
                v = float(val) / 100 if key.endswith("_gbp") else float(val)   # cost comes in pence
                row = days.setdefault(d, {})
                row[key] = round(row.get(key, 0) + v, 2)
    # Bright returns zeros for days not yet received from the meter: drop trailing all-zero days
    series = [dict(v, date=k) for k, v in sorted(days.items())]
    while series and not any(series[-1].get(k) for k in ("elec_kwh", "gas_kwh")):
        series.pop()
    return series


def block_energy(b):
    """Daily electricity and gas use and cost: from the Bright app's official API (BRIGHT_USERNAME / BRIGHT_PASSWORD secrets),
    or from E.ON Next's Kraken API if you have an account API key (EON_API_KEY). Smart meter readings arrive a day or two late."""
    from zoneinfo import ZoneInfo
    user, pw = os.environ.get("BRIGHT_USERNAME", "").strip(), os.environ.get("BRIGHT_PASSWORD", "").strip()
    if user and pw:
        try:
            return {"days": bright_days(user, pw, NOW.astimezone(ZoneInfo("Europe/London")).date(), b.get("days", 31)), "via": "Bright"}
        except RuntimeError as e:
            return {"error": str(e) + ". Check BRIGHT_USERNAME and BRIGHT_PASSWORD."}
    key = os.environ.get("EON_API_KEY", "").strip()
    if not key:
        return {"setup": True}
    from zoneinfo import ZoneInfo
    today = NOW.astimezone(ZoneInfo("Europe/London")).date()
    t = eon_gql('mutation($k: String!) { obtainKrakenToken(input: {APIKey: $k}) { token } }', {"k": key})
    token = ((t.get("data") or {}).get("obtainKrakenToken") or {}).get("token")
    if not token:
        return {"error": "E.ON Next didn't accept the API key. Check it in your E.ON Next account and update the EON_API_KEY secret."}
    accts = (((eon_gql("query { viewer { accounts { number } } }", token=token).get("data") or {}).get("viewer") or {}).get("accounts") or [])
    if not accts:
        return {"error": "No E.ON Next account found for this key."}
    start = today - timedelta(days=b.get("days", 35))
    d = eon_gql(EON_USE_Q, {"n": accts[0]["number"], "from": "%sT00:00:00Z" % start, "to": "%sT00:00:00Z" % today}, token=token)
    days = {}
    for prop in (((d.get("data") or {}).get("account") or {}).get("properties") or []):
        for fuel in ("elec", "gas"):
            for e in ((prop.get(fuel) or {}).get("edges") or []):
                n = e.get("node") or {}
                day = (n.get("startAt") or "")[:10]
                if not day or n.get("value") is None:
                    continue
                cost = None
                for st in ((n.get("metaData") or {}).get("statistics") or []):
                    amt = (st.get("costInclTax") or {}).get("estimatedAmount")
                    if amt is not None:
                        cost = (cost or 0) + float(amt) / 100   # Kraken gives pence
                row = days.setdefault(day, {})
                row[fuel + "_kwh"] = round(row.get(fuel + "_kwh", 0) + float(n["value"]), 2)
                if cost is not None:
                    row[fuel + "_gbp"] = round(row.get(fuel + "_gbp", 0) + cost, 2)
    series = [dict(v, date=k) for k, v in sorted(days.items())]
    return {"days": series, "via": "E.ON Next"}


def block_famly(b):
    """Nursery updates from Famly's notification emails (Famly has no API for parents, and its app blocks automated access),
    read from the mailbox in the FAMLY_IMAP_* secrets. Text only: no photos or attachments."""
    import email, imaplib
    from email.header import decode_header, make_header
    from email.utils import parsedate_to_datetime as _pd
    host, user, pw = (os.environ.get("FAMLY_IMAP_" + k, "").strip() for k in ("HOST", "USER", "PASSWORD"))
    if not (user and pw):
        return {"setup": True}
    since = (NOW - timedelta(days=b.get("days", 3))).strftime("%d-%b-%Y")
    m = imaplib.IMAP4_SSL(host or "imap.gmail.com", 993)
    try:
        m.login(user, pw)
    except imaplib.IMAP4.error:
        return {"error": "The mailbox didn't accept the login. Check FAMLY_IMAP_USER and the app password in FAMLY_IMAP_PASSWORD."}
    m.select(b.get("folder", "INBOX"), readonly=True)   # read-only: nothing is marked read, moved or deleted
    _, ids = m.search(None, '(SINCE "%s" FROM "famly")' % since)
    out = []
    for i in (ids[0].split() if ids and ids[0] else [])[-b.get("limit", 8):]:
        _, msg = m.fetch(i, "(BODY.PEEK[])")
        em = email.message_from_bytes(msg[0][1])
        subj = str(make_header(decode_header(em.get("Subject", ""))))
        text = ""
        for part in em.walk():
            ctype = part.get_content_type()
            if ctype in ("text/plain", "text/html") and not part.get_filename():
                raw = part.get_payload(decode=True) or b""
                txt = raw.decode(part.get_content_charset() or "utf-8", "replace")
                text = clean(txt) if ctype == "text/html" else re.sub(r"\s+", " ", txt)
                if ctype == "text/plain":
                    break
        text = re.sub(r"https?://\S+", "", text)
        text = re.split(r"(?i)(view (it )?in famly|open (the )?famly|unsubscribe|you('re| are) receiving this|manage (your )?notifications)", text)[0].strip()
        try:
            when = _pd(em.get("Date")).astimezone(timezone.utc).isoformat()
        except Exception:
            when = None
        out.append({"subject": subj.strip(), "text": text[:400], "time": when})
    m.logout()
    out.sort(key=lambda x: x["time"] or "", reverse=True)
    return {"updates": out, "days": b.get("days", 3)}


MSE_FILE = "mse.json"   # MoneySavingExpert best buys, read once a day (public pages; robots.txt allows them)
MSE_SAVINGS = "https://www.moneysavingexpert.com/savings/savings-accounts-best-interest/"
MSE_CARDS = "https://www.moneysavingexpert.com/credit-cards/best-credit-card-rewards/"


def mse_page(url):
    if not robots_allowed(url, UA):
        raise RuntimeError("robots.txt does not allow " + url)
    return fetch(url, timeout=60).decode("utf-8", "replace")


def mse_updated(page):
    m = re.search(r"Updated (\d{1,2} [A-Z][a-z]+ 20\d\d)", clean(re.sub(r"<(script|style)\b.*?</\1>", " ", page[:400000], flags=re.S)))
    return m.group(1) if m else ""


def mse_savings():
    """MSE's easy-access best buys: cash ISAs, easy-access accounts in rate order, and 'ways to boost' (higher rates on small sums)."""
    page = mse_page(MSE_SAVINGS)
    a = page.find("Easy-access accounts")
    b = page.find("Top fixed-term savings accounts", a)
    seg = page[a:b] if a > 0 and b > a else ""
    starts = [m.start() for m in re.finditer(r'class="product-item"', seg)]
    field = lambda chunk, k: (lambda m: clean(m.group(1)) if m else "")(re.search(r'class="product-item__%s"[^>]*>(.*?)</(?:div|td|span|p|a)>' % k, chunk, re.S))
    out, group = [], "easy"
    for i, st in enumerate(starts):
        before = clean(re.sub(r"<(script|style)\b.*?</\1>", " ", seg[(starts[i - 1] if i else 0):st], flags=re.S))
        if "Ways to boost your interest" in before:
            group = "boost"
        chunk = seg[st:starts[i + 1] if i + 1 < len(starts) else len(seg)]
        idm = re.search(r'id="([^"]+)"', chunk[:200])
        bank = re.sub(r"\s*,\s*[\d.]+%.*$", "", field(chunk, "bank")).strip()
        rate = field(chunk, "aer")
        caveat, perks, cond = field(chunk, "caveats"), field(chunk, "key-perks").lstrip("- "), field(chunk, "highlight").lstrip("- ")
        isa = "ISA" in (caveat + " " + cond)
        mx = field(chunk, "max").replace("Max. ", "")
        r = re.search(r"([\d.]+)%", rate)
        out.append({"id": idm.group(1) if idm else "", "bank": bank, "rate": float(r.group(1)) if r else None, "rate_text": rate,
                    "group": "isa" if isa else group, "label": caveat, "how": perks, "max": mx, "conditions": cond.replace(" - ", "; "),
                    "open": field(chunk, "open").lstrip("- ")})
    out.sort(key=lambda x: (["isa", "easy", "boost"].index(x["group"]), -(x["rate"] or 0)))
    return out, mse_updated(page)


def mse_cards():
    """MSE's reward cards, keeping cashback credit cards that aren't American Express (debit cards and points cards left out)."""
    page = mse_page(MSE_CARDS)
    starts = [m.start() for m in re.finditer(r'class="mse-xe5d2-product"', page)]
    out, seen = [], set()
    for i, st in enumerate(starts):
        body = clean(re.sub(r"<(script|style)\b.*?</\1>", " ", page[st:starts[i + 1] if i + 1 < len(starts) else st + 8000], flags=re.S))
        body = re.sub(r'^class="mse-xe5d2-product">\s*', "", body)
        m = re.match(r"(.+?) (No fee|Free for first year[^%]*?|£[\d.]+/yr fee) ([\d.]+% (?:rep APR|annual interest)) (.*)", body)
        if not m:
            continue   # no APR: a debit card or something else
        name, fee, apr, rest = m.groups()
        if re.search(r"\bamex\b|american express", name, re.I) or name in seen or "cashback" not in rest.lower():
            continue
        seen.add(name)
        part = lambda label: (lambda x: x.group(1).strip() if x else "")(re.search(label + r":\s*(.+?)(?= (?:Intro rewards|Ongoing rewards|Other perks):|\. [A-Z][^.]{0,60}\. (?:CHECK|Apply)|CHECK ELIGIBILITY|Apply$|$)", rest))
        verdict = re.search(r"([A-Z][^.()]{3,80}\.)\s*(?:Not in our eligibility[^.]*\.\s*)?(?:CHECK ELIGIBILITY|Apply)\b", rest)
        verdict = verdict.group(1).strip() if verdict else ""
        perks = part("Other perks")
        perks = re.sub(r"\s*Not in our eligibility.*$", "", perks.replace(verdict, "")).strip()
        out.append({"name": name.strip(), "fee": fee.strip(), "apr": apr, "intro": part("Intro rewards"), "ongoing": part("Ongoing rewards"),
                    "perks": perks, "verdict": verdict})
    return out, mse_updated(page)


def block_mse(b):
    """MoneySavingExpert best buys: top easy-access savings and non-Amex cashback credit cards. Read once a day; new entries
    and rate changes are marked against the previous day."""
    today = NOW.date().isoformat()
    try:
        cache = json.load(open(MSE_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    cache = cache if isinstance(cache, dict) else {}
    if cache.get("date") == today and cache.get("block"):
        return cache["block"]
    prev = cache.get("block") or {}
    savings, s_upd = mse_savings()
    cards, c_upd = mse_cards()
    if not savings and not cards:
        raise RuntimeError("MSE's best buy tables weren't found on the page")
    old_rates = {x["bank"] + "|" + x["group"]: x.get("rate") for x in prev.get("savings", [])}
    for x in savings:
        k = x["bank"] + "|" + x["group"]
        if prev and k not in old_rates:
            x["new"] = True
        elif old_rates.get(k) is not None and x["rate"] is not None and abs(old_rates[k] - x["rate"]) > 1e-9:
            x["was"] = old_rates[k]
    old_cards = {c["name"]: c.get("ongoing") for c in prev.get("cards", [])}
    for c in cards:
        if prev and c["name"] not in old_cards:
            c["new"] = True
        elif c["name"] in old_cards and old_cards[c["name"]] != c["ongoing"]:
            c["changed"] = True
    block = {"savings": savings, "cards": cards, "savings_updated": s_upd, "cards_updated": c_upd,
             "savings_link": MSE_SAVINGS, "cards_link": MSE_CARDS, "checked": today}
    with open(MSE_FILE, "w", encoding="utf-8") as f:
        json.dump({"date": today, "block": block}, f, ensure_ascii=False, indent=1)
    return block


# Moneyfacts best buys (MSE blocks GitHub's servers with 403; Moneyfacts serves them, and its robots.txt only disallows
# /search-results/). The savings and ISA tables are embedded as JSON in the page's data-model attribute; the cards table
# is plain HTML. Read once a day.
MF_FILE = "bestbuys.json"
MF_SAVINGS = "https://moneyfactscompare.co.uk/savings-accounts/easy-access-savings-accounts/"
MF_ISAS = "https://moneyfactscompare.co.uk/isa/easy-access-cash-isas/"
MF_CARDS = "https://moneyfactscompare.co.uk/credit-cards/cashback-credit-cards/"
LIMITED_ACCESS = re.compile(r"\b(limited|single|double|dual|triple|\d+) access\b", re.I)


def mf_page(url):
    if not robots_allowed(url, UA):
        raise RuntimeError("robots.txt does not allow " + url)
    return fetch(url, timeout=90).decode("utf-8", "replace")


def mf_when(text):
    """"6 hours ago" is only true when it is read, and the page shows it all day: the day it stands for."""
    m = re.match(r"(?:(\d+)|an?)\s+(minute|hour|day|week)s?\s+ago", (text or "").strip(), re.I)
    if not m:
        return text or ""
    return (uk_now() - timedelta(**{m.group(2).lower() + "s": int(m.group(1) or 1)})).strftime("%-d %b")


def mf_products(url, group):
    """Best account per provider from a Moneyfacts savings table, best rate first. Where a provider has several tiers
    at the same rate (Revolut), the one without a monthly fee wins."""
    page = mf_page(url)
    m = re.search(r'data-model="([^"]+)"', page)
    if not m:
        raise RuntimeError("Moneyfacts table not found on " + url)
    model = json.loads(html.unescape(m.group(1)))
    best = {}
    for r in model.get("Results") or []:
        p = r.get("PrimaryProduct") or {}
        if p.get("AER") is None or p.get("IsChildrensAccount") or p.get("IsRegularSavingsAccount") or (p.get("Notice") or "None") != "None":
            continue
        key_info = re.sub(r"\s+", " ", p.get("KeyInformation") or "").strip(" .")
        fee = bool(re.search(r"monthly fee", key_info, re.I))
        rank = (round(p["AER"], 2), not fee)
        prov = (p.get("ProviderName") or "").strip()
        name = re.sub(r"\s+", " ", p.get("ProductName") or "").strip()
        limited = bool(LIMITED_ACCESS.search(name))
        slot = (prov, limited and group == "easy")   # a limited account must not hide the same bank's easy-access one
        if slot in best and best[slot][0] >= rank:
            continue
        bonus = re.sub(r"\s+", " ", p.get("IntroBonusNote") or "").strip(" .")
        bonus = re.sub(r"\b1 months\b", "1 month", re.sub(r"^Rate includes ", "incl. ", bonus))
        portion = re.sub(r"Lower rate paid on portion of balance over ", "lower rate over ", p.get("PortionText") or "")
        portion = re.sub(r"£(\d{4,})", lambda m: "£{:,}".format(int(m.group(1))), portion)
        how = "app only" if p.get("OpenMobileApp") and not p.get("OpenOnline") and not p.get("OpenBranch") else "online" if p.get("OpenOnline") else ""
        best[slot] = (rank, {"id": p.get("MoneyfactsID") or "", "bank": prov, "product": name, "rate": round(p["AER"], 2),
                             "rate_text": "%.2f%%" % p["AER"], "group": group if not limited or group == "isa" else "limited",
                             "label": key_info, "how": how, "max": portion, "conditions": bonus,
                             "open": "", "limited": limited})
    out = [v[1] for v in best.values()]
    out.sort(key=lambda x: -x["rate"])
    return out, (model.get("LastUpdated") or "").strip()


def mf_cards():
    """Moneyfacts' cashback credit card table, Amex left out. Cashback, fee, intro rate and APR as Moneyfacts shows them."""
    page = mf_page(MF_CARDS)
    txt = lambda s: re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()
    starts = [m.start() for m in re.finditer(r'class="credit-cards-table-item table-item', page)]
    out, seen = [], set()
    for i, st in enumerate(starts):
        chunk = re.sub(r"<(script|style)\b.*?</\1>", " ", page[st:starts[i + 1] if i + 1 < len(starts) else st + 30000], flags=re.S)
        nm = re.search(r'<span><strong>(.*?)</strong></span>\s*<span>(.*?)</span>', chunk, re.S)
        name = (txt(nm.group(1)) + " " + txt(nm.group(2))) if nm else ""
        if not name or name in seen or re.search(r"\bamex\b|american express", name, re.I):
            continue
        seen.add(name)
        cells = {txt(a).split(" Press for")[0].strip(): txt(b) for a, b in re.findall(
            r'class="table-item-cell-heading"[^>]*>(.*?)</div>\s*(?:</div>\s*)?<div class="table-item-cell-value[^"]*"[^>]*>(.*?)</div>', chunk, re.S)}
        rows = [txt(x) for x in re.findall(r'class="table-item-cell-value-stacked-row"[^>]*>(.*?)</div>', chunk, re.S)]
        rep = re.search(r'class="table-item-information-rep-example".*?Representative Example:</strong>(.*?)</div>', chunk, re.S)
        rep = txt(rep.group(1)) if rep else ""
        apr = re.search(r"Representative ([\d.]+% APR)", rep)
        apr = apr.group(1) if apr else (cells.get("APR", "") + " APR").strip()
        cash = [r for r in rows if "cashback" in r.lower()]
        fee = next((r for r in rows if re.search(r"\bfee of £|no annual fee", r, re.I)), "")
        if not fee:
            f = re.search(r"Fee of (£[\d.,]+) per (annum|month)", rep)
            fee = (f.group(1) + ("/yr" if f.group(2) == "annum" else "/month")) if f else "No fee"
        fee = re.sub(r"^Monthly fee of (£[\d.,]+)$", r"\1/month", fee)
        fee = "No fee" if re.match(r"no annual fee", fee, re.I) else fee
        intro = cells.get("Intro Rate for Purchases", "")
        intro = "" if intro.lower().startswith("no intro") else "0% purchases " + intro.replace("0.0% ", "") if intro.startswith("0") else intro
        out.append({"name": name, "fee": fee, "apr": apr, "intro": intro, "ongoing": "; ".join(cash) or "Cashback rate not shown",
                    "perks": "; ".join(r for r in rows if r not in cash and not re.search(r"\bfee of £|no annual fee", r, re.I)), "verdict": "", "no_rate": not cash})
    top = lambda c: max([float(x) for x in re.findall(r"([\d.]+)% cashback", c["ongoing"])] or [0])
    out.sort(key=lambda c: (c["no_rate"], c["fee"] != "No fee", -top(c)))   # no-fee cards first, best cashback first
    upd = re.search(r"updated: ([^<\"]{1,30}? ago)", page)
    return out, upd.group(1) if upd else ""


MF_MORTGAGE5 = "https://moneyfactscompare.co.uk/mortgages/5-year-fixed-rate/"


def mf_mortgage5():
    """The cheapest 5-year fix over its first five years, fees included, from every product in Moneyfacts' 5-year fixed
    table (all ~1,400, not just the ones with apply links that the page shows first). Moneyfacts' default search sets the
    loan, property value and buyer type; those are returned so the page can say what the figures assume."""
    page = mf_page(MF_MORTGAGE5)
    m = re.search(r"data-id=\"mortgages-finder\" data-model='([^']+)'", page)
    if not m:
        raise RuntimeError("Moneyfacts' mortgage table not found")
    model = json.loads(html.unescape(m.group(1)))
    srch = model.get("Search") or {}

    def years(x):
        y = re.match(r"(\d+) Years?", x.get("Period") or "")
        if y:
            return float(y.group(1))
        y = re.match(r"(\d\d)/(\d\d)/(\d{4})$", x.get("Period") or "")
        if y:
            return (datetime(int(y.group(3)), int(y.group(2)), int(y.group(1))).date() - NOW.date()).days / 365.25
        return 0
    prods = [r.get("PrimaryProduct") or {} for r in model.get("Results") or []]
    five = [x for x in prods if x.get("Rate") and x.get("TotalRepayableOver5Years") and 4.5 <= years(x) < 6]
    if not five:
        raise RuntimeError("no 5-year fixes in Moneyfacts' table")
    x = min(five, key=lambda x: (x["TotalRepayableOver5Years"], x["Rate"]))
    loan, value = srch.get("AmountToBorrow") or 0, srch.get("PropertyValue") or 0
    return {"id": x.get("Id") or "", "provider": x.get("ProviderName") or "", "rate": x["Rate"],
            "fixed": re.sub(r"^[\d.]+% ", "", x.get("Description") or ""), "max_ltv": int(float(x.get("MaxLTV") or 0)),
            "fee": x.get("ProductFees") or 0, "reverts": (x.get("FirstRevertText") or "").strip(), "aprc": x.get("APRC") or "",
            "cost5": x["TotalRepayableOver5Years"], "monthly": x.get("InitialMonthlyPayment"),
            "loan": loan, "ltv": round(100.0 * loan / value) if value else None, "term": srch.get("Term"),
            "buyer": ((srch.get("BuyerType") or {}).get("Text") or ""), "count": len(five),
            "updated": (model.get("LastUpdatedDate") or "").strip()}


def block_bestbuys(b):
    """Moneyfacts best buys: top easy-access savings, easy-access cash ISAs, non-Amex cashback credit cards and the
    cheapest 5-year fixed mortgage. Read once a day; new entries and rate changes are marked against the previous day."""
    today = NOW.date().isoformat()
    try:
        cache = json.load(open(MF_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    cache = cache if isinstance(cache, dict) else {}
    conf = json.dumps(b, sort_keys=True) + "|v4"   # a config or code change reads the tables again the same day
    if cache.get("date") == today and cache.get("block") and cache.get("conf") == conf and not (
            cache.get("retry") and cache.get("tried", "") < (NOW - timedelta(hours=2)).isoformat()):
        return cache["block"]
    # what to compare with: yesterday's, also when today's is read a second time because a part of it had failed
    prev = (cache.get("prev") if cache.get("date") == today and cache.get("retry") else cache.get("block")) or {}
    retry = []
    easy, s_upd = mf_products(MF_SAVINGS, "easy")
    isas, _ = mf_products(MF_ISAS, "isa")
    cards, c_upd = mf_cards()
    if not easy and not cards:
        raise RuntimeError("Moneyfacts' best buy tables weren't found on the page")
    n = int(b.get("show", 5))
    savings = [x for x in easy if not x["limited"]][:n] + isas[:int(b.get("isas", n))]
    cards = [c for c in cards if not c["no_rate"]][:int(b.get("cards", n))]
    mortgage = None
    if b.get("mortgage", True):
        try:
            mortgage = mf_mortgage5()
        except Exception as e:   # the savings and cards still show if the mortgage table fails
            print("  mortgage table failed:", type(e).__name__, e, file=sys.stderr)
            retry.append("mortgage")
            mortgage = {k: v for k, v in (prev.get("mortgage") or {}).items() if k not in ("new", "was")} or None
        old = prev.get("mortgage") or {}
        if mortgage and old and old.get("id") != mortgage["id"]:
            mortgage["new"] = True
            if old.get("rate") is not None and old["rate"] != mortgage["rate"]:
                mortgage["was"] = old["rate"]
    old_rates = {x["bank"] + "|" + x["group"]: x.get("rate") for x in prev.get("savings", [])}
    for x in savings:
        k = x["bank"] + "|" + x["group"]
        if prev and k not in old_rates:
            x["new"] = True
        elif old_rates.get(k) is not None and abs(old_rates[k] - x["rate"]) > 1e-9:
            x["was"] = old_rates[k]
    old_cards = {c["name"]: c.get("ongoing") for c in prev.get("cards", [])}
    for c in cards:
        if prev and c["name"] not in old_cards:
            c["new"] = True
        elif c["name"] in old_cards and old_cards[c["name"]] != c["ongoing"]:
            c["changed"] = True
    try:
        inflation = ons_cpih()
    except Exception as e:
        print("  CPIH failed:", type(e).__name__, e, file=sys.stderr)
        retry.append("inflation")
        inflation = prev.get("inflation")
    # When the best easy-access rate last went up, for the "needs attention" line at the top of Money
    top, before = next((x for x in savings if x["group"] == "easy"), None), next((x for x in prev.get("savings", []) if x.get("group") == "easy"), None)
    rise = prev.get("top_rise")
    if top and before and top["rate"] > before["rate"]:
        rise = {"rate": top["rate"], "bank": top["bank"], "was": before["rate"], "since": today}
    elif not top or not rise or top["rate"] != rise["rate"]:
        rise = None
    block = {"source": "Moneyfacts", "top_rise": rise, "savings": savings, "cards": cards, "mortgage": mortgage, "inflation": inflation, "savings_updated": mf_when(s_upd),
             "cards_updated": mf_when(c_upd), "savings_link": MF_SAVINGS, "isa_link": MF_ISAS, "cards_link": MF_CARDS,
             "mortgage_link": MF_MORTGAGE5, "checked": today}
    with open(MF_FILE, "w", encoding="utf-8") as f:
        json.dump(dict({"date": today, "conf": conf, "block": block}, **({"retry": retry, "tried": NOW.isoformat(), "prev": prev} if retry else {})),
                  f, ensure_ascii=False, indent=1)
    return block


# Energy deal watch: prices every standard household tariff that suppliers publish through their public Kraken product
# APIs (Octopus incl. Co-op, E.ON Next incl. Sainsbury's, EDF) on your own yearly usage in your region, and compares
# them with your current tariff. Read once a day. A cheaper deal (after exit fees) opens an "Energy alert" issue,
# which GitHub emails to you, and goes into the morning phone notification.
ENERGY_FILE = "energy_deals.json"
ENERGY_SUPPLIERS = [("Octopus", "https://api.octopus.energy", "https://octopus.energy/tariffs/"),
                    ("E.ON Next", "https://api.eonnext-kraken.energy", "https://www.eonnext.com/tariffs"),
                    ("EDF", "https://api.edfgb-kraken.energy", "https://www.edfenergy.com/")]
# Not standard single-rate household tariffs: EV, heat pump, time-of-use, tracker, prepay, export, staff and test ones
ENERGY_SKIP = re.compile(r"EV\b|_EV_|DRIVE|PUMP|HEAT|COSY|\bGO\b|GO-|INTELLI|IOG|FLUX|AGILE|SNUG|ZERO|BATTERY|OPTIMISE|PAYG|"
                         r"PREPAY|-PP-|KEY|TOU|DYNAMIC|STATIC|FREEPHASE|TEST|EMPLOYEE|SCOOT|SMART_SAVER|TRACK|PLEDGE|"
                         r"LP-VAR|SILVER|_HH$|PODPOINT|SNC_|Time of Use|Pay as You Go", re.I)


def energy_label(supplier, name):
    if supplier == "E.ON Next" and name.startswith("Next "):
        return "E.ON " + name
    return name if supplier.split()[0].lower() in name.lower() else supplier + " " + name


def kraken_get(url):
    return json.loads(fetch(url, timeout=60).decode("utf-8"))


def energy_family(code):
    """A tariff's code without its date or version: OE-FIX-12M-26-12-16 and next week's OE-FIX-12M-26-12-23 are one tariff."""
    dated = re.sub(r"-\d\d-\d\d-\d\d$", "", code)
    return re.sub(r"_GAS(?=_|$)", "", dated if dated != code else re.sub(r"[-_]V?\d+(_\d+)?$", "", code))


def energy_tariffs(region):
    """Standard tariffs on sale now in one region, newest version of each, with their unit rates and standing charges
    (pence, VAT included as the supplier states it)."""
    out = []
    for sup, base, link in ENERGY_SUPPLIERS:
        url, prods = base + "/v1/products/?is_business=false", []
        while url:
            d = kraken_get(url)
            prods += d.get("results") or []
            url = d.get("next")
        fam = {}
        for p in prods:
            if p.get("direction") != "IMPORT" or p.get("is_business") or p.get("is_restricted") or \
                    ENERGY_SKIP.search(p.get("code", "")) or ENERGY_SKIP.search(p.get("display_name", "")):
                continue
            key = energy_family(p["code"])
            if key not in fam or (p.get("available_from") or "") > (fam[key].get("available_from") or ""):
                fam[key] = p
        for p in fam.values():
            d = kraken_get(base + "/v1/products/" + p["code"] + "/")
            pick = lambda k: (lambda t: t.get("direct_debit_monthly") or t.get("varying") or {})((d.get(k) or {}).get("_" + region) or {})
            e, g = pick("single_register_electricity_tariffs"), pick("single_register_gas_tariffs")
            if e.get("standard_unit_rate_inc_vat") is None or g.get("standard_unit_rate_inc_vat") is None:
                continue   # dual fuel only
            term = "variable" if p.get("is_variable") else ("%dm fixed" % p["term"]) if p.get("term") else "fixed"
            m = re.search(r"(?:until|to) (\d{1,2} \w+ 20\d\d|\w+ 20\d\d)", re.sub(r"<[^>]+>", " ", d.get("description") or ""))
            if term == "fixed" and m:
                term = "fixed to " + m.group(1)
            out.append({"supplier": sup, "name": p["display_name"], "label": energy_label(sup, p["display_name"]), "code": p["code"], "term": term, "link": link,
                        "e_unit": round(e["standard_unit_rate_inc_vat"], 3), "e_sc": round(e["standing_charge_inc_vat"], 3),
                        "g_unit": round(g["standard_unit_rate_inc_vat"], 3), "g_sc": round(g["standing_charge_inc_vat"], 3),
                        "exit_fee": round(((e.get("exit_fees_inc_vat") or 0) + (g.get("exit_fees_inc_vat") or 0)) / 100)})
    return out


def block_energy_deals(b):
    today = NOW.date()
    cur = b["current"]
    ce, cg = cur["electricity"], cur["gas"]
    cost = lambda kwh, unit, sc, vat=0: (kwh * unit / 100 + 365 * sc / 100) * (1 + vat / 100.0)
    cur_e = cost(ce["kwh"], ce["unit_p"], ce["standing_p"], ce.get("vat", 0))
    cur_g = cost(cg["kwh"], cg["unit_p"], cg["standing_p"], cg.get("vat", 5))
    cur_total = cur_e + cur_g
    ends = datetime.strptime(cur["ends"], "%Y-%m-%d").date()
    window = ends - timedelta(days=49)   # Ofgem: no exit fees when the switch completes in the last 49 days of a fix
    try:
        cache = json.load(open(ENERGY_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    cache = cache if isinstance(cache, dict) else {}
    conf = json.dumps(b, sort_keys=True)
    if cache.get("date") == today.isoformat() and cache.get("conf") == conf and cache.get("block"):
        return cache["block"]
    deals = []
    for t in energy_tariffs(b.get("region", "C")):
        total = cost(ce["kwh"], t["e_unit"], t["e_sc"]) + cost(cg["kwh"], t["g_unit"], t["g_sc"])
        same = t["supplier"] == cur["supplier"]
        exit_now = 0 if same or today >= window or today > ends else 2 * cur.get("exit_fee_per_fuel", 0)
        deals.append(dict(t, total=round(total, 2), diff=round(total - cur_total, 2), exit_now=exit_now,
                          net=round(cur_total - total - exit_now, 2)))
    if not deals:
        raise RuntimeError("no tariffs came back from the suppliers' APIs")
    deals.sort(key=lambda x: (x["total"], x["supplier"], bool(re.search(r"co-op|sainsbury", x["name"], re.I)), x["name"]))
    # the same prices under another brand (Co-op is Octopus, Sainsbury's is E.ON Next) are folded into one row
    rows = []
    for x in deals:
        twin = next((r for r in rows if r["supplier"] == x["supplier"] and abs(r["total"] - x["total"]) < 0.01), None)
        if twin:
            twin.setdefault("also", []).append(x["name"])
        else:
            rows.append(x)
    best = rows[0]
    threshold = float(b.get("alert_saving", 50))
    alert = max(rows, key=lambda x: x["net"])   # the biggest saving after exit fees, which need not be the lowest price
    alert = alert if alert["net"] >= threshold else None
    alerted = cache.get("alerted") or []
    if alert:
        about, band = "%s|%s|" % (cur["ends"], energy_family(alert["code"])), int(alert["net"] // 25)
        told = [int(k[2]) for k in (x.split("|") for x in alerted) if len(k) == 3 and k[0] == cur["ends"] and energy_family(k[1]) == energy_family(alert["code"])]
        if not told or band > max(told):   # again only when it has become better still
            if tell("Energy alert: %s could save £%d a year" % (alert["label"], alert["net"]),
                              "On your usage (%s kWh electricity, %s kWh gas a year), **%s** (%s) would cost about **£%s a year**, "
                              "against **£%s** on your current %s. That's **£%s a year less**%s.\n\n"
                              "Electricity %.2fp/kWh + %.2fp/day; gas %.2fp/kWh + %.2fp/day (VAT included).\n\n"
                              "Check eligibility and the exact quote on %s before switching. See the Money tab: "
                              "https://lshen67.github.io/my-news/index.html?screen=money" % (
                                  "{:,}".format(ce["kwh"]), "{:,}".format(cg["kwh"]), alert["label"], alert["term"],
                                  "{:,.0f}".format(alert["total"]), "{:,.0f}".format(cur_total), energy_label(cur["supplier"], cur["tariff"]),
                                  "{:,.0f}".format(alert["net"]),
                                  " after £%d exit fees" % alert["exit_now"] if alert["exit_now"] else "",
                                  alert["e_unit"], alert["e_sc"], alert["g_unit"], alert["g_sc"], alert["link"]), "energy-alert"):
                alerted.append(about + str(band))
    window_key = "window|" + cur["ends"]
    if window <= today <= ends and window_key not in alerted:
        if tell("Energy: your fix ends %s, switch now with no exit fee" % ends.strftime("%-d %B %Y"),
                          "Your %s ends on %s. From %s you can switch with no exit fee (Ofgem's 49-day rule). "
                          "Today's cheapest deal on your usage: %s, about £%s a year (yours now: £%s). "
                          "See https://lshen67.github.io/my-news/index.html?screen=money" % (
                              energy_label(cur["supplier"], cur["tariff"]), ends.strftime("%-d %B %Y"), window.strftime("%-d %B %Y"),
                              best["label"], "{:,.0f}".format(best["total"]), "{:,.0f}".format(cur_total)), "energy-alert"):
            alerted.append(window_key)
    block = {"current": {"supplier": cur["supplier"], "tariff": cur["tariff"], "label": energy_label(cur["supplier"], cur["tariff"]), "ends": cur["ends"],
                         "e_kwh": ce["kwh"], "g_kwh": cg["kwh"], "e_cost": round(cur_e, 2), "g_cost": round(cur_g, 2),
                         "total": round(cur_total, 2), "e_unit": ce["unit_p"] * (1 + ce.get("vat", 0) / 100.0),
                         "e_sc": ce["standing_p"] * (1 + ce.get("vat", 0) / 100.0),
                         "g_unit": round(cg["unit_p"] * (1 + cg.get("vat", 5) / 100.0), 3),
                         "g_sc": round(cg["standing_p"] * (1 + cg.get("vat", 5) / 100.0), 3), "source": cur.get("source", "")},
             "deals": rows[:int(b.get("show", 5))] + ([alert] if alert and alert not in rows[:int(b.get("show", 5))] else []), "alert": alert, "threshold": threshold,
             "window_from": window.isoformat(), "window_open": window <= today <= ends, "ended": today > ends,
             "region_name": b.get("region_name", ""), "suppliers": [s for s, _, _ in ENERGY_SUPPLIERS],
             "checked": today.isoformat(), "count": len(deals)}
    with open(ENERGY_FILE, "w", encoding="utf-8") as f:
        json.dump({"date": today.isoformat(), "conf": conf, "alerted": alerted[-50:], "block": block}, f, ensure_ascii=False, indent=1)
    return block


def tell(title, body, label):
    """open_github_issue, but trouble at GitHub doesn't lose the box or what was told before it. -> True when it went out"""
    try:
        open_github_issue(title, body, label)
        return True
    except Exception as e:
        print("  couldn't open an issue:", type(e).__name__, e, file=sys.stderr)
        return False


def open_github_issue(title, body, label):
    """Opens an issue on this repo (GitHub emails the owner). Without a token (local runs) it only prints."""
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        print("  (no GITHUB_TOKEN; would open issue)", title, file=sys.stderr)
        return
    if PRIVATE_MODE:   # issues are public: say only that there is something to look at
        title = "%s: see your page" % label.replace("-", " ").capitalize()
        body = "The details are in the private part of your page."
    req = urllib.request.Request("https://api.github.com/repos/%s/issues" % repo, method="POST",
                                 data=json.dumps({"title": title, "body": body, "labels": [label]}).encode(),
                                 headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        print("  opened issue", json.load(r).get("number"), file=sys.stderr)


# Pension transfer deals: SIPP cashback and transfer offers from Generation Money's monthly-updated roundup (public
# page; its robots.txt allows it; Money to the Masses refuses automated requests with 403, so it isn't used). Read
# once a day. The pension's value is never stored or shown: only the offers and the date the pension can move.
PENSION_FILE = "pension_deals.json"
PENSION_SOURCE = "https://generationmoney.co.uk/sipp-cashback/"


def pension_offers():
    page = fetch(PENSION_SOURCE, timeout=60).decode("utf-8", "replace")
    upd = re.search(r'"dateModified":"(\d{4}-\d\d-\d\d)', page)
    page = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S)
    txt = lambda x: re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", x))).strip()
    a = page.find(">SIPP Cashback Offers<")
    z = page.find("How SIPP cashback is paid", a)
    if a < 0 or z < 0:
        raise RuntimeError("SIPP offers section not found on " + PENSION_SOURCE)
    parts = re.split(r"(<h3[^>]*>.*?</h3>)", page[a:z], flags=re.S)
    out = []
    for i in range(1, len(parts), 2):
        head = re.sub(r"^(?:[^\w£]|\d\ufe0f?\u20e3)+", "", txt(parts[i])).strip()
        body = txt(parts[i + 1])
        if "–" not in head or re.search(r"\bTBC\b|cashback alerts", head, re.I) or not re.search(r"cashback|bonus", head, re.I):
            continue   # no offer this month, the newsletter box, or a perk that isn't transfer cashback (free shares)
        provider, headline = [x.strip() for x in head.split("–", 1)]
        sent = re.split(r"(?<=[.!])\s+", body)
        summary = next((x for x in sent if re.search(r"£[\d,]+", x) and re.search(r"transfer|deposit|open", x, re.I)
                        and not re.search(r"assets under|users|stocks|founded", x, re.I)), "")
        deadline = re.search(r"Deadline:\s*([^*]+?)(?:\s*\*|\s+Capital|\s+Terms|$)", body)
        hold = re.search(r"(?:keep|hold)[^.]{0,60}?(\d+ months)|(\d+)-month holding", body, re.I)
        top = max([int(x.replace(",", "")) for x in re.findall(r"£([\d,]+)", headline)] or [0])
        summary = re.split(r":\s", summary)[0].strip()
        summary = re.sub(r"^(?:Currently|Right now),?\s*", "", summary)
        summary = summary[:1].upper() + summary[1:]
        out.append({"provider": provider, "headline": headline, "summary": summary[:240],
                    "deadline": deadline.group(1).strip() if deadline else "", "top": top,
                    "hold": (hold.group(1) or hold.group(2) + " months") if hold else "",
                    "cashback": bool(re.search(r"cashback", headline, re.I))})
    return out, upd.group(1) if upd else ""


def offer_ends(text, today):
    """The day in "31st January 2027" or "31st January" (then the one nearest to today); None if there is none."""
    m = re.search(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3})[a-z]*(?:\s+(20\d\d))?", text or "")
    if not m or m.group(2).lower() not in MONTHS:
        return None
    try:
        days = [date(int(y), MONTHS[m.group(2).lower()], int(m.group(1))) for y in ([m.group(3)] if m.group(3) else (today.year - 1, today.year, today.year + 1))]
    except ValueError:
        return None
    return min(days, key=lambda d: abs((d - today).days))


def block_pension_deals(b):
    today = NOW.date()
    move = datetime.strptime(b["switch_from"], "%Y-%m-%d").date()
    remind = move - timedelta(days=int(b.get("remind_days", 56)))
    try:
        cache = json.load(open(PENSION_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    cache = cache if isinstance(cache, dict) else {}
    conf = json.dumps(b, sort_keys=True)
    if cache.get("date") == today.isoformat() and cache.get("conf") == conf and cache.get("block"):
        return cache["block"]
    offers, upd = pension_offers()
    offers = [o for o in offers if not (offer_ends(o["deadline"], today) or today) < today]   # over
    seen, alerted, listed = cache.get("seen") or {}, cache.get("alerted") or [], dict(cache.get("listed") or {})
    first_run = "seen" not in cache
    for k in seen:
        listed.setdefault(k, today.isoformat())
    min_alert = int(b.get("alert_min", 500))
    for o in offers:
        key = o["provider"] + "|" + o["headline"]
        if key not in seen:
            seen[key] = today.isoformat()
        o["since"], listed[key] = seen[key], today.isoformat()
        o["new"] = not first_run and seen[key] == today.isoformat()
        if o["new"] and o["cashback"] and o["top"] >= min_alert and key not in alerted:
            if tell("Pension deal: %s, %s" % (o["provider"], o["headline"]),
                              "%s\n\nDeadline: %s. %s\n\nYour pension can move from %s. Read the full terms (minimum transfer, holding "
                              "period, exit fees and any guarantees you'd give up) before transferring: %s" % (
                                  o["summary"], o["deadline"] or "not stated", ("Holding period: " + o["hold"] + ".") if o["hold"] else "",
                                  move.strftime("%-d %B %Y"), PENSION_SOURCE), "pension-alert"):
                alerted.append(key)
            else:   # not told: it is still new at the next check
                del seen[key]
    rkey = "remind|" + b["switch_from"]
    if remind <= today <= move and rkey not in alerted:
        best = sorted([o for o in offers if o["cashback"]], key=lambda o: -o["top"])
        if tell("Pension: you can move it from %s, today's transfer offers" % move.strftime("%-d %B %Y"),
                          "Your pension can be transferred from %s. Offers listed today:\n\n%s\n\nSource: %s" % (
                              move.strftime("%-d %B %Y"),
                              "\n".join("- **%s**: %s (deadline %s)" % (o["provider"], o["headline"], o["deadline"] or "not stated") for o in best) or "- none right now",
                              PENSION_SOURCE), "pension-alert"):
            alerted.append(rkey)
    offers.sort(key=lambda o: (not o["cashback"], -o["top"]))
    block = {"offers": offers, "updated": upd, "link": PENSION_SOURCE, "switch_from": b["switch_from"],
             "days_left": (move - today).days, "remind_from": remind.isoformat(), "checked": today.isoformat(),
             "alert_min": min_alert}
    # an offer that has been away for two weeks is forgotten: when it comes back, it is a new one
    gone = {k for k, d in listed.items() if d < (today - timedelta(days=14)).isoformat()}
    seen, listed, alerted = {k: v for k, v in seen.items() if k not in gone}, {k: v for k, v in listed.items() if k not in gone}, [k for k in alerted if k not in gone]
    with open(PENSION_FILE, "w", encoding="utf-8") as f:
        json.dump({"date": today.isoformat(), "conf": conf, "seen": seen, "listed": listed, "alerted": alerted[-50:], "block": block}, f, ensure_ascii=False, indent=1)
    return block


# Morgan Housel: one exact quote a day from his own posts, never a headline's wording of what he said. housel_quotes.json
# is a checked set that comes round in rotation; the key bold line of a new post of his goes first for a week. No AI.
HOUSEL_FILE = "housel.json"
HOUSEL_LIBRARY = "housel_quotes.json"
HOUSEL_FEED = "https://collabfund.com/feed.xml"


def housel_new_posts(cache):
    """Key bold line of each post in the blog's feed whose page names Morgan Housel as its only author."""
    authors, posts = cache.get("authors") or {}, []
    root = ET.fromstring(fetch(HOUSEL_FEED))
    for it in root.iter("item"):
        link = (it.findtext("link") or "").strip()
        if link not in authors:
            pg = fetch(link, timeout=30).decode("utf-8", "replace")
            a = re.search(r'<meta name="author" content="([^"]+)"', pg)
            authors[link] = html.unescape(a.group(1)) if a else ""
        if authors[link] != "Morgan Housel":
            continue
        body = re.sub(r"<blockquote.*?</blockquote>", " ", it.findtext("description") or "", flags=re.S)  # others' words
        for st in re.findall(r"<strong>(.*?)</strong>", body, re.S):
            t = clean(re.sub(r"<[^>]+>", "", st))
            if len(t.split()) >= 8 and t[-1:] in ".!?":
                d = parse_date(it.findtext("pubDate"))
                posts.append({"text": t, "post": clean(it.findtext("title")), "link": link,
                              "date": d.date().isoformat() if d else ""})
                break
    return posts, authors


def block_housel(b):
    import random
    from zoneinfo import ZoneInfo
    today = NOW.astimezone(ZoneInfo("Europe/London")).date()
    try:
        cache = json.load(open(HOUSEL_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    cache = cache if isinstance(cache, dict) else {}
    conf = json.dumps(b, sort_keys=True) + "|v2"
    again = cache.get("failed") and cache["failed"] < (NOW - timedelta(hours=2)).isoformat()   # the feed didn't answer: ask it again
    if cache.get("date") == today.isoformat() and cache.get("conf") == conf and cache.get("block") and not again:
        return cache["block"]
    failed = ""
    lib = json.load(open(HOUSEL_LIBRARY, encoding="utf-8"))["quotes"]
    authors, posts = cache.get("authors") or {}, []
    try:
        posts, authors = housel_new_posts(cache)
    except Exception as e:   # the feed is only for new posts: the checked set still gives today's quote
        print("  Housel feed failed:", type(e).__name__, e)
        failed = NOW.isoformat()
    order = list(range(len(lib)))
    random.Random(len(lib)).shuffle(order)   # a fixed order, so each quote comes round once before any repeats
    quotes = [dict(lib[order[today.toordinal() % len(lib)]], new=False)]
    since = (today - timedelta(days=int(b.get("new_days", 7)))).isoformat()
    fresh = sorted((q for q in posts if q["date"] > since), key=lambda q: q["date"], reverse=True)
    told = cache.get("told") or []
    for q in fresh[:1]:
        quotes.insert(0, dict(q, new=q["link"] not in told))   # "new" (and in the morning alert) on its first day only
        told = told + ([q["link"]] if q["link"] not in told else [])
    block = {"quotes": quotes, "checked": today.isoformat(), "total": len(lib)}
    with open(HOUSEL_FILE, "w", encoding="utf-8") as f:
        json.dump({"date": today.isoformat(), "conf": conf, "authors": authors, "told": told[-50:], "block": block, "failed": failed}, f,
                  ensure_ascii=False, indent=1)
    return block


# "Coming up": your key dates, soonest first, each with the days before it that the morning alert mentions it
# (scripts/notify.py). Fixed dates are in report_config.json ("coming_up"); the rest come from the boxes that own them.
def coming_up(cfg, report):
    from zoneinfo import ZoneInfo
    today = NOW.astimezone(ZoneInfo("Europe/London")).date()
    long_day = lambda d: d.strftime("%-d %B")
    items = [dict(x) for x in cfg.get("coming_up") or []]
    for sec in cfg["sections"]:
        for b in sec["blocks"]:
            if b["type"] == "energy_deals":
                cur = b["current"]
                ends = datetime.strptime(cur["ends"], "%Y-%m-%d").date()
                window = ends - timedelta(days=49)   # the same 49-day rule as block_energy_deals
                items.append({"date": cur["ends"], "title": "%s energy fix ends" % cur["supplier"], "screen": "money",
                              "note": "no exit fee to switch now" if today >= window else
                                      "no exit fee from %s" % long_day(window), "remind": [49, 28, 7, 1, 0]})
            elif b["type"] == "pension_deals":
                live = next((x for s in report["sections"] for x in s["blocks"] if x.get("type") == "pension_deals"), {})
                n = len(live.get("offers") or [])
                items.append({"date": b["switch_from"], "title": "Your pension can move", "screen": "money",
                              "note": "%d transfer offer%s listed now" % (n, "" if n == 1 else "s") if n else "",
                              "remind": [int(b.get("remind_days", 56)), 28, 7, 1, 0]})
    sales = {}   # theatre sales that haven't opened yet: "On sale 5 January 10am" on the shows you follow
    for s in report["sections"]:
        for b in s["blocks"]:
            for x in (b.get("shows") or []) if b.get("type") == "shows" else []:
                sale = x.get("sale") or {}
                m = re.match(r"On sale (\d{1,2}) ([A-Z][a-z]+)(?:\s+(\d{1,2}(?:[.:]\d\d)?\s*[ap]m))?", sale.get("note") or "")
                if not m:
                    continue
                try:   # no year on the page: the one that puts it nearest today
                    d = min((datetime.strptime("%s %s %d" % (m.group(1), m.group(2), y), "%d %B %Y").date()
                             for y in (today.year - 1, today.year, today.year + 1)), key=lambda v: abs((v - today).days))
                except ValueError:
                    continue
                sales.setdefault((d.isoformat(), m.group(3) or "", sale["name"], sale["url"]), []).append(x["title"])
    for s in report["sections"]:   # the next match of a team you follow, home or away, with where to listen
        for b in s["blocks"]:
            n = b.get("next") or {}
            if n.get("home") and n.get("away") and n.get("time"):
                ko = datetime.fromisoformat(n["time"].replace("Z", "+00:00")).astimezone(ZoneInfo("Europe/London"))
                x = {"date": ko.date().isoformat(), "time": ko.strftime("%-I:%M%p").lower().replace(":00", ""),
                     "title": "%s v %s" % (n["home"], n["away"]), "remind": [0],
                     "note": " · ".join(v for v in (n.get("where"), "listen on BBC Sport" if "bbc.co.uk" in n.get("listen", "") else "") if v)}
                x.update({"link": n["listen"], "listen": True} if n.get("listen") else {"screen": "news"})
                items.append(x)
    for (d, at, name, url), titles in sales.items():
        items.append({"date": d, "time": at, "title": "Theatre %s" % re.sub(r"\s+20\d\d$", "", name), "link": url,
                      "note": "%d shows on your list" % len(titles) if len(titles) > 1 else titles[0],
                      "remind": [7, 1, 0]})
    for x in items:
        x.setdefault("remind", [7, 1, 0])
    return sorted((x for x in items if x["date"] >= today.isoformat()), key=lambda x: x["date"])


# Joke of the day, under "Today in 60 seconds": comedians' one-liners from the Edinburgh Fringe Funniest Joke top-10s
# (jokes_en.json, each with its comedian and year), a fresh deck each day in rotation. English only. No AI.
JOKES_FILE = "jokes.json"
JOKES_EN = "jokes_en.json"


def daily_jokes(deck=20):
    """Today's deck: `deck` jokes from jokes_en.json, taking the next ones in a fixed shuffled order each day so the
    whole list comes round before any repeats. The first (the joke of the day) is never one marked dark."""
    import random
    from zoneinfo import ZoneInfo
    today = NOW.astimezone(ZoneInfo("Europe/London")).date()
    allj = json.load(open(JOKES_EN, encoding="utf-8"))["jokes"]
    order = list(range(len(allj)))
    random.Random(len(allj)).shuffle(order)   # a fixed order (same every run), so the rotation is stable
    n = today.toordinal()
    start = (n * deck) % len(order)
    pick = [allj[order[(start + i) % len(order)]] for i in range(min(deck, len(order)))]
    # The first card is the joke of the day: keep it clean. Darker ones ("dark": true) only turn up when you swipe.
    clean = next((i for i, j in enumerate(pick) if not j.get("dark")), 0)
    pick.insert(0, pick.pop(clean))
    jokes = {"date": today.isoformat(),
             "list": [{"text": j["text"], "by": j["by"], "year": j.get("year"), "lang": "en"} for j in pick]}
    with open(JOKES_FILE, "w", encoding="utf-8") as f:
        json.dump({"date": today.isoformat(), "jokes": jokes}, f, ensure_ascii=False, indent=1)
    return jokes


# London air quality: TfL's forecast from the London Air Quality Network (Powered by TfL Open Data), fetched each build.
def block_air_quality(b):
    out = {"link": "https://www.londonair.org.uk/forecast", "days": []}
    if b.get("centre"):   # near you: the nearest reporting station (the page shows only this)
        out["local"] = laqn_nearest(b["centre"], float(b.get("max_km", 4)))
        return out
    d = json.loads(fetch("https://api.tfl.gov.uk/AirQuality", timeout=30))
    for f in d.get("currentForecast") or []:
        text = clean(re.sub(r"<[^>]+>", " ", html.unescape(f.get("forecastText") or "")))
        text = re.split(r"(?<=[.!])\s", text)[0] if text else ""
        out["days"].append({"when": "now" if f.get("forecastType") == "Current" else "next",
                            "band": f.get("forecastBand") or "", "summary": f.get("forecastSummary") or "",
                            "text": text[:220],
                            "pollutants": {k: f.get(v) for k, v in (("NO₂", "nO2Band"), ("O₃", "o3Band"), ("PM10", "pM10Band"),
                                                                    ("PM2.5", "pM25Band"), ("SO₂", "sO2Band"))}})
    if not out["days"]:
        raise RuntimeError("no forecast in TfL's air quality feed")
    if b.get("centre"):
        try:
            out["local"] = laqn_nearest(b["centre"], float(b.get("max_km", 4)))
        except Exception as e:
            print("  local air quality failed:", type(e).__name__, e)
    return out


LAQN = "https://api.erg.ic.ac.uk/AirQuality"


def laqn_nearest(centre, max_km):
    """Hourly readings from the nearest London Air Quality Network station that is reporting (Imperial College's
    Environmental Research Group, free API). Stations are tried nearest first; one with no readings is skipped
    and named, so the page can say it's offline."""
    lat0, lon0 = centre
    sites = json.loads(fetch(LAQN + "/Information/MonitoringSites/GroupName=London/Json", timeout=60))["Sites"]["Site"]
    near = []
    for st in sites:
        if st.get("@DateClosed"):
            continue
        try:
            la, lo = float(st["@Latitude"]), float(st["@Longitude"])
        except (KeyError, ValueError):
            continue
        km = math.hypot((la - lat0) * 111.0, (lo - lon0) * 111.0 * math.cos(math.radians(lat0)))
        if km <= max_km:
            near.append((km, st))
    near.sort(key=lambda x: x[0])
    skipped = []
    names = {"NO2": "NO₂", "PM25": "PM2.5", "PM10": "PM10", "O3": "O₃", "SO2": "SO₂"}
    for km, st in near[:6]:
        d = json.loads(fetch(LAQN + "/Hourly/MonitoringIndex/SiteCode=%s/Json" % st["@SiteCode"], timeout=40))
        site = d["HourlyAirQualityIndex"]["LocalAuthority"]["Site"]
        sp = site.get("species") or []
        sp = sp if isinstance(sp, list) else [sp]
        got = [{"name": names.get(x["@SpeciesCode"], x["@SpeciesCode"]), "index": int(x["@AirQualityIndex"]),
                "band": x["@AirQualityBand"]} for x in sp if x.get("@AirQualityBand") not in (None, "", "No data")]
        if not got:
            skipped.append({"name": st["@SiteName"], "km": round(km, 2)})
            continue
        top = max(got, key=lambda g: g["index"])
        return {"site": st["@SiteName"], "code": st["@SiteCode"], "type": st.get("@SiteType", ""), "km": round(km, 2),
                "time": site.get("@BulletinDate", ""), "pollutants": got, "index": top["index"], "band": top["band"],
                "skipped": skipped, "link": "https://www.londonair.org.uk/london/asp/publicdetails.asp?site=" + st["@SiteCode"]}
    raise RuntimeError("no nearby station reporting")


# Crime nearby: police.uk street-level crime for a small square around a public landmark (not the home), by month.
# The data comes out about two months late. Kept in crime.json and refreshed when a new month is published.
CRIME_FILE = "crime.json"


def block_crime(b):
    lat, lng = b["centre"]
    half = float(b.get("half_km", 0.5))
    dlat, dlng = half / 111.0, half / (111.0 * math.cos(math.radians(lat)))
    poly = ":".join("%.5f,%.5f" % p for p in ((lat + dlat, lng - dlng), (lat + dlat, lng + dlng),
                                              (lat - dlat, lng + dlng), (lat - dlat, lng - dlng)))
    months = [m["date"] for m in json.loads(fetch("https://data.police.uk/api/crimes-street-dates", timeout=40))]
    latest = months[0]
    try:
        cache = json.load(open(CRIME_FILE, encoding="utf-8"))
    except Exception:
        cache = {}
    conf = json.dumps(b, sort_keys=True)
    if cache.get("latest") == latest and cache.get("conf") == conf and cache.get("block"):
        return cache["block"]
    y, m = int(latest[:4]), int(latest[5:])
    prev = "%04d-%02d" % ((y, m - 1) if m > 1 else (y - 1, 12))
    year_ago = "%04d-%02d" % (y - 1, m)

    def month(ym):
        url = "https://data.police.uk/api/crimes-street/all-crime?" + urllib.parse.urlencode({"poly": poly, "date": ym})
        rows = json.loads(fetch(url, timeout=90))
        cats = {}
        for r in rows:
            cats[r["category"]] = cats.get(r["category"], 0) + 1
        return len(rows), cats
    total, cats = month(latest)
    ptotal = month(prev)[0] if prev in months else None
    ytotal = month(year_ago)[0] if year_ago in months else None
    nice = lambda k: {"anti-social-behaviour": "Anti-social behaviour", "other-theft": "Other theft",
                      "theft-from-the-person": "Theft from the person", "violent-crime": "Violence and sexual offences",
                      "criminal-damage-arson": "Criminal damage and arson", "public-order": "Public order",
                      "vehicle-crime": "Vehicle crime", "bicycle-theft": "Bicycle theft", "shoplifting": "Shoplifting",
                      "burglary": "Burglary", "robbery": "Robbery", "drugs": "Drugs",
                      "possession-of-weapons": "Possession of weapons", "other-crime": "Other crime"}.get(k, k.replace("-", " ").capitalize())
    top = sorted(cats.items(), key=lambda kv: -kv[1])
    block = {"month": latest, "total": total, "prev_total": ptotal, "year_ago_total": ytotal,
             "categories": [{"name": nice(k), "count": v} for k, v in top], "place": b.get("place", ""),
             "size_km": round(2 * half, 1), "link": "https://www.police.uk/pu/your-area/metropolitan-police-service/"}
    with open(CRIME_FILE, "w", encoding="utf-8") as f:
        json.dump({"latest": latest, "conf": conf, "block": block}, f, ensure_ascii=False, indent=1)
    return block


def ons_cpih():
    """CPIH 12-month rate, all items (ONS series L55O): the latest month and the one before."""
    m = json.loads(fetch("https://www.ons.gov.uk/economy/inflationandpriceindices/timeseries/l55o/mm23/data", timeout=40))["months"]
    return {"rate": float(m[-1]["value"]), "prev": float(m[-2]["value"]), "month": "%s %s" % (m[-1]["month"], m[-1]["year"]),
            "link": "https://www.ons.gov.uk/economy/inflationandpriceindices/timeseries/l55o/mm23"}


# Running bests: your fastest 1 km, 5K and 10K in the last 6 months, the last 12 months and all time, from the
# fastest splits Garmin records for each run (official Personal API, activity list; no GPS is read or kept). Half and
# full marathon are estimated from runs at least that long (whole-run pace), marked as estimates. Treadmill runs are
# left out (their distance is less reliable).
RUN_BEST_DISTANCES = [("1 km", 1000, "fastestSplit_1000"), ("5K", 5000, "fastestSplit_5000"), ("10K", 10000, "fastestSplit_10000"), ("15K", 15000, None),
                      ("Half marathon", 21097.5, None), ("Marathon", 42195, None)]


def block_run_bests(b):
    key = os.environ.get("GARMIN_PERSONAL_API_KEY", "").strip()
    if not key:
        return {"setup": True}
    from zoneinfo import ZoneInfo
    today = NOW.astimezone(ZoneInfo("Europe/London")).date()
    try:
        token = garmin_token(key)
    except urllib.error.HTTPError as e:
        return garmin_refused(e)
    runs, start = [], 0
    while True:
        page = garmin_get(token, "/activitylist-service/activities/search/activities",
                          {"start": start, "limit": 100, "activityType": "running", "startDate": "2000-01-01",
                           "endDate": today.isoformat()})
        page = page if isinstance(page, list) else []
        runs += page
        if len(page) < 100 or start >= 5000:
            break
        start += 100
    runs = [a for a in runs if (a.get("activityType") or {}).get("typeKey") not in ("treadmill_running", "indoor_running", "virtual_run")]
    windows = [("6m", (today - timedelta(days=182)).isoformat()), ("12m", (today - timedelta(days=365)).isoformat()), ("all", "0000")]
    rows = []
    for label, dist, field in RUN_BEST_DISTANCES:
        row = {"label": label, "metres": dist, "estimate": field is None}
        for wkey, since in windows:
            best = None
            for a in runs:
                day = str(a.get("startTimeLocal") or "")[:10]
                if day < since:
                    continue
                cands = []
                if field:
                    t = a.get(field)
                    # GPS glitches: ignore a split faster than 3:00/km, or over 1.6x the run's own average speed
                    avg = a.get("averageSpeed") or 0
                    if t and not (t < dist * 0.18 or (avg and dist / t > 1.6 * avg)):
                        cands.append((t, False))
                # any run at least this long (2% GPS leeway): its whole-run pace over the distance, an upper bound on
                # the best stretch inside it. Garmin only records some splits (10K in a few runs), so this fills the gaps.
                d, t0 = a.get("distance") or 0, a.get("movingDuration") or a.get("duration")
                if d >= 0.98 * dist and t0 and t0 * dist / d >= dist * 0.18:
                    cands.append((t0 * dist / d, True))
                for t, est in cands:
                    if best is None or t < best[0]:
                        best = (t, day, est)
            row[wkey] = {"s": round(best[0]), "date": best[1], "est": best[2]} if best else None
        if row["all"]:
            rows.append(row)
    newest = max((r["all"]["date"] for r in rows if r.get("all")), default="")
    # How much training lately (for seeing a plan through): the last 12 weeks, Monday to Sunday, and the last 12 months.
    # Counts, distance, time and average heart rate only: never routes or places.
    day_of = lambda a: str(a.get("startTimeLocal") or "")[:10]
    def total(acts):
        hr = [a["averageHR"] for a in acts if a.get("averageHR")]
        return {"runs": len(acts), "km": round(sum((a.get("distance") or 0) for a in acts) / 1000, 1),
                "min": round(sum((a.get("movingDuration") or a.get("duration") or 0) for a in acts) / 60),
                "hr": round(sum(hr) / len(hr)) if hr else None}
    monday = today - timedelta(days=today.weekday())
    weeks = []
    for k in range(11, -1, -1):
        w0 = (monday - timedelta(days=7 * k)).isoformat()
        w1 = (monday - timedelta(days=7 * k - 7)).isoformat()
        weeks.append(dict(total([a for a in runs if w0 <= day_of(a) < w1]), start=w0))
    months = []
    for k in range(11, -1, -1):
        y, mth = today.year, today.month - k
        while mth < 1:
            y, mth = y - 1, mth + 12
        key = "%d-%02d" % (y, mth)
        months.append(dict(total([a for a in runs if day_of(a)[:7] == key]), month=key))
    try:   # anything that wasn't an outdoor run in those 12 weeks (swims, strength, treadmill...), by week and kind
        acts = garmin_get(token, "/activitylist-service/activities/search/activities",
                          {"start": 0, "limit": 200, "startDate": weeks[0]["start"], "endDate": today.isoformat()})
        ids = {a.get("activityId") for a in runs}
        for a in acts if isinstance(acts, list) else []:
            kind = (a.get("activityType") or {}).get("typeKey") or "other"
            if a.get("activityId") in ids:
                continue
            for w in reversed(weeks):
                if day_of(a) >= w["start"]:
                    w.setdefault("other", {})[kind] = w.get("other", {}).get(kind, 0) + 1
                    w["other_min"] = w.get("other_min", 0) + round((a.get("movingDuration") or a.get("duration") or 0) / 60)
                    break
    except Exception as e:
        print("  other activities unavailable:", type(e).__name__, file=sys.stderr)
    before = previous_block("run_bests")
    had = before.get("best_seen") or {x["label"]: {"s": x["all"]["s"], "at": ""} for x in before.get("rows") or [] if x.get("all")}
    best_seen = {}
    for x in rows:   # a run can reach Garmin hours or days later, so "new" goes by when this page first saw it
        h = had.get(x["label"])
        best_seen[x["label"]] = h if h and h["s"] <= x["all"]["s"] else {"s": x["all"]["s"], "at": NOW.isoformat() if had else ""}
    return {"rows": rows, "best_seen": best_seen, "runs": len(runs), "since": min((str(a.get("startTimeLocal") or "")[:10] for a in runs), default=""),
            "new_best": [k for k, v in best_seen.items() if v["at"] > (NOW - timedelta(hours=24)).isoformat()],
            "checked": today.isoformat(), "latest_best": newest, "weeks": weeks, "months": months}


# Training plan (Health tab): the week's target sessions and what Garmin shows was done. Counts and minutes only:
# never times of day, places or routes, and the plan never names where you train.
PLAN_RUN_IN = ("treadmill_running", "indoor_running", "virtual_run")
PLAN_CARDIO = ("elliptical", "indoor_cardio", "hiit", "rowing", "indoor_rowing", "stair_climbing")


def plan_kind(type_key):
    """What a Garmin activity counts as in the plan: run (outdoors), treadmill, swim, strength, cardio or other."""
    t = (type_key or "").lower()
    if t in PLAN_RUN_IN:
        return "treadmill"
    if "run" in t:
        return "run"
    if "swim" in t:
        return "swim"
    if "strength" in t:
        return "strength"
    return "cardio" if t in PLAN_CARDIO or "cycling" in t else "other"


def plan_paces(metres, seconds):
    """Training paces in seconds per km from a recent best time: Daniels and Gilbert's oxygen-cost equations (the ones
    behind the VDOT tables). Easy is 61-68% of the fitness score and hard repeats 97.5%, which match the published
    calculator's easy and interval paces (a 25:00 5K gives 38.3, easy about 6:33 and intervals 4:51 per km)."""
    t = seconds / 60.0
    v = metres / t
    score = (-4.60 + 0.182258 * v + 0.000104 * v * v) / (0.8 + 0.1894393 * math.exp(-0.012778 * t) + 0.2989558 * math.exp(-0.1932605 * t))
    def pace(share):
        speed = (-0.182258 + math.sqrt(0.182258 ** 2 + 4 * 0.000104 * (4.60 + score * share))) / (2 * 0.000104)
        return int(round(60000.0 / speed / 5.0) * 5)   # to the nearest 5 seconds
    return {"score": round(score, 1), "easy": [pace(0.68), pace(0.61)], "hard": pace(0.975)}


def plan_best_5k(runs, since):
    """Fastest 5K among outdoor runs on or after `since`: (seconds, date), from Garmin's fastest-5K split, or the whole
    run's pace when it was at least 5 km. The same checks as the running bests box."""
    best = None
    for day, a in runs:
        if day < since:
            continue
        cands, avg = [], a.get("averageSpeed") or 0
        t = a.get("fastestSplit_5000")
        if t and not (t < 900 or (avg and 5000.0 / t > 1.6 * avg)):
            cands.append(t)
        d, t0 = a.get("distance") or 0, a.get("movingDuration") or a.get("duration")
        if d >= 4900 and t0 and t0 * 5000.0 / d >= 900:
            cands.append(t0 * 5000.0 / d)
        for t in cands:
            if best is None or t < best[0]:
                best = (t, day)
    return best


def plan_week(acts, targets, run_min):
    """A week's sessions against the plan. acts: [(kind, minutes)]. The outdoor run counts once it reaches 80% of the
    target time; anything beyond the first run and first swim (or a treadmill or other cardio session) is the extra."""
    runs = sorted((m for k, m in acts if k == "run"), reverse=True)
    swims = [m for k, m in acts if k == "swim"]
    strength = sum(1 for k, _ in acts if k == "strength")
    spare = max(0, len(runs) - 1) + max(0, len(swims) - 1) + sum(1 for k, m in acts if k in ("treadmill", "cardio") and m >= 15)
    out = {"run": {"n": len(runs), "longest": runs[0] if runs else 0, "done": bool(runs) and runs[0] >= 0.8 * run_min},
           "strength": {"n": strength, "done": min(strength, int(targets.get("strength", 2)))},
           "swim": {"n": len(swims), "min": sum(swims), "done": bool(swims)},
           "extra": {"n": spare, "done": spare > 0}}
    out["core"] = int(out["run"]["done"]) + out["strength"]["done"] + int(out["swim"]["done"])
    return out


def block_training_plan(b):
    """Which week of the plan it is, that week's targets, and what Garmin shows was done so far (Monday to Sunday)."""
    from zoneinfo import ZoneInfo
    today = NOW.astimezone(ZoneInfo("Europe/London")).date()
    start = datetime.strptime(b["start"], "%Y-%m-%d").date()
    monday = today - timedelta(days=today.weekday())
    week = (monday - start).days // 7 + 1          # 1 = the first week; 0 or less = not started yet
    total = int(b.get("weeks", 12))
    targets = dict({"strength": 2}, **(b.get("targets") or {}))

    def targets_of(w):
        light = bool(b.get("easy_every")) and 1 <= w <= total and w % int(b["easy_every"]) == 0   # every fourth week: a third less
        w = min(max(w, 1), total)
        p = next((x for x in b["phases"] if w <= x["to_week"]), b["phases"][-1])
        cut = (lambda m: int(round(m * 2 / 3.0 / 5.0) * 5)) if light else (lambda m: m)
        run = (b.get("run_mins") or [])[w - 1:w]   # the long run week by week (steps of 10% or less), else the phase's
        return {"phase": p["name"], "run_min": cut(run[0] if run else p["run_min"]), "swim_min": cut(p["swim_min"]), "lifts": p["lifts"],
                "hard": (b.get("test_week") or {}).get("hard", "") if light else p.get("hard", ""), "swim": p.get("swim", ""),
                "hard_pace": bool(p.get("hard_pace")) and not light,   # the hard effort is run at the paces' "hard" speed
                "note": p.get("note", ""), "light": light}

    out = {"start": b["start"], "weeks": total, "week": week, "targets": targets, "now": targets_of(week),
           "sessions": b.get("sessions", {}), "rules": b.get("rules", []), "why": b.get("why", []), "week_start": monday.isoformat(),
           "ended": week > total, "core_of": 2 + int(targets["strength"])}
    # Tests: before the plan starts, then in each lighter week. The 5K is read from Garmin; the others are typed on the page.
    tests = [{"week": 0, "label": "Start"}]
    for k in range(1, total + 1):
        if b.get("test_week") and b.get("easy_every") and k % int(b["easy_every"]) == 0:
            w0 = start + timedelta(days=7 * (k - 1))
            tests.append({"week": k, "label": "Week %d" % k, "from": w0.isoformat(), "to": (w0 + timedelta(days=6)).isoformat()})
    if b.get("test_week"):
        out["tests"] = {"rows": tests, "items": b["test_week"].get("items", [])}
    key = os.environ.get("GARMIN_PERSONAL_API_KEY", "").strip()
    if not key:
        return dict(out, untracked="Connect Garmin to count sessions automatically.")
    try:
        since = min(monday, start) if week <= total + 4 else monday   # the whole plan so far; afterwards just this week
        far = min(since, today - timedelta(days=182))                 # six months, for the paces and the long-run cap
        if week <= total + 4:
            far = min(far, start - timedelta(days=182))               # and the six months before the plan, for its starting 5K
        token, acts, at = garmin_token(key), [], 0
        while True:
            page = garmin_get(token, "/activitylist-service/activities/search/activities",
                              {"start": at, "limit": 100, "startDate": far.isoformat(), "endDate": today.isoformat()})
            page = page if isinstance(page, list) else []
            acts += page
            if len(page) < 100 or at >= 900:
                break
            at += 100
    except Exception as e:   # the plan itself is still worth showing
        print("  plan tracking unavailable:", type(e).__name__, file=sys.stderr)
        return dict(out, untracked="Garmin didn't answer this time, so sessions aren't counted yet.")
    by_week, runs, lifted = {}, [], ""
    for a in acts:
        day = str(a.get("startTimeLocal") or "")[:10]
        if not re.fullmatch(r"\d{4}-\d\d-\d\d", day):
            continue
        d = datetime.strptime(day, "%Y-%m-%d").date()
        kind = plan_kind((a.get("activityType") or {}).get("typeKey"))
        if kind == "run":
            runs.append((day, a))
        if kind == "strength":
            lifted = max(lifted, day)
        if d < since:
            continue
        by_week.setdefault((d - timedelta(days=d.weekday())).isoformat(), []).append(
            (kind, round((a.get("movingDuration") or a.get("duration") or 0) / 60)))
    # Paces from the best 5K of the last six months, so they follow your fitness (and each test)
    best = plan_best_5k(runs, (today - timedelta(days=182)).isoformat())
    if best:
        out["paces"] = dict(plan_paces(5000, best[0]), s=int(round(best[0])), date=best[1])
    # The long-run cap: 10% over the longest outdoor run of the last 30 days
    recent = [(a.get("distance") or 0, day) for day, a in runs if day >= (today - timedelta(days=30)).isoformat() and day < today.isoformat()]
    if recent and max(recent)[0] >= 1000:
        far_run = max(recent)
        out["cap"] = {"km": round(far_run[0] * 1.1 / 1000.0, 1), "longest_km": round(far_run[0] / 1000.0, 1), "date": far_run[1], "days": 30, "over": 10}
    if lifted >= (today - timedelta(days=3)).isoformat():
        out["lifted"] = lifted          # the page suggests leaving two days before the hard run
    for t in out.get("tests", {}).get("rows", []):
        # the starting point is the best 5K of the six months before the plan; after that, the fastest 5K run in the test week
        if t["week"] == 0:
            got = plan_best_5k([r for r in runs if r[0] < b["start"]], (start - timedelta(days=182)).isoformat())
        else:
            got = plan_best_5k([r for r in runs if r[0] <= t["to"]], t["from"])
        if got:
            t["five_k"] = {"s": int(round(got[0])), "date": got[1]}
    out["this"] = plan_week(by_week.get(monday.isoformat(), []), targets, out["now"]["run_min"])
    out["history"] = []
    for k in range(1, min(week, total) + 1):
        w0 = start + timedelta(days=7 * (k - 1))
        if w0 < since:
            break
        t = targets_of(k)
        pw = plan_week(by_week.get(w0.isoformat(), []), targets, t["run_min"])
        out["history"].append({"week": k, "core": pw["core"], "extra": pw["extra"]["done"], "light": t["light"]})
    return out


HANDLERS = {"training_plan": block_training_plan,
            "weekend": lambda b: {"days": [], "picks": []},   # filled in by weekend_picks() once the Kids boxes are built
            "feed": block_feed, "search": block_search, "companies": block_companies,
            "swap": block_swap, "prices": block_prices, "etfs": block_etfs, "manual_prices": block_manual_prices, "sales": block_sales, "home_values": block_home_values, "listings": block_listings, "kids": block_kids, "shows": block_shows, "ticket_deals": block_ticket_deals, "museums": block_museums, "tfl_stations": block_tfl_stations, "sleep": block_sleep, "workouts": block_workouts, "run_bests": block_run_bests, "health_status": block_health_status, "energy": block_energy, "mse": block_mse, "bestbuys": block_bestbuys, "energy_deals": block_energy_deals, "pension_deals": block_pension_deals, "housel": block_housel, "air_quality": block_air_quality, "crime": block_crime, "famly": block_famly, "price": block_price, "watchlist": block_watchlist, "economy": block_economy, "claude": block_claude, "companies_house": block_companies_house,
            "learn": block_learn, "learn_new": block_learn_new}
try:   # boxes whose code is private too: scripts/private_blocks.py, sealed with the private files
    import private_blocks
    for _name in ("fetch", "NOW", "HOME_FILE", "LR_SPARQL"):
        setattr(private_blocks, _name, globals()[_name])
    HANDLERS.update(private_blocks.BLOCKS)
except ImportError:
    pass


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
            "home": g["HomeTeam"], "away": g["AwayTeam"], "where": g["Location"], "time": g["DateUtc"].replace(" ", "T"),
            "listen": n.get("listen", "")}   # the page that says which radio station has the match, with its Listen link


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
            if sec.get("screen") or (PRIVATE_MODE and sec.get("private")):   # news only: not the Career, Kids and Health screens
                continue
            for b in sec["blocks"]:
                if b.get("type") not in ("feed", "search", "companies"):
                    continue
                for i in b.get("items") or []:
                    if not i.get("title") or (i.get("time") or "")[:10] < (today - timedelta(days=7)).isoformat():
                        continue   # this week's stories only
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
HISTORY_PRIVATE = "seen_history.private.json"   # private mode: the same for the private sections


def mark_new(out):
    """Flag stories that did not appear in any report from the previous 7 UK days (same link or same story)."""
    from zoneinfo import ZoneInfo
    today = NOW.astimezone(ZoneInfo("Europe/London")).date()
    hists = []
    for name in (HISTORY_FILE, HISTORY_PRIVATE):
        try:
            hists.append(json.load(open(name, encoding="utf-8")))
        except Exception:
            hists.append({})
    if PRIVATE_MODE and not os.path.exists(HISTORY_PRIVATE):   # first private run: the mixed history moves out of public view
        hists = [{}, hists[0]]
    days = set(hists[0]) | set(hists[1])
    earlier = [d for d in days if d < today.isoformat() and d >= (today - timedelta(days=7)).isoformat()]
    links = set(l for h in hists for d in earlier for l in h.get(d, {}).get("links", []))
    words = [headline_words(t) for h in hists for d in earlier for t in h.get(d, {}).get("titles", [])]
    both = [{"links": [], "titles": []}, {"links": [], "titles": []}]   # public, private
    for sec in out["sections"]:
        shown = both[1 if PRIVATE_MODE and sec.get("private") else 0]
        for b in sec["blocks"]:
            for i in b.get("items") or []:
                if not i.get("title"):
                    continue
                if earlier and (i.get("source") or "").startswith("Companies House"):
                    i["new"] = (i.get("link") or i.get("key")) not in links  # filings: by link/id (two companies can file the same wording)
                elif earlier:  # nothing to compare with on the very first day
                    w = headline_words(i["title"])
                    i["new"] = not i.get("older") and i.get("link") not in links and not any(same_story(w, x) for x in words)
                shown["links"].append(i.get("link") or i.get("key"))
                shown["titles"].append(i["title"])
    # Keep every story shown at any point today (the news refreshes hourly), so tomorrow's NEW badges
    # compare with everything you could have seen today, not only the last update
    for name, hist, shown in zip((HISTORY_FILE, HISTORY_PRIVATE), hists, both):
        if name == HISTORY_PRIVATE and not PRIVATE_MODE:
            continue
        before = hist.get(today.isoformat(), {"links": [], "titles": []})
        shown["links"] = list(dict.fromkeys(before.get("links", []) + shown["links"]))
        shown["titles"] = list(dict.fromkeys(before.get("titles", []) + shown["titles"]))
        hist[today.isoformat()] = shown
        hist = {d: v for d, v in hist.items() if d >= (today - timedelta(days=7)).isoformat()}
        with open(name, "w", encoding="utf-8") as f:
            json.dump(hist, f, indent=1, ensure_ascii=False, sort_keys=True)


def main():
    cfg = load_config()
    out = {"title": cfg["title"], "updated": NOW.isoformat(timespec="minutes"), "sections": [], "kept": []}
    if cfg.get("weather"):   # where the page's weather card and the weather warnings are for
        out["weather"] = cfg["weather"]
    good = last_good_blocks()
    remember_previous()
    for sec in cfg["sections"]:
        s = {"name": sec["name"], "blocks": []}
        if sec.get("screen"):   # its own screen (tab) in the installed app, e.g. "board"
            s["screen"] = sec["screen"]
        if sec.get("time_filter"):  # "I have 5 / 15 / 30 min" buttons (Career)
            s["time_filter"] = sec["time_filter"]
        if sec.get("subtabs"):  # sub-tabs for its boxes (Kids: Shows, Things to do, Any day)
            s["subtabs"] = True
        if sec.get("private"):  # sealed before saving in private mode (scripts/split_report.py)
            s["private"] = True
        for b in sec["blocks"]:
            quiet = PRIVATE_MODE and sec.get("private")
            with hushed(quiet):
                fails_before, since = FETCH_FAILS[0], None
                try:
                    data = HANDLERS[b["type"]](b)
                except Exception as e:  # one failing source shouldn't break the report
                    print("Failed:", b["name"], type(e).__name__, str(e)[:300], file=sys.stderr, flush=True)   # stderr: shows at once
                    since = PREVIOUS.get(b["name"], (None, None))[1]
                    data = kept_box(b) or {"error": "Couldn't load this today."}
                failed = data.pop("failed", None) if b.get("type") == "companies" else None
                # A source failed and the box came out thinner than before: keep today's earlier stories for it
                old = good.get(b["name"]) or []
                fresh = lambda items: sum(1 for i in items if not i.get("older"))   # older stories that fill the gap don't count
                if FETCH_FAILS[0] > fails_before and old and isinstance(data.get("items", []), list) \
                        and (len(data.get("items") or []) < len(old) or fresh(data.get("items") or []) < fresh(old)):
                    cut = NOW - timedelta(days=b.get("max_age_days") or b.get("days", 14))
                    items = data.get("items") or []
                    same = lambda i: i.get("key") or i.get("link") or i.get("title")   # filings can have the same words and no link
                    have = set(same(i) for i in items) | set(i.get("title") for i in items if not i.get("key"))
                    told = ([] if b.get("tab_only") else list(SHOWN)) + [headline_words(i.get("title") or "") for i in items]
                    size, added = max(len(old), len(items)), 0
                    for i in old:
                        if (same(i) in have or i.get("title") in have or not i.get("time")
                                or datetime.fromisoformat(i["time"]) < cut):
                            continue
                        if b.get("type") == "companies" and i.get("tag") not in (failed or []):
                            continue   # that search worked: the story has dropped out of it
                        words = headline_words(i.get("title") or "")
                        if not i.get("key") and any(same_story(words, w) for w in told):
                            continue   # already told, here or in another box, in other words
                        if len(items) >= size:   # full: a story from this week takes the place of an older one
                            filler = next((k for k in range(len(items) - 1, -1, -1) if items[k].get("older")), None)
                            if filler is None or i.get("older"):
                                continue
                            items.pop(filler)
                            items.insert(next((k for k, x in enumerate(items) if x.get("older")), len(items)), i)
                        else:
                            items.append(i)
                        told.append(words)
                        added += 1
                    if b.get("type") == "companies":  # keep the original companies first and the box limit
                        prio = {c["name"]: c.get("priority", 1) for c in b["companies"]}
                        items.sort(key=lambda i: prio.get(i.get("tag"), 1))
                        if b.get("limit"):
                            items = items[: b["limit"]]
                        data["note"] = companies_note(b, items, failed or [])
                    data["items"] = items
                    if items:
                        data.pop("error", None)
                    if added:
                        out["kept"].append(b["name"])
                        if since:
                            data["kept_from"] = since
                        print("  kept earlier stories for", b["name"], "(a source was unavailable)")
                data.update({"name": b["name"], "type": b["type"]})
                if b.get("about"):  # a line for the box's note (what is being watched)
                    data["about"] = b["about"]
                if b.get("tab"):  # short name for the Learn and Career sub-tabs
                    data["tab"] = b["tab"]
                if b.get("tab_only"):  # shown only on its sub-tab, not under All (e.g. new episodes, also in New this week)
                    data["tab_only"] = True
                if not b.get("tab_only"):  # a box shown only on its own sub-tab doesn't stop later boxes repeating its stories
                    SHOWN.extend(headline_words(i["title"]) for i in data.get("items") or [] if i.get("title"))
                s["blocks"].append(data)
                # a short line per box: a whole box on one line made the Actions log drop everything after it
                print(b["name"], "->", len(data.get("items", [])) if "items" in data else
                      str({k: v for k, v in data.items() if k not in ("name", "type")})[:300], flush=True)
            if quiet:
                print("private box %d: %s" % (len(s["blocks"]), "could not load" if data.get("error") else "ok"), flush=True)
        out["sections"].append(s)
    save_google_cache()
    for s in out["sections"]:   # the plan's "keep today easy" hint uses last night's HRV from the Sleep box
        hrv = next(((x.get("hrv") or {}) for x in s["blocks"] if x.get("type") == "sleep"), {})
        for x in s["blocks"]:
            if x.get("type") == "training_plan" and hrv.get("status") and (hrv.get("date") or "9") >= (uk_now().date() - timedelta(days=1)).isoformat():
                x["hrv"] = {"status": hrv["status"], "last": hrv.get("last"), "weekly": hrv.get("weekly"),   # the status follows the 7-day average
                            "low": hrv.get("bal_low"), "high": hrv.get("bal_high")}
    for s in out["sections"]:   # "This weekend" is chosen from the other Kids boxes, so it is filled in once they are all built
        for x in s["blocks"]:
            if x.get("type") == "weekend":
                try:
                    x.update(weekend_picks(out, int(x.get("limit", 6))))
                    x.pop("error", None)
                except Exception as e:
                    print("Weekend picks failed:", type(e).__name__, "" if PRIVATE_MODE else e)
                    x["error"] = "Couldn't choose this weekend's picks"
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
        out["jokes"] = daily_jokes()
    except Exception as e:
        print("Jokes failed:", type(e).__name__, e)
    try:
        out["coming_up"] = coming_up(cfg, out)
    except Exception as e:
        print("Coming up failed:", type(e).__name__, "" if PRIVATE_MODE else e)
    try:
        out["recap"] = weekly_recap()
    except Exception as e:
        print("Recap failed:", type(e).__name__, e)
    try:   # what is different from yesterday (scripts/brief.py)
        import brief
        out["brief"] = brief.make(out, brief.read("report.json").get("brief"), brief.read("prices.json"), NOW)
    except Exception as e:
        print("Morning brief failed:", type(e).__name__, "" if PRIVATE_MODE else e)
    try:
        before = json.load(open("report.json", encoding="utf-8")).get("pictures") or {}
    except Exception:
        before = {}
    pics = gather_pictures(out, cfg, before)
    if pics:
        out["pictures"] = pics
    with open("report.json", "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
    if PRIVATE_MODE:
        import quiet
        quiet.keep("".join(PRIVATE_LOG), "build_report.py")


if __name__ == "__main__":
    main()

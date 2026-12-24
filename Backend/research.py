"""
Viral research: find recent videos in our niches that massively outperformed
their channel size ("outliers"), measure what they have in common, and turn
that into topic ideas in our formats.

Uses only the official YouTube Data API (search.list costs 100 quota units per
query, so a default run uses about 2,000 of the daily 10,000).

Usage:
    python Backend/research.py            # write research/report.json + report.md
    python Backend/research.py --apply    # also put the best ideas at the front of the topic queues
"""

import json
import os
import re
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from utils import ENV_FILE, PROJECT_ROOT  # noqa: E402

load_dotenv(ENV_FILE)

OUT_DIR = PROJECT_ROOT / "research"
# Elite Mind's winning lane (Dec 2026): social power psychology, not money
DEFAULT_QUERIES = [
    "psychology tricks respect", "body language psychology", "eye contact psychology",
    "signs someone is manipulating you", "dark psychology tricks", "how to be more confident psychology",
    "stoicism marcus aurelius", "socrates lesson", "psychology experiment explained", "social psychology facts",
]
# Live search demand: YouTube's US autocomplete for these seeds (plus a-z) shows what people type right now.
# It is free (no API quota); the top phrases then become the day's outlier searches.
DEMAND_SEEDS = [
    "how to be respected", "how to make people respect you", "how to read people", "body language", "charisma",
    "how to be more confident", "how to talk to anyone", "how to make people like you", "psychology facts",
    "psychology tricks", "dark psychology", "manipulation tactics", "signs someone", "eye contact", "stoicism",
    "why people", "how to deal with", "48 laws of power", "social skills", "how to get respect",
]
NICHE_WORDS = ("respect", "people", "psycholog", "body language", "charisma", "confident", "confidence", "talk",
               "manipulat", "eye contact", "stoic", "read", "signs", "social", "power", "like you", "narcissist",
               "lie", "lying", "jealous", "attractive", "silent", "mind", "deal with", "hate you", "ignore")
JUNK_WORDS = ("song", "lyrics", "roblox", "movie", "kids", "game", "fnf", "remix", "slowed", "minecraft", "fortnite",
              "nigerian", "yoruba", "dance", "trend", "meme", "filter", "album", "audiobook", "toddler", "autism",
              "school", "crush", "girl", "boys", "feminine", "seattle", "anesthesia", "photoshop", "spm", "ft.",
              "podcast", "asleep", "for women", "anxiety", "depression")


def search_demand(seeds=DEMAND_SEEDS, top=40) -> list:
    """[(phrase, score)]: what US viewers type into YouTube search in our lane, most popular first."""
    import string
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor

    import requests

    def suggest(query):
        try:
            reply = requests.get("https://suggestqueries.google.com/complete/search",
                                 params={"client": "firefox", "ds": "yt", "q": query, "gl": "US", "hl": "en"}, timeout=10)
            return [s.lower() for s in reply.json()[1] if isinstance(s, str)]
        except Exception:
            return []

    queries = list(seeds) + [f"{s} {c}" for s in seeds for c in string.ascii_lowercase]
    with ThreadPoolExecutor(16) as pool:
        replies = list(pool.map(suggest, queries))
    score = Counter()
    for query, phrases in zip(queries, replies):
        weight = 1.0 if query in seeds else 0.35  # a phrase ranked high for the bare seed is the strongest signal
        for rank, phrase in enumerate(phrases):
            if (2 <= len(phrase.split()) <= 7 and any(w in phrase for w in NICHE_WORDS)
                    and not any(w in phrase for w in JUNK_WORDS)):
                score[phrase] += weight * (10 - rank)
    return [(p, round(s, 1)) for p, s in score.most_common(top)]


def distinct_phrases(demand, count=10) -> list:
    """The most popular phrases, skipping near-repeats ("how to be respected" / "... by others") so each search is new."""
    stop = {"how", "to", "be", "by", "you", "the", "a", "of", "people", "others", "make", "get"}
    picked, seen = [], []
    for phrase, _ in demand:
        words = set(phrase.split()) - stop
        if words and not any(len(words & s) / len(words) >= 0.5 for s in seen):
            picked.append(phrase)
            seen.append(words)
        if len(picked) == count:
            break
    return picked


def us_trends() -> list:
    """Google Trends' live US list (free RSS): [{"trend", "traffic", "headline", "source", "link"}]."""
    import xml.etree.ElementTree as ET

    import requests

    ns = {"ht": "https://trends.google.com/trending/rss"}
    try:
        root = ET.fromstring(requests.get("https://trends.google.com/trending/rss?geo=US", timeout=20).content)
    except Exception as err:
        print(f"[-] US trends unavailable: {err}", flush=True)
        return []
    out = []
    for item in root.iter("item"):
        news = item.find("ht:news_item", ns)
        out.append({
            "trend": item.findtext("title", ""),
            "traffic": item.findtext("ht:approx_traffic", "", ns),
            "headline": news.findtext("ht:news_item_title", "", ns) if news is not None else "",
            "source": news.findtext("ht:news_item_source", "", ns) if news is not None else "",
            "link": news.findtext("ht:news_item_url", "", ns) if news is not None else "",
        })
    return out


def news_ideas(trends: list) -> list:
    """
    Up to 2 "psychology of the news" Short topics from today's US trends, ready for the front of topics.txt.
    They expire after a day (a news Short is only worth posting while people are searching for it).
    """
    if not trends:
        return []
    listing = "\n".join(f'- {t["trend"]} ({t["traffic"]} searches): "{t["headline"]}" ({t["source"]})' for t in trends)
    reply = _chat(f"""You pick news for "Elite Mind Decoder", a psychology YouTube Shorts channel for US adults (social power,
respect, body language, confidence, influence, how people behave). Today's US Google Trends with one headline each:
{listing}

Pick AT MOST 2 trends that have a strong human-behavior angle our viewers would search for: a viral argument or
confrontation, a public feud, a comeback, someone keeping their cool under pressure, a famous person's habit or
mindset, a crowd reaction. Skip weather, sports scores, stocks, deaths and tragedies, crimes, accusations,
politics, health, anything featuring children, and anything where the headline alone does not tell you what happened.
For each, the Short explains the PSYCHOLOGY behind it with one real, named study or concept, using ONLY what the
headline says about the event. Never diagnose, insult or accuse a real person; talk about the behavior, not
their character. Return ONLY JSON: {{"picks": [{{"trend": "...", "event": "one plain sentence of what happened,
from the headline only", "psychology": "the named study or concept that explains it", "title": "under 60
characters, names the person or event first, then the psychology hook"}}]}} (an empty list if nothing fits).""")
    match = re.search(r"\{.*\}", reply or "", re.DOTALL)
    try:
        picks = json.loads(match.group(0)).get("picks", [])[:2] if match else []
    except json.JSONDecodeError:
        return []
    expires = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d")
    by_trend = {t["trend"].lower(): t for t in trends}
    lines = []
    for p in picks:
        src = by_trend.get(str(p.get("trend", "")).lower(), {})
        if not (p.get("event") and p.get("title")):
            continue
        lines.append(
            f"In the news today: {p['event']} (reported by {src.get('source', 'the news')}: \"{src.get('headline', '')}\"). "
            f"Explain the psychology behind it through {p.get('psychology', '')}, using only the reported facts; "
            f"talk about the behavior, never diagnose or accuse anyone || Title: {p['title']} || Expires: {expires}"
        )
    return lines


def phrase_heat(rows) -> list:
    """Per searched phrase: median views per day of the videos found for it (how hot the topic is right now)."""
    by_query = {}
    for r in rows:
        by_query.setdefault(r["query"], []).append(r["views_per_day"])
    return sorted(((q, round(statistics.median(v)), len(v)) for q, v in by_query.items()), key=lambda x: -x[1])


# "Proven" = at least this many views; these topics already showed they can reach millions
PROVEN_VIEWS = int(os.getenv("RESEARCH_PROVEN_VIEWS", "1000000"))
# Long explainers (4+ minutes) reach fewer views, so a lower bar counts as proven for them
PROVEN_LONG_VIEWS = int(os.getenv("RESEARCH_PROVEN_LONG_VIEWS", "300000"))


def _seconds(duration: str) -> int:
    match = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", duration or "")
    if not match:
        return 0
    hours, minutes, secs = (int(x or 0) for x in match.groups())
    return hours * 3600 + minutes * 60 + secs


def collect(youtube, queries, days=365, per_query=25, durations=("short", "medium")):
    published_after = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ids = {}
    for query in queries:
        # Each search costs 100 of the 10,000 daily quota units that both channels' uploads share
        for duration in durations:  # "short" = under 4 min, "medium" = 4-20 min
            response = youtube.search().list(
                part="id", q=query, type="video", order="viewCount", maxResults=per_query,
                publishedAfter=published_after, videoDuration=duration, relevanceLanguage="en",
            ).execute()
            for item in response.get("items", []):
                ids.setdefault(item["id"]["videoId"], query)

    videos = []
    id_list = list(ids)
    for start in range(0, len(id_list), 50):
        response = youtube.videos().list(part="snippet,statistics,contentDetails", id=",".join(id_list[start:start + 50])).execute()
        videos += response.get("items", [])

    channel_ids = list({v["snippet"]["channelId"] for v in videos})
    subs = {}
    for start in range(0, len(channel_ids), 50):
        response = youtube.channels().list(part="statistics", id=",".join(channel_ids[start:start + 50])).execute()
        for channel in response.get("items", []):
            subs[channel["id"]] = int(channel["statistics"].get("subscriberCount", 0) or 0)

    now = datetime.now(timezone.utc)
    rows = []
    for video in videos:
        stats = video.get("statistics", {})
        views = int(stats.get("viewCount", 0))
        if views < 20000:
            continue
        published = datetime.fromisoformat(video["snippet"]["publishedAt"].replace("Z", "+00:00"))
        age_days = max(1.0, (now - published).total_seconds() / 86400)
        channel_subs = subs.get(video["snippet"]["channelId"], 0)
        likes = int(stats.get("likeCount", 0) or 0)
        comments = int(stats.get("commentCount", 0) or 0)
        seconds = _seconds(video["contentDetails"]["duration"])
        rows.append({
            "id": video["id"],
            "title": video["snippet"]["title"],
            "channel": video["snippet"]["channelTitle"],
            "query": ids[video["id"]],
            "views": views,
            "views_per_day": round(views / age_days),
            "subs": channel_subs,
            # Views relative to channel size: high = the video itself went viral
            "outlier": round(views / max(channel_subs, 1000), 1),
            "like_rate": round(100 * likes / views, 2),
            "comment_rate": round(100 * comments / views, 3),
            "seconds": seconds,
            "type": "short" if seconds <= 180 else "long",
            "thumbnail": video["snippet"]["thumbnails"].get("high", {}).get("url", ""),
            # Real hashtags this video uses (Backend/hashtags.py ranks them for our descriptions)
            "hashtags": sorted({t.lower() for t in re.findall(
                r"#(\w{3,30})", video["snippet"]["title"] + " " + video["snippet"].get("description", ""))}),
        })
    return sorted(rows, key=lambda r: r["outlier"], reverse=True)


def title_patterns(rows):
    def share(predicate):
        return round(100 * sum(1 for r in rows if predicate(r["title"])) / max(1, len(rows)))

    return {
        "videos_analysed": len(rows),
        "starts_with_number_%": share(lambda t: bool(re.match(r"^\d", t))),
        "has_number_%": share(lambda t: bool(re.search(r"\d", t))),
        "says_you_%": share(lambda t: bool(re.search(r"\byou(r)?\b", t, re.I))),
        "pov_%": share(lambda t: "pov" in t.lower()),
        "why_how_%": share(lambda t: bool(re.match(r"^(why|how)\b", t, re.I))),
        "question_%": share(lambda t: "?" in t),
        "all_caps_word_%": share(lambda t: bool(re.search(r"\b[A-Z]{3,}\b", t))),
        "median_title_chars": statistics.median([len(r["title"]) for r in rows]) if rows else 0,
        "median_short_seconds": statistics.median([r["seconds"] for r in rows if r["type"] == "short"] or [0]),
        "median_long_seconds": statistics.median([r["seconds"] for r in rows if r["type"] == "long"] or [0]),
    }


def _chat(prompt: str) -> str:
    """OpenAI (sharper ideas, pennies a week) when a key is set, else the free hosted models."""
    try:
        import requests
        from thumbnail_ai import API, _key

        response = requests.post(
            f"{API}/chat/completions", headers={"Authorization": f"Bearer {_key()}"},
            json={"model": os.getenv("OPENAI_TEXT_MODEL", "gpt-5.4-mini"), "response_format": {"type": "json_object"},
                  "messages": [{"role": "user", "content": prompt}]},
            timeout=180,
        )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"]
    except Exception as err:
        print(f"[-] OpenAI research failed ({str(err)[:120]}), using the free models", flush=True)
        from gpt import hosted_chat

        return hosted_chat(prompt)


def ai_insights(top, patterns, demand=(), heat=()):

    listing = "\n".join(
        f'- "{r["title"]}" | {r["views"]:,} views | {r["outlier"]}x channel size | {r["seconds"]}s | like rate {r["like_rate"]}%'
        for r in top[:40]
    )
    from learning import load_lessons

    lessons = load_lessons()
    own = ""
    if lessons.get("summary"):
        # Our own analytics outrank other channels' patterns
        own = (
            "What OUR OWN viewers respond to (weigh this above the list above): "
            + lessons["summary"]
            + " Topic tips: " + " ".join(lessons.get("topic_tips", []))
            + " Make more like: " + "; ".join(lessons.get("more_like", []))
            + ". Avoid the style of: " + "; ".join(lessons.get("less_like", []))
        )
    proven = "\n".join(
        f'- "{r["title"]}" | {r["views"]:,} views | {r["seconds"]}s'
        for r in sorted(top, key=lambda r: r["views"], reverse=True) if r["views"] >= PROVEN_VIEWS
    )[:6000] or "(none this week)"
    proven_long = "\n".join(
        f'- "{r["title"]}" | {r["views"]:,} views | {r["seconds"] // 60} min'
        for r in sorted(top, key=lambda r: r["views"], reverse=True)
        if r["views"] >= PROVEN_LONG_VIEWS and r["seconds"] >= 240
    )[:4000] or "(none this week)"
    demand_block = "\n".join(f"- {p} (popularity {s})" for p, s in demand[:30]) or "(not available today)"
    heat_block = "\n".join(f"- {q}: new videos get a median {v:,} views a day ({n} found)" for q, v, n in heat) or "(none)"
    prompt = f"""
You are a YouTube growth analyst for "Elite Mind Decoder", a faceless psychology channel for a mostly
US adult audience. What wins on OUR channel: 1-1.5 minute Shorts on social power psychology (earning
respect, eye contact and body language, spotting manipulation, staying calm, Socrates and the Stoics),
each grounded in a real study, book or famous person. Money topics and made-up stories flop.

PROVEN topics: videos in our niche with {PROVEN_VIEWS:,}+ views (the topic itself is proven to travel):
{proven}

PROVEN LONG explainers (4+ minutes, {PROVEN_LONG_VIEWS:,}+ views):
{proven_long}

Recent videos that outperformed their channel size the most:
{listing}

Title stats: {json.dumps(patterns)}
{own}

WHAT US VIEWERS ARE TYPING INTO YOUTUBE SEARCH RIGHT NOW (live autocomplete, most popular first):
{demand_block}

HOW HOT EACH SEARCH IS (videos from the last 90 days):
{heat_block}

Aim most ideas at the most popular and hottest searches above: the title STARTS with the searched phrase or
its exact promise (e.g. "How to Read People: 3 Signs Most Miss"), and the video opens by stating that payoff.

Make OUR OWN videos on proven topics. Take the topic and the promise to the viewer, NEVER their words:
write a brand-new title, and build each idea on a real, checkable source (a named study, book, or person).
Never copy or lightly reword another video's title, script or hook. Skip anything you cannot ground in a
real source. No financial advice.

Return ONLY JSON with these keys:
"patterns": 6 short bullet strings on what the proven winners have in common (topic, angle, emotion, title formula),
"title_formulas": 5 reusable title templates,
"hooks": 5 opening lines in that style, in our own words,
"shorts": 12 objects {{"from": "<the exact PROVEN title it is our version of>", "topic": "<what our Short covers, naming the real study, book or person behind it>", "title": "<our own curiosity title>", "search": "<the searched phrase above it targets, or empty>"}}. Every one must take on a PROVEN topic or a top search (same subject and promise, e.g. reading liars, body language confidence, resisting manipulation, earning respect, learned helplessness), stay in our lane, and never be generic self-help (no gratitude, productivity or morning-routine hacks). Titles: specific and curious like our winners ("7 Silent Signals That Make People Respect You Before You Speak", "Socrates Said This Right Before They Sentenced Him to Death"), never "#1 Way" or "Will Change Your Life", under 60 characters with the subject and hook in the first 40 (the mobile Shorts feed cuts there),
"clay": 3 real psychology experiments that would make a great "In this town..." claymation story (name, year, researcher, the result),
"long": 3 objects {{"from": "<the exact PROVEN LONG title it is our version of>", "topic": "<an 8-12 minute explainer: the chapters it covers, each built on a named real study, book or person>", "title": "<our own curiosity title>"}}, same subject and promise as the proven long video, deeper and better sourced, in our lane (no POV, no generic self-help).
"""
    for attempt in range(5):
        reply = _chat(
            prompt if attempt == 0
            else prompt + "\nReturn strictly valid JSON: double quotes, commas between items, no trailing commas, no comments."
        )
        match = re.search(r"\{.*\}", reply, re.DOTALL)
        if not match:
            continue
        text = match.group(0)
        # Common model slips: trailing commas and smart quotes
        text = re.sub(r",\s*([\]}])", r"\1", text).replace("“", '"').replace("”", '"')
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            continue
    return {}


def _too_close(title: str, sources) -> bool:
    """True if our title reuses most of the words of one of the researched titles (never copy titles)."""
    def words(text):
        return {w for w in re.findall(r"[a-z']+", text.lower()) if len(w) > 3}

    mine = words(title)
    return bool(mine) and any(len(mine & words(s)) / len(mine) >= 0.6 for s in sources)


def apply_ideas(insights, sources=()):
    def prepend(path, lines):
        file = PROJECT_ROOT / path
        existing = [l for l in file.read_text(encoding="utf-8").splitlines() if l.strip()] if file.exists() else []
        new = [l for l in lines if l and l not in existing]
        # Hand-picked topics (they carry "|| Title:") stay first; research ideas queue right after them
        keep = 0
        while keep < len(existing) and "|| Title:" in existing[keep]:
            keep += 1
        file.write_text("\n".join(existing[:keep] + new + existing[keep:]) + "\n", encoding="utf-8")
        return len(new)

    def interleave(path, lines, every=2):
        # Research ideas go in among the hand-picked topics (one after every `every` queued topics),
        # so proven ideas reach the channel within days instead of waiting behind the whole queue
        file = PROJECT_ROOT / path
        existing = [l for l in file.read_text(encoding="utf-8").splitlines() if l.strip()] if file.exists() else []
        used_file = file.with_name(f"{file.stem}_used.txt")
        used = used_file.read_text(encoding="utf-8").lower() if used_file.exists() else ""
        new = [l for l in lines if l not in existing and l.split("|| Title:")[-1].strip().lower() not in used]
        out, pending = [], list(new)
        for i, line in enumerate(existing):
            out.append(line)
            if pending and (i + 1) % every == 0:
                out.append(pending.pop(0))
        file.write_text("\n".join(out + pending) + "\n", encoding="utf-8")
        return len(new)

    # Titles we already queued or posted, so a researched idea never repeats one of ours
    own_titles = []
    for name in ("topics.txt", "topics_used.txt"):
        file = PROJECT_ROOT / name
        if file.exists():
            own_titles += [l.split("|| Title:")[-1] for l in file.read_text(encoding="utf-8").splitlines() if "|| Title:" in l]

    def ours(line):
        # Our own title only: drop ideas whose title reuses most words of a researched video's title
        # (never copy) or of one of our own videos (never repeat)
        title = line.split("|| Title:")[-1]
        return "|| Title:" in line and not _too_close(title, sources) and not _too_close(title, own_titles)

    def _line(idea):
        # {"from", "topic", "title"} -> queue line; None if our title is too close to the original's
        if isinstance(idea, dict):
            if _too_close(idea.get("title", ""), [idea.get("from", "")]):
                return None
            return f"{idea.get('topic', '').strip()} || Title: {idea.get('title', '').strip()}"
        return idea

    shorts = [t for t in (_line(x) for x in insights.get("shorts", [])) if t and ours(t)]
    added = {
        "shorts": interleave("topics.txt", shorts[:10]),
        "long": interleave("topics_long.txt", [t for t in (_line(x) for x in insights.get("long", [])) if t and ours(t)][:2], every=1),
    }
    series_file = PROJECT_ROOT / "topics_series.txt"
    existing_series = [l for l in series_file.read_text(encoding="utf-8").splitlines() if l.strip()] if series_file.exists() else []
    # New series goes after the one in progress so it never interrupts a running series
    # Only well-formed "Title (Part N/M): episode" lines; skip placeholder titles
    new_series = [
        line for line in insights.get("series", [])
        if re.search(r"\(Part \d+/\d+\)", line) and not line.lower().startswith("series title")
    ]
    if len(new_series) >= 3:
        series_file.write_text("\n".join(existing_series + new_series) + "\n", encoding="utf-8")
    added["series"] = len(new_series) if len(new_series) >= 3 else 0
    return added


HEADLINE_QUERIES = [
    "plane emergency landing story", "aviation mystery", "biggest heist in history", "con artist true story",
    "unsolved mystery", "prison escape true story", "true crime documentary short", "ghost ship mystery",
    "famous hoax history", "art heist story",
]


def headline_research() -> None:
    """
    Headline Tales: proven videos (1M+ views) about real plane emergencies, heists, cons, escapes and
    mysteries become NEW real cases in channels/headline_tales/cases.txt (each checked against an existing
    Wikipedia article; the case Short is then written and fact-checked from Wikipedia, never from the video).
    Also refreshes Headline's trending hashtags.
    """
    import requests
    from youtube import get_authenticated_service

    os.environ["YOUTUBE_TOKEN_FILE"] = "youtube-oauth2-headline_tales.json"
    raw_file = OUT_DIR / "raw_headline.json"
    OUT_DIR.mkdir(exist_ok=True)
    if "--reuse" in sys.argv and raw_file.exists():
        rows = json.loads(raw_file.read_text(encoding="utf-8"))
    else:
        # Headline is Shorts only: one search per query (half the quota of Elite's research)
        rows = collect(get_authenticated_service(), HEADLINE_QUERIES, durations=("short",))
        raw_file.write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    from hashtags import save as save_hashtags

    save_hashtags(rows, "headline")

    cases_file = PROJECT_ROOT / "channels" / "headline_tales" / "cases.txt"
    used_file = cases_file.with_name("cases_used.txt")
    known = [l for f in (cases_file, used_file) if f.exists()
             for l in f.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    # Every story already posted or written (auto and hand-written scripts), so nothing is told twice
    scripts = PROJECT_ROOT / "channels" / "headline_tales" / "scripts"
    told = " ".join(f.read_text(encoding="utf-8", errors="ignore")[:600] for f in scripts.rglob("*.txt")).lower()
    proven = "\n".join(
        f'- "{r["title"]}" | {r["views"]:,} views | {r["seconds"]}s'
        for r in sorted(rows, key=lambda r: r["views"], reverse=True) if r["views"] >= PROVEN_VIEWS
    )[:6000] or "(none)"
    reply = _chat(f"""
You pick stories for "Headline Tales", a faceless channel of 60-90 second true-story Shorts for a US audience.
Its winners: plane emergencies ("This Jet Fell 5 Miles in One Minute", 2,021 views), famous cons ("The Real
Catch Me If You Can Conman Was Lying About Almost Everything"), heists, escapes and real mysteries.

Videos on these subjects with {PROVEN_VIEWS:,}+ views:
{proven}

Cases we already have (never repeat): {"; ".join(c.split("||")[0].strip() for c in known)[:4000]}

Suggest 8 REAL, well-documented cases the proven videos show people love (same kind of story, a different or
equally famous case is fine), each with its exact English Wikipedia article title. No graphic violence, no mass
deaths, no harm to children. Return ONLY JSON: {{"cases": [{{"from": "<proven title it matches>",
"subject": "<starts with the case's name, then what happened and the hook>", "wiki": "<exact Wikipedia article title>"}}]}}
""")
    try:
        ideas = json.loads(re.search(r"\{.*\}", reply, re.DOTALL).group(0)).get("cases", [])
    except (AttributeError, json.JSONDecodeError):
        ideas = []
    from news import too_similar

    added = []
    for idea in ideas:
        subject, wiki = str(idea.get("subject", "")).strip(), str(idea.get("wiki", "")).strip()
        if not subject or not wiki or too_similar(subject, known + added):
            continue
        # Already told (its name appears in our scripts or case lists), or a mass-casualty story: skip
        name = wiki.split("(")[0].strip().lower()
        if name in told or name in " ".join(known + added).lower():
            print(f"[-] Already told: {wiki}")
            continue
        if re.search(r"disaster|massacre|bombing|shooting|murders?|genocide|attack", wiki, re.I):
            print(f"[-] Mass-casualty or violent story, skipped: {wiki}")
            continue
        # The article must really exist: every case Short is written and checked from it
        page = requests.get("https://en.wikipedia.org/w/api.php", timeout=20,
                            headers={"User-Agent": "HeadlineTales-research/1.0"},
                            params={"action": "query", "titles": wiki, "format": "json", "redirects": 1}).json()
        if any(int(pid) < 0 for pid in page.get("query", {}).get("pages", {"-1": {}})):
            print(f"[-] No Wikipedia article '{wiki}', skipped")
            continue
        added.append(f"{subject} || wiki: {wiki}")
    if added and "--apply" in sys.argv:
        lines = cases_file.read_text(encoding="utf-8").splitlines() if cases_file.exists() else []
        head = [l for l in lines if l.startswith("#")]
        rest = [l for l in lines if l.strip() and not l.startswith("#")]
        cases_file.write_text("\n".join(head + added + rest) + "\n", encoding="utf-8")
    report = [f"# Headline research - {datetime.now(timezone.utc).isoformat(timespec='minutes')}", "",
              f"## Proven ({PROVEN_VIEWS:,}+ views)"]
    report += [f"- {r['views']:,} views | {r['seconds']}s | [{r['title']}](https://youtu.be/{r['id']})"
               for r in sorted(rows, key=lambda r: r["views"], reverse=True) if r["views"] >= PROVEN_VIEWS][:30]
    report += ["", "## New cases"] + [f"- {a}" for a in added]
    (OUT_DIR / "report_headline.md").write_text("\n".join(report) + "\n", encoding="utf-8")
    print(f"Headline: analysed {len(rows)} videos, {len(added)} new cases" + (" queued" if "--apply" in sys.argv else ""))


def main():
    from youtube import get_authenticated_service

    if "--headline" in sys.argv:
        headline_research()
        return
    if "--news" in sys.argv:
        # Daily, no YouTube quota: today's US trends -> same-day news Shorts at the front of the queue
        trends = us_trends()
        news = news_ideas(trends)
        OUT_DIR.mkdir(exist_ok=True)
        (OUT_DIR / "news.md").write_text(
            f"# US trends {datetime.now(timezone.utc):%Y-%m-%d}\n\n"
            + "".join(f"- {t['trend']} ({t['traffic']}): {t['headline']}\n" for t in trends)
            + "\n## News Shorts picked\n" + "".join(f"- {n}\n" for n in news), encoding="utf-8")
        if "--apply" in sys.argv and news:
            queue = PROJECT_ROOT / "topics.txt"
            existing = [l for l in queue.read_text(encoding="utf-8").splitlines() if l.strip()] if queue.exists() else []
            queue.write_text("\n".join(news + [l for l in existing if l not in news]) + "\n", encoding="utf-8")
        print(f"[+] {len(news)} news Shorts from {len(trends)} US trends")
        return

    queries = [q.strip() for q in os.getenv("RESEARCH_QUERIES", "").split(",") if q.strip()] or DEFAULT_QUERIES
    raw_file = OUT_DIR / "raw.json"
    OUT_DIR.mkdir(exist_ok=True)
    if "--reuse" in sys.argv and raw_file.exists():
        # Re-run the analysis without spending search quota again
        rows = json.loads(raw_file.read_text(encoding="utf-8"))
    else:
        youtube = get_authenticated_service()
        if not os.getenv("RESEARCH_QUERIES"):
            # The day's searches come from live demand: the 10 most-typed phrases in our lane, last 90 days
            # (10 phrases x 2 lengths = 2,000 quota units, the same as the old fixed list)
            demand = search_demand()
            if len(demand) >= 5:
                queries = distinct_phrases(demand)
            (OUT_DIR / "demand.json").write_text(json.dumps(demand, indent=1), encoding="utf-8")
        rows = collect(youtube, queries, days=90 if queries != DEFAULT_QUERIES else 365)
        raw_file.write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    if any("hashtags" in r for r in rows):
        from hashtags import save as save_hashtags

        save_hashtags(rows)
    patterns = title_patterns(rows[:100])
    demand_file = OUT_DIR / "demand.json"
    demand = [tuple(x) for x in json.loads(demand_file.read_text(encoding="utf-8"))] if demand_file.exists() else []
    heat = phrase_heat(rows)
    insights = ai_insights(rows, patterns, demand, heat)

    OUT_DIR.mkdir(exist_ok=True)
    report = {
        "generated": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "queries": queries,
        "patterns": patterns,
        "demand": demand,
        "heat": heat,
        "insights": insights,
        "top": rows[:40],
    }
    (OUT_DIR / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    lines = [f"# Viral research - {report['generated']}", "", "## What US viewers are searching (live)"]
    lines += [f"- {p} ({sc})" for p, sc in demand[:25]]
    lines += ["", "## How hot each search is (last 90 days, median views a day)"]
    lines += [f"- {q}: {v:,}/day ({n} videos)" for q, v, n in heat]
    lines += ["", "## Top outliers"]
    lines += [f"- **{r['outlier']}x** | {r['views']:,} views | {r['seconds']}s | [{r['title']}](https://youtu.be/{r['id']})" for r in rows[:20]]
    lines += ["", "## Title stats", "```", json.dumps(patterns, indent=2), "```"]
    lines += ["", f"## Proven ({PROVEN_VIEWS:,}+ views)"]
    lines += [f"- {r['views']:,} views | {r['seconds']}s | [{r['title']}](https://youtu.be/{r['id']})"
              for r in sorted(rows, key=lambda r: r["views"], reverse=True) if r["views"] >= PROVEN_VIEWS][:30]
    for key in ("patterns", "title_formulas", "hooks", "shorts", "clay", "long"):
        lines += ["", f"## {key.replace('_', ' ').title()}"] + [
            f"- {x.get('title', '')} (from: {x.get('from', '')}) — {x.get('topic', '')}" if isinstance(x, dict) else f"- {x}"
            for x in insights.get(key, [])
        ]
    (OUT_DIR / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    if "--apply" in sys.argv:
        print("Added to queues:", apply_ideas(insights, [r["title"] for r in rows]))
    print(f"Analysed {len(rows)} videos; report in research/report.md")


if __name__ == "__main__":
    main()

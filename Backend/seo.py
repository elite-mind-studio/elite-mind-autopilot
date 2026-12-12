"""
vidIQ-style SEO for every upload, from free YouTube data:

1. Keyword research: YouTube's own search suggestions (what people really type) for the video's topic;
   the most popular phrase that matches the video becomes its main keyword.
2. Competition: the top 10 search results for that keyword (one search, 100 quota units) and their views.
3. Tags: the tags those top-ranking videos really use (read from the videos), plus the keyword and its
   related searches.
4. SEO score (0-100): keyword in the title, in the description's opening, in the tags; tag count;
   description length; hashtags; title length. Logged with every upload.

    python Backend/seo.py "7 Silent Signals That Make People Respect You"   # report only
"""
import re
import sys
from collections import Counter
from typing import List, Optional

import requests

SUGGEST = "https://suggestqueries.google.com/complete/search"
STOP = set("a an the and or of to in on for with your you are is it this that these those why how what when who "
           "do does did be been make makes made people never always just secretly instantly really before after "
           "than then into from about will can".split())


def suggestions(query: str) -> List[str]:
    """YouTube search autocomplete for `query`, most popular first."""
    try:
        reply = requests.get(SUGGEST, params={"client": "firefox", "ds": "yt", "q": query}, timeout=10).json()
        return [s for s in reply[1] if isinstance(s, str)]
    except Exception:
        return []


def _words(text: str) -> List[str]:
    return [w for w in re.findall(r"[a-z']+", text.lower()) if w not in STOP and len(w) > 2]


def keyword_research(title: str, subject: str = "", tags: str = "") -> dict:
    """
    The main keyword (most popular real search that matches this video) and related searches.
    Popularity = how high a phrase ranks in the suggestions, summed over several seeds.
    """
    mine = set(_words(f"{title} {subject} {tags}"))
    seeds = []
    for text in (title, subject.split(":")[0], *tags.split(",")[:4]):
        words = _words(text)
        for size in (2, 3):
            if len(words) >= size:
                seeds.append(" ".join(words[:size]))
    score = Counter()
    for seed in dict.fromkeys(seeds):  # unique, in order
        for rank, phrase in enumerate(suggestions(seed)):
            words = set(_words(phrase))
            # A short real search phrase (2-5 words, not another video's title or a meme) whose
            # meaningful words are mostly this video's own words
            if 2 <= len(phrase.split()) <= 5 and words and len(words & mine) / len(words) >= 0.7:
                score[phrase] += 10 - rank
    ranked = [p for p, _ in score.most_common(12)]
    return {"keyword": ranked[0] if ranked else "", "related": ranked[1:6], "popularity": score}


def competition(youtube, keyword: str) -> dict:
    """Top 10 results for the keyword: their median views (competition) and the tags they use."""
    if not keyword:
        return {"median_views": 0, "tags": []}
    found = youtube.search().list(part="id", q=keyword, type="video", maxResults=10, relevanceLanguage="en").execute()
    ids = [item["id"]["videoId"] for item in found.get("items", [])]
    if not ids:
        return {"median_views": 0, "tags": []}
    videos = youtube.videos().list(part="snippet,statistics", id=",".join(ids)).execute().get("items", [])
    views = sorted(int(v["statistics"].get("viewCount", 0)) for v in videos)
    counts = Counter()
    for video in videos:
        channel = video["snippet"]["channelTitle"].lower()
        for tag in {t.lower().strip() for t in video["snippet"].get("tags", [])}:
            # Real topic tags only: skip other channels' brand names and very long phrases
            if tag and len(tag.split()) <= 4 and tag not in channel and channel not in tag:
                counts[tag] += 1
    # Tags used by at least two of the top videos are the ones that rank
    shared = [t for t, n in counts.most_common(30) if n >= 2]
    return {"median_views": views[len(views) // 2] if views else 0, "tags": shared[:12]}


def seo_score(title: str, description: str, tags: List[str], keyword: str) -> dict:
    """vidIQ-style checklist score (0-100) with the reasons."""
    checks = []
    kw = keyword.lower()
    kw_words = set(_words(kw))
    title_hit = kw and (kw in title.lower() or kw_words <= set(_words(title)))
    checks.append(("keyword in title", 25, bool(title_hit)))
    checks.append(("keyword early in title", 10, bool(title_hit) and any(w in title.lower()[: len(title) // 2 + 5] for w in kw_words)))
    checks.append(("keyword in description opening", 20, bool(kw) and kw in description.lower()[:300]))
    checks.append(("keyword in tags", 10, kw in [t.lower() for t in tags]))
    checks.append(("8+ tags", 10, len(tags) >= 8))
    checks.append(("description 200+ characters", 10, len(description) >= 200))
    checks.append(("hashtags", 5, "#" in description))
    checks.append(("title 30-70 characters", 10, 30 <= len(title.replace("#shorts", "").strip()) <= 70))
    return {"score": sum(points for _, points, ok in checks if ok),
            "missing": [name for name, _, ok in checks if not ok]}


def optimize(title: str, subject: str, description: str, tags: List[str], youtube=None, log=print) -> dict:
    """
    Main keyword, final tags (keyword + related searches + top-ranking videos' tags + our own, within
    YouTube's 500-character limit), a description line naming the searches, and the SEO score.
    """
    research = keyword_research(title, subject, ",".join(tags))
    keyword = research["keyword"]
    comp = {"median_views": 0, "tags": []}
    if youtube is not None and keyword:
        try:
            comp = competition(youtube, keyword)
        except Exception as err:
            log(f"[-] SEO competition check failed: {err}")
    final, size = [], 0
    for tag in [keyword, *research["related"][:3], *comp["tags"], *tags]:
        tag = re.sub(r"[<>\"]", "", (tag or "").strip())
        if tag and tag.lower() not in {t.lower() for t in final} and size + len(tag) + 1 <= 480:
            final.append(tag)
            size += len(tag) + 1
    line = ""
    if keyword:
        searches = [keyword, *research["related"][:2]]
        line = "This video covers: " + ", ".join(searches) + "."
    score = seo_score(title, f"{line}\n{description}", final, keyword)
    level = "high" if comp["median_views"] > 1_000_000 else "medium" if comp["median_views"] > 100_000 else "low"
    log(f"[+] SEO: keyword '{keyword}' (competition {level}, top-10 median {comp['median_views']:,} views), "
        f"{len(final)} tags, score {score['score']}/100" + (f", missing: {', '.join(score['missing'])}" if score["missing"] else ""))
    return {"keyword": keyword, "related": research["related"], "tags": final, "description_line": line,
            "competition": comp["median_views"], **score}


def improve_description(description: str, line: str) -> str:
    """Put the keyword line right after the first paragraph (the part search reads most)."""
    if not line:
        return description
    head, sep, rest = description.partition("\n\n")
    return f"{head}\n\n{line}\n\n{rest}".strip() if sep else f"{description}\n\n{line}"


if __name__ == "__main__":
    result = optimize(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "", "", [])
    print(result["tags"])

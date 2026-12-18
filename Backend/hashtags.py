"""
Trending hashtags for descriptions, taken from the hashtags the top videos in our lane actually use
(collected by research.py into research/hashtags.json, refreshed twice a week). Each video gets the
trending ones that match its own topic, never off-topic ones (YouTube treats misleading hashtags as spam).

    from hashtags import pick
    pick("7 Silent Signals ... body language, respect", short=True)  # "#psychology #bodylanguage ... #shorts"
"""
import json
import os
import re
from pathlib import Path

RESEARCH = Path(__file__).resolve().parent.parent / "research"


def _file(lane: str = "") -> Path:
    """Each channel has its own trending list (profile setting HASHTAG_LANE; Elite is the default)."""
    lane = lane or os.getenv("HASHTAG_LANE", "elite")
    return RESEARCH / ("hashtags.json" if lane == "elite" else f"hashtags_{lane}.json")

# Engagement bait and unrelated tags seen on viral videos: never used
BLOCK = re.compile(
    r"^(shorts?|viral\w*|\w*shorts\w*|trending|fyp\w*|foryou\w*|subscribe|views|like\w*|explore\w*|"
    r"blackpink|cr7|bts|kpop|schoollife|studentlife|crushsigns|aura|relationshipadvice|love|lover|couple|"
    # Our audience is mostly American: no country-specific or generic filler tags
    r"\w*india\w*|\w*hindi\w*|\w*desi\w*|bollywood|facts?|film|movie\w*|reels?|instagram|tiktok)$"
)
# Used when a lane's research file is missing (first run)
FALLBACK = {
    "elite": ["psychology", "selfimprovement", "bodylanguage", "mindset", "confidence", "darkpsychology",
              "psychologyfacts", "humanbehavior", "socialskills", "selfrespect", "stoicism", "emotionalintelligence"],
    "engineering": ["engineering", "howitworks", "science", "explained", "mechanicalengineering", "physics",
                    "stem", "education", "howthingswork", "learning", "technology", "didyouknow"],
    "headline": ["truecrime", "mystery", "history", "aviation", "heist", "truestory", "unsolvedmysteries",
                 "documentary", "crime", "conartist", "planecrash", "historyfacts"],
}


def trending(lane: str = "") -> list:
    """The lane's hashtags, most-viewed first (used by at least 5 different channels, no spam)."""
    lane = lane or os.getenv("HASHTAG_LANE", "elite")
    fallback = FALLBACK.get(lane, FALLBACK["elite"])
    try:
        rows = json.loads(_file(lane).read_text(encoding="utf-8"))
        tags = [r["tag"] for r in rows if r.get("channels", 0) >= 5 and not BLOCK.match(r["tag"])]
        return tags or fallback
    except (OSError, ValueError, KeyError):
        return fallback


def pick(text: str, short: bool = False, count: int = 4) -> str:
    """
    Up to `count` trending hashtags for a video about `text` (title, tags, subject): the trending tags
    whose words appear in the topic first, then the lane's most popular ones; #shorts last.
    """
    tags = trending()
    flat = re.sub(r"[^a-z0-9]", "", text.lower())
    matching = [t for t in tags if t in flat or (len(t) > 6 and t.rstrip("s") in flat)]
    chosen = []
    # Tags that match this video first, then the lane's most popular ones
    for tag in matching + tags:
        if tag not in chosen:
            chosen.append(tag)
        if len(chosen) >= count:
            break
    return " ".join(f"#{t}" for t in chosen) + (" #shorts" if short else "")


def save(rows: list, lane: str = "elite") -> None:
    """research.py: rank hashtags by the views of the videos using them."""
    score, channels = {}, {}
    for row in rows:
        for tag in row.get("hashtags", []):
            score[tag] = score.get(tag, 0) + row["views"]
            channels.setdefault(tag, set()).add(row.get("channel", ""))
    ranked = sorted(score, key=score.get, reverse=True)[:80]
    RESEARCH.mkdir(exist_ok=True)
    _file(lane).write_text(json.dumps([{"tag": t, "views": score[t], "channels": len(channels[t])} for t in ranked], indent=1),
                    encoding="utf-8")

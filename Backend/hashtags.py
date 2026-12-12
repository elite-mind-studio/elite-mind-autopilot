"""
Trending hashtags for descriptions, taken from the hashtags the top videos in our lane actually use
(collected by research.py into research/hashtags.json, refreshed twice a week). Each video gets the
trending ones that match its own topic, never off-topic ones (YouTube treats misleading hashtags as spam).

    from hashtags import pick
    pick("7 Silent Signals ... body language, respect", short=True)  # "#psychology #bodylanguage ... #shorts"
"""
import json
import re
from pathlib import Path

FILE = Path(__file__).resolve().parent.parent / "research" / "hashtags.json"

# Engagement bait and unrelated tags seen on viral videos: never used
BLOCK = re.compile(
    r"^(shorts?|viral\w*|\w*shorts\w*|trending|fyp\w*|foryou\w*|subscribe|views|like\w*|explore\w*|"
    r"blackpink|cr7|bts|kpop|schoollife|studentlife|crushsigns|aura|relationshipadvice|love|lover|couple)$"
)
# Used when the research file is missing (first run)
FALLBACK = ["psychology", "selfimprovement", "bodylanguage", "mindset", "confidence", "darkpsychology",
            "psychologyfacts", "humanbehavior", "socialskills", "selfrespect", "stoicism", "emotionalintelligence"]


def trending() -> list:
    """Lane hashtags, most-viewed first (used by at least 5 different channels, no spam)."""
    try:
        rows = json.loads(FILE.read_text(encoding="utf-8"))
        tags = [r["tag"] for r in rows if r.get("channels", 0) >= 5 and not BLOCK.match(r["tag"])]
        return tags or FALLBACK
    except (OSError, ValueError, KeyError):
        return FALLBACK


def pick(text: str, short: bool = False, count: int = 4) -> str:
    """
    Up to `count` trending hashtags for a video about `text` (title, tags, subject): the top lane tag,
    then the trending tags whose words appear in the topic, then the next most popular; #shorts last.
    """
    tags = trending()
    flat = re.sub(r"[^a-z0-9]", "", text.lower())
    matching = [t for t in tags[1:] if t in flat or (len(t) > 6 and t.rstrip("s") in flat)]
    chosen = []
    for tag in [tags[0]] + matching + tags[1:]:
        if tag not in chosen:
            chosen.append(tag)
        if len(chosen) >= count:
            break
    return " ".join(f"#{t}" for t in chosen) + (" #shorts" if short else "")


def save(rows: list) -> None:
    """research.py: rank hashtags by the views of the videos using them."""
    score, channels = {}, {}
    for row in rows:
        for tag in row.get("hashtags", []):
            score[tag] = score.get(tag, 0) + row["views"]
            channels.setdefault(tag, set()).add(row.get("channel", ""))
    ranked = sorted(score, key=score.get, reverse=True)[:80]
    FILE.parent.mkdir(exist_ok=True)
    FILE.write_text(json.dumps([{"tag": t, "views": score[t], "channels": len(channels[t])} for t in ranked], indent=1),
                    encoding="utf-8")

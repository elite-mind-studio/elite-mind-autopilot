"""
Auto-repackaging (the Growati idea, Dec 2026): a long video that is still weak 3 days after posting gets one
new, clearer title and a new thumbnail, the way the owner's five long videos were repackaged by hand on
Dec 22 2026. Each video is repackaged at most once; old and new titles are kept in research/repackaged.json
so a change can be undone.

YouTube's API does not give impressions or click rate, so "weak" means few views for its age.

    python Backend/repackage.py             # Elite Mind, at most REPACK_PER_RUN videos
    python Backend/repackage.py --dry-run   # show what would change
"""
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from utils import PROJECT_ROOT  # noqa: E402

LOG = PROJECT_ROOT / "research" / "repackaged.json"
MIN_DAYS, MAX_DAYS = 3, 14
WEAK_VIEWS = int(os.getenv("REPACK_WEAK_VIEWS", "40"))   # fewer views than this after 3+ days = repackage
PER_RUN = int(os.getenv("REPACK_PER_RUN", "1"))         # one a day: each costs an AI thumbnail
DRY = "--dry-run" in sys.argv


def _seconds(duration: str) -> int:
    return sum(int(n) * {"H": 3600, "M": 60, "S": 1}[u] for n, u in re.findall(r"(\d+)([HMS])", duration or ""))


def weak_long_videos(youtube, done: set) -> list:
    channel = youtube.channels().list(part="contentDetails", mine=True).execute()["items"][0]
    uploads = channel["contentDetails"]["relatedPlaylists"]["uploads"]
    ids = [i["contentDetails"]["videoId"] for i in youtube.playlistItems().list(
        part="contentDetails", playlistId=uploads, maxResults=50).execute()["items"]]
    now = datetime.now(timezone.utc)
    weak = []
    for video in youtube.videos().list(part="snippet,statistics,contentDetails,status", id=",".join(ids)).execute()["items"]:
        age = now - datetime.fromisoformat(video["snippet"]["publishedAt"].replace("Z", "+00:00"))
        views = int(video["statistics"].get("viewCount", 0))
        if (video["id"] not in done and video["status"]["privacyStatus"] == "public"
                and _seconds(video["contentDetails"]["duration"]) > 180
                and timedelta(days=MIN_DAYS) <= age <= timedelta(days=MAX_DAYS) and views < WEAK_VIEWS):
            weak.append(video)
    return sorted(weak, key=lambda v: v["snippet"]["publishedAt"])  # oldest first: it has waited longest


def new_title(video: dict) -> str:
    from research import _chat

    demand_file = PROJECT_ROOT / "research" / "demand.json"
    searches = ", ".join(p for p, _ in json.loads(demand_file.read_text(encoding="utf-8"))[:20]) if demand_file.exists() else ""
    s = video["snippet"]
    reply = _chat(f"""This YouTube long video is getting almost no clicks. Write ONE new title for it.
Current title: {s['title']}
What the video covers: {s.get('description', '')[:900]}
Phrases US viewers search for right now in this niche: {searches}

Rules: 40-65 characters; start with the plain words people would search, or a specific benefit or surprising
question for the viewer (e.g. "How to Make People Respect You: 10 Silent Habits", "Being Ignored Hurts Like
a Punch. Here's Why"); it must promise exactly what the video covers, nothing more; a number only if the
video really is a list of that many things; no hype words (insane, secret, ultimate); American English.
Return ONLY JSON: {{"title": "..."}}""")
    match = re.search(r"\{.*\}", reply or "", re.DOTALL)
    return json.loads(match.group(0))["title"].strip() if match else ""


def main() -> None:
    from thumbnail_ai import make as ai_thumbnail
    from youtube import get_authenticated_service, set_thumbnail

    log = json.loads(LOG.read_text(encoding="utf-8")) if LOG.exists() else []
    youtube = get_authenticated_service()
    candidates = weak_long_videos(youtube, {r["id"] for r in log})
    print(f"[+] {len(candidates)} weak long video(s) aged {MIN_DAYS}-{MAX_DAYS} days with under {WEAK_VIEWS} views")
    for video in candidates[:PER_RUN]:
        s = video["snippet"]
        title = new_title(video)
        if not title or title.lower() == s["title"].lower():
            print(f"[-] No better title for {video['id']}")
            continue
        print(f"[+] {video['id']}: '{s['title']}' -> '{title}'")
        if DRY:
            continue
        thumb = PROJECT_ROOT / "channel_art" / "repack" / f"{video['id']}_auto.jpg"
        thumb.parent.mkdir(parents=True, exist_ok=True)
        try:
            ai_thumbnail(title, str(thumb), context=s.get("description", "")[:1500])
        except Exception as err:
            print(f"[-] Thumbnail failed, changing the title only: {err}")
            thumb = None
        body = {"id": video["id"], "snippet": {"title": title[:100], "description": s.get("description", ""),
                                               "categoryId": s["categoryId"], "tags": s.get("tags", [])}}
        if s.get("defaultLanguage"):
            body["snippet"]["defaultLanguage"] = s["defaultLanguage"]
        youtube.videos().update(part="snippet", body=body).execute()
        if thumb:
            set_thumbnail(video["id"], str(thumb))
        log.append({"id": video["id"], "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                    "old_title": s["title"], "new_title": title, "new_thumbnail": bool(thumb),
                    "views_before": int(video["statistics"].get("viewCount", 0))})
        LOG.write_text(json.dumps(log, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"[+] Repackaged https://youtu.be/{video['id']}")


if __name__ == "__main__":
    main()

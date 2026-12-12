"""
Takeoff alerts (vidIQ-style views per hour): every few hours, measure each recent Elite video's views per
hour since the last check. When one is taking off (well above the channel's usual pace), alert the owner's
phone and put a follow-up to it at the front of the topic queue, so the next Short rides the wave.

Snapshots are kept in research/views.json (saved back by the takeoff workflow).

    python Backend/takeoff.py            # check, alert, queue follow-ups
    python Backend/takeoff.py --dry-run  # only print
"""
import json
import os
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from utils import PROJECT_ROOT  # noqa: E402

# --headline checks Headline Tales instead of Elite (its own login and snapshots; alerts only, since its
# Shorts are hand-written or come from the famous-case list rather than a topic queue)
HEADLINE = "--headline" in sys.argv
NAME = "Headline Tales" if HEADLINE else "Elite"
STATE = PROJECT_ROOT / "research" / ("views_headline.json" if HEADLINE else "views.json")
TOPICS = PROJECT_ROOT / "topics.txt"
# Taking off = at least this many views per hour AND several times the channel's usual pace
MIN_VPH = float(os.getenv("TAKEOFF_MIN_VPH", "10"))
FACTOR = float(os.getenv("TAKEOFF_FACTOR", "3"))


def recent_videos(youtube, count: int = 20) -> list:
    channel = youtube.channels().list(part="contentDetails", mine=True).execute()["items"][0]
    uploads = channel["contentDetails"]["relatedPlaylists"]["uploads"]
    items = youtube.playlistItems().list(part="contentDetails", playlistId=uploads, maxResults=count).execute()
    ids = [i["contentDetails"]["videoId"] for i in items.get("items", [])]
    videos = youtube.videos().list(part="snippet,statistics,status", id=",".join(ids)).execute().get("items", [])
    return [v for v in videos if v["status"]["privacyStatus"] == "public"]


def main() -> None:
    from youtube import get_authenticated_service

    dry = "--dry-run" in sys.argv
    if HEADLINE:
        os.environ["YOUTUBE_TOKEN_FILE"] = "youtube-oauth2-headline_tales.json"
    now = datetime.now(timezone.utc)
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {"videos": {}, "alerted": []}
    rates = {}
    for video in recent_videos(get_authenticated_service()):
        vid, views = video["id"], int(video["statistics"].get("viewCount", 0))
        published = datetime.fromisoformat(video["snippet"]["publishedAt"].replace("Z", "+00:00"))
        last = state["videos"].get(vid)
        if last:
            hours = (now - datetime.fromisoformat(last["at"])).total_seconds() / 3600
        else:
            # First sighting: average pace since it was published
            hours, last = (now - published).total_seconds() / 3600, {"views": 0}
        if hours >= 0.5:
            rates[vid] = ((views - last["views"]) / hours, video["snippet"]["title"], views, published)
        state["videos"][vid] = {"at": now.isoformat(timespec="minutes"), "views": views,
                                "title": video["snippet"]["title"][:100]}

    usual = statistics.median([r[0] for r in rates.values()] or [0])
    print(f"[*] Usual pace: {usual:.1f} views/hour across {len(rates)} recent videos")
    for vid, (vph, title, views, published) in sorted(rates.items(), key=lambda x: -x[1][0]):
        # Only new videos (under 7 days) count as taking off
        fresh = (now - published).days < 7
        hot = fresh and vph >= MIN_VPH and vph >= FACTOR * max(usual, 1)
        print(f"    {vph:7.1f}/h  {views:>7,} views  {'TAKING OFF  ' if hot else ''}{title[:70]}")
        if not hot or vid in state["alerted"]:
            continue
        state["alerted"].append(vid)
        if dry:
            continue
        from notify import notify

        notify(f"🚀 {NAME} video taking off",
               f"{title}\n{vph:.0f} views/hour ({views:,} total)."
               + ("" if HEADLINE else " A follow-up is now first in the queue."),
               f"https://youtu.be/{vid}")
        if HEADLINE:
            continue
        # The next Short goes deeper on the same idea while it's hot
        clean = title.replace("#shorts", "").strip()
        follow = (f"A follow-up to our Short '{clean}', which is taking off: go deeper on the same idea with "
                  f"new points, grounded in a different real study, book or person; open by naming the idea "
                  f"so the viewer knows it's the sequel")
        topics = TOPICS.read_text(encoding="utf-8") if TOPICS.exists() else ""
        if clean not in topics:
            TOPICS.write_text(follow + "\n" + topics, encoding="utf-8")
            print(f"[+] Follow-up queued first: {clean}")

    # Keep the file small: only videos seen recently
    state["videos"] = dict(list(state["videos"].items())[-60:])
    state["alerted"] = state["alerted"][-60:]
    if not dry:
        STATE.parent.mkdir(exist_ok=True)
        STATE.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()

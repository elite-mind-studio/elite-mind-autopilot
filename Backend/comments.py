"""
Comment replies (the yt-comment skill's playbook, automated): on our videos from the last 7 days, sort
new comments into questions, corrections, praise and bait, then reply in the channel's voice. Questions
are answered, correct corrections are thanked, a few praise comments get a specific reply, bait is never
answered. Replies are under 30 words, never promise a video, never invent a fact, no emoji.

Each reply costs 50 of the 10,000 daily quota units both channels share, so a run posts at most
MAX_REPLIES. Already-handled comments are remembered in research/comments_<channel>.json.

    python Backend/comments.py               # Elite Mind
    python Backend/comments.py --headline    # Headline Tales
    python Backend/comments.py --dry-run     # print the replies, post nothing
"""
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from utils import PROJECT_ROOT  # noqa: E402

HEADLINE = "--headline" in sys.argv
DRY = "--dry-run" in sys.argv
STATE = PROJECT_ROOT / "research" / ("comments_headline.json" if HEADLINE else "comments_elite.json")
MAX_REPLIES = int(os.getenv("COMMENT_MAX_REPLIES", "5"))
VOICE = (
    "Headline Tales: calm, curious storyteller of real cases (heists, cons, plane emergencies, mysteries)"
    if HEADLINE else
    "Elite Mind Decoder: calm, confident psychology channel; practical, respectful, grounded in real studies"
)


def main() -> None:
    from research import _chat
    from youtube import get_authenticated_service

    if HEADLINE:
        os.environ["YOUTUBE_TOKEN_FILE"] = "youtube-oauth2-headline_tales.json"
    youtube = get_authenticated_service()
    me = youtube.channels().list(part="id,contentDetails", mine=True).execute()["items"][0]
    uploads = me["contentDetails"]["relatedPlaylists"]["uploads"]
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {"handled": []}
    handled = set(state["handled"])

    items = youtube.playlistItems().list(part="contentDetails,snippet", playlistId=uploads, maxResults=15).execute()
    since = datetime.now(timezone.utc) - timedelta(days=7)
    new = []
    for item in items.get("items", []):
        published = item["contentDetails"].get("videoPublishedAt") or item["snippet"]["publishedAt"]
        if datetime.fromisoformat(published.replace("Z", "+00:00")) < since:
            continue
        vid, title = item["contentDetails"]["videoId"], item["snippet"]["title"]
        try:
            threads = youtube.commentThreads().list(part="snippet,replies", videoId=vid, maxResults=50,
                                                    order="time", textFormat="plainText").execute()
        except Exception:
            continue  # comments off, or a premiere not live yet
        for thread in threads.get("items", []):
            top = thread["snippet"]["topLevelComment"]["snippet"]
            author = top.get("authorChannelId", {}).get("value")
            replied = any(r["snippet"].get("authorChannelId", {}).get("value") == me["id"]
                          for r in thread.get("replies", {}).get("comments", []))
            if thread["id"] in handled or author == me["id"] or replied:
                continue
            new.append({"id": thread["id"], "video": title, "text": top["textDisplay"][:500]})
    if not new:
        print("[*] No new comments to answer")
        return

    listing = "\n".join(f'[{i}] on "{c["video"]}": {c["text"]}' for i, c in enumerate(new[:40]))
    reply = _chat(f"""You manage the comment section for the YouTube channel {VOICE}.
Sort each comment into: question, correction, praise or bait (insults, spam, arguments, trolling, self-promotion).
Then write replies, following these rules exactly:
- Questions: answer in the first sentence. Corrections: if the viewer is plausibly right, say so plainly and
  thank them; never argue a fact you cannot check. Praise: reply to at most 3, each with something specific
  from their comment (never a generic "thank you!"). Bait: no reply.
- Under 30 words, plain and warm, no emoji, no hashtags, no links.
- Never invent a number, study or fact; never promise a future video; never ask them to subscribe.
- At most one question back, only when it is real.

Comments:
{listing}

Return ONLY JSON: {{"replies": [{{"index": 0, "kind": "question|correction|praise|bait", "reply": "..."}}]}}
(use an empty reply for bait).""")
    try:
        decisions = json.loads(re.search(r"\{.*\}", reply, re.DOTALL).group(0))["replies"]
    except (AttributeError, KeyError, json.JSONDecodeError):
        print("[-] Could not read the reply plan")
        return

    order = {"question": 0, "correction": 1, "praise": 2}
    posted = 0
    for d in sorted(decisions, key=lambda d: order.get(d.get("kind"), 9)):
        idx = d.get("index")
        if not isinstance(idx, int) or not 0 <= idx < len(new):
            continue
        comment = new[idx]
        handled.add(comment["id"])  # bait and skipped ones are not looked at again either
        text = str(d.get("reply", "")).strip()
        if d.get("kind") == "bait" or not text or posted >= MAX_REPLIES:
            continue
        text = " ".join(text.split()[:35])
        print(f"[{d.get('kind')}] {comment['text'][:80]!r}\n   -> {text}")
        if not DRY:
            youtube.comments().insert(part="snippet", body={"snippet": {"parentId": comment["id"],
                                                                        "textOriginal": text}}).execute()
        posted += 1
    print(f"[+] {posted} replies {'drafted' if DRY else 'posted'}")
    if not DRY:
        state["handled"] = list(handled)[-500:]
        STATE.parent.mkdir(exist_ok=True)
        STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()

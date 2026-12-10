"""
Daily documentary from the news, for Headline Tales: pick today's biggest
advertiser-friendly world story from public RSS feeds, read the articles,
write a long script and a Short using only those facts, fact-check them, and
save script files that `channel.py publish` turns into videos.

Nothing is posted from here; a failed fact check raises, so nothing is posted.

Usage:
    python Backend/news.py          # writes channels/headline_tales/scripts/auto/<date>_<slug>_{long,short}.txt
"""

import json
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import List, Optional

import requests

from gpt import HOOK_OPENERS

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "channels" / "headline_tales" / "scripts" / "auto"
POSTED = ROOT / "channels" / "headline_tales" / "posted.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (HeadlineTales documentary research; +https://youtube.com/@headlinetales)"}
FEEDS = {
    "BBC World": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "BBC Business": "https://feeds.bbci.co.uk/news/business/rss.xml",
    "BBC Technology": "https://feeds.bbci.co.uk/news/technology/rss.xml",
    "Al Jazeera": "https://www.aljazeera.com/xml/rss/all.xml",
    "The Guardian World": "https://www.theguardian.com/world/rss",
    "NPR World": "https://feeds.npr.org/1004/rss.xml",
    "DW": "https://rss.dw.com/rdf/rss-en-world",
    "CNBC World": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100727362",
    # US stories: most of the audience is American, and the best Short so far was a US event
    "NPR National": "https://feeds.npr.org/1003/rss.xml",
    "CBS News US": "https://www.cbsnews.com/latest/rss/us",
    "ABC News US": "https://abcnews.go.com/abcnews/usheadlines",
    "NBC News": "https://feeds.nbcnews.com/nbcnews/public/news",
}
# Groq free tier: ~8K tokens per minute, counting the reserved reply length too.
# ~1800 source words (~2.5K tokens) + instructions + a 3.5K reply fits in one minute.
MAX_SOURCE_WORDS = 1500  # with the reply cap, stays inside the free 8,000 tokens-per-minute budget
REPLY_TOKENS = "4500"  # a full documentary plus its Short in one JSON reply (3,500 cut some off)
CALL_GAP_SECONDS = 62


_last_call = 0.0


def chat(prompt: str) -> str:
    """Hosted text model with patience for free-tier rate limits."""
    import os
    from gpt import hosted_chat

    os.environ["GROQ_MAX_TOKENS"] = REPLY_TOKENS
    global _last_call
    wait = CALL_GAP_SECONDS - (time.time() - _last_call)
    if wait > 0:  # one big request per minute keeps us inside the free per-minute budget
        time.sleep(wait)
    for attempt in range(6):
        try:
            _last_call = time.time()
            return hosted_chat(prompt)
        except Exception as err:
            if attempt == 5:
                raise
            print(f"[-] Text model busy ({str(err)[:220]}), retrying in 65s", flush=True)
            time.sleep(65)


def chat_json(prompt: str):
    for attempt in range(4):
        reply = chat(prompt if attempt == 0 else prompt + "\nReturn strictly valid JSON only.")
        match = re.search(r"[\[{].*[\]}]", reply or "", re.DOTALL)
        if not match:
            continue
        text = re.sub(r",\s*([\]}])", r"\1", match.group(0)).replace("“", '"').replace("”", '"')
        try:
            return json.loads(text, strict=False)  # scripts contain raw line breaks
        except json.JSONDecodeError:
            continue
    raise RuntimeError("Text model did not return valid JSON")


def headlines() -> List[dict]:
    items = []
    for source, url in FEEDS.items():
        try:
            root = ET.fromstring(requests.get(url, headers=HEADERS, timeout=20).content)
        except Exception as err:
            print(f"[-] {source} feed failed: {err}", flush=True)
            continue
        for item in root.iter():
            if not item.tag.endswith("item"):
                continue
            get = lambda name: next((c.text or "" for c in item if c.tag.endswith(name)), "").strip()
            title, link = get("title"), get("link")
            if title and link:
                items.append({"source": source, "title": title, "link": link,
                              "summary": re.sub(r"<[^>]+>", "", get("description"))[:300]})
    return items


class _Paragraphs(HTMLParser):
    """Collects the text of <p> elements (article bodies), skipping scripts and menus."""

    def __init__(self):
        super().__init__()
        self.parts, self._in_p, self._skip = [], False, 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "nav", "footer", "aside"):
            self._skip += 1
        elif tag == "p":
            self._in_p = True
            self.parts.append("")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "nav", "footer", "aside"):
            self._skip = max(0, self._skip - 1)
        elif tag == "p":
            self._in_p = False

    def handle_data(self, data):
        if self._in_p and not self._skip and self.parts:
            self.parts[-1] += data


def article_text(url: str) -> str:
    try:
        parser = _Paragraphs()
        parser.feed(requests.get(url, headers=HEADERS, timeout=25).text)
        paragraphs = [re.sub(r"\s+", " ", p).strip() for p in parser.parts]
        return "\n".join(p for p in paragraphs if len(p.split()) >= 8)
    except Exception:
        return ""


def wikipedia(query: str) -> Optional[dict]:
    try:
        api = "https://en.wikipedia.org/w/api.php"
        hits = requests.get(api, params={"action": "query", "list": "search", "srsearch": query, "format": "json", "srlimit": 1},
                            headers=HEADERS, timeout=20).json()["query"]["search"]
        if not hits:
            return None
        title = hits[0]["title"]
        pages = requests.get(api, params={"action": "query", "prop": "extracts", "explaintext": 1, "titles": title, "format": "json"},
                             headers=HEADERS, timeout=20).json()["query"]["pages"]
        text = next(iter(pages.values())).get("extract", "")
        return {"source": f"Wikipedia, {title}", "link": f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}", "text": text}
    except Exception:
        return None


def recent_topics() -> List[str]:
    topics = []
    for path in sorted(list(SCRIPTS_DIR.glob("*_long.txt")) + list(SCRIPTS_DIR.glob("*_news.txt")))[-40:]:
        match = re.search(r"^SUBJECT: (.+)$", path.read_text(encoding="utf-8"), re.M)
        if match:
            topics.append(match.group(1))
    if POSTED.exists():
        topics += [v.get("title", "") for v in json.loads(POSTED.read_text(encoding="utf-8")).values()]
    return topics


# What made the best Short so far ("This Jet Fell 5 Miles in One Minute. Investigators Found a Clue"):
# a fresh American event, one staggering number, and an open question investigators are working on
# Headline Tales = real mysteries and true crime, one every day (the channel's winners were all of this kind)
SHORT_CRITERIA = """- is a REAL MYSTERY, CRIME, HEIST, FRAUD, DISAPPEARANCE, ACCIDENT INVESTIGATION or SURVIVAL story;
  NOT general politics, economics, diplomacy or business news;
- happened in the last 48 hours, preferably in the United States (most viewers are American);
- has ONE staggering, concrete number or fact that makes people stop scrolling (a fall, a speed, a sum, a distance);
- has an open question that investigators, scientists or police are working on (a cause, a clue, a missing piece);
- good examples: a plane or train accident under investigation, a heist or fraud, a rescue, a strange discovery,
  a missing person found, a con exposed, a mystery solved;"""
LONG_CRITERIA = """- is a REAL MYSTERY, CRIME, HEIST, FRAUD, DISAPPEARANCE, ACCIDENT INVESTIGATION or SURVIVAL story in the news,
  NOT general politics, economics, diplomacy or business news;
- has enough concrete facts and numbers for an 8-minute documentary (who, what happened, the clues, what is next);"""
NO_REPEAT_LONG = """- is not a near-repeat of these recent topics, UNLESS today's headlines bring a genuinely NEW development
  in one of them (an investigation report, an arrest, a deal, a new record): then choose it as a follow-up,
  say "FOLLOW-UP:" at the start of the angle, and describe what is new:"""
NO_REPEAT_SHORT = """- is a NEW topic: never one of these recent topics, not even as a follow-up (viewers have seen them):"""
US_SOURCES = ("NPR National", "CBS News US", "ABC News US", "NBC News")


def pick_story(items: List[dict], for_short: bool = False, exclude: Optional[List[str]] = None) -> dict:
    listing = "\n".join(f"{i}. [{it['source']}] {it['title']} - {it['summary'][:140]}" for i, it in enumerate(items[:150]))
    done = "\n".join(f"- {t}" for t in recent_topics() + list(exclude or [])) or "- (none yet)"
    return chat_json(f"""
You choose today's story for "Headline Tales", a YouTube channel of real mysteries and true crime:
short, neutral, well-sourced stories, one every day. Pick ONE story from today's headlines.

Choose a story that:
{SHORT_CRITERIA if for_short else LONG_CRITERIA}
- is advertiser-friendly: NOT mainly about mass deaths, terrorism, sexual violence, child harm or graphic crime;
- is NOT about elections, campaigns, candidates or partisan politics (strict YouTube election rules);
{NO_REPEAT_SHORT if for_short else NO_REPEAT_LONG}
{done}

Headlines:
{listing}

Return ONLY JSON: {{"subject": "short documentary subject", "angle": "one sentence: the story to tell",
"items": [indices of 3-6 headlines about this same story], "wiki_query": "Wikipedia search for background"}}
""")


def gather(story: dict, items: List[dict]) -> List[dict]:
    sources = []
    for i in story.get("items", [])[:6]:
        if 0 <= i < len(items):
            text = article_text(items[i]["link"])
            if len(text.split()) > 120:
                sources.append({"source": items[i]["source"], "title": items[i]["title"], "link": items[i]["link"], "text": text})
    wiki = wikipedia(story.get("wiki_query") or story["subject"])
    if wiki and len(wiki["text"].split()) > 120:
        sources.append({**wiki, "title": wiki["source"]})
    # Share the word budget fairly between sources
    budget = MAX_SOURCE_WORDS // max(1, len(sources))
    for s in sources:
        s["text"] = " ".join(s["text"].split()[:budget])
    return sources


def _sources_block(sources: List[dict]) -> str:
    return "\n\n".join(f"[S{i + 1}] {s['source']}: {s['title']}\n{s['text']}" for i, s in enumerate(sources))


def write_scripts(story: dict, sources: List[dict]) -> dict:
    return chat_json(f"""
You write for "Headline Tales": neutral, gripping YouTube documentaries about current events.
Subject: {story['subject']}. Angle: {story['angle']}
{"This is a FOLLOW-UP to a story we covered before: open with 'Remember the ...? Here is what happened next.' and focus on what is new." if "FOLLOW-UP" in story.get("angle", "") else ""}

STRICT RULES:
- Use ONLY facts stated in the SOURCES below. No outside facts, no guesses, no invented numbers, quotes or names.
- Attribute claims ("according to ...", "officials said") when sources do. Neutral tone, never take sides.
- Make viewers FEEL the story, using only sourced facts: open with the most gripping fact and what it means
  for ordinary people; include one human moment from the sources (workers, families, passengers, sailors);
  add a mini-cliffhanger halfway ("But that was only the beginning."); short, vivid sentences. Never invent
  emotions, quotes or details that are not in the sources, and never sensationalise deaths.
- Numbers are written in words for narration (e.g. "two hundred and forty-six").
- No graphic descriptions of violence.

LONG script: 1000-1150 words, 11-13 paragraphs separated by blank lines. Paragraph 1 is a hook (the most
striking fact), then context/history, what happened, impact on ordinary people, the latest, what could happen
next, and a closing paragraph asking viewers to subscribe and to tell us in the comments which story
in the news we should explain next, and to subscribe because we explain one big story every single day.

SHORT script: 80-100 words (about 50-60 seconds), 5-6 short paragraphs. Start directly with the action ("X did Y, and ..."),
each sentence a consequence of the last, then end with: "This is the story of <subject>. For the full
documentary, like, subscribe, and check the description for the full video. Which story should we explain next? Tell us in the comments."

GRAPHICS for the long video: 2-4 animated cards placed on long-script paragraphs (0-based index), using
only numbers from the sources:
- {{"type": "title", "kicker": "HEADLINE TALES", "title": "...", "counter": {{"label": "...", "to": NUMBER}}, "stamp": "ONE WORD"}} (counter and stamp optional; use on paragraph 0)
- {{"type": "stat", "value": NUMBER, "prefix": "", "suffix": "", "caption": "short caption", "sub": "short source note"}}
- {{"type": "chart", "title": "...", "sub": "UNITS", "prefix": "", "suffix": "", "points": [["LABEL", NUMBER], ...]}} (only with 3+ real data points)

SOURCES:
{_sources_block(sources)}

Return ONLY JSON:
{{"long_title": "YouTube title, max 90 chars, curiosity + clarity", "short_title": "YouTube Shorts title, max 80 chars",
"title_bar": "2-4 WORD HOOK", "thumb_word": "ONE OR TWO WORDS", "description": "2-3 sentence description",
"tags": "comma separated tags", "long_script": "...", "short_script": "...",
"graphics": [{{"paragraph": 0, "card": {{...}}}}]}}
""")


def write_short_only(story: dict, sources: List[dict]) -> dict:
    return chat_json(f"""
You write for "Headline Tales": neutral, gripping YouTube Shorts that summarise today's news.
Subject: {story['subject']}. Angle: {story['angle']}
{"This is a FOLLOW-UP to a story we covered before: open with 'Remember the ...? Here is what happened next.' and focus on what is new." if "FOLLOW-UP" in story.get("angle", "") else ""}

STRICT RULES:
- Use ONLY facts stated in the SOURCES below. No outside facts, no guesses, no invented numbers, quotes or names.
- Neutral tone, never take sides; attribute claims when the sources do. Numbers written in words.
- American English for a mostly US audience: American spelling, dollars, miles and feet.
- Make it emotional but true: lead with the most gripping fact, show what it means for real people, and keep
  tension rising sentence by sentence. Never invent details, and never sensationalise deaths.
- 80-100 words (about 50-60 seconds), 5-6 short paragraphs. Start directly with the action ("X did Y, and ..."), each sentence a
  consequence of the last, the most surprising fact early. End with exactly:
  "Which story should we explain next? Tell us in the comments, and subscribe for one big story every day."

SOURCES:
{_sources_block(sources)}

- Paragraph 1 is ONLY two sentences: a short opener of 3-7 words, then the most staggering true fact.
  {HOOK_OPENERS}
- Name the case, person or place from the title in the first two sentences, so the viewer instantly knows
  this is the story the title promised; no slow scene-setting before the payoff.
- That fact sentence opens a question, like
  "This private jet fell about five miles in one minute. And investigators may have found a clue to why."
- short_title follows the same pattern: the staggering fact, then the open question or clue, e.g.
  "This Jet Fell 5 Miles in One Minute. Investigators Found a Clue". Digits for numbers, never a false promise.

Return ONLY JSON: {{"short_title": "YouTube Shorts title, max 80 chars", "title_bar": "2-4 WORD HOOK",
"description": "1-2 sentence description", "tags": "comma separated tags", "short_script": "..."}}
""")


def fact_check(text: str, sources: List[dict]) -> List[str]:
    """Claims in `text` that the sources do not support (empty list = all supported)."""
    result = chat_json(f"""
Fact-check this narration against the SOURCES. List every factual claim (numbers, dates, names, events,
quotes) that is NOT supported by the sources. Opinions, transitions and calls to subscribe are fine.

NARRATION:
{text}

SOURCES:
{_sources_block(sources)}

Return ONLY JSON: {{"unsupported": ["exact sentence from the narration", ...]}}
""")
    return [s for s in result.get("unsupported", []) if s.strip()]


def remove_sentences(text: str, sentences: List[str]) -> str:
    for sentence in sentences:
        text = text.replace(sentence.strip(), "")
    return re.sub(r"[ \t]{2,}", " ", re.sub(r"\n{3,}", "\n\n", text)).strip()


def _checked(text: str, sources: List[dict], label: str, rounds: int = 3) -> str:
    """Remove unsupported sentences; the last round only verifies, so what is posted passed a clean check."""
    for round_ in range(rounds):
        bad = fact_check(text, sources)
        if not bad:
            return text
        if round_ == rounds - 1:
            break
        print(f"[-] {label}: removing {len(bad)} unsupported claim(s): {bad}", flush=True)
        text = remove_sentences(text, bad)
    raise RuntimeError(f"{label} still has unsupported claims after fact-check; not posting")


ASK_NEXT = "Which story should we explain next? Tell us in the comments."


def _with_ending(text: str, ending: str) -> str:
    """Every Headline Tales video ends by asking what to explain next (comments = topic ideas)."""
    text = text.strip()
    if "explain next" not in text.lower():
        text = f"{text}\n\n{ending}"
    return text


def _slug(subject: str) -> str:
    return f"{date.today().isoformat()}_" + re.sub(r"[^a-z0-9]+", "_", subject.lower()).strip("_")[:40]


def prepare_short() -> Path:
    """A standalone news Short on another of today's big stories (no long video)."""
    items = headlines()
    if len(items) < 10:
        raise RuntimeError(f"Only {len(items)} headlines fetched")
    # US stories first, so the picker sees them within its list
    items = sorted(items, key=lambda it: it["source"] not in US_SOURCES)
    recent, rejected = recent_topics(), []
    for _ in range(3):
        story = pick_story(items, for_short=True, exclude=rejected)
        repeat = too_similar(f"{story['subject']} {story.get('angle', '')}", recent + rejected)
        if not repeat:
            break
        print(f"[-] Picked a repeat ({story['subject']!r} ~ {repeat!r}); picking again", flush=True)
        rejected.append(story["subject"])
    else:
        raise RuntimeError("Only repeats of recent stories today; not posting a news Short")
    print(f"[+] Short story: {story['subject']} - {story['angle']}", flush=True)
    sources = gather(story, items)
    if len(sources) < 2:
        raise RuntimeError("Not enough readable sources for this story")
    draft = write_short_only(story, sources)
    draft["short_script"] = _with_ending(
        _checked(draft["short_script"], sources, "news short"),
        ASK_NEXT + " And subscribe for one big story every day.",
    )
    if len(draft["short_script"].split()) < 98:  # ~45 s including the ~20-word ending; shorter Shorts flopped
        raise RuntimeError("Short too short after fact-check; not posting")
    SCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
    path = SCRIPTS_DIR / f"{_slug(story['subject'])}_news.txt"
    source_lines = "\n".join(f"SOURCE: {s['source']} - {s['link']}" for s in sources)
    path.write_text(
        f"FORMAT: short\nSUBJECT: {story['subject']}\nTITLE: {draft.get('title_bar', story['subject'])}\n"
        f"YT_TITLE: {draft['short_title']}\nTAGS: {draft.get('tags', '')}\nDESCRIPTION: {draft.get('description', '')}\n"
        f"{source_lines}\n\n" + draft["short_script"].strip() + "\n",
        encoding="utf-8",
    )
    print(f"[+] Script: {path.name}", flush=True)
    return path


CASES = ROOT / "channels" / "headline_tales" / "cases.txt"
CASES_USED = ROOT / "channels" / "headline_tales" / "cases_used.txt"
STOPWORDS = set("""the a an and or of to in on at for with from by is was were are be been this that these those it its
his her their they them he she who what when where why how after before over into out about than then just more most
new news story says said could would will can may might what's whats""".split())


def _keywords(text: str) -> set:
    words = re.findall(r"[a-z0-9$]+", text.lower())
    # crude stemming so "hack", "hacked" and "hacking" count as the same word
    return {re.sub(r"(ing|ed|es|s)$", "", w) for w in words if len(w) > 2 and w not in STOPWORDS}


def too_similar(subject: str, topics: List[str]) -> Optional[str]:
    """The recent topic this subject repeats (shares most of its key words), if any.
    The picker is told not to repeat topics, but it did (one FBI hack story went out 7 times)."""
    mine = _keywords(subject)
    for topic in topics:
        theirs = _keywords(topic)
        shared = mine & theirs
        if len(shared) >= 2 and len(shared) / max(1, min(len(mine), len(theirs))) >= 0.4:
            return topic
    return None


def write_case_short(case: str, sources: List[dict]) -> dict:
    return chat_json(f"""
You write for "Headline Tales": gripping, neutral YouTube Shorts about famous real mysteries, heists, cons and
escapes. Today's case: {case}

STRICT RULES:
- Use ONLY facts stated in the SOURCES below. No outside facts, no guesses, no invented numbers, quotes or names.
- Neutral tone; when the source says something is disputed or unknown, say so. Numbers written in words.
- American English for a mostly US audience: American spelling, dollars, miles and feet.
- Tell it as a story (the channel's winners were 1-1.5 minute stories, not quick fact lists): the most astonishing
  true fact first, then set the scene with concrete details (who, where, what they saw), let the tension build
  step by step, each sentence pulling the viewer to the next, and save the twist or open question for the end.
  Never sensationalise deaths.
- Family-friendly for advertisers: leave out nudity, crude or sexual details, gore and slurs, even if the source has them.
- 150-190 words before the ending line (about 70-85 seconds): 7-9 short paragraphs separated by blank lines,
  each one to three short sentences. End with exactly:
  "Which story should we explain next? Tell us in the comments, and subscribe for one big story every day."

SOURCES:
{_sources_block(sources)}

- Paragraph 1 is ONLY two sentences: a short opener of 3-7 words, then the most staggering true fact.
  {HOOK_OPENERS}
- Name the case, person or place from the title in the first two sentences, so the viewer instantly knows
  this is the story the title promised; no slow scene-setting before the payoff.
- short_title: a story title about a person or a moment, like the channel's best ones: "The Window Blew Out at
  17,000 Feet. The Captain Went With It", "The Real 'Catch Me If You Can' Conman Was Lying About Almost Everything",
  "The Sandwich That Solved a $100 Million Heist". Do NOT use the "X... And Y" pattern (it was overused and flopped).
  Digits for numbers, never a false promise.

Return ONLY JSON: {{"short_title": "YouTube Shorts title, max 80 chars", "title_bar": "2-4 WORD HOOK",
"description": "1-2 sentence description", "tags": "comma separated tags", "short_script": "..."}}
""")


# Sentences with these words are dropped from Shorts (advertisers; the model ignores the rule sometimes)
CRUDE = re.compile(r"\b(buttocks?|butt|naked|nude|nudity|sex|sexual|spank\w*|genital\w*|porn\w*|stripper|orgy)\b", re.I)


def _family_friendly(text: str) -> str:
    """Drop crude sentences and the empty paragraphs any removal leaves behind."""
    paragraphs = []
    for para in re.split(r"\n\s*\n", text):
        sentences = [s for s in re.split(r"(?<=[.!?])\s+", para.strip()) if s and not CRUDE.search(s)]
        if sentences:
            paragraphs.append(" ".join(sentences))
    return "\n\n".join(paragraphs)


def _shortened(text: str, limit: int = 200) -> str:
    """Models overshoot word counts: ask once for a tighter version (same facts only) when it runs long."""
    body = text.split("Which story should we explain next")[0].strip()
    if len(body.split()) <= limit:
        return text
    reply = chat(f"""Shorten this YouTube Short narration to 160-185 words. Keep the first two sentences' hook,
the story's build-up, the twist and the ending question. Use ONLY facts already in it; add nothing new. 7-9 short
paragraphs separated by blank lines. Return only the narration.

{body}""").strip()
    print(f"[*] Shortened the Short from {len(body.split())} to {len(reply.split())} words", flush=True)
    return reply if 140 <= len(reply.split()) < len(body.split()) else text


def prepare_case_short() -> Optional[Path]:
    """A Short on the next famous case in cases.txt (Wikipedia as the source). None if none are left."""
    if not CASES.exists():
        return None
    lines = CASES.read_text(encoding="utf-8").splitlines()
    cases = [l for l in lines if l.strip() and not l.startswith("#")]
    recent = recent_topics()
    for line in cases:
        subject, _, wiki_title = line.partition("|| wiki:")
        subject, wiki_title = subject.strip(), wiki_title.strip() or subject.strip()
        # whatever happens, this case is used up (a failed source should not block the list)
        lines.remove(line)
        CASES.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with CASES_USED.open("a", encoding="utf-8") as used:
            used.write(line + "\n")
        repeat = too_similar(subject, recent)
        if repeat:
            print(f"[-] Skipping case {subject!r}: too close to {repeat!r}", flush=True)
            continue
        wiki = wikipedia(wiki_title)
        if not wiki or len(wiki["text"].split()) < 300:
            print(f"[-] Skipping case {subject!r}: no usable Wikipedia article", flush=True)
            continue
        print(f"[+] Case Short: {subject}", flush=True)
        sources = [{**wiki, "title": wiki["source"], "text": " ".join(wiki["text"].split()[:MAX_SOURCE_WORDS])}]
        draft = write_case_short(subject, sources)
        draft["short_script"] = _family_friendly(_shortened(_family_friendly(draft["short_script"])))
        draft["short_script"] = _with_ending(
            _checked(draft["short_script"], sources, "case short"),
            ASK_NEXT + " And subscribe for one big story every day.",
        )
        draft["short_script"] = _family_friendly(draft["short_script"])
        if len(draft["short_script"].split()) < 150:  # ~65 s with the ending; the 40-second case Shorts got 0-30 views
            print(f"[-] Case {subject!r} too short after the fact-check; trying the next", flush=True)
            continue
        SCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
        path = SCRIPTS_DIR / f"{_slug(subject)}_news.txt"
        path.write_text(
            f"FORMAT: short\nSUBJECT: {subject}\nTITLE: {draft.get('title_bar', subject)}\n"
            f"YT_TITLE: {draft['short_title']}\nTAGS: {draft.get('tags', '')}\nDESCRIPTION: {draft.get('description', '')}\n"
            f"SOURCE: {wiki['source']} - {wiki['link']}\n\n" + draft["short_script"].strip() + "\n",
            encoding="utf-8",
        )
        print(f"[+] Script: {path.name}", flush=True)
        return path
    return None


def prepare() -> tuple:
    items = headlines()
    if len(items) < 10:
        raise RuntimeError(f"Only {len(items)} headlines fetched")
    story = pick_story(items)
    print(f"[+] Story: {story['subject']} - {story['angle']}", flush=True)
    sources = gather(story, items)
    if len(sources) < 2:
        raise RuntimeError("Not enough readable sources for this story")
    print(f"[+] Sources: {', '.join(s['source'] for s in sources)}", flush=True)

    draft = write_scripts(story, sources)
    for key in ("long_script", "short_script"):
        draft[key] = _with_ending(_checked(draft[key], sources, key, rounds=4), ASK_NEXT)
    # The documentary's description has a one-tap subscribe link (clickable on long videos)
    if os.getenv("YOUTUBE_SUBSCRIBE_LINK", "").strip() and "link in the description" not in draft["long_script"]:
        draft["long_script"] = draft["long_script"].rstrip() + " Tap the subscribe link in the description, so you never miss a story."

    if len(draft["long_script"].split()) < 700:
        raise RuntimeError("Long script too short after fact-check; not posting")

    SCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
    slug = f"{date.today().isoformat()}_" + re.sub(r"[^a-z0-9]+", "_", story["subject"].lower()).strip("_")[:40]
    source_lines = "\n".join(f"SOURCE: {s['source']} - {s['link']}" for s in sources)
    long_path = SCRIPTS_DIR / f"{slug}_long.txt"
    long_path.write_text(
        f"FORMAT: long\nSUBJECT: {story['subject']}\nTITLE: {draft['long_title']}\nYT_TITLE: {draft['long_title']}\n"
        f"THUMB_WORD: {draft.get('thumb_word', 'THE STORY')}\nTAGS: {draft.get('tags', '')}\n"
        f"DESCRIPTION: {draft.get('description', '')}\n{source_lines}\n"
        + "".join(f"GRAPHIC: {g['paragraph']} | {json.dumps(g['card'])}\n" for g in draft.get("graphics", []))
        + "\n" + draft["long_script"].strip() + "\n",
        encoding="utf-8",
    )
    short_path = SCRIPTS_DIR / f"{slug}_short.txt"
    short_path.write_text(
        f"FORMAT: short\nSUBJECT: {story['subject']}\nTITLE: {draft.get('title_bar', story['subject'])}\n"
        f"YT_TITLE: {draft['short_title']}\nTAGS: {draft.get('tags', '')}\nDESCRIPTION: {draft.get('description', '')}\n"
        f"{source_lines}\n\n" + draft["short_script"].strip() + "\n",
        encoding="utf-8",
    )
    print(f"[+] Scripts: {long_path.name}, {short_path.name}", flush=True)
    return long_path, short_path


if __name__ == "__main__":
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    load_dotenv(ROOT / "channels" / "headline_tales.env", override=True)
    prepare()

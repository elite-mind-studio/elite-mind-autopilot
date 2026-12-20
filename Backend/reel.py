"""
Animated reels and "What if YOU..." episodes, made with the private reel kit (REEL_KIT, the adapted
dark-history-reel skill: elite-mind-studio/reel-kit) and posted through channel.py.

  reel    a 60-100 s vertical Short: a strange TRUE event, fact-checked against Wikipedia, fully narrated.
  whatif  a 12-15 min horizontal long video in the second person ("What if you could read minds?"), the
          TOI format (owner's pick, Dec 14 2026), told in chapters, fully narrated.

Pictures: free Cloudflare for reels; free Kaggle GPU in one batch for episodes (about 100+ pictures), then
Cloudflare for any gaps. OpenAI is used for text and thumbnails only, never for video pictures (owner's rule).
Narrator: Brian on Elite; Headline rotates 8 Microsoft neural voices (free), see HEADLINE_VOICES.

    python Backend/reel.py elite_reel reel [--topic "..."] [--publish-at 2026-12-15T20:00:00Z] [--no-upload]
    python Backend/reel.py elite_whatif whatif
    python Backend/reel.py headline_tales reel
    python Backend/reel.py headline_tales whatif

Ideas come from channels/<profile>/reel_topics.txt or whatif_topics.txt (first line; used lines move to
*_used.txt). A reel line can name its Wikipedia article: "<event> || wiki: <title>".
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from utils import ENV_FILE, PROJECT_ROOT  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ENV_FILE)  # keys for Kaggle (HF_TOKEN, KAGGLE_*), the writer and the uploads

KIT = Path(os.getenv("REEL_KIT", str(PROJECT_ROOT / "reel-kit"))).resolve()
if not (KIT / "scripts" / "build.py").exists():
    KIT = (PROJECT_ROOT.parent / "reel-kit").resolve()
STYLE = json.loads((KIT / "plan.example.json").read_text(encoding="utf-8"))["style"] if KIT.exists() else ""
VOICE = {"provider": "edge", "name": os.getenv("REEL_VOICE", "en-US-BrianNeural"), "rate": "-3%"}
# Headline rotates narrators video to video (men and women, US and UK) instead of one voice for everything
HEADLINE_VOICES = ["en-US-AndrewNeural", "en-US-AvaNeural", "en-GB-RyanNeural", "en-US-EmmaNeural",
                   "en-US-ChristopherNeural", "en-GB-SoniaNeural", "en-US-BrianNeural", "en-US-AriaNeural"]


def pick_voice(kind: str, channel: str) -> dict:
    if channel != "headline" or os.getenv("REEL_VOICE"):
        return VOICE
    # Moves on one voice per day, and fact and build Shorts on the same day sit half the list apart
    i = datetime.utcnow().toordinal() + (len(HEADLINE_VOICES) // 2 if kind == "build" else 0)
    return {**VOICE, "name": HEADLINE_VOICES[i % len(HEADLINE_VOICES)]}
ACCENT = {"elite": "#F2B33D", "headline": "#F0563A"}


def log(message: str) -> None:
    print(message, flush=True)


def _chat_json(prompt: str) -> dict:
    from research import _chat

    import time

    for attempt in range(6):
        try:
            reply = _chat(prompt if attempt == 0 else prompt + "\nReturn strictly valid JSON only.")
        except Exception as err:  # a dropped connection: wait for it to come back instead of losing the whole video
            log(f"[-] Writer unreachable ({str(err)[:80]}), retrying in 60 s")
            time.sleep(60)
            continue
        match = re.search(r"\{.*\}", reply or "", re.DOTALL)
        if match:
            try:
                return json.loads(re.sub(r",\s*([\]}])", r"\1", match.group(0)))
            except json.JSONDecodeError:
                continue
    raise RuntimeError("The writer did not return usable JSON")


def normalize_captions(plan: dict) -> dict:
    """The writer sometimes returns a shot's captions as one string instead of a list: narration then spoke it
    letter by letter. Every shot except the hook gets a clean list of non-empty lines."""
    for s in plan.get("shots", []):
        c = s.get("captions")
        if c == "HOOK":
            continue
        if isinstance(c, str):
            c = [x.strip() for x in re.split(r"(?<=[.!?])\s+", c) if x.strip()]
        s["captions"] = [str(x).strip() for x in (c or []) if str(x).strip() and re.search(r"[A-Za-z0-9]", str(x))]
    plan["shots"] = [s for s in plan.get("shots", []) if s.get("captions")]
    return plan


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40]


def next_topic(profile: str, kind: str, override: str = "") -> str:
    if override:
        return override
    file = PROJECT_ROOT / "channels" / profile / f"{kind}_topics.txt"
    lines = [l.strip() for l in file.read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.startswith("#")] if file.exists() else []
    if not lines:
        raise RuntimeError(f"No ideas left in {file}")
    return lines[0]


def mark_used(profile: str, kind: str, topic: str) -> None:
    file = PROJECT_ROOT / "channels" / profile / f"{kind}_topics.txt"
    if file.exists():
        keep = [l for l in file.read_text(encoding="utf-8").splitlines() if l.strip() != topic]
        file.write_text("\n".join(keep) + "\n", encoding="utf-8")
    with (file.with_name(f"{kind}_used.txt")).open("a", encoding="utf-8") as f:
        f.write(topic + "\n")


SHOT_RULES = """Each shot: {"id": "sNN", "cast": [...keys of cast that appear], "world": true/false (false = no cast, e.g. a diagram
or another place), "move": one of push, pull, pan_up, pan_down, pan_left, pan_right, drift, "fx": up to 2 of fog, fog_low, mist,
rays, dust, fireflies, bubbles, spray, flicker, birds, "image": one detailed sentence of what we SEE (who is where, their
expression matching the caption's emotion, the place, the light; no text anywhere), "captions": [1-2 short spoken sentences, 4-12
words each, plain words, the one word to stress wrapped in *stars*]}.
The picture must show exactly what the captions say (laughing people look happy, frightened people look scared; never default
to tears). Faces of real, living, famous people are never shown: real public figures appear only from behind or far away."""


def write_reel(topic: str, channel: str) -> dict:
    """A true-event reel plan, every number checked against the Wikipedia article."""
    from news import wikipedia

    subject, _, wiki_title = topic.partition("|| wiki:")
    wiki = wikipedia((wiki_title or subject).strip())
    if not wiki or len(wiki["text"]) < 1500:
        raise RuntimeError(f"No solid Wikipedia source for {topic!r}")
    source = wiki["text"][:9000]
    prompt = f"""You write a 70-95 second animated, fully narrated YouTube Short about a strange TRUE event:
{subject.strip()}

Use ONLY facts from this source. Every number you write must appear in it. Never invent names, quotes or numbers.
SOURCE ({wiki['source']}):
{source}

Shape: (1) "hook": one spoken sentence, 8-13 words, starting "In <year>," and ending on the strange thing;
(2) the normal world; (3) the first strange sign; (4) it spreads / escalates; (5) how people reacted; (6) the real cause in plain
words with one everyday comparison; (7) the big number; (8) a last line that turns it or makes the viewer think.
About 20-24 captions in total after the hook, grade-5 words, American English. Show fear and grief, never wounds or bodies.
No call to action.

{SHOT_RULES}
Shot s01 is a face close-up for the hook: "captions": "HOOK". Shot s02 has "card": true. 16-19 shots in total.
Cast: 2-3 recurring ordinary people of that place and time (age, skin, hair, exact clothes) plus "SETTING" (the place).

Return ONLY JSON: {{"title": "...", "yt_title": "curious YouTube title under 60 characters, hook in the first 40",
"hook": "...", "hook_keys": ["year,", "key word"], "card": {{"place": "PLACE, COUNTRY", "year": "YEAR"}},
"end": {{"title": "2-4 WORDS", "sub": "PLACE  ·  YEAR"}}, "cast": {{"NAME": "description", "SETTING": "description"}},
"people": ["NAME", ...], "description": "2-3 sentence YouTube description with the key facts",
"tags": "comma separated", "ask": "one first-comment question starting with 👇", "shots": [...]}}"""
    plan = normalize_captions(_chat_json(prompt))
    # The hook is spoken over the first shot; it must not come back as a caption
    for s in plan["shots"]:
        if isinstance(s.get("captions"), list):
            s["captions"] = [c for c in s["captions"] if re.sub(r"\W", "", c.replace("*", "")).lower()
                             != re.sub(r"\W", "", plan["hook"]).lower()]
    allowed = re.sub(r"[,\s]", "", source)
    captions = " ".join(c for s in plan["shots"] if isinstance(s.get("captions"), list) for c in s["captions"])
    bad = [n for n in re.findall(r"\d[\d,.]*", plan["hook"] + " " + captions)
           if n.strip(".,").replace(",", "") not in allowed]
    if bad:
        raise RuntimeError(f"Numbers not in the source, not posting: {sorted(set(bad))}")
    plan.update({"sources": [f"{wiki['source']} - {wiki['link']}"], "accent": ACCENT[channel], "narrate": True})
    return plan


def write_whatif(topic: str, channel: str) -> dict:
    """A 12-15 minute second-person episode, written chapter by chapter (one call per chapter keeps it long)."""
    flavor = ("Weave in real, well-known psychology (named effects, famous experiments) where it fits naturally; "
              "never invent statistics or studies." if channel == "elite" else
              "Ground it in real history and real places where it fits; never invent historical facts.")
    outline = _chat_json(f"""Plan a 12-15 minute animated YouTube episode in the second person, in the style of the hit
"What if YOU..." channels: the viewer IS the main character ("You wake up and..."), present tense, escalating stages,
a twist, and a satisfying, thought-provoking ending. Premise: {topic}
{flavor} Family-friendly, no gore.

Return ONLY JSON: {{"title": "the premise as a question, e.g. What If You Could Read Minds?",
"yt_title": "YouTube title under 70 characters", "card_line": "the premise start, max 20 letters, e.g. WHAT IF YOU COULD",
"card_word": "the power or place in 1-2 words, max 12 letters, e.g. READ MINDS",
"end": {{"title": "2-4 WORDS", "sub": "a short line"}},
"you": "the main character YOU, {'a man' if channel == 'elite' else 'an adult'} aged 28 to 35: skin, hair, exact clothes (kept identical in every picture)",
"cast": {{"NAME": "description of each recurring person and place, including SETTING"}},
"chapters": [{{"name": "chapter name", "beats": "what happens, in detail"}}, ... exactly 10 chapters],
"description": "2-3 sentence YouTube description", "tags": "comma separated",
"ask": "a first-comment question starting with 👇", "hook": "one spoken opening sentence, 10-16 words"}}""")
    cast = {"YOU": outline["you"], **{k: v for k, v in outline.get("cast", {}).items() if k != "YOU"}}
    shots, n = [], 1
    shots.append({"id": "s01", "cast": ["YOU"], "move": "push", "fx": ["dust"], "captions": "HOOK",
                  "image": f"Close-up of YOU at the very start of the story, curious and surprised, looking straight at the camera. {outline['chapters'][0]['beats'][:200]}"})
    for i, ch in enumerate(outline["chapters"]):
        part = _chat_json(f"""Write chapter {i + 1} of 10 of the second-person episode "{outline['title']}".
Chapter: {ch['name']}: {ch['beats']}
Earlier chapters: {"; ".join(c['name'] for c in outline['chapters'][:i]) or "none"}
{flavor}
About 250-280 spoken words in this chapter: 13-15 shots with exactly 2 captions each, each caption 8-13 words.
Second person and present tense ONLY: the narrator talks TO the viewer ("You open the door. You hear..."). Never use
"I", "me" or "my" for the main character. Keep the story moving: a new event, discovery or twist every few shots.
Write CONCRETE, vivid moments, never abstract lines: say exactly what happens and what someone thinks or says
(e.g. "Your boss smiles at you. In his head: 'He's gone by Friday.'"), with real stakes for you (money, a job,
a friendship, danger), simple everyday words, and a cliffhanger in the last shot of the chapter.
Cast keys available: {", ".join(cast)}. YOU is: {cast['YOU']}
{SHOT_RULES}
Return ONLY JSON: {{"shots": [...]}}""")
        text = " ".join(c for s in part.get("shots", []) for c in (s.get("captions") or []) if isinstance(c, str))
        if len(re.findall(r"\b(I|me|my)\b", text)) > 3:
            log(f"[-] Chapter {i + 1} slipped into first person; rewriting it")
            part = _chat_json("Rewrite every caption in second person and present tense (you, your), keep everything else. "
                              "Return the same JSON." + chr(10) + json.dumps(part, ensure_ascii=False))
        for s in part.get("shots", []):
            n += 1
            s["id"] = f"s{n:02d}"
            if i == 0 and n == 2:
                s["card"] = True
            shots.append(s)
    return {
        "title": outline["title"], "yt_title": outline["yt_title"], "hook": outline["hook"],
        "hook_keys": [w for w in outline["hook"].split() if len(w) > 5][:1],
        "card": {"place": outline["card_line"].upper()[:24], "year": outline["card_word"].upper()[:12]},
        "end": outline["end"], "cast": cast, "people": [k for k in cast if k != "SETTING"],
        "description": outline["description"], "tags": outline["tags"], "ask": outline["ask"],
        "sources": [], "accent": ACCENT[channel], "narrate": True, "shots": shots,
    }


# Each channel's recurring cartoon host: drawn once per pose, background removed, reused in every video so the
# character looks identical everywhere (the recognisable-mascot trick of the viral 2D fact channels)
MASCOTS = {
    "elite": "MAX, the Elite Mind Decoder mascot: a friendly, slim, athletic cartoon man in his early 30s with warm brown skin, short neat "
             "black hair, a short trimmed beard, big glossy expressive eyes, no glasses, a black suit jacket over a white shirt and a gold tie",
    "headline": "SCOOP, the Headline Tales mascot: a curious cartoon reporter in his 30s with light tan skin, messy auburn hair, "
                "big glossy eyes, round glasses, a red baseball cap, a tan trench coat and a small notebook",
}
POSES = {
    "neutral": "standing relaxed with a friendly smile, arms at his sides",
    "pointing": "pointing to the side with one arm, curious expression",
    "shocked": "both hands on his cheeks, mouth wide open in shock, eyes huge",
    "thinking": "one hand on his chin, looking up, thinking hard",
    "laughing": "laughing with his eyes closed, one hand on his belly",
    "worried": "biting his nails, worried eyebrows, leaning back a little",
    "explaining": "one hand raised with an open palm, explaining something, confident smile",
    "thumbs_up": "giving a big thumbs up, wide happy smile",
}


def mascot_dir(channel: str) -> Path:
    return PROJECT_ROOT / "channels" / "mascots" / channel


def make_mascot(channel: str) -> None:
    """Draw the channel mascot in every pose (free Kaggle, else Cloudflare), remove the backgrounds, save PNGs."""
    from PIL import Image
    from rembg import remove

    out = mascot_dir(channel)
    out.mkdir(parents=True, exist_ok=True)
    todo = [p for p in POSES if not (out / f"{p}.png").exists()]
    if not todo:
        log(f"[*] {channel} mascot already has all {len(POSES)} poses")
        return
    style = STYLE.replace("Vertical 9:16 frame.", "").split("Backgrounds are")[0]
    prompts = {p: (f"Full body character art of {MASCOTS[channel]}, {POSES[p]}, standing, centered, the whole body visible "
                   f"from head to shoes, on a plain flat pure white background, no shadow, no floor, no other objects, no text. {style}")
               for p in todo}
    raw = {}
    try:
        os.environ.setdefault("KAGGLE_IMAGE_KERNEL", "elite-mind-reelgen")
        import kaggle_images

        if kaggle_images.available():
            raw = kaggle_images.generate([{"id": p, "prompt": prompts[p], "width": 576, "height": 1024} for p in todo],
                                         on_log=lambda m, l: log(m), timeout_minutes=90)
    except Exception as err:
        log(f"[-] Kaggle mascot run failed: {err}")
    for pose in todo:
        data = raw.get(pose)
        if data is None:
            import visuals

            visuals.IMAGE_STYLE = ""
            gen = visuals.ImageGenerator(on_log=lambda m, l: log(m), size=(576, 1024))
            tmp = out / f"_{pose}.jpg"
            if not gen.generate(prompts[pose], str(tmp)):
                log(f"[-] Could not draw the {pose} pose")
                continue
            data = tmp.read_bytes()
            tmp.unlink()
        cut = remove(Image.open(io.BytesIO(data)).convert("RGB"))
        cut = cut.crop(cut.getbbox() or (0, 0, cut.width, cut.height))
        cut.save(out / f"{pose}.png")
        log(f"[+] {channel} mascot: {pose}")


def write_fact(topic: str, channel: str) -> dict:
    """A 20-35 s 'Can we...? / Why...?' 2D fact Short: the mascot reacts in every shot, facts from Wikipedia only."""
    from news import wikipedia

    question, _, wiki_title = topic.partition("|| wiki:")
    wiki = wikipedia((wiki_title or question).strip())
    if not wiki or len(wiki["text"]) < 800:
        raise RuntimeError(f"No solid Wikipedia source for {topic!r}")
    source = wiki["text"][:7000]
    plan = _chat_json(f"""Write a 22-32 second animated, narrated YouTube Short that answers: {question.strip()}
Use ONLY facts from this source; every number must appear in it. No invented facts.
SOURCE ({wiki['source']}):
{source}

Style: a fun, fast, curious explainer for everyone, in simple punchy everyday words (say "crashed", not "catastrophic
mishaps"; never talk about the video itself, e.g. no "punchline"). Open with the question itself as the spoken hook. Then 6-8 shots,
1-2 short captions each (55-80 spoken words in total), one surprising detail per shot, and a punchy last line.
Each shot shows a SCENE WITHOUT the mascot (objects, places, diagrams, other people), and the mascot reacts in it.
Shot fields: "id" "sNN", "image" (what the background scene shows, no text anywhere, objects and vehicles never
have faces or eyes, leave the lower third fairly plain), "fx" (up to 2 of mist, rays, dust, fireflies, bubbles, spray), "move" (push, pull, pan_up, pan_down, drift),
"pose" (one of {", ".join(POSES)}), "side" ("left" or "right"), "captions" [...], word to stress in *stars*.
Shot s01 is the hook: "captions": "HOOK".

Return ONLY JSON: {{"title": "the question", "yt_title": "the question as a title, under 55 characters",
"hook": "the question, spoken", "hook_keys": ["one key word"], "end": {{"title": "2-3 WORDS", "sub": "a short line"}},
"description": "2 sentence description", "tags": "comma separated", "ask": "first-comment question starting with 👇",
"shots": [...]}}""")
    plan = normalize_captions(plan)
    allowed = re.sub(r"[,\s]", "", source)
    text = plan["hook"] + " " + " ".join(c for s in plan["shots"] if isinstance(s.get("captions"), list) for c in s["captions"])
    bad = [n for n in re.findall(r"\d[\d,.]*", text) if n.strip(".,").replace(",", "") not in allowed]
    if bad:
        raise RuntimeError(f"Numbers not in the source, not posting: {sorted(set(bad))}")
    poses = mascot_dir(channel)
    for i, s in enumerate(plan["shots"]):
        s.update({"world": False, "cast": []})
        pose = s.pop("pose", "explaining")
        pose = pose if (poses / f"{pose}.png").exists() else "neutral"
        left = s.pop("side", "left" if i % 2 else "right") == "left"
        s["sprites"] = [{"file": str(poses / f"{pose}.png"), "x": 0.26 if left else 0.74, "y": 0.985, "h": 0.36,
                         "enter": "pop" if i else "bottom", "anim": "talk", "flip": not left}]
    plan.update({"sources": [f"{wiki['source']} - {wiki['link']}"], "accent": ACCENT[channel], "narrate": True,
                 "cast": {}, "people": [], "card": None})
    return plan


BUILD_STYLE = ("clean low-poly 3D render like a simple engineering game, soft daylight, bright friendly colors, toy-like "
               "models, cutaway views that show the inside parts where useful, plain sky or plain studio background, "
               "the same object growing step by step, vertical composition with the object in the center, no text, no letters")


def write_build(topic: str, channel: str) -> dict:
    """
    The build-it-up format ("You want X. But <problem>. So you <fix>. This is the <part>."), for engineering in plain
    English: by the end the viewer has 'built' a car, a plane or a dam and understands how it works. Facts from the
    topic's Wikipedia article(s) only.
    """
    from news import wikipedia

    thing, _, wiki_titles = topic.partition("|| wiki:")
    texts, sources = [], []
    for title in [t.strip() for t in (wiki_titles or thing).split(";") if t.strip()][:2]:
        wiki = wikipedia(title)
        if wiki and len(wiki["text"]) > 1200:
            texts.append(wiki["text"][:6000])
            sources.append(f"{wiki['source']} - {wiki['link']}")
    if not texts:
        raise RuntimeError(f"No solid Wikipedia source for {topic!r}")
    source = "\n\n".join(texts)
    plan = _chat_json(f"""Write a 60-100 second animated, narrated YouTube Short in the "build it step by step" format about:
{thing.strip()}

The format, exactly: the viewer builds the thing from nothing. Every step is a PROBLEM then a FIX:
"You want to <goal>. But <real problem>. So you add <part>. This is the <part name>."
10-13 steps (60-95 seconds in total), each one shot with 1-2 short captions (grade-5 words, plain English, no jargon
without explaining it).
It ends with: "Congratulations. You've just built <the thing>." Real engineering only: use ONLY facts from the
source; every number must appear in it; never invent a part or how it works.
SOURCE:
{source}

Shot fields: "id" "sNN", "image" (the SAME object at this stage of the build, growing step by step, with the new part
clearly visible, a cutaway when the part is inside; no text), "label" (the new part in 1-3 words, e.g. "THE RADIATOR"),
"move" (push, pull, pan_up, pan_down, drift), "fx" (up to 1 of dust, rays, mist, spray), "captions" [...], the key word in
*stars*. Shot s01 is the hook: "captions": "HOOK" (the hook is the first "You want to..." line, spoken).

Return ONLY JSON: {{"object": "ONE exact look for the thing, kept identical in every picture: type, color, size, and the
camera angle (e.g. 'a white compact sedan seen from the left side at eye level')",
"title": "How a <thing> works", "yt_title": "curious title of 30-55 characters, e.g. How a Car Actually Works",
"hook": "You want to ...", "hook_keys": ["key word"], "end": {{"title": "2-3 WORDS", "sub": "a short line"}},
"description": "2 sentence description", "tags": "comma separated", "ask": "first-comment question starting with 👇",
"shots": [...]}}""")
    plan = normalize_captions(plan)
    allowed = re.sub(r"[,\s]", "", source)
    text = plan["hook"] + " " + " ".join(c for s in plan["shots"] for c in (s["captions"] if isinstance(s["captions"], list) else []))
    bad = [n for n in re.findall(r"\d[\d,.]*", text) if n.strip(".,").replace(",", "") not in allowed]
    if bad:
        raise RuntimeError(f"Numbers not in the source, not posting: {sorted(set(bad))}")
    obj = str(plan.get("object", "")).strip()
    for s in plan["shots"]:
        s.update({"world": False, "cast": []})
        if obj:  # the same object in every step, so the viewer watches ONE thing grow
            s["image"] = f"{obj}. {s.get('image', '')}"
        if s.get("label"):
            s["stamp"] = str(s.pop("label"))[:22]
    plan.update({"sources": sources, "accent": ACCENT[channel], "narrate": True, "cast": {}, "people": [],
                 "card": None, "build_style": True})
    return plan


def moodboard(plan: dict, run: Path) -> None:
    """All pictures on one sheet before rendering (a quick look catches a bad picture early)."""
    files = [str(run / "shots" / f"{s['id']}.png") for s in plan["shots"] if (run / "shots" / f"{s['id']}.png").exists()]
    if files:
        subprocess.run([sys.executable, str(KIT / "scripts" / "sheet.py"), *files[:60], "--height", "260", "--cols", "10",
                        "--out", str(run / "moodboard.jpg")], check=False)
        log(f"[+] Mood board: {run / 'moodboard.jpg'}")


def make_pictures(plan: dict, run: Path, kind: str) -> None:
    """Episodes: one free Kaggle batch for every shot, then Cloudflare for gaps. Reels: Cloudflare."""
    sys.path.insert(0, str(KIT / "scripts"))
    import shots as kit_shots

    (run / "shots").mkdir(exist_ok=True)
    landscape = kind == "whatif"
    # Episodes always use Kaggle; reels too when REEL_KAGGLE=true (saves the Cloudflare allowance for the Shorts)
    if landscape or os.getenv("REEL_KAGGLE", "").lower() == "true":
        try:
            # Its own Kaggle notebook, so a regular video's image run can never overwrite this one's pictures
            os.environ.setdefault("KAGGLE_IMAGE_KERNEL", "elite-mind-reelgen")
            import kaggle_images
            from PIL import Image

            if kaggle_images.available():
                w, h = (1024, 576) if landscape else (576, 1024)
                jobs = [{"id": s["id"], "prompt": kit_shots.prompt(plan, s, [])[:1800], "width": w, "height": h}
                        for s in plan["shots"] if not (run / "shots" / f"{s['id']}.png").exists()]
                results = kaggle_images.generate(jobs, on_log=lambda m, l: log(m), timeout_minutes=240)
                for s in plan["shots"]:
                    if s["id"] in results:
                        img = Image.open(io.BytesIO(results[s["id"]])).convert("RGB").resize(
                            (1920, 1080) if landscape else (1080, 1920), Image.LANCZOS)
                        img.save(run / "shots" / f"{s['id']}.png")
                log(f"[+] Kaggle made {len(results)}/{len(plan['shots'])} pictures")
        except Exception as err:
            log(f"[-] Kaggle pictures failed: {err}")
    missing = [s["id"] for s in plan["shots"] if not (run / "shots" / f"{s['id']}.png").exists()]
    if missing:
        log(f"[*] Making {len(missing)} pictures with the free providers")
        subprocess.run([sys.executable, str(KIT / "scripts" / "shots.py"), "images", str(run / "plan.json"),
                        "--only", ",".join(missing), "--parallel", "3", "--model", "free"], check=False)
    still = [s["id"] for s in plan["shots"] if not (run / "shots" / f"{s['id']}.png").exists()]
    if len(still) > max(1, len(plan["shots"]) // 10):
        raise RuntimeError(f"{len(still)} pictures could not be made: {still[:8]}")
    # A few missing shots reuse their neighbour's picture rather than failing the whole video
    for sid in still:
        i = [s["id"] for s in plan["shots"]].index(sid)
        donor = plan["shots"][i - 1 if i else i + 1]["id"]
        shutil.copy(run / "shots" / f"{donor}.png", run / "shots" / f"{sid}.png")


def spec_text(plan: dict, kind: str, publish_at: str) -> str:
    body = [plan["hook"]] + [re.sub(r"\*", "", c) for s in plan["shots"] if s.get("captions") != "HOOK"
                             for c in s["captions"]]
    head = [f"FORMAT: {'long' if kind == 'whatif' else 'short'}", f"SUBJECT: {plan['title']}",
            f"TITLE: {plan['end']['title']}", "VOICE: calm", "TONE: tense", f"YT_TITLE: {plan['yt_title'][:100]}",
            f"THUMB_WORD: {plan['end']['title'][:16]}", f"TAGS: {plan['tags']}", f"DESCRIPTION: {plan['description']}"]
    head += [f"SOURCE: {s}" for s in plan.get("sources", [])]
    head += [f"ASK: {plan['ask']}"] + ([f"PUBLISH_AT: {publish_at}"] if publish_at else [])
    return "\n".join(head) + "\n\n" + "\n\n".join(body) + "\n"


def main() -> None:
    args = sys.argv[1:]
    profile, kind = args[0], args[1]
    opt = lambda name: args[args.index(name) + 1] if name in args else ""
    channel = "headline" if profile.startswith("headline") else "elite"
    if kind == "mascot":
        make_mascot(channel)
        return
    if opt("--resume"):
        # Pick up a stopped run: keep its script and the pictures already made
        run = Path(opt("--resume")).resolve()
        plan = normalize_captions(json.loads((run / "plan.json").read_text(encoding="utf-8")))
        (run / "plan.json").write_text(json.dumps(plan, indent=1, ensure_ascii=False), encoding="utf-8")
        topic, slug = plan.get("topic", ""), run.name
        log(f"[+] Resuming {slug}: {len(list((run / 'shots').glob('*.png')))}/{len(plan['shots'])} pictures already made")
    else:
        topic = next_topic(profile, kind, opt("--topic"))
        log(f"[+] {kind} for {profile}: {topic}")
        plan, run, slug = new_plan(topic, kind, channel)
    env = {**os.environ, "PYTHONUTF8": "1", "MONEYPRINTER_BACKEND": str(PROJECT_ROOT / "Backend"),
           "REEL_SIZE": "1920x1080" if kind == "whatif" else "1080x1920"}
    if kind == "fact":
        env["REEL_CAP_Y"] = "0.56"  # captions above the mascot in the lower third
    if kind == "build":
        env.update({"REEL_STAMP_FONT": "Inter.ttf", "REEL_STAMP_SIZE": "96"})  # big chunky step labels
    os.environ.update(env)
    if opt("--resume") and (run / "video.mp4").exists():
        log("[+] Already rendered: going straight to the upload")
    else:
        make_pictures(plan, run, kind)
        moodboard(plan, run)
        subprocess.run([sys.executable, str(KIT / "scripts" / "voice.py"), str(run / "plan.json")], check=True, env=env)
        subprocess.run([sys.executable, str(KIT / "scripts" / "build.py"), str(run / "plan.json")], check=True, env=env)
    finish(plan, run, slug, kind, profile, topic, opt, args, env)


def new_plan(topic: str, kind: str, channel: str):
    if kind == "fact" and not any(mascot_dir(channel).glob("*.png")):
        make_mascot(channel)
    plan = normalize_captions({"reel": write_reel, "whatif": write_whatif, "fact": write_fact,
                               "build": write_build}[kind](topic, channel))
    plan["topic"] = topic
    plan.update({"style": BUILD_STYLE if kind == "build" else
                 STYLE.replace("Vertical 9:16 frame", "Horizontal 16:9 frame" if kind == "whatif" else "Vertical 9:16 frame"),
                 "voice": pick_voice(kind, channel), "music": {"key": "D", "bpm": 78, "mood": "eerie"}, "refs": {},
                 "cast_sheet": ""})
    slug = f"{dict(whatif='wi', reel='rl', fact='fc', build='bd')[kind]}_{datetime.utcnow():%Y%m%d}_{_slug(plan['title'])}"
    run = PROJECT_ROOT / "reels" / slug
    run.mkdir(parents=True, exist_ok=True)
    (run / "plan.json").write_text(json.dumps(plan, indent=1, ensure_ascii=False), encoding="utf-8")
    log(f"[+] {len(plan['shots'])} shots written -> {run}")
    return plan, run, slug


def finish(plan, run, slug, kind, profile, topic, opt, args, env) -> None:
    video = run / "video.mp4"
    log(f"[+] Rendered {video}")
    if "--no-upload" in args:
        return

    scripts = PROJECT_ROOT / "channels" / profile / "scripts" / "reels"
    scripts.mkdir(parents=True, exist_ok=True)
    spec = scripts / f"{slug}.txt"
    spec.write_text(spec_text(plan, kind, opt("--publish-at")), encoding="utf-8")
    approved = PROJECT_ROOT / "channels" / profile / "approved"
    approved.mkdir(parents=True, exist_ok=True)
    shutil.copy(video, approved / f"{slug}.mp4")
    subprocess.run([sys.executable, str(PROJECT_ROOT / "Backend" / "channel.py"), profile, "post", str(spec)],
                   check=True, env=env)
    if topic and not opt("--topic"):
        mark_used(profile, kind, topic)


if __name__ == "__main__":
    main()

import json
import os
import re
import shutil
import subprocess
import time

from apiclient.errors import HttpError
from moviepy import (
    AudioFileClip,
    CompositeAudioClip,
    VideoFileClip,
    afx,
    concatenate_audioclips,
)
from pathlib import Path
from uuid import uuid4

from gpt import (
    generate_image_prompts,
    generate_versus_prompts,
    generate_stock_queries,
    generate_metadata,
    generate_script,
    get_search_terms,
    thumbnail_word,
    unload_model,
)
from logstream import log
from search import search_for_stock_videos
from edgevoice import edge_tts_save
from kokorovoice import kokoro_tts_save
from tiktokvoice import tts
from visuals import build_ai_video, build_stock_video, group_scenes
from utils import (
    song_credit,
    BASE_DIR,
    PROJECT_ROOT,
    SONGS_DIR,
    SUBTITLES_DIR,
    TEMP_DIR,
    choose_random_song,
)
from video import (
    combine_videos,
    generate_subtitles,
    generate_bold_thumbnail,
    generate_thumbnail,
    generate_video,
    save_video,
)
from youtube import add_to_playlist, latest_long_video, post_comment, set_thumbnail, upload_video


# Sentence boundary: . ! ? followed by whitespace, except after titles like
# "Mr." so "Mr. Black" isn't split into two sentences
SENTENCE_END = r"(?<=[.!?])(?<!\bMr\.)(?<!\bMrs\.)(?<!\bMs\.)(?<!\bDr\.)\s+"


class PipelineCancelled(Exception):
    pass


# Delivery per topic: (exaggeration, cfg_weight). Higher exaggeration = more feeling;
# lower cfg = slower, more deliberate pacing.
# suspense: intense but slow and deliberate, like a thriller narrator leaning in
VOICE_MOODS = {"calm": (0.5, 0.5), "emotional": (0.78, 0.33), "suspense": (0.62, 0.22)}
DRAMATIC_WORDS = (
    "crash", "killed", "dead", "death", "war", "attack", "hack", "heist", "theft", "disaster",
    "collapse", "scandal", "secret", "betray", "revenge", "shocking", "trapped", "missing", "pov",
)


def _voice_mood(data: dict) -> str:
    """Stories and dramatic news get an emotional read; lists and explainers stay calm."""
    subject = data.get("videoSubject", "").lower()
    if data.get("series") or any(word in subject for word in DRAMATIC_WORDS):
        return "emotional"
    return "calm"


TRAGIC_WORDS = ("killed", "dead", "died", "death", "victims", "crash", "disaster", "tragedy", "mourning", "funeral")
TENSE_WORDS = ("war", "attack", "hack", "heist", "theft", "secret", "scandal", "betray", "collapse", "crisis", "trapped", "pov")


def designed_thumbnail(title: str, script: str, fallback_image: str, words: str = "", emit=None) -> str:
    """
    Long-video thumbnail in the curiosity-channel style: a fresh bright scene made for
    the thumbnail plus 2-3 huge teaser words. Falls back to the first scene image.
    """
    import visuals as _visuals
    from gpt import thumbnail_concept
    from video import generate_designed_thumbnail

    concept_words, scene = thumbnail_concept(title, script)
    image = fallback_image
    if scene:
        made = _visuals.thumbnail_image(scene, str(Path(TEMP_DIR) / f"thumb_scene_{uuid4().hex[:8]}.jpg"),
                                        on_log=emit)
        image = made or fallback_image
    return generate_designed_thumbnail(image, words or concept_words)


LETTER_NAMES = {
    "A": "ay", "B": "bee", "C": "see", "D": "dee", "E": "ee", "F": "eff", "G": "jee", "H": "aitch",
    "I": "eye", "J": "jay", "K": "kay", "L": "el", "M": "em", "N": "en", "O": "oh", "P": "pee", "Q": "cue",
    "R": "ar", "S": "ess", "T": "tee", "U": "you", "V": "vee", "W": "double you", "X": "ex", "Y": "why", "Z": "zee",
}


def _spoken(sentence: str) -> str:
    """
    Text as the voice should say it: initials like "D.B." or "J. K." are read letter by letter
    ("dee bee"); a viewer said the voice mangled "D.B. Cooper". Captions keep the written form.
    """
    def letters(match: "re.Match") -> str:
        return " ".join(LETTER_NAMES[c] for c in re.findall(r"[A-Z]", match.group(0))) + " "

    return re.sub(r"(?<![A-Za-z])(?:[A-Z]\.\s?){2,}", letters, sentence).replace("  ", " ").strip()


def _tone(data: dict, script: str) -> str:
    """tragic | tense | upbeat: drives music, pacing, colour and sound design."""
    if data.get("tone"):
        return data["tone"]
    text = f"{data.get('videoSubject', '')} {script}".lower()
    if any(f" {w}" in text for w in TRAGIC_WORDS):
        return "tragic"
    if data.get("series") or any(w in text for w in TENSE_WORDS):
        return "tense"
    return "upbeat"


def _apply_tone(tone: str, data: dict) -> None:
    """Tragedies are told slowly and respectfully; everything else keeps the energetic edit."""
    tragic = tone == "tragic"
    os.environ["SCENE_PUNCH"] = "false" if tragic else "true"        # no flashes / zoom punches
    os.environ["SFX_MODE"] = "tragic" if tragic else "full"          # only the dark hit, no booms
    os.environ["VIDEO_GRADE"] = "somber" if tragic else ""           # darker, desaturated colour
    os.environ["SUBSCRIBE_BUTTON"] = "false" if tragic else "true"
    os.environ["MEMORIAL_TEXT"] = data.get("memorial", "") if tragic else ""
    # Suspense ("what would you do?" stories): night grade, slow drift, short captions, a choice at the end
    os.environ["STORY_CAST"] = data.get("cast", "")
    import json as _json

    os.environ["STORY_CUES"] = _json.dumps(data.get("cues", []))
    suspense = tone == "suspense"
    # Suspense narration: deeper voice, faint echo; the pitch drop already slows it, so less atempo
    os.environ["NARRATION_FX"] = "asetrate=22800,aresample=24000,aecho=0.8:0.55:55:0.10" if suspense else ""
    os.environ["NARRATION_TEMPO"] = "0.97" if suspense else "0.92"
    if suspense:
        os.environ["SCENE_PUNCH"] = "false"
        os.environ["SFX_MODE"] = "suspense"
        os.environ["VIDEO_GRADE"] = "night"
    # Quiz ("test your confidence"): the same cue engine (options, countdown, answer), bright look,
    # normal voice, no drone; the countdown ticks come from the cues
    if tone == "quiz":
        os.environ["SCENE_PUNCH"] = "false"
        os.environ["SFX_MODE"] = "suspense"
        os.environ["VIDEO_GRADE"] = ""
        os.environ["LIKE_BADGE"] = "false"
    os.environ["LIKE_BADGE"] = "false" if suspense or tragic or tone == "quiz" else "true"
    os.environ["CAPTION_WORDS"] = "2" if suspense else "3"
    os.environ["CAPTION_CHARS"] = "12" if suspense else "16"
    choice = [c.strip() for c in data.get("choice", "").split("|")] if suspense else []
    os.environ["CHOICE_A"], os.environ["CHOICE_B"] = (choice + ["", ""])[:2] if len(choice) >= 2 else ("", "")


def _chatterbox_batch(sentences: list, reference: str, emit, mood: str = "calm", pauses: "list | None" = None) -> "list | None":
    """
    Narrate every sentence with Chatterbox (natural, expressive; voice cloned from
    voices/<reference>.wav). Returns one WAV per sentence, each followed by a short
    breath of silence, or None when Chatterbox isn't installed or fails.
    """
    import json as _json

    python = os.getenv("CHATTERBOX_PYTHON", "").strip()
    # "builtin" = Chatterbox's own voice, made from real human recordings (no cloning)
    ref = Path(__file__).resolve().parent.parent / "voices" / f"{reference}.wav"
    if not python or not Path(python).exists() or (reference != "builtin" and not ref.exists()):
        return None
    work = Path(TEMP_DIR) / f"chatterbox_{uuid4().hex[:8]}"
    work.mkdir(parents=True, exist_ok=True)
    (work / "sentences.json").write_text(_json.dumps(sentences), encoding="utf-8")
    emit(f"[+] Narrating {len(sentences)} sentences with Chatterbox ({reference})...", "info")
    try:
        subprocess.run(
            [python, str(Path(__file__).resolve().parent / "chatterbox_tts.py"),
             "builtin" if reference == "builtin" else str(ref), str(work / "sentences.json"),
             str(work / "raw"), str(VOICE_MOODS.get(mood, VOICE_MOODS["calm"])[0]), str(VOICE_MOODS.get(mood, VOICE_MOODS["calm"])[1])],
            check=True, timeout=int(os.getenv("CHATTERBOX_TIMEOUT", "5400")),
        )
        import imageio_ffmpeg

        files = []
        for i in range(len(sentences)):
            out = work / f"{i:03d}.wav"
            # A short pause after each sentence, like a narrator taking a breath
            subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-y", "-i", str(work / "raw" / f"{i:03d}.wav"),
                            # Slightly slower delivery (pitch kept) + a breath after each sentence
                            # NARRATION_FX (suspense): a little deeper, with a faint dark-room echo
                            "-af", (f"{os.getenv('NARRATION_FX')}," if os.getenv("NARRATION_FX") else "")
                                   + f"atempo={os.getenv('NARRATION_TEMPO', '0.92')},"
                                   f"apad=pad_dur={(pauses or [])[i] if pauses and i < len(pauses) else 0.4}",
                            "-ar", "24000", str(out)], check=True)
            files.append(str(out))
        return files
    except Exception as err:
        emit(f"[-] Chatterbox failed: {err}", "warning")
        return None


def run_generation_pipeline(
    data: dict,
    is_cancelled,
    on_log,
    amount_of_stock_videos: int = 5,
) -> str:
    def emit(message: str, level: str = "info") -> None:
        log(message, level)
        if on_log:
            on_log(message, level)

    def guard_cancelled() -> None:
        if is_cancelled and is_cancelled():
            raise PipelineCancelled("Video generation was cancelled.")

    paragraph_number = int(data.get("paragraphNumber", 1))
    # POV Shorts are told in 4 short stages
    if data.get("format", "short") == "short" and data["videoSubject"].lower().startswith("pov"):
        paragraph_number = min(paragraph_number, 4)
    # "short": 1080x1920 YouTube Short; "long": 1920x1080 long-form video
    video_format = data.get("format", "short")
    frame_size = (1920, 1080) if video_format == "long" else (1080, 1920)
    # Longer videos need more distinct clips so footage doesn't loop visibly
    amount_of_stock_videos = int(data.get("stockVideos", amount_of_stock_videos))
    ai_model = data.get("aiModel")
    n_threads = data.get("threads")
    subtitles_position = data.get("subtitlesPosition")
    text_color = data.get("color")
    use_music = data.get("useMusic", False)
    automate_youtube_upload = data.get("automateYoutubeUpload", False)

    emit("[Video to be generated]", "info")
    emit("   Subject: " + data["videoSubject"], "info")
    emit("   AI Model: " + str(ai_model), "info")
    emit("   Custom Prompt: " + data["customPrompt"], "info")

    guard_cancelled()

    voice = data.get("voice", "")
    voice_prefix = voice[:2]

    if not voice:
        emit('[!] No voice was selected. Defaulting to "en_us_001"', "warning")
        voice = "en_us_001"
        voice_prefix = voice[:2]

    # A hand-written script (e.g. fact-checked documentaries) is used as-is
    # VIDEO_LAYOUT=auto: numbered list Shorts use the title-bar layout, story Shorts go full screen
    if (os.getenv("VIDEO_LAYOUT_MODE") or os.getenv("VIDEO_LAYOUT", "")) == "auto":
        os.environ["VIDEO_LAYOUT_MODE"] = "auto"
        numbered = bool(re.match(r"\s*\d", data.get("videoSubject", "")))
        os.environ["VIDEO_LAYOUT"] = "letterbox" if numbered else "full"
    script = data.get("script") or generate_script(
        data["videoSubject"],
        paragraph_number,
        ai_model,
        voice,
        data["customPrompt"],
        video_format=video_format,
        # Long videos can use their own style (e.g. "pov" stories)
        script_style=data.get("scriptStyle")
        # The long-video style (e.g. "pov") only fits POV topics; guides get the normal explainer
        or (os.getenv("LONG_SCRIPT_STYLE") if video_format == "long" and data["videoSubject"].lower().startswith("pov") else None)
        # "POV: You're ..." topics are told as POV stories, Shorts included
        or ("pov" if data["videoSubject"].lower().startswith("pov") else None),
        series=data.get("series"),
    )
    if not script and not data.get("script"):
        # The model sometimes refuses when rules clash; retry once with the core rules only
        emit("[-] Script rejected, retrying with the core rules only", "warning")
        script = generate_script(
            data["videoSubject"], paragraph_number, ai_model, voice, data["customPrompt"],
            video_format=video_format,
            script_style=data.get("scriptStyle")
            # The long-video style (e.g. "pov") only fits POV topics; guides get the normal explainer
        or (os.getenv("LONG_SCRIPT_STYLE") if video_format == "long" and data["videoSubject"].lower().startswith("pov") else None)
            or ("pov" if data["videoSubject"].lower().startswith("pov") else None),
            series=data.get("series"), extra_rules_enabled=False,
        )

    if not script:
        raise RuntimeError(
            "Could not generate a script. Try a different model or prompt."
        )

    # Long videos: the model often stops early (a 4:41 "long" video); expand until it's 8+ minutes
    min_long = int(os.getenv("LONG_MIN_WORDS", "1100"))
    if video_format == "long" and not data.get("script"):
        from gpt import generate_response

        for _ in range(2):
            words = len(script.split())
            if words >= min_long:
                break
            emit(f"[*] Long script is only {words} words; expanding it", "info")
            longer = generate_response(
                f"""Expand this YouTube video script to about {min_long + 200} words. Keep the same opening line,
structure, facts and ending. Add depth inside each section: one concrete real-world example, a short
explanation of why it works, and a practical takeaway. Do NOT invent statistics, studies, quotes or names.
Plain spoken English, paragraphs separated by blank lines, no headings, no markdown. Return only the script.

{script}""", ai_model) or ""
            if len(longer.split()) > words:
                script = longer.replace("*", "").replace("#", "").strip()

    # Hard length cap: TikTok voices speak ~3 words/second, so trim the script
    # at a sentence boundary once it passes VIDEO_MAX_WORDS
    max_words = int(data.get("maxWords") or os.getenv("VIDEO_MAX_WORDS", "0") or 0)
    if max_words and len(script.split()) > max_words and not data.get("script"):
        original_words = len(script.split())
        # Shorten every paragraph evenly (dropping closing sentences from the
        # longest one first) so numbered list items are never cut off the end
        paragraphs = [
            [s for s in re.split(SENTENCE_END, p.strip()) if s.strip()]
            for p in re.split(r"\n\s*\n", script.strip())
            if p.strip()
        ]
        count = lambda: sum(len(s.split()) for p in paragraphs for s in p)
        while count() > max_words:
            longest = max(paragraphs, key=lambda p: sum(len(s.split()) for s in p))
            # List items keep "Number one." + the item name; story paragraphs
            # can shrink to a single sentence
            keep = 2 if longest and longest[0].lower().startswith("number") else 1
            if len(longest) <= keep:
                break
            longest.pop()
        script = "\n\n".join(" ".join(p) for p in paragraphs)
        emit(f"[*] Script trimmed from {original_words} to {count()} words.", "info")

    # Hook upgrade (yt-script skill): 5 formula-based openings scored against the current one; the best
    # replaces it only when clearly stronger. Hand-written scripts and series parts keep their openings.
    if not data.get("script") and not data.get("series"):
        try:
            from craft import upgrade_hook

            script = upgrade_hook(script, data.get("ytTitle") or data["videoSubject"], data["videoSubject"],
                                  log=lambda m: emit(m, "info"))
        except Exception as hook_err:
            emit(f"[-] Hook upgrade skipped: {hook_err}", "warning")

    # Spoken outro appended to every video, e.g. "Like, share and subscribe!"
    call_to_action = os.getenv("VIDEO_CALL_TO_ACTION", "").strip()
    series = data.get("series")
    if series and series["part"] < series["parts"]:
        # Series parts end with a reason to follow instead of the generic outro
        call_to_action = (
            f"Follow Elite Mind Decoder for more explanations. Part {series['part'] + 1} is tomorrow!"
        )
    elif series:
        call_to_action = "Follow Elite Mind Decoder for more explanations."
    # Long videos: the description's one-tap subscribe link is clickable there (not in Shorts)
    if video_format == "long" and os.getenv("YOUTUBE_SUBSCRIBE_LINK", "").strip():
        call_to_action = f"{call_to_action} Tap the subscribe link in the description.".strip()
    # Elite Shorts tease the next topic instead of a generic "subscribe"
    if data.get("nextTitle") and video_format == "short" and not series:
        call_to_action = (f"Coming up next: {data['nextTitle']}. "
                          "Tap the subscribe button right below this video, so you don't miss it.")
    # Teaser Shorts send viewers to the full long video (linked under the Short as its related video)
    if data.get("longTeaser") and video_format == "short":
        call_to_action = ("That's just one part of the story. The full video is linked right below, "
                          "or tap my channel name, it's the newest video there.")
    # A topic can fix its own outro ("|| Outro: Follow Elite Mind Decoder for more explanations.")
    if data.get("outro") and video_format == "short":
        call_to_action = data["outro"]
    if call_to_action:
        script = f"{script.rstrip().rstrip('.')}. {call_to_action}"
    # Kept for the learning loop (autopilot records the hook of each posted video)
    (TEMP_DIR / "script.txt").write_text(script, encoding="utf-8")

    def fetch_stock_videos() -> list:
        search_terms = get_search_terms(
            data["videoSubject"], amount_of_stock_videos, script, ai_model
        )

        video_urls = []
        it = 15
        min_dur = 10

        for search_term in search_terms:
            guard_cancelled()
            found_urls = search_for_stock_videos(search_term, it, min_dur)
            for url in found_urls:
                if url not in video_urls:
                    video_urls.append(url)
                    break

        if not video_urls:
            raise RuntimeError("No videos found to download.")

        video_paths = []
        emit(f"[+] Downloading {len(video_urls)} videos...", "info")

        for video_url in video_urls:
            guard_cancelled()
            try:
                saved_video_path = save_video(video_url)
                video_paths.append(saved_video_path)
            except Exception:
                emit(f"[-] Could not download video: {video_url}", "error")

        emit("[+] Videos downloaded!", "success")
        return video_paths

    # "ai_images": AI-generated stills per scene; "stock": stock footage
    visual_mode = (
        data.get("visualMode")
        or (os.getenv("LONG_VISUAL_MODE") if video_format == "long" else None)
        or os.getenv("VISUAL_MODE", "stock")
    ).strip().lower()
    # Scene-matched modes fetch their own visuals after the voiceover
    video_paths = fetch_stock_videos() if visual_mode == "stock" else []

    emit("[+] Script generated!", "success")

    guard_cancelled()

    # Split on sentence endings (. ! ?) and line breaks, keeping chunks short for TTS
    sentences = [s.strip() for s in re.split(SENTENCE_END + r"|\n+", script)]
    sentences = [s for s in sentences if s]
    # A "[pause]" line in a hand-written script = a long silence after the line before it
    long_pause = set()
    pause_seconds = {}
    kept = []
    for s in sentences:
        marker = re.fullmatch(r"\[pause(?:\s+(\d+(?:\.\d+)?))?\]", s.strip().lower())
        if marker:
            if kept:
                # "[pause]" = 1.6 s; "[pause 5]" = 5 s (e.g. a quiz countdown)
                long_pause.add(len(kept) - 1)
                pause_seconds[len(kept) - 1] = float(marker.group(1) or 1.6)
            continue
        kept.append(s)
    sentences = kept
    script = re.sub(r"\n?\[pause(?:\s+\d+(?:\.\d+)?)?\]", "", script, flags=re.IGNORECASE)
    paths = []
    sentence_durations = []

    # Tone of the story: music, pacing, colour and sound design follow it
    tone = _tone(data, script)
    _apply_tone(tone, data)
    emit(f"[+] Story tone: {tone}", "info")

    # Chatterbox voices ("chatterbox:<reference>") are made for every sentence in one batch
    chatterbox_files = None
    if voice.startswith("chatterbox:"):
        mood = data.get("voiceMood") or ("emotional" if tone in ("tragic", "tense") else _voice_mood(data))
        emit(f"[+] Voice delivery: {mood}", "info")
        # A tragedy gets a moment of silence before its closing line
        pauses = [
            pause_seconds.get(i, 1.6) if i in long_pause
            else 1.4 if tone == "tragic" and i + 1 < len(sentences) and sentences[i + 1].lower().startswith("this is the story")
            else (0.5 if tone in ("tragic", "suspense") else 0.4)
            for i in range(len(sentences))
        ]
        chatterbox_files = _chatterbox_batch([_spoken(s) for s in sentences], voice.split(":", 1)[1], emit, mood, pauses)
        if chatterbox_files is None:
            voice = os.getenv("CHATTERBOX_FALLBACK_VOICE", "kokoro:am_onyx")
            voice_prefix = voice[:2]
            emit(f"[-] Chatterbox unavailable, narrating with {voice}", "warning")

    for index, sentence in enumerate(sentences):
        guard_cancelled()
        if chatterbox_files:
            audio_clip = AudioFileClip(chatterbox_files[index])
            paths.append(audio_clip)
            sentence_durations.append(audio_clip.duration)
            continue
        current_tts_path = str(TEMP_DIR / f"{uuid4()}.mp3")
        # The TTS endpoints and network fail intermittently, so retry before giving up
        for attempt in range(5):
            try:
                if voice.startswith("kokoro:"):
                    kokoro_tts_save(_spoken(sentence), voice.split(":", 1)[1], current_tts_path)
                elif voice.endswith("Neural"):
                    edge_tts_save(_spoken(sentence), voice, current_tts_path)
                else:
                    tts(_spoken(sentence), voice, filename=current_tts_path)
            except Exception as err:
                emit(f"[-] TTS attempt {attempt + 1} failed: {err}", "warning")
            if os.path.exists(current_tts_path):
                break
            time.sleep(5 * (attempt + 1))
        else:
            raise RuntimeError(f"Text-to-speech failed for sentence: {sentence}")
        audio_clip = AudioFileClip(current_tts_path)
        paths.append(audio_clip)
        sentence_durations.append(audio_clip.duration)

    final_audio = concatenate_audioclips(paths)
    tts_path = str(TEMP_DIR / f"{uuid4()}.mp3")
    try:
        final_audio.write_audiofile(tts_path)
    finally:
        final_audio.close()
        for audio_clip in paths:
            audio_clip.close()

    try:
        subtitles_path = generate_subtitles(
            audio_path=tts_path,
            sentences=sentences,
            audio_clips=paths,
            voice=voice_prefix,
        )
    except Exception as err:
        emit(f"[-] Error generating subtitles: {err}", "error")
        subtitles_path = None

    if not subtitles_path:
        raise RuntimeError(
            "Could not generate subtitles. Check AssemblyAI key or local subtitle settings."
        )

    combined_video_path = None
    import visuals as _visuals_state

    _visuals_state.LAST_SCENE_CUTS = []  # set again by the AI-image builder
    if visual_mode == "stock_scenes":
        # One stock clip per scene, matched to what is being said
        scenes = group_scenes(
            sentences,
            sentence_durations,
            target=float(data.get("sceneSeconds") or os.getenv("IMAGE_SCENE_SECONDS", "5")),
        )
        emit(f"[+] Finding stock footage for {len(scenes)} scenes...", "info")
        queries = generate_stock_queries(data["videoSubject"], [text for text, _ in scenes])
        unload_model(ai_model)
        try:
            combined_video_path = build_stock_video(
                scenes, queries, on_log=emit, size=frame_size
            )
        except Exception as err:
            emit(f"[-] Scene stock footage failed, using a stock montage: {err}", "warning")
            video_paths = fetch_stock_videos()
    elif visual_mode == "ai_images":
        versus = data.get("layout") == "versus" and video_format == "short"
        scenes = group_scenes(
            sentences,
            sentence_durations,
            # Split screen: one tip (sentence) per scene
            target=0.1 if versus else float(data.get("sceneSeconds") or os.getenv("IMAGE_SCENE_SECONDS", "5")),
        )
        emit(f"[+] Writing image prompts for {len(scenes)} scenes...", "info")
        if versus:
            prompts = generate_versus_prompts(data["videoSubject"], [text for text, _ in scenes], ai_model)
        else:
            prompts = generate_image_prompts(
                data["videoSubject"], [text for text, _ in scenes], ai_model
            )
        # Free the model's RAM before image generation and rendering
        unload_model(ai_model)
        try:
            # Shorts can use the letterbox "explainer" layout with a title bar
            layout = os.getenv("VIDEO_LAYOUT", "full") if video_format == "short" else "full"
            if versus:
                layout = "versus"
            combined_video_path = build_ai_video(
                scenes,
                prompts,
                on_log=emit,
                size=frame_size,
                layout=layout,
                title=data.get("title") or data["videoSubject"],
            )
            if layout == "letterbox":
                subtitles_position = "center,letterbox"
            # HyperFrames motion graphics (maps, counters, charts) over chosen paragraphs
            if data.get("graphics"):
                from motion import add_graphics
                import visuals as _vis

                combined_video_path = add_graphics(
                    combined_video_path, data["graphics"], script, sentences, sentence_durations,
                    frame_size, Path(TEMP_DIR),
                    image=(_vis.LAST_SCENE_IMAGES or [None])[0], emit=emit,
                )
        except Exception as err:
            # AI_IMAGES_FALLBACK=none: never post a lower-quality video; fail the run
            # so the topic is retried at the next slot
            if os.getenv("AI_IMAGES_FALLBACK", "stock").strip().lower() == "none":
                raise RuntimeError(f"Not enough sharp AI images, skipping this video: {err}") from err
            emit(f"[-] AI images failed, falling back to stock footage: {err}", "warning")
            video_paths = fetch_stock_videos()
    else:
        # Free the model's RAM before the memory-heavy rendering steps
        unload_model(ai_model)

    if not combined_video_path:
        temp_audio = AudioFileClip(tts_path)
        try:
            combined_video_path = combine_videos(
                video_paths, temp_audio.duration, 5, n_threads or 2, size=frame_size
            )
        finally:
            temp_audio.close()

    # A big hook headline over the first seconds of a full-screen Short (also its feed cover).
    # Letterbox Shorts already show their title in the top bar.
    hook_text = (data.get("hook") or data.get("title") or "").strip()
    os.environ["HOOK_TEXT"] = (
        hook_text if video_format == "short" and os.getenv("VIDEO_LAYOUT", "full") != "letterbox" and len(hook_text) <= 40 else ""
    )

    try:
        final_video_path = generate_video(
            combined_video_path,
            tts_path,
            subtitles_path,
            n_threads or 2,
            subtitles_position,
            text_color or "#FFFF00",
            font_size=70 if video_format == "long" else 100,
        )
    except Exception as err:
        raise RuntimeError(
            f"Could not render final video. Check subtitle/font/ImageMagick setup. ({err})"
        ) from err

    title, description, keywords = generate_metadata(
        data["videoSubject"], script, ai_model
    )
    if data.get("ytTitle"):
        title = data["ytTitle"][:100]  # a title fixed in the topic queue
    elif series:
        # Series parts keep a consistent, numbered title so viewers can binge in order
        title = data["videoSubject"][:100]
    elif video_format == "long" and data["videoSubject"].lower().startswith("pov:"):
        # "POV: You're ..." titles are the hook itself, keep them exactly
        title = data["videoSubject"][:100]
    else:
        # Title checker (yt-package skill): a few options, the best by length (40-character mobile cut for
        # Shorts), a concrete number or name, no vague words and the subject up front
        try:
            from craft import _chat, pick_title

            reply = _chat(f"""Write 4 YouTube {'Shorts ' if video_format == 'short' else ''}titles for this video.
Topic: {data['videoSubject']}
Script: {script[:1500]}
Rules: {'under 50 characters with the key words in the first 40' if video_format == 'short' else '40 to 60 characters'};
start with the plain words people would type into YouTube search, or a specific benefit or surprising question
for the viewer (e.g. "How to Read People: 3 Signs Most Miss", "Never Praised as a Kid? Here's What It Did");
a number only when the script really is a list of that many things (never "1 Idea"); no jargon labels like
"Praise Scarcity" and no study names up front; no vague hype words (amazing, insane, secret, ultimate);
curiosity without lying; American English.
Return ONLY JSON: {{"titles": ["...", "...", "...", "..."]}}""")
            options = json.loads(re.search(r"\{.*\}", reply, re.DOTALL).group(0))["titles"]
            title = pick_title([title] + list(options), short=video_format == "short",
                               log=lambda m: emit(m, "info"))[:100] or title
        except Exception as title_err:
            emit(f"[-] Title options skipped: {title_err}", "warning")

    emit("[-] Metadata for YouTube upload:", "info")
    emit("   Title:", "info")
    emit(f"   {title}", "info")
    emit("   Description:", "info")
    emit(f"   {description}", "info")
    emit("   Keywords:", "info")
    emit(f"  {', '.join(keywords)}", "info")

    final_output_path = str(PROJECT_ROOT / final_video_path)
    rendered_video_path = str(TEMP_DIR / final_video_path)
    render_threads = n_threads or (os.cpu_count() or 2)

    guard_cancelled()

    # Suspense: silence windows after "[pause]" lines, for the soundscape (no music then)
    if tone in ("suspense", "quiz"):
        windows, clock = [], 0.0
        for i, length in enumerate(sentence_durations):
            clock += length
            if i in long_pause:
                windows.append(f"{max(0.0, clock - pause_seconds.get(i, 1.6)):.2f}-{clock + 0.15:.2f}")
        os.environ["SUSPENSE_SILENCE"] = ",".join(windows)
        emit(f"[+] Suspense silence windows: {os.environ['SUSPENSE_SILENCE'] or 'none'} "
             f"(pause after sentences {sorted(long_pause)})", "info")
        # Owner: the drone alone didn't hit hard enough, so a dark track plays quietly under it;
        # a story with MUSIC lines gets its own music plan (mixed in video.py) instead
        if any(c.get("kind") == "music" for c in data.get("cues", [])):
            use_music = False

    music_credit = ""
    if use_music:
        song_path = choose_random_song(tone)

        if not song_path:
            emit(
                "[-] Could not find songs in Songs/. Continuing without background music.",
                "warning",
            )
            use_music = False

        if use_music:
            music_credit = song_credit(song_path)
            video_clip = VideoFileClip(rendered_video_path)
            song_clip = None
            mixed_audio = None
            mixed_audio_path = str(TEMP_DIR / f"{uuid4()}_mixed_audio.m4a")
            try:
                original_duration = video_clip.duration
                original_audio = video_clip.audio
                song_clip = AudioFileClip(song_path).with_fps(44100)
                song_clip = song_clip.with_effects(
                    [afx.AudioLoop(duration=original_duration)]
                )
                song_clip = song_clip.with_volume_scaled(float(os.getenv("MUSIC_VOLUME", "0.04")) * (1.4 if tone in ("tragic", "suspense") else 1.0)).with_fps(44100)

                mixed_audio = CompositeAudioClip(
                    [original_audio, song_clip]
                ).with_duration(original_duration)
                mixed_audio.write_audiofile(
                    mixed_audio_path,
                    fps=44100,
                    codec="aac",
                    bitrate="192k",
                )
            finally:
                video_clip.close()
                if mixed_audio is not None:
                    mixed_audio.close()
                if song_clip is not None:
                    song_clip.close()

            try:
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-i",
                        rendered_video_path,
                        "-i",
                        mixed_audio_path,
                        "-map",
                        "0:v:0",
                        "-map",
                        "1:a:0",
                        "-c:v",
                        "copy",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "192k",
                        "-shortest",
                        final_output_path,
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
            except Exception:
                emit(
                    "[!] ffmpeg remux failed. Falling back to MoviePy render for music mix.",
                    "warning",
                )
                video_clip = VideoFileClip(rendered_video_path)
                song_clip = None
                try:
                    original_duration = video_clip.duration
                    original_audio = video_clip.audio
                    song_clip = AudioFileClip(song_path).with_fps(44100)
                    song_clip = song_clip.with_effects(
                        [afx.AudioLoop(duration=original_duration)]
                    )
                    song_clip = song_clip.with_volume_scaled(float(os.getenv("MUSIC_VOLUME", "0.04")) * (1.4 if tone in ("tragic", "suspense") else 1.0)).with_fps(44100)
                    comp_audio = CompositeAudioClip(
                        [original_audio, song_clip]
                    ).with_duration(original_duration)
                    video_clip = (
                        video_clip.with_audio(comp_audio)
                        .with_fps(30)
                        .with_duration(original_duration)
                    )
                    video_clip.write_videofile(
                        final_output_path,
                        threads=render_threads,
                        fps=30,
                        codec="libx264",
                        audio_codec="aac",
                        preset="medium",
                    )
                finally:
                    video_clip.close()
                    if song_clip is not None:
                        song_clip.close()
            finally:
                if os.path.exists(mixed_audio_path):
                    os.remove(mixed_audio_path)

    if not use_music:
        shutil.copy2(rendered_video_path, final_output_path)

    if automate_youtube_upload:
        client_secrets_file = str((BASE_DIR / "client_secret.json").resolve())
        skip_yt_upload = False
        if not os.path.exists(client_secrets_file):
            skip_yt_upload = True
            emit(
                "[-] Client secrets file missing. YouTube upload will be skipped.",
                "warning",
            )
            emit(
                "[-] Please download the client_secret.json from Google Cloud Platform and store this inside the /Backend directory.",
                "error",
            )

        if not skip_yt_upload:
            video_category_id = os.getenv("YOUTUBE_CATEGORY_ID", "28")
            privacy_status = os.getenv("YOUTUBE_PRIVACY_STATUS", "private")
            # e.g. "Educational content only, not financial advice."
            footer = os.getenv("YOUTUBE_DESCRIPTION_FOOTER", "").strip()
            # Shorts point viewers to the newest long video (Shorts -> long-form funnel)
            latest = None
            links = []
            if video_format == "short":
                try:
                    teaser = data.get("longTeaser")
                    latest = (teaser["id"], teaser["title"]) if teaser else latest_long_video()
                    if latest:
                        links.append(f"🎬 Watch the full story: https://youtu.be/{latest[0]}")
                except Exception as link_err:
                    emit(f"[-] Could not find a long video to link: {link_err}", "warning")
            # One-tap subscribe link (?sub_confirmation=1)
            subscribe_link = os.getenv("YOUTUBE_SUBSCRIBE_LINK", "").strip()
            if subscribe_link:
                links.append(f"🔔 Subscribe for a new video every day: {subscribe_link}")
            # Search and previews show only the first ~125 characters: the video's own hook stays there,
            # the links follow its first paragraph
            from craft import preview_first

            description = preview_first(description, "\n\n".join(links))
            # Trending hashtags from the top videos in our lane that match this topic, instead of the
            # ones the AI made up (Backend/hashtags.py, refreshed by the research runs)
            from hashtags import pick as trending_hashtags

            description = re.sub(r"(\s*#\w+)+\s*$", "", description).rstrip()
            # vidIQ-style SEO: main keyword from real YouTube searches, the top-ranking videos' tags,
            # a description line naming the searches, and an SEO score in the log
            try:
                import seo
                from youtube import get_authenticated_service as _yt

                optimized = seo.optimize(title, data["videoSubject"], description, list(keywords), _yt(),
                                         log=lambda m: emit(m, "info"))
                keywords = optimized["tags"]
                description = seo.improve_description(description, optimized["description_line"])
            except Exception as seo_err:
                emit(f"[-] SEO step skipped: {seo_err}", "warning")
            # Chapters for long videos (yt-chapters skill), timed from the subtitles
            if video_format == "long" and subtitles_path:
                try:
                    from craft import chapters, name_sections

                    block = chapters(subtitles_path, name_sections(
                        [p for p in re.split(r"\n\s*\n", script) if p.strip()]), log=lambda m: emit(m, "info"))
                    if block:
                        description = f"{description}\n\n{block}"
                except Exception as chapter_err:
                    emit(f"[-] Chapters skipped: {chapter_err}", "warning")
            description = f"{description}\n\n" + trending_hashtags(
                f"{title} {data['videoSubject']} {' '.join(keywords)}", video_format == "short")
            video_metadata = {
                "video_path": final_output_path,
                "title": title,
                "description": "\n\n".join(
                    part for part in (description, music_credit, footer) if part
                ),
                "category": video_category_id,
                "keywords": ",".join(keywords),
                "privacyStatus": privacy_status,
            }

            try:
                video_response = upload_video(
                    video_path=video_metadata["video_path"],
                    title=video_metadata["title"],
                    description=video_metadata["description"],
                    category=video_metadata["category"],
                    keywords=video_metadata["keywords"],
                    privacy_status=video_metadata["privacyStatus"],
                )
                emit(f"Uploaded video ID: {video_response.get('id')}", "success")

                # Thumbnail failures shouldn't fail an already-uploaded video
                try:
                    thumb_size = (1280, 720) if video_format == "long" else (1080, 1920)
                    import visuals as _visuals

                    from notify import custom_thumbnail

                    custom = custom_thumbnail(os.getenv("THUMB_CHANNEL", "elite")) if video_format == "long" else None
                    ai_thumb = None
                    if not custom and video_format == "long" and (os.getenv("OPENAI_API_KEY") or Path(__file__).with_name("openai_key.txt").exists()):
                        # A designed, clickable thumbnail from OpenAI (Backend/thumbnail_ai.py)
                        try:
                            from thumbnail_ai import make as ai_thumbnail

                            # An art-directed concept for this exact video, drawn under the house style guide
                            ai_thumb = ai_thumbnail(title, str(Path(TEMP_DIR) / "ai_thumbnail.jpg"),
                                                    context=script[:1500], look=os.getenv("IMAGE_PROMPT_KIND", ""))
                            emit("[+] AI thumbnail generated", "info")
                        except Exception as err:
                            emit(f"[-] AI thumbnail failed, using the designed one: {err}", "warning")
                    if custom:
                        thumbnail_path = str(custom)
                    elif ai_thumb:
                        thumbnail_path = ai_thumb
                    elif video_format == "long" and visual_mode == "ai_images" and _visuals.LAST_SCENE_IMAGES:
                        thumbnail_path = designed_thumbnail(title, script, _visuals.LAST_SCENE_IMAGES[0], emit=emit)
                    elif visual_mode == "ai_images" and _visuals.LAST_SCENE_IMAGES:
                        word = f"PART {series['part']}" if series else thumbnail_word(title)
                        thumbnail_path = generate_bold_thumbnail(
                            _visuals.LAST_SCENE_IMAGES[0], word, size=thumb_size
                        )
                    else:
                        thumbnail_path = generate_thumbnail(combined_video_path, title, size=thumb_size)
                    set_thumbnail(video_response.get("id"), thumbnail_path)
                    emit("[+] Custom thumbnail set.", "success")
                    if video_format == "long":
                        from notify import posted_alert

                        posted_alert(os.getenv("THUMB_CHANNEL", "elite"), title,
                                     f"https://youtu.be/{video_response.get('id')}", bool(custom))
                except Exception as thumb_err:
                    emit(
                        f"[-] Could not set thumbnail (is the channel phone-verified?): {thumb_err}",
                        "warning",
                    )

                # Group uploads in a playlist so viewers binge (more watch time)
                playlist_titles = [os.getenv("YOUTUBE_PLAYLIST", "").strip()]
                if series:
                    playlist_titles.append(series["title"].title())
                if data.get("playlist"):
                    playlist_titles.append(data["playlist"])
                binge_link = ""
                for playlist_title in [t for t in playlist_titles if t]:
                    try:
                        playlist_id = add_to_playlist(video_response.get("id"), playlist_title)
                        emit(f"[+] Added to playlist: {playlist_title}", "success")
                        if playlist_title == data.get("playlist") or (series and playlist_title == series["title"].title()):
                            binge_link = f"📚 Watch every {playlist_title} episode: https://www.youtube.com/playlist?list={playlist_id}"
                    except Exception as playlist_err:
                        emit(f"[-] Could not add to playlist: {playlist_err}", "warning")

                # First comment: the topic's question, the series playlist and the full video
                comment_lines = [data.get("commentAsk", ""), binge_link]
                if os.getenv("YOUTUBE_SUBSCRIBE_LINK", "").strip():
                    comment_lines.append(f"🔔 Subscribe: {os.getenv('YOUTUBE_SUBSCRIBE_LINK').strip()}")
                if latest:
                    # A teaser's comment leads with its full video
                    comment_lines.insert(0 if data.get("longTeaser") else len(comment_lines),
                                         f"▶ Watch the full video: https://youtu.be/{latest[0]} ({latest[1]})")
                comment_text = "\n\n".join(line for line in comment_lines if line)
                if comment_text:
                    try:
                        post_comment(video_response.get("id"), comment_text)
                    except Exception as comment_err:
                        emit(f"[-] Could not post the first comment: {comment_err}", "warning")
            except HttpError as err:
                emit(
                    f"An HTTP error {err.resp.status} occurred:\n{err.content}", "error"
                )


    emit(f"[+] Video generated: {final_video_path}!", "success")

    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/f", "/im", "ffmpeg.exe"],
            check=False,
            capture_output=True,
            text=True,
        )
    elif shutil.which("pkill"):
        subprocess.run(
            ["pkill", "-f", "ffmpeg"],
            check=False,
            capture_output=True,
            text=True,
        )

    return final_video_path

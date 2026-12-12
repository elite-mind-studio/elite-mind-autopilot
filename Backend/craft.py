"""
Packaging and retention craft, adapted from the yt-script / yt-package / yt-chapters skills
(https://github.com/Jakeschincariol/youtube-agent-skill, MIT; the scorers are vendored in Backend/ytkit):

- upgrade_hook(): write 5 alternative openings on 5 of the 21 hook formulas, score them all with
  hookscore (specificity, talking to "you", stakes, curiosity, length; weakest-link weighted) and swap in
  the best one when it clearly beats the current opening. Only facts already in the script are allowed.
- pick_title(): score title options with the title checker (desktop 60 / mobile 40 character cuts,
  concrete number or name, no vague words, subject up front, no repeat of the thumbnail words).
- chapters(): YouTube chapters for a long video from the subtitle timings (starts at 0:00, at least
  three chapters, each at least 10 seconds, or YouTube silently ignores them).
"""
import json
import random
import re
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from ytkit import hookscore, title as title_lint

HOOKS = json.loads((Path(__file__).parent / "ytkit" / "hooks.json").read_text(encoding="utf-8"))


def _chat(prompt: str) -> str:
    from research import _chat as chat  # OpenAI when a key is set, else the free models

    return chat(prompt)


def hook_score(text: str) -> int:
    return hookscore.score(" ".join(text.split()))[1]


def upgrade_hook(script: str, video_title: str, subject: str, log: Callable = print, margin: int = 8) -> str:
    """Return the script with a stronger first paragraph if one of 5 formula-based options scores higher."""
    paragraphs = [p for p in re.split(r"\n\s*\n", script.strip()) if p.strip()]
    if len(paragraphs) < 2:
        return script
    current = paragraphs[0]
    formulas = random.sample(HOOKS["hooks"], 5)
    listing = "\n".join(f'- {f["name"]}: {f["shape"]} Example: "{f["example"]}"' for f in formulas)
    reply = _chat(f"""Write 5 alternative OPENINGS for this short narrated video, one per hook formula below.
Video title: {video_title}
Topic: {subject}

Hook formulas:
{listing}

Rules: {" ".join(HOOKS["rules"])}
- Each opening is 1-2 spoken sentences, 9 to 30 words, and must lead naturally into the rest of the script.
- Use ONLY facts, numbers and names that already appear in the script. Never invent a number or source.
- Confirm what the title promises in the first sentence, in NEW words: never read the title out or reuse
  a run of its words. Start inside the idea (a fact, a scene, a warning, a question to "you").
- No greetings, no channel name, no "in this video", no subscribe ask.

The script (its first paragraph is the opening to replace):
{script[:3000]}

Return ONLY JSON: {{"openings": ["...", "...", "...", "...", "..."]}}""")
    try:
        options = [str(o).strip() for o in json.loads(re.search(r"\{.*\}", reply, re.DOTALL).group(0))["openings"]]
    except (AttributeError, KeyError, json.JSONDecodeError, TypeError):
        log("[-] Hook upgrade: no usable options")
        return script
    # Facts check: an option may not bring in numbers the script does not contain
    allowed = {n.strip(".,") for n in re.findall(r"\d[\d,.]*", f"{script} {video_title}")}
    title_words = re.findall(r"[a-z0-9']+", video_title.lower())
    title_runs = {" ".join(title_words[i:i + 4]) for i in range(len(title_words) - 3)}

    def recites_title(option):
        # The scorer rewards numbers and "you", so reading the title out would "win"; it is a weak opener
        o = " ".join(re.findall(r"[a-z0-9']+", option.lower()))
        return any(run in o for run in title_runs) or re.search(r"(in this video|this video will)", o)

    kept = [o for o in options if o and not recites_title(o)
            and {n.strip(".,") for n in re.findall(r"\d[\d,.]*", o)} <= allowed]
    if len(kept) < len(options):
        log(f"[*] Hook upgrade: {len(options) - len(kept)} option(s) dropped (new numbers or reciting the title)")
    now = hook_score(current)
    scored = sorted(((hook_score(o), o) for o in kept), reverse=True)
    if not scored:
        log(f"[*] Hook kept ({now}; no clean alternative)")
        return script
    best_score, best = scored[0]
    if best_score >= now + margin:
        log(f"[+] Hook upgraded ({now} -> {best_score}): {best}")
        return "\n\n".join([best] + paragraphs[1:])
    log(f"[*] Hook kept ({now}; best alternative scored {best_score})")
    return script


def pick_title(options: List[str], thumb: str = "", short: bool = False, log: Callable = print) -> str:
    """Best title by the title checker (Shorts favour the 40-character mobile cut)."""
    def rank(t):
        result = title_lint.check(t, thumb or None)
        return result["score"] - (8 if short and len(t) > 50 else 0)

    options = [o.strip().strip('"') for o in options if o and o.strip()]
    if not options:
        return ""
    best = max(options, key=rank)
    log(f"[+] Title: {best} (score {rank(best)} of {len(options)} options)")
    return best


def title_report(video_title: str, thumb: str = "", log: Callable = print) -> None:
    """Log the checker's verdict on a fixed title (hand-made titles are never changed)."""
    result = title_lint.check(video_title, thumb or None)
    issues = "; ".join(f"{k}: {v}" for k, v in result["issues"])
    log(f"[*] Title check {result['score']}/100" + (f" - {issues}" if issues else ""))


def _srt_words(srt_path: str) -> List[Tuple[float, str]]:
    """(start seconds, word) for every spoken word in an .srt file."""
    text = Path(srt_path).read_text(encoding="utf-8", errors="ignore")
    out = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.strip().splitlines()
        stamp = next((l for l in lines if "-->" in l), "")
        match = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)", stamp.strip())
        if not match:
            continue
        h, m, s, ms = (int(x) for x in match.groups())
        start = h * 3600 + m * 60 + s + ms / 1000
        body = " ".join(l for l in lines if "-->" not in l and not l.strip().isdigit())
        out += [(start, w) for w in re.findall(r"[a-z0-9']+", body.lower())]
    return out


def chapters(srt_path: str, sections: List[Tuple[str, str]], log: Callable = print) -> str:
    """
    A description chapter block from (first words of a section, chapter name) pairs, timed by finding
    each section's opening words in the subtitles. Empty when YouTube's rules cannot be met.
    """
    words = _srt_words(srt_path)
    if not words:
        return ""
    stream = [w for _, w in words]
    marks, cursor = [], 0
    for opening, name in sections:
        key = re.findall(r"[a-z0-9']+", opening.lower())[:4]
        if not key:
            continue
        for i in range(cursor, len(stream) - len(key) + 1):
            if stream[i:i + len(key)] == key:
                marks.append((words[i][0], name))
                cursor = i + len(key)
                break
    if not marks:
        return ""
    marks[0] = (0.0, marks[0][1])  # YouTube requires the first chapter at 0:00
    kept = [marks[0]]
    for t, name in marks[1:]:
        if t - kept[-1][0] >= 10:  # every chapter at least 10 seconds
            kept.append((t, name))
    if len(kept) < 3:
        log("[-] Chapters: fewer than 3 usable sections, skipped")
        return ""
    stamp = lambda t: f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{int(t % 60):02d}" if t >= 3600 else f"{int(t // 60)}:{int(t % 60):02d}"
    block = "Chapters:\n" + "\n".join(f"{stamp(t)} {name}" for t, name in kept)
    log(f"[+] {len(kept)} chapters added")
    return block


def name_sections(paragraphs: List[str], count: int = 7) -> List[Tuple[str, str]]:
    """Split a long script into about `count` sections and name each in 2-5 words (one AI call)."""
    if len(paragraphs) < 3:
        return []
    size = max(1, round(len(paragraphs) / count))
    groups = [paragraphs[i:i + size] for i in range(0, len(paragraphs), size)]
    listing = "\n\n".join(f"[{i + 1}] " + " ".join(g)[:600] for i, g in enumerate(groups))
    reply = _chat(f"""Name each section of this video for YouTube chapters: 2 to 5 words each, specific and
curious (e.g. "The Cyberball Experiment", "Why Silence Feels Like Rejection"), the first one is the intro.
Return ONLY JSON: {{"names": ["...", ...]}} with exactly {len(groups)} names.

{listing}""")
    try:
        names = json.loads(re.search(r"\{.*\}", reply, re.DOTALL).group(0))["names"]
    except (AttributeError, KeyError, json.JSONDecodeError):
        return []
    return [(g[0], str(n).strip()) for g, n in zip(groups, names) if str(n).strip()]


def preview_first(description: str, subscribe_line: str) -> str:
    """
    YouTube shows only the first ~125 characters of a description in search and previews: keep the
    video's own hook there and move the subscribe link after the first paragraph.
    """
    body = description.replace(subscribe_line, "").strip() if subscribe_line else description.strip()
    if not subscribe_line:
        return body
    head, sep, rest = body.partition("\n\n")
    return f"{head}\n\n{subscribe_line}\n\n{rest}".strip() if sep else f"{body}\n\n{subscribe_line}"

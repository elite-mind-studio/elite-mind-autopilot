"""
Detailed, clean YouTube thumbnails with OpenAI.

Two steps: a small text model acts as "art director" and designs one concept for this exact video
(one visual idea + 2-3 words), then the image model draws it under a fixed style guide (one subject,
clean background, sharp detail, bold readable text, high contrast, no clutter).

The key comes from OPENAI_API_KEY or Backend/openai_key.txt (gitignored, never printed).
Drawn at 2560x1440 (exactly 16:9, so nothing is cropped off), then downsized to YouTube's 1280x720 with a
light sharpen and full-color JPEG (no chroma blur on text edges): a crisp, detailed thumbnail.

    python Backend/thumbnail_ai.py "<video title>" <out.jpg> ["<topic / script summary>"]
"""
import base64
import io
import json
import os
import sys
from pathlib import Path

import requests
from PIL import Image, ImageFilter, ImageOps

KEY_FILE = Path(__file__).resolve().parent / "openai_key.txt"
API = "https://api.openai.com/v1"

# The house style every thumbnail follows, whatever the concept
STYLE_GUIDE = """Style rules (follow strictly):
- 16:9 YouTube thumbnail, ultra sharp, highly detailed, professional digital art with cinematic lighting.
- Beautiful and premium: a richly detailed, polished illustration (intricate textures in skin, fabric, fur,
  feathers, metal and wood; glowing warm light, depth and atmosphere), like a movie poster or a top creator's
  thumbnail, never flat, plain or cheap-looking.
- Tack-sharp focus on the subject: crisp edges, fine texture detail, high micro-contrast, no motion blur,
  no haze, no soft focus on the subject (only the background may be softly blurred).
- ONE clear main subject, large in frame (taking 40-60% of the image), placed on the right or left third.
- The text sits on the opposite side, in empty space, never covering the subject's face.
- Clean, uncluttered background with depth (soft blur or simple dark gradient); no busy patterns, no extra objects.
- Strong contrast: the subject is rim-lit and pops off the background; one accent color.
- Text: the exact words given, huge bold condensed sans-serif in capitals, with a thick dark outline or
  shadow, perfectly spelled, at most 2 lines, readable at phone size, kept fully inside the frame with a
  clear margin (at least 6% of the width/height) from every edge, never touching or cut by the border. No other text anywhere: no small
  labels, captions, signs, notes or writing on objects, no logos, no watermarks.
- Expressive human emotion when a person is shown (surprise, realization, concern), realistic hands and face."""


def _key() -> str:
    key = os.getenv("OPENAI_API_KEY", "").strip() or (KEY_FILE.read_text(encoding="utf-8").strip() if KEY_FILE.exists() else "")
    if not key:
        raise RuntimeError("No OpenAI key: set OPENAI_API_KEY or create Backend/openai_key.txt")
    return key


def reference_thumbnails(count: int = 3) -> list:
    """
    The most-viewed English long videos' thumbnails from the daily niche research (research/report.json), so the
    art director learns from what gets clicked now instead of guessing (the Thumbmagic idea, Dec 2026).
    """
    report = Path(__file__).resolve().parent.parent / "research" / "report.json"
    try:
        rows = json.loads(report.read_text(encoding="utf-8")).get("top", [])
    except (OSError, ValueError):
        return []
    english = [r for r in rows if r.get("type") == "long" and r.get("thumbnail")
               and all(ord(ch) < 0x250 for ch in r.get("title", ""))]
    return [r["thumbnail"] for r in sorted(english, key=lambda r: -r.get("views", 0))[:count]]


def design(title: str, context: str = "", look: str = "") -> dict:
    """Art-director step: one concept for this video. Returns {"words", "scene", "accent"}."""
    brief = f"Video title: {title}\nTopic: {context[:1500]}\nChannel look: {look or 'dark, premium, gold accents'}"
    refs = reference_thumbnails()
    if refs:
        brief += ("\n\nThe images are the most-clicked thumbnails in this niche right now. Learn WHY they get clicked "
                  "(composition, emotion, contrast, how few words, where the eye goes) and apply those principles; "
                  "never copy their scene, person, text or layout.")
        try:
            return _design_call([{"type": "text", "text": brief}]
                                + [{"type": "image_url", "image_url": {"url": u}} for u in refs], title)
        except RuntimeError as err:
            print(f"[-] Thumbnail concept with references failed, retrying without: {err}", flush=True)
    return _design_call(brief, title)


def _design_call(user_content, title: str) -> dict:
    response = requests.post(
        f"{API}/chat/completions",
        headers={"Authorization": f"Bearer {_key()}"},
        json={
            "model": os.getenv("OPENAI_TEXT_MODEL", "gpt-5.4-mini"),
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": (
                    "You are the art director behind the most-clicked thumbnails on YouTube (MrBeast, Veritasium, "
                    "Ryan Trahan level). Design ONE scroll-stopping thumbnail that a phone viewer cannot ignore, "
                    "without lying about the video. Rules: one bold, surprising visual twist that makes the brain "
                    "ask 'wait, what?' (an impossible contrast, a dramatic before/after, an object at a shocking "
                    "scale, a moment frozen at its peak), never a generic stock image; if a person is shown, an "
                    "exaggerated, readable emotion (shock, disbelief, fear, triumph) with eyes looking at the key "
                    "object; vivid saturated colors with one strong complementary accent; dramatic rim light and a "
                    "darker background so the subject pops; still clean, with one subject and no clutter. Add 2 or "
                    "3 punchy words that ADD curiosity instead of repeating the title, read as ONE short phrase "
                    "(never a list, no commas), like 'EAT IT?', 'HE WAITED', 'BIG MISTAKE', 'NOBODY NOTICED'. "
                    "Reply as JSON: "
                    "{\"words\": \"2-3 WORDS\", \"scene\": \"one detailed paragraph: the subject, its exaggerated "
                    "emotion, the visual twist, camera angle and composition, lighting and colors\", "
                    "\"accent\": \"one accent color\"}.")},
                {"role": "user", "content": user_content},
            ],
        },
        timeout=90,
    )
    if not response.ok:
        raise RuntimeError(f"OpenAI text error {response.status_code}: {response.text[:300]}")
    concept = json.loads(response.json()["choices"][0]["message"]["content"])
    concept["words"] = " ".join(str(concept.get("words", "")).upper().split()[:3]) or title.upper()[:20]
    return concept


def generate(prompt: str, out_path: str, quality: str = "") -> str:
    """Draw `prompt` as a 16:9 image and save it as a sharp 1280x720 JPEG (YouTube's size, under 2 MB)."""
    response = requests.post(
        f"{API}/images/generations",
        headers={"Authorization": f"Bearer {_key()}"},
        # 2560x1440 is exactly 16:9 (sides must be multiples of 16), so the text is never cropped off;
        # downsizing 2x gives crisper edges than drawing at 1280x720
        json={"model": os.getenv("OPENAI_IMAGE_MODEL", "gpt-image-2"), "prompt": prompt,
              "size": os.getenv("OPENAI_IMAGE_SIZE", "2560x1440"),
              "quality": quality or os.getenv("OPENAI_IMAGE_QUALITY", "high"), "n": 1},
        timeout=400,
    )
    if not response.ok:
        raise RuntimeError(f"OpenAI image error {response.status_code}: {response.text[:300]}")
    image = Image.open(io.BytesIO(base64.b64decode(response.json()["data"][0]["b64_json"]))).convert("RGB")
    image = ImageOps.fit(image, (1280, 720), Image.LANCZOS)
    # Light sharpen after the downsize; full-color JPEG (subsampling 0) keeps colored text edges crisp
    image = image.filter(ImageFilter.UnsharpMask(radius=1.1, percent=70, threshold=2))
    for jpeg_quality in (95, 90, 85):
        image.save(out_path, "JPEG", quality=jpeg_quality, subsampling=0, optimize=True)
        if os.path.getsize(out_path) < 2_000_000:  # YouTube's thumbnail limit
            break
    return out_path


def make(title: str, out_path: str, context: str = "", look: str = "") -> str:
    """Design a concept for this video, then draw it under the house style guide."""
    concept = design(title, context, look)
    prompt = (f"{concept['scene']}\n\nText on the thumbnail, exactly: \"{concept['words']}\". "
              f"Accent color: {concept.get('accent', 'gold')}.\n\n{STYLE_GUIDE}")
    print(f"[+] Thumbnail concept: {concept['words']} | {concept['scene'][:140]}", flush=True)
    return generate(prompt, out_path)


if __name__ == "__main__":
    print(make(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else ""))

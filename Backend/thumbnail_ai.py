"""
Detailed, clean YouTube thumbnails with OpenAI.

Two steps: a small text model acts as "art director" and designs one concept for this exact video
(one visual idea + 2-3 words), then the image model draws it under a fixed style guide (one subject,
clean background, sharp detail, bold readable text, high contrast, no clutter).

The key comes from OPENAI_API_KEY or Backend/openai_key.txt (gitignored, never printed).
Output is a 1280x720 JPEG, YouTube's thumbnail size.

    python Backend/thumbnail_ai.py "<video title>" <out.jpg> ["<topic / script summary>"]
"""
import base64
import io
import json
import os
import sys
from pathlib import Path

import requests
from PIL import Image, ImageOps

KEY_FILE = Path(__file__).resolve().parent / "openai_key.txt"
API = "https://api.openai.com/v1"

# The house style every thumbnail follows, whatever the concept
STYLE_GUIDE = """Style rules (follow strictly):
- 16:9 YouTube thumbnail, ultra sharp, highly detailed, professional digital art with cinematic lighting.
- ONE clear main subject, large in frame (taking 40-60% of the image), placed on the right or left third.
- The text sits on the opposite side, in empty space, never covering the subject's face.
- Clean, uncluttered background with depth (soft blur or simple dark gradient); no busy patterns, no extra objects.
- Strong contrast: the subject is rim-lit and pops off the background; one accent color.
- Text: the exact words given, huge bold condensed sans-serif in capitals, with a thick dark outline or
  shadow, perfectly spelled, at most 2 lines, readable at phone size. No other text anywhere: no small
  labels, captions, signs, notes or writing on objects, no logos, no watermarks.
- Expressive human emotion when a person is shown (surprise, realization, concern), realistic hands and face."""


def _key() -> str:
    key = os.getenv("OPENAI_API_KEY", "").strip() or (KEY_FILE.read_text(encoding="utf-8").strip() if KEY_FILE.exists() else "")
    if not key:
        raise RuntimeError("No OpenAI key: set OPENAI_API_KEY or create Backend/openai_key.txt")
    return key


def design(title: str, context: str = "", look: str = "") -> dict:
    """Art-director step: one concept for this video. Returns {"words", "scene", "accent"}."""
    response = requests.post(
        f"{API}/chat/completions",
        headers={"Authorization": f"Bearer {_key()}"},
        json={
            "model": os.getenv("OPENAI_TEXT_MODEL", "gpt-5.4-mini"),
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": (
                    "You are a top YouTube thumbnail art director. Design ONE thumbnail concept that makes a viewer "
                    "curious enough to click, without lying about the video. Think of the single strongest visual "
                    "metaphor for this exact topic (not a generic image), and 2 or 3 punchy words that ADD curiosity "
                    "instead of repeating the title. Reply as JSON: {\"words\": \"2-3 WORDS\", \"scene\": \"one detailed "
                    "paragraph describing the subject, its emotion, the key object or metaphor, the composition and "
                    "lighting\", \"accent\": \"one accent color\"}.")},
                {"role": "user", "content": f"Video title: {title}\nTopic: {context[:1500]}\nChannel look: {look or 'dark, premium, gold accents'}"},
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
    """Draw `prompt` as a 16:9 image and save it as a 1280x720 JPEG."""
    response = requests.post(
        f"{API}/images/generations",
        headers={"Authorization": f"Bearer {_key()}"},
        json={"model": os.getenv("OPENAI_IMAGE_MODEL", "gpt-image-2"), "prompt": prompt, "size": "1536x1024",
              "quality": quality or os.getenv("OPENAI_IMAGE_QUALITY", "high"), "n": 1},
        timeout=300,
    )
    if not response.ok:
        raise RuntimeError(f"OpenAI image error {response.status_code}: {response.text[:300]}")
    image = Image.open(io.BytesIO(base64.b64decode(response.json()["data"][0]["b64_json"]))).convert("RGB")
    ImageOps.fit(image, (1280, 720), Image.LANCZOS).save(out_path, "JPEG", quality=92)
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

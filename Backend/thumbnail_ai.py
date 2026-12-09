"""
Eye-catching YouTube thumbnails with OpenAI's image model.

The key comes from OPENAI_API_KEY or Backend/openai_key.txt (gitignored, never printed).
Output is a 1280x720 JPEG, YouTube's thumbnail size.

    python Backend/thumbnail_ai.py "<prompt>" <out.jpg>
"""
import base64
import io
import os
import sys
from pathlib import Path

import requests
from PIL import Image, ImageOps

KEY_FILE = Path(__file__).resolve().parent / "openai_key.txt"


def _key() -> str:
    key = os.getenv("OPENAI_API_KEY", "").strip() or (KEY_FILE.read_text(encoding="utf-8").strip() if KEY_FILE.exists() else "")
    if not key:
        raise RuntimeError("No OpenAI key: set OPENAI_API_KEY or create Backend/openai_key.txt")
    return key


def generate(prompt: str, out_path: str, quality: str = "medium") -> str:
    """Generate a 16:9 thumbnail for `prompt` and save it as a 1280x720 JPEG."""
    response = requests.post(
        "https://api.openai.com/v1/images/generations",
        headers={"Authorization": f"Bearer {_key()}"},
        json={"model": os.getenv("OPENAI_IMAGE_MODEL", "gpt-image-2"), "prompt": prompt, "size": "1536x1024", "quality": quality, "n": 1},
        timeout=240,
    )
    if not response.ok:
        raise RuntimeError(f"OpenAI image error {response.status_code}: {response.text[:300]}")
    image = Image.open(io.BytesIO(base64.b64decode(response.json()["data"][0]["b64_json"]))).convert("RGB")
    ImageOps.fit(image, (1280, 720), Image.LANCZOS).save(out_path, "JPEG", quality=90)
    return out_path


if __name__ == "__main__":
    print(generate(sys.argv[1], sys.argv[2]))

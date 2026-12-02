"""
Deploy scheduler/worker.js to Cloudflare Workers with a 15-minute cron trigger.

Reads CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_API_TOKEN from .env and the GitHub dispatch token from
Backend/github_dispatch_token.txt (stored as a Worker secret; never printed).

    python scheduler/deploy.py
"""
import json
import os
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
ACCOUNT = os.environ["CLOUDFLARE_ACCOUNT_ID"].strip()
HEADERS = {"Authorization": f"Bearer {os.environ['CLOUDFLARE_API_TOKEN'].strip()}"}
NAME = "elite-mind-scheduler"
API = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/workers/scripts/{NAME}"


def check(response, step):
    body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
    if not response.ok or not body.get("success", True):
        raise SystemExit(f"[-] {step} failed: HTTP {response.status_code} {json.dumps(body.get('errors', response.text[:300]))}")
    print(f"[+] {step}")


metadata = {"main_module": "worker.js", "compatibility_date": "2026-11-01"}
check(requests.put(API, headers=HEADERS, files={
    "metadata": (None, json.dumps(metadata), "application/json"),
    "worker.js": ("worker.js", (ROOT / "scheduler" / "worker.js").read_bytes(), "application/javascript+module"),
}, timeout=60), "Uploaded the worker")

token = (ROOT / "Backend" / "github_dispatch_token.txt").read_text(encoding="utf-8").strip()
check(requests.put(f"{API}/secrets", headers=HEADERS, json={"name": "GITHUB_DISPATCH_TOKEN", "text": token,
                                                           "type": "secret_text"}, timeout=60), "Saved the GitHub key as a secret")

check(requests.put(f"{API}/schedules", headers=HEADERS, json=[{"cron": "*/15 * * * *"}], timeout=60),
      "Set the 15-minute timer")

# A workers.dev address for the health page (optional)
r = requests.post(f"{API}/subdomain", headers=HEADERS, json={"enabled": True}, timeout=60)
print("[+] Health page enabled" if r.ok else f"[*] Health page not enabled ({r.status_code}); the timer works without it")

#!/usr/bin/env python3
"""YouTube OAuth helper - generates the YOUTUBE_REFRESH_TOKEN value.

Flow (works on any device):
  1. Create OAuth credentials in Google Cloud Console (Desktop app) with the
     YouTube Data API v3 + YouTube Analytics API enabled.
  2. Run this script and open the printed URL in any browser.
  3. Approve access. The browser lands on a http://localhost... page that
     may say "can't connect" - that is fine: copy the FULL address-bar URL
     and paste it back here.
  4. The script exchanges it for a refresh token and writes it into
     backend/.env automatically.

IMPORTANT (Google policy): an OAuth app left in "Testing" status issues
refresh tokens that expire after 7 days. In Google Cloud Console -> OAuth
consent screen, set the app to "In production" for long-lived tokens.
"""
from __future__ import annotations

import re
import sys
import urllib.parse
from pathlib import Path

import httpx

BACKEND_ENV = Path(__file__).resolve().parents[1] / "backend" / ".env"
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REDIRECT_URI = "http://localhost:8766"


def read_env(key: str) -> str:
    if not BACKEND_ENV.exists():
        return ""
    for line in BACKEND_ENV.read_text().splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip()
    return ""


def write_env(key: str, value: str) -> None:
    text = BACKEND_ENV.read_text() if BACKEND_ENV.exists() else ""
    line = f"{key}={value}"
    if re.search(rf"^{re.escape(key)}=.*$", text, flags=re.M):
        text = re.sub(rf"^{re.escape(key)}=.*$", line, text, flags=re.M)
    else:
        text = text.rstrip() + ("\n" if text and not text.endswith("\n") else "") + line + "\n"
    BACKEND_ENV.write_text(text)


def main() -> int:
    client_id = read_env("YOUTUBE_CLIENT_ID") or input("YOUTUBE_CLIENT_ID: ").strip()
    client_secret = read_env("YOUTUBE_CLIENT_SECRET") or input("YOUTUBE_CLIENT_SECRET: ").strip()
    if not client_id or not client_secret:
        print("Missing client id/secret.")
        return 1

    params = {
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
    }
    url = f"{AUTH_URL}?{urllib.parse.urlencode(params)}"
    print("\n1) Open this URL in your browser and approve access:\n")
    print(url)
    print("\n2) After approving, copy the FULL URL from the address bar")
    print(f"   (it starts with {REDIRECT_URI} and may show an error page).\n")
    landed = input("Paste the full redirect URL here: ").strip()
    code = None
    if "code=" in landed:
        code = urllib.parse.parse_qs(urllib.parse.urlparse(landed).query).get("code", [None])[0]
    if not code:
        print("No authorization code found in that URL.")
        return 1

    r = httpx.post(TOKEN_URL, data={
        "code": code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": REDIRECT_URI,
        "grant_type": "authorization_code",
    }, timeout=30)
    if r.status_code != 200:
        print(f"Token exchange failed ({r.status_code}): {r.text[:400]}")
        return 1
    data = r.json()
    refresh = data.get("refresh_token")
    if not refresh:
        print("No refresh token returned - revoke prior grants at "
              "https://myaccount.google.com/permissions and retry with prompt=consent.")
        return 1

    write_env("YOUTUBE_CLIENT_ID", client_id)
    write_env("YOUTUBE_CLIENT_SECRET", client_secret)
    write_env("YOUTUBE_REFRESH_TOKEN", refresh)
    print(f"\n✓ Refresh token saved to {BACKEND_ENV}")
    print("  Restart the backend to pick it up: scripts/stop.sh && scripts/start.sh")
    return 0


if __name__ == "__main__":
    sys.exit(main())

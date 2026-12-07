"""YouTube Data API v3 client: OAuth, channel info, trend search, resumable upload.

Only one Google account is connected (single-user tool). Tokens live in SQLite.
Quota note: search.list costs 100 units per call; the default daily quota is 10,000.
"""
import os
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from . import db
from .config import settings

PROVIDER = "youtube"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
)


class YouTubeError(Exception):
    pass


def is_configured() -> bool:
    return bool(settings.google_client_id and settings.google_client_secret)


def auth_url(state: str) -> str:
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.oauth_redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    return f"{AUTH_URL}?{urlencode(params)}"


def _store_token_response(data: dict[str, Any]) -> None:
    db.save_token(
        PROVIDER,
        data["access_token"],
        data.get("refresh_token"),
        time.time() + int(data.get("expires_in", 3600)) - 60,
    )


async def exchange_code(code: str) -> None:
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(TOKEN_URL, data={
            "code": code,
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "redirect_uri": settings.oauth_redirect_uri,
            "grant_type": "authorization_code",
        })
    if resp.status_code != 200:
        raise YouTubeError(f"Token exchange failed: HTTP {resp.status_code}")
    _store_token_response(resp.json())


async def _access_token() -> str:
    tok = db.get_token(PROVIDER)
    if not tok:
        raise YouTubeError("YouTube is not connected. Visit /api/youtube/connect first.")
    if tok["expires_at"] > time.time():
        return tok["access_token"]
    if not tok["refresh_token"]:
        raise YouTubeError("Stored token expired and has no refresh token. Reconnect YouTube.")
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(TOKEN_URL, data={
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "refresh_token": tok["refresh_token"],
            "grant_type": "refresh_token",
        })
    if resp.status_code != 200:
        raise YouTubeError("Could not refresh YouTube token. Reconnect YouTube.")
    data = resp.json()
    _store_token_response(data)
    return data["access_token"]


async def _get(path: str, params: dict[str, Any]) -> dict[str, Any]:
    token = await _access_token()
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(f"{API}/{path}", params=params,
                                headers={"Authorization": f"Bearer {token}"})
    if resp.status_code != 200:
        raise YouTubeError(f"YouTube API error {resp.status_code}: {resp.text[:200]}")
    return resp.json()


async def my_channel() -> dict[str, Any]:
    data = await _get("channels", {"part": "snippet,statistics", "mine": "true"})
    items = data.get("items", [])
    if not items:
        raise YouTubeError("No YouTube channel found for the connected account")
    ch = items[0]
    return {
        "id": ch["id"],
        "title": ch["snippet"]["title"],
        "subscribers": int(ch["statistics"].get("subscriberCount", 0)),
        "views": int(ch["statistics"].get("viewCount", 0)),
        "videos": int(ch["statistics"].get("videoCount", 0)),
    }


async def search_trends(query: str, max_results: int = 10) -> list[dict[str, Any]]:
    data = await _get("search", {
        "part": "snippet",
        "q": query,
        "type": "video",
        "order": "viewCount",
        "videoDuration": "short",
        "maxResults": max_results,
    })
    return [
        {
            "video_id": it["id"]["videoId"],
            "title": it["snippet"]["title"],
            "channel": it["snippet"]["channelTitle"],
            "published_at": it["snippet"]["publishedAt"],
        }
        for it in data.get("items", [])
        if it.get("id", {}).get("videoId")
    ]


async def upload_video(path: str, title: str, description: str, tags: list[str]) -> str:
    """Resumable upload. Streams the file from disk, so large files are fine."""
    token = await _access_token()
    size = os.path.getsize(path)
    metadata = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": tags[:30],
            "categoryId": "22",
        },
        "status": {
            "privacyStatus": settings.youtube_default_privacy,
            "selfDeclaredMadeForKids": False,
        },
    }
    async with httpx.AsyncClient(timeout=None) as client:
        init = await client.post(
            UPLOAD_URL,
            params={"uploadType": "resumable", "part": "snippet,status"},
            headers={
                "Authorization": f"Bearer {token}",
                "X-Upload-Content-Type": "video/*",
                "X-Upload-Content-Length": str(size),
            },
            json=metadata,
        )
        if init.status_code != 200 or "location" not in init.headers:
            raise YouTubeError(f"Upload init failed: HTTP {init.status_code}")

        with open(path, "rb") as fh:
            done = await client.put(
                init.headers["location"],
                content=fh,
                headers={"Content-Length": str(size), "Content-Type": "video/*"},
            )
    if done.status_code not in (200, 201):
        raise YouTubeError(f"Video upload failed: HTTP {done.status_code}")
    return done.json()["id"]

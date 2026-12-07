"""Server-side Gemini client. The API key never reaches the browser."""
import asyncio
import json

import httpx

from .config import settings

REEL_FIELDS = ("title", "hook", "script", "visualCues", "caption")
RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {f: {"type": "STRING"} for f in REEL_FIELDS},
    "required": list(REEL_FIELDS),
}
RETRY_DELAYS = (1, 2, 4)
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class GeminiError(Exception):
    """Raised when Gemini is unconfigured, unreachable, or returns unusable output."""


def build_prompt(handle: str, niche: str, platform: str, style: str) -> str:
    return (
        "You are Katran AI, an elite viral short-form video strategist and automated editor.\n"
        "Generate a complete, high-retention 35-45 second YouTube Short / Instagram Reel "
        "package tailored for:\n"
        f"- Handle: {handle}\n- Niche: {niche}\n- Platform: {platform}\n- Editing Style: {style}\n\n"
        "Return ONLY valid JSON matching the requested schema."
    )


async def generate_reel(handle: str, niche: str, platform: str, style: str) -> dict[str, str]:
    if not settings.gemini_api_key:
        raise GeminiError("GEMINI_API_KEY is not set on the server")

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.gemini_model}:generateContent"
    )
    payload = {
        "contents": [{"parts": [{"text": build_prompt(handle, niche, platform, style)}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": RESPONSE_SCHEMA,
        },
    }
    headers = {"x-goog-api-key": settings.gemini_api_key}

    data = None
    async with httpx.AsyncClient(timeout=60) as client:
        for attempt in range(len(RETRY_DELAYS) + 1):
            try:
                resp = await client.post(url, json=payload, headers=headers)
                if resp.status_code in RETRYABLE_STATUS and attempt < len(RETRY_DELAYS):
                    await asyncio.sleep(RETRY_DELAYS[attempt])
                    continue
                if resp.status_code != 200:
                    raise GeminiError(f"Gemini returned HTTP {resp.status_code}")
                data = resp.json()
                break
            except httpx.TransportError as exc:
                if attempt == len(RETRY_DELAYS):
                    raise GeminiError(f"Gemini unreachable: {exc}") from exc
                await asyncio.sleep(RETRY_DELAYS[attempt])

    try:
        raw = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(raw)
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
        raise GeminiError("Gemini returned an unexpected response") from exc

    if not all(isinstance(parsed.get(f), str) and parsed[f].strip() for f in REEL_FIELDS):
        raise GeminiError("Gemini response is missing required fields")
    return parsed

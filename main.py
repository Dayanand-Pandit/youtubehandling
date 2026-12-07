"""Katran AI Studio API. Serves the frontend and the backend endpoints from one process."""
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db, gemini, youtube
from .config import settings

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
MAX_VIDEO_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB

@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    os.makedirs(settings.upload_dir, exist_ok=True)
    yield


app = FastAPI(title="Katran AI Studio", version="0.2.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.cors_origins),
    allow_methods=["*"],
    allow_headers=["*"],
)

# OAuth state values issued by /connect and checked on /callback (single-user, in-memory).
_pending_oauth_states: set[str] = set()


class GenerateRequest(BaseModel):
    handle: str = Field(min_length=1, max_length=100)
    niche: str = Field(min_length=1, max_length=300)
    platform: str = Field(min_length=1, max_length=50)
    style: str = Field(min_length=1, max_length=200)


class StageUpdate(BaseModel):
    stage: Literal["making", "scheduled", "posted"]


@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok",
        "gemini_configured": bool(settings.gemini_api_key),
        "youtube_configured": youtube.is_configured(),
    }


@app.post("/api/generate")
async def generate(req: GenerateRequest) -> dict:
    try:
        script = await gemini.generate_reel(req.handle, req.niche, req.platform, req.style)
    except gemini.GeminiError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return db.insert_reel({
        "handle": req.handle,
        "platform": "YouTube Shorts" if req.platform.startswith("Both") else req.platform,
        "niche": req.niche,
        "style": req.style,
        "title": script["title"],
        "hook": script["hook"],
        "script": script["script"],
        "visual_cues": script["visualCues"],
        "caption": script["caption"],
        "qc_score": 0,
    })


@app.get("/api/reels")
def reels() -> list[dict]:
    return db.list_reels()


@app.patch("/api/reels/{reel_id}")
def set_stage(reel_id: str, body: StageUpdate) -> dict:
    if not db.get_reel(reel_id):
        raise HTTPException(status_code=404, detail="Reel not found")
    db.update_reel(reel_id, stage=body.stage)
    return db.get_reel(reel_id)


@app.post("/api/reels/{reel_id}/video")
async def upload_reel_video(reel_id: str, file: UploadFile = File(...)) -> dict:
    if not db.get_reel(reel_id):
        raise HTTPException(status_code=404, detail="Reel not found")
    if not (file.content_type or "").startswith("video/"):
        raise HTTPException(status_code=415, detail="File must be a video")
    target = Path(settings.upload_dir) / f"{reel_id}.mp4"
    written = 0
    with open(target, "wb") as out:
        while chunk := await file.read(1024 * 1024):
            written += len(chunk)
            if written > MAX_VIDEO_BYTES:
                out.close()
                target.unlink(missing_ok=True)
                raise HTTPException(status_code=413, detail="Video exceeds 2 GB limit")
            out.write(chunk)
    db.update_reel(reel_id, video_path=str(target))
    return db.get_reel(reel_id)


@app.post("/api/reels/{reel_id}/publish/youtube")
async def publish_youtube(reel_id: str) -> dict:
    reel = db.get_reel(reel_id)
    if not reel:
        raise HTTPException(status_code=404, detail="Reel not found")
    # Human approval gate: nothing goes live unless a person moved it to "scheduled".
    if reel["stage"] != "scheduled":
        raise HTTPException(status_code=409, detail="Approve the reel (stage 'scheduled') before publishing")
    if not reel["video_path"] or not os.path.exists(reel["video_path"]):
        raise HTTPException(status_code=409, detail="Upload the rendered video first")
    try:
        video_id = await youtube.upload_video(
            reel["video_path"],
            title=reel["title"],
            description=f"{reel['hook']}\n\n{reel['caption']}",
            tags=[t.strip("#") for t in reel["caption"].split() if t.startswith("#")],
        )
    except youtube.YouTubeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    db.update_reel(reel_id, stage="posted", youtube_video_id=video_id)
    return db.get_reel(reel_id)


@app.get("/api/youtube/status")
async def youtube_status() -> dict:
    connected = db.get_token(youtube.PROVIDER) is not None
    return {"configured": youtube.is_configured(), "connected": connected}


@app.get("/api/youtube/connect")
def youtube_connect() -> RedirectResponse:
    if not youtube.is_configured():
        raise HTTPException(status_code=503, detail="GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET not set")
    state = secrets.token_urlsafe(16)
    _pending_oauth_states.add(state)
    return RedirectResponse(youtube.auth_url(state))


@app.get("/api/youtube/callback")
async def youtube_callback(code: str = "", state: str = "", error: str = "") -> RedirectResponse:
    if error:
        raise HTTPException(status_code=400, detail=f"Google declined: {error}")
    if state not in _pending_oauth_states:
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state")
    _pending_oauth_states.discard(state)
    try:
        await youtube.exchange_code(code)
    except youtube.YouTubeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return RedirectResponse("/")


@app.get("/api/youtube/channel")
async def youtube_channel() -> dict:
    try:
        return await youtube.my_channel()
    except youtube.YouTubeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.get("/api/youtube/trends")
async def youtube_trends(q: str = Query(min_length=2, max_length=100)) -> dict:
    try:
        return {"query": q, "results": await youtube.search_trends(q)}
    except youtube.YouTubeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


# Frontend is mounted last so /api/* routes take precedence.
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")

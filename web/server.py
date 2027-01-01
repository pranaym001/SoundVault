"""FastAPI backend serving the modern Music Downloader UI & REST/SSE API."""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from downloader.config import (
    DEFAULT_DOWNLOAD_DIR,
    IS_CLOUD,
    MAX_CONCURRENCY,
    MAX_PLAYLIST_TRACKS,
    QUALITY_PRESETS,
    SAMPLE_RATES,
    SUPPORTED_FORMATS,
    SUPPORTED_PLATFORMS,
    ensure_download_dir,
    load_settings,
    save_settings,
)
from downloader.engine import download_playlist_or_track, download_single_track
from downloader.library import delete_track, get_track_cover, list_library_tracks, resolve_safe_path
from downloader.models import DownloadOptions, PlaylistInfo, TrackInfo
from downloader.resolvers import detect_platform, resolve_link
from downloader.tagger import read_tags

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="SoundVault - Universal Music & Playlist Downloader", version="1.0.0")

# Ensure target download folder exists on startup
ensure_download_dir(DEFAULT_DOWNLOAD_DIR)

# In-memory job manager & preview cache
_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}
_CANCEL_EVENTS: dict[str, threading.Event] = {}
_PREVIEW_CACHE: dict[str, PlaylistInfo] = {}
_SUBSCRIBERS: list[asyncio.Queue[dict[str, Any]]] = []
_MAIN_LOOP: asyncio.AbstractEventLoop | None = None


@app.on_event("startup")
async def _on_startup() -> None:
    global _MAIN_LOOP
    _MAIN_LOOP = asyncio.get_running_loop()


def _broadcast(event: dict[str, Any]) -> None:
    loop = _MAIN_LOOP
    if not loop:
        return
    for q in list(_SUBSCRIBERS):
        try:
            loop.call_soon_threadsafe(q.put_nowait, event)
        except Exception:
            pass


def _active_download_dir() -> Path:
    cfg = load_settings()
    raw = cfg.get("download_dir") or str(DEFAULT_DOWNLOAD_DIR)
    try:
        return ensure_download_dir(raw)
    except Exception:
        return ensure_download_dir(DEFAULT_DOWNLOAD_DIR)


def _pick_folder_native(initial_dir: str) -> str | None:
    """Open a native OS folder selection dialog via tkinter (with topmost focus)."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.wm_attributes("-topmost", 1)
        root.lift()
        root.focus_force()
        chosen = filedialog.askdirectory(
            parent=root,
            initialdir=initial_dir if Path(initial_dir).exists() else str(Path.home()),
            title="Choose folder where songs / playlist should be saved",
            mustexist=False,
        )
        root.destroy()
        return chosen or None
    except Exception:
        return None


def _get_quick_roots() -> list[dict[str, str]]:
    home = Path.home()
    roots: list[dict[str, str]] = [
        {"label": "downloaded music", "path": str(ensure_download_dir(DEFAULT_DOWNLOAD_DIR)), "kind": "shortcut"},
    ]
    for name in ("Music", "Downloads", "Desktop", "Documents"):
        p = home / name
        if p.exists() and p.is_dir():
            roots.append({"label": name, "path": str(p), "kind": "shortcut"})
    if sys.platform == "win32":
        import string

        for letter in string.ascii_uppercase:
            drive = Path(f"{letter}:\\")
            if drive.exists():
                roots.append({"label": f"Drive {letter}:\\", "path": str(drive), "kind": "drive"})
    else:
        roots.append({"label": "Root /", "path": "/", "kind": "drive"})
    return roots


def _list_directories(raw_path: str | None) -> dict[str, Any]:
    target = Path(raw_path).expanduser() if raw_path else _active_download_dir()
    if not target.exists() or not target.is_dir():
        target = _active_download_dir()
    target = target.resolve()
    parent = str(target.parent) if target.parent != target else None
    dirs: list[dict[str, str]] = []
    try:
        entries = sorted(target.iterdir(), key=lambda p: p.name.lower())
        for entry in entries:
            try:
                if entry.is_dir() and not entry.name.startswith("$"):
                    dirs.append({"name": entry.name, "path": str(entry)})
            except PermissionError:
                continue
    except PermissionError:
        pass
    return {"path": str(target), "parent": parent, "dirs": dirs}


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

class ResolveRequest(BaseModel):
    url: str = Field(..., min_length=1)


class FolderRequest(BaseModel):
    path: str | None = None


class MkdirRequest(BaseModel):
    parent: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)


class SettingsRequest(BaseModel):
    download_dir: str | None = None
    ask_save_location: bool | None = None


class DownloadRequest(BaseModel):
    url: str = Field(..., min_length=1)
    preview_id: str | None = None
    selected_indices: list[int] | None = None
    output_dir: str | None = None
    audio_format: str = "mp3"
    quality: str = "320"
    sample_rate: int | None = None
    playlist_subfolder: bool = False
    enrich_metadata: bool = True
    embed_cover: bool = True
    embed_lyrics: bool = True
    normalize_audio: bool = False
    skip_existing: bool = True
    save_m3u: bool = False
    save_json_sidecar: bool = False
    save_cover_file: bool = False
    concurrency: int = 2


class TrackDownloadRequest(BaseModel):
    track: dict[str, Any]
    audio_format: str = "mp3"
    quality: str = "320"
    sample_rate: int | None = None
    enrich_metadata: bool = True
    embed_cover: bool = True
    embed_lyrics: bool = True
    normalize_audio: bool = False


# ---------------------------------------------------------------------------
# API Routes
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
async def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
async def serve_favicon() -> FileResponse:
    return FileResponse(STATIC_DIR / "pm-favicon.png", media_type="image/png")


@app.get("/api/config")
async def api_config() -> dict[str, Any]:
    active_dir = _active_download_dir()
    settings = load_settings()
    return {
        "is_cloud": IS_CLOUD,
        "download_dir": str(active_dir),
        "download_folder_name": active_dir.name or str(active_dir),
        "ask_save_location": bool(settings.get("ask_save_location", not IS_CLOUD)),
        "max_playlist_tracks": MAX_PLAYLIST_TRACKS,
        "max_concurrency": MAX_CONCURRENCY,
        "formats": SUPPORTED_FORMATS,
        "qualities": QUALITY_PRESETS,
        "sample_rates": SAMPLE_RATES,
        "platforms": SUPPORTED_PLATFORMS,
    }


@app.get("/api/fs/roots")
async def api_fs_roots() -> dict[str, Any]:
    return {
        "current": str(_active_download_dir()),
        "roots": await asyncio.to_thread(_get_quick_roots),
    }


@app.get("/api/fs/list")
async def api_fs_list(path: str | None = Query(default=None)) -> dict[str, Any]:
    return await asyncio.to_thread(_list_directories, path)


@app.post("/api/fs/mkdir")
async def api_fs_mkdir(req: MkdirRequest) -> dict[str, Any]:
    clean_name = "".join(c for c in req.name.strip() if c not in '<>:"/\\|?*').strip(" .")
    if not clean_name:
        raise HTTPException(status_code=400, detail="Invalid folder name.")
    parent = Path(req.parent).expanduser()
    if not parent.exists() or not parent.is_dir():
        raise HTTPException(status_code=400, detail="Parent folder does not exist.")
    new_dir = parent / clean_name
    try:
        new_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Cannot create folder: {exc}")
    return {"path": str(new_dir.resolve()), "name": clean_name}


@app.post("/api/choose-folder")
async def api_choose_folder(req: FolderRequest | None = None) -> dict[str, Any]:
    current = (req.path if req and req.path else None) or str(_active_download_dir())
    chosen = await asyncio.to_thread(_pick_folder_native, current)
    if not chosen:
        return {"selected": False, "path": str(_active_download_dir())}
    target = ensure_download_dir(chosen)
    save_settings({"download_dir": str(target)})
    return {"selected": True, "path": str(target), "folder_name": target.name or str(target)}


@app.post("/api/settings")
async def api_update_settings(req: SettingsRequest) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    if req.download_dir:
        target = ensure_download_dir(req.download_dir)
        updates["download_dir"] = str(target)
    if req.ask_save_location is not None:
        updates["ask_save_location"] = bool(req.ask_save_location)
    cfg = save_settings(updates)
    active = _active_download_dir()
    return {
        "download_dir": str(active),
        "download_folder_name": active.name or str(active),
        "ask_save_location": bool(cfg.get("ask_save_location", True)),
    }


@app.post("/api/detect")
async def api_detect(req: ResolveRequest) -> dict[str, str]:
    return {"platform": detect_platform(req.url)}


@app.post("/api/resolve")
async def api_resolve(req: ResolveRequest) -> dict[str, Any]:
    try:
        info = await asyncio.to_thread(resolve_link, req.url)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    preview_id = uuid.uuid4().hex[:12]
    with _LOCK:
        # Cap cache size
        if len(_PREVIEW_CACHE) > 25:
            oldest = next(iter(_PREVIEW_CACHE))
            _PREVIEW_CACHE.pop(oldest, None)
        _PREVIEW_CACHE[preview_id] = info

    data = info.to_dict()
    data["preview_id"] = preview_id
    return data


@app.post("/api/track/download")
async def api_track_download(req: TrackDownloadRequest) -> Response:
    """Stateless single-track download: encodes in an isolated temp dir, streams bytes back, then cleans up.

    Avoids cross-container HTTP 404s, background thread timeouts (~300s), and /tmp disk exhaustion on cloud deployments.
    """
    track = TrackInfo.from_dict(req.track)
    req_dir = Path(tempfile.mkdtemp(prefix="sv_req_"))
    options = DownloadOptions(
        audio_format=req.audio_format,
        quality=req.quality,
        sample_rate=req.sample_rate,
        output_dir=str(req_dir),
        playlist_subfolder=False,
        enrich_metadata=req.enrich_metadata,
        embed_cover=req.embed_cover,
        embed_lyrics=req.embed_lyrics,
        normalize_audio=req.normalize_audio,
        skip_existing=False,
        save_m3u=False,
        save_json_sidecar=False,
        save_cover_file=False,
        concurrency=1,
    )

    def _cleanup(dir_path: str = str(req_dir)) -> None:
        shutil.rmtree(dir_path, ignore_errors=True)

    try:
        res = await asyncio.to_thread(
            download_single_track,
            track=track,
            options=options,
            target_dir=req_dir,
        )
    except Exception as exc:
        _cleanup()
        raise HTTPException(status_code=500, detail=str(exc))

    file_path_str = res.get("path")
    if res.get("status") != "completed" or not file_path_str or not Path(file_path_str).exists():
        _cleanup()
        raise HTTPException(status_code=500, detail=str(res.get("error") or "Track download failed."))

    file_path = Path(file_path_str)
    filename = str(res.get("filename") or file_path.name)
    headers = {
        "Cache-Control": "no-store",
        "X-SV-Filename": quote(filename, safe=""),
        "X-SV-Title": quote(str(res.get("title") or track.title), safe=""),
        "X-SV-Artist": quote(str(res.get("artist") or track.artist_display), safe=""),
        "X-SV-Genre": quote(str(res.get("genre") or ""), safe=""),
        "X-SV-Publisher": quote(str(res.get("publisher") or ""), safe=""),
        "X-SV-Author": quote(str(res.get("author") or ""), safe=""),
        "X-SV-Cover-Url": quote(str(track.cover_url or ""), safe=""),
        "X-SV-Size-MB": str(res.get("size_mb") or 0),
        "Access-Control-Expose-Headers": "X-SV-Filename, X-SV-Title, X-SV-Artist, X-SV-Genre, X-SV-Publisher, X-SV-Author, X-SV-Cover-Url, X-SV-Size-MB",
    }
    return FileResponse(
        file_path,
        filename=filename,
        media_type="application/octet-stream",
        headers=headers,
        background=BackgroundTask(_cleanup, str(req_dir)),
    )


@app.post("/api/download")
async def api_download(req: DownloadRequest) -> dict[str, Any]:
    clean_url = req.url.strip()
    fmt_key = req.audio_format.upper()
    qual_key = str(req.quality)

    # Deduplicate: if the exact same URL/format/quality is already queued or running, reuse it
    with _LOCK:
        for existing_id, existing_job in _JOBS.items():
            if (
                existing_job.get("status") in ("queued", "running")
                and (existing_job.get("url") or "").strip() == clean_url
                and existing_job.get("format") == fmt_key
                and str(existing_job.get("quality")) == qual_key
            ):
                snap = dict(existing_job)
                snap["tracks"] = dict(existing_job.get("tracks") or {})
                return {"job_id": existing_id, "status": "already_running", "job": snap}

    job_id = uuid.uuid4().hex[:10]
    cancel_event = threading.Event()

    target_dir = _active_download_dir() if IS_CLOUD else (ensure_download_dir(req.output_dir) if req.output_dir else _active_download_dir())
    if not IS_CLOUD:
        save_settings({"download_dir": str(target_dir)})

    options = DownloadOptions(
        audio_format=req.audio_format,
        quality=req.quality,
        sample_rate=req.sample_rate,
        output_dir=str(target_dir),
        playlist_subfolder=req.playlist_subfolder,
        enrich_metadata=req.enrich_metadata,
        embed_cover=req.embed_cover,
        embed_lyrics=req.embed_lyrics,
        normalize_audio=req.normalize_audio,
        skip_existing=req.skip_existing,
        save_m3u=req.save_m3u,
        save_json_sidecar=req.save_json_sidecar,
        save_cover_file=req.save_cover_file,
        concurrency=max(1, min(req.concurrency, MAX_CONCURRENCY)),
    )

    cached_playlist: PlaylistInfo | None = None
    if req.preview_id:
        with _LOCK:
            cached_playlist = _PREVIEW_CACHE.get(req.preview_id)

    initial_job: dict[str, Any] = {
        "job_id": job_id,
        "url": req.url,
        "platform": cached_playlist.platform if cached_playlist else detect_platform(req.url),
        "title": cached_playlist.title if cached_playlist else req.url,
        "format": options.audio_format.upper(),
        "quality": options.quality,
        "status": "queued",
        "tracks": {},
        "total": len(req.selected_indices) if req.selected_indices is not None else (len(cached_playlist.tracks) if cached_playlist else 1),
        "completed": 0,
        "skipped": 0,
        "failed": 0,
        "error": None,
        "output_dir": str(target_dir),
    }

    with _LOCK:
        _JOBS[job_id] = initial_job
        _CANCEL_EVENTS[job_id] = cancel_event

    _broadcast({"type": "job_update", "job": initial_job})

    def progress_cb(evt: dict[str, Any]) -> None:
        with _LOCK:
            job = _JOBS.get(job_id)
            if not job:
                return
            job["status"] = "running"
            if evt.get("stage") == "resolving":
                job["message"] = evt.get("message", "")
            elif evt.get("stage") == "playlist_resolved":
                if evt.get("playlist_title"):
                    job["title"] = evt["playlist_title"]
                if evt.get("platform"):
                    job["platform"] = evt["platform"]
                if evt.get("track_total"):
                    job["total"] = int(evt["track_total"])
                job["message"] = evt.get("message", "")
            else:
                if evt.get("path") and not evt.get("rel_path"):
                    try:
                        evt["rel_path"] = Path(evt["path"]).resolve().relative_to(target_dir.resolve()).as_posix()
                    except Exception:
                        evt["rel_path"] = evt.get("filename") or ""
                idx = str(evt.get("track_index", 0))
                job["tracks"][idx] = evt
                job["total"] = max(job["total"], int(evt.get("track_total", 1)))
                job["completed"] = sum(1 for t in job["tracks"].values() if t.get("stage") == "completed")
                job["skipped"] = sum(1 for t in job["tracks"].values() if t.get("stage") == "skipped")
                job["failed"] = sum(1 for t in job["tracks"].values() if t.get("stage") == "error")
        _broadcast({"type": "track_progress", "job_id": job_id, "event": evt})

    def worker() -> None:
        try:
            summary = download_playlist_or_track(
                url_or_query=cached_playlist if cached_playlist else req.url,
                options=options,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
                selected_indices=req.selected_indices,
                job_id=job_id,
            )
            with _LOCK:
                job = _JOBS[job_id]
                job["title"] = summary["playlist_title"]
                job["platform"] = summary["platform"]
                job["output_dir"] = summary["output_dir"]
                job["total"] = summary["total"]
                job["completed"] = summary["completed"]
                job["skipped"] = summary["skipped"]
                job["failed"] = summary["failed"]
                job["status"] = "cancelled" if cancel_event.is_set() else "done"
                snapshot = dict(job)
                snapshot["tracks"] = dict(job["tracks"])
            _broadcast({"type": "job_done", "job": snapshot})
        except Exception as exc:
            with _LOCK:
                job = _JOBS[job_id]
                job["status"] = "error"
                job["error"] = str(exc)
                snapshot = dict(job)
                snapshot["tracks"] = dict(job["tracks"])
            _broadcast({"type": "job_done", "job": snapshot})
        finally:
            with _LOCK:
                _CANCEL_EVENTS.pop(job_id, None)

    threading.Thread(target=worker, daemon=True).start()
    return {"job_id": job_id, "status": "started", "job": initial_job}


@app.post("/api/jobs/{job_id}/cancel")
async def api_cancel_job(job_id: str) -> dict[str, Any]:
    with _LOCK:
        ev = _CANCEL_EVENTS.get(job_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Active job not found.")
    ev.set()
    return {"job_id": job_id, "status": "cancelling"}


@app.get("/api/jobs")
async def api_list_jobs() -> dict[str, Any]:
    with _LOCK:
        jobs = list(_JOBS.values())
    return {"jobs": list(reversed(jobs[-30:]))}


@app.delete("/api/jobs/completed")
async def api_clear_jobs() -> dict[str, Any]:
    with _LOCK:
        active = {k: v for k, v in _JOBS.items() if v.get("status") in ("queued", "running")}
        _JOBS.clear()
        _JOBS.update(active)
    return {"cleared": True}


@app.get("/api/events")
async def api_events() -> StreamingResponse:
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    _SUBSCRIBERS.append(queue)

    async def stream():
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (240.0 if IS_CLOUD else 3600.0)
        try:
            yield f"data: {json.dumps({'type': 'connected'})}\n\n"
            while loop.time() < deadline:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield f"data: {json.dumps(event)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            if queue in _SUBSCRIBERS:
                _SUBSCRIBERS.remove(queue)

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.get("/api/library")
async def api_library(q: str = Query(default="")) -> dict[str, Any]:
    active_dir = _active_download_dir()
    tracks = await asyncio.to_thread(list_library_tracks, active_dir)
    if q.strip():
        ql = q.strip().lower()
        tracks = [
            t for t in tracks
            if ql in (t.get("title", "") + " " + t.get("artist", "") + " " + t.get("album", "") + " " + t.get("genre", "") + " " + t.get("publisher", "")).lower()
        ]
    return {"download_dir": str(active_dir), "count": len(tracks), "tracks": tracks}


@app.get("/api/library/tags")
async def api_library_tags(rel_path: str = Query(...)) -> dict[str, Any]:
    path = resolve_safe_path(rel_path, _active_download_dir())
    if not path:
        raise HTTPException(status_code=404, detail="Track not found.")
    tags = await asyncio.to_thread(read_tags, path)
    tags["rel_path"] = rel_path
    return tags


@app.get("/api/library/cover")
async def api_library_cover(rel_path: str = Query(...)) -> Response:
    cov = await asyncio.to_thread(get_track_cover, rel_path, _active_download_dir())
    if not cov:
        raise HTTPException(status_code=404, detail="No embedded cover art.")
    data, mime = cov
    return Response(content=data, media_type=mime, headers={"Cache-Control": "max-age=3600"})


@app.get("/api/library/audio")
async def api_library_audio(rel_path: str = Query(...)) -> FileResponse:
    path = resolve_safe_path(rel_path, _active_download_dir())
    if not path:
        raise HTTPException(status_code=404, detail="Audio file not found.")
    return FileResponse(path)


@app.get("/api/library/download")
async def api_library_download(rel_path: str = Query(...)) -> FileResponse:
    path = resolve_safe_path(rel_path, _active_download_dir())
    if not path:
        raise HTTPException(status_code=404, detail="Audio file not found.")
    return FileResponse(path, filename=path.name, media_type="application/octet-stream")


@app.get("/api/jobs/{job_id}/zip")
async def api_job_zip(job_id: str) -> Response:
    """Bundle all completed/skipped tracks of a job into a single downloadable ZIP archive."""
    with _LOCK:
        job = _JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Download job not found.")
        job_title = str(job.get("title") or "playlist")
        tracks_copy = list((job.get("tracks") or {}).values())

    active_dir = _active_download_dir()
    files: list[Path] = []
    seen: set[Path] = set()
    for t in tracks_copy:
        rel = t.get("rel_path")
        if not rel or t.get("stage") not in ("completed", "skipped"):
            continue
        p = resolve_safe_path(rel, active_dir)
        if p and p not in seen:
            seen.add(p)
            files.append(p)

    if not files:
        raise HTTPException(status_code=404, detail="No completed songs available to zip yet.")

    def _build_zip_file() -> str:
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip", prefix="sv_zip_")
        tmp_path = tmp.name
        tmp.close()
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_STORED) as zf:
            for fp in files:
                zf.write(fp, arcname=fp.name)
        return tmp_path

    zip_path = await asyncio.to_thread(_build_zip_file)
    safe_name = "".join(c for c in job_title if c not in '<>:"/\\|?*').strip(" .")[:80] or "SoundVault_Playlist"
    if safe_name.startswith("http"):
        safe_name = "SoundVault_Playlist"
    return FileResponse(
        zip_path,
        filename=f"{safe_name}.zip",
        media_type="application/zip",
        background=BackgroundTask(lambda p=zip_path: os.path.exists(p) and os.unlink(p)),
    )


@app.delete("/api/library")
async def api_library_delete(rel_path: str = Query(...)) -> dict[str, Any]:
    ok = await asyncio.to_thread(delete_track, rel_path, _active_download_dir())
    if not ok:
        raise HTTPException(status_code=404, detail="Track not found.")
    return {"deleted": True, "rel_path": rel_path}


@app.post("/api/open-folder")
async def api_open_folder() -> dict[str, Any]:
    folder = _active_download_dir()
    if IS_CLOUD:
        return {"opened": False, "path": "Browser Downloads", "error": "Cloud mode saves files directly to your browser Downloads."}
    try:
        if sys.platform == "win32":
            os.startfile(str(folder))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(folder)])
        else:
            subprocess.Popen(["xdg-open", str(folder)])
        return {"opened": True, "path": str(folder)}
    except Exception as exc:
        return {"opened": False, "path": str(folder), "error": str(exc)}


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

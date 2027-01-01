"""Local library scanner for the 'downloaded music' folder."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import AUDIO_EXTENSIONS, DEFAULT_DOWNLOAD_DIR, ensure_download_dir
from .tagger import extract_cover, read_tags


def list_library_tracks(download_dir: Path | str | None = None) -> list[dict[str, Any]]:
    folder = ensure_download_dir(download_dir or DEFAULT_DOWNLOAD_DIR)
    tracks: list[dict[str, Any]] = []
    for path in folder.rglob("*"):
        if path.is_file() and path.suffix.lower() in AUDIO_EXTENSIONS:
            tags = read_tags(path)
            rel = path.relative_to(folder).as_posix()
            tags["rel_path"] = rel
            tracks.append(tags)
    tracks.sort(key=lambda t: t.get("modified", 0), reverse=True)
    return tracks


def resolve_safe_path(rel_path: str, download_dir: Path | str | None = None) -> Path | None:
    folder = ensure_download_dir(download_dir or DEFAULT_DOWNLOAD_DIR).resolve()
    candidate = (folder / rel_path).resolve()
    try:
        candidate.relative_to(folder)
    except ValueError:
        return None
    if not candidate.exists() or not candidate.is_file():
        return None
    return candidate


def get_track_cover(rel_path: str, download_dir: Path | str | None = None) -> tuple[bytes, str] | None:
    path = resolve_safe_path(rel_path, download_dir)
    if not path:
        return None
    return extract_cover(path)


def delete_track(rel_path: str, download_dir: Path | str | None = None) -> bool:
    path = resolve_safe_path(rel_path, download_dir)
    if not path:
        return False
    path.unlink(missing_ok=True)
    return True

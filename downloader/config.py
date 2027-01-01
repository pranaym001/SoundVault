"""Configuration, paths, and quality/format presets."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
IS_CLOUD = bool(os.getenv("VERCEL") or os.getenv("VERCEL_ENV") or os.getenv("CLOUD_MODE") == "1")


def _default_writable_base() -> Path:
    if IS_CLOUD:
        return Path(tempfile.gettempdir())
    return BASE_DIR


_WRITABLE_BASE = _default_writable_base()
DEFAULT_DOWNLOAD_DIR = _WRITABLE_BASE / "downloaded music"
SETTINGS_FILE = _WRITABLE_BASE / ".settings.json"
ENV_FILE = BASE_DIR / ".env"
MAX_PLAYLIST_TRACKS = 300
MAX_CONCURRENCY = 50

SUPPORTED_FORMATS = {
    "mp3": {
        "label": "MP3",
        "ext": "mp3",
        "lossless": False,
        "description": "Universal compatibility (ID3v2.4 tags + cover art)",
        "default_bitrate": "320",
    },
    "m4a": {
        "label": "M4A (AAC)",
        "ext": "m4a",
        "lossless": False,
        "description": "High efficiency, great for Apple & Android",
        "default_bitrate": "256",
    },
    "flac": {
        "label": "FLAC",
        "ext": "flac",
        "lossless": True,
        "description": "Lossless container with full Vorbis comments",
        "default_bitrate": "best",
    },
    "opus": {
        "label": "OPUS",
        "ext": "opus",
        "lossless": False,
        "description": "Best quality-per-MB for modern players",
        "default_bitrate": "192",
    },
    "ogg": {
        "label": "OGG Vorbis",
        "ext": "ogg",
        "lossless": False,
        "description": "Open format with full Vorbis metadata",
        "default_bitrate": "256",
    },
    "wav": {
        "label": "WAV",
        "ext": "wav",
        "lossless": True,
        "description": "Uncompressed studio audio (ID3 metadata chunk)",
        "default_bitrate": "best",
    },
}

QUALITY_PRESETS = [
    {"id": "best", "label": "Best / Lossless", "bitrate": None, "description": "Highest available source quality"},
    {"id": "320", "label": "320 kbps", "bitrate": "320", "description": "Studio quality (recommended for MP3)"},
    {"id": "256", "label": "256 kbps", "bitrate": "256", "description": "High quality (recommended for M4A)"},
    {"id": "192", "label": "192 kbps", "bitrate": "192", "description": "Balanced quality & file size"},
    {"id": "128", "label": "128 kbps", "bitrate": "128", "description": "Compact / data saver"},
    {"id": "96", "label": "96 kbps", "bitrate": "96", "description": "Smallest file size"},
]

SAMPLE_RATES = [
    {"id": "auto", "label": "Auto (Source)", "value": None},
    {"id": "48000", "label": "48 kHz", "value": 48000},
    {"id": "44100", "label": "44.1 kHz (CD)", "value": 44100},
]

SUPPORTED_PLATFORMS = [
    {"name": "YouTube Music", "id": "youtube_music", "color": "#ff0033"},
    {"name": "YouTube", "id": "youtube", "color": "#ff0000"},
    {"name": "Spotify", "id": "spotify", "color": "#1db954"},
    {"name": "JioSaavn", "id": "jiosaavn", "color": "#2bc5b4"},
    {"name": "Gaana", "id": "gaana", "color": "#e72c30"},
    {"name": "Apple Music", "id": "apple_music", "color": "#fa243c"},
    {"name": "Deezer", "id": "deezer", "color": "#a238ff"},
    {"name": "SoundCloud", "id": "soundcloud", "color": "#ff5500"},
    {"name": "Bandcamp", "id": "bandcamp", "color": "#629aa9"},
    {"name": "Any URL / Search", "id": "generic", "color": "#8b5cf6"},
]

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

MUSICBRAINZ_HEADERS = {
    "User-Agent": "UniversalMusicDownloader/1.0 (local-desktop-tool)",
    "Accept": "application/json",
}

AUDIO_EXTENSIONS = {".mp3", ".m4a", ".flac", ".opus", ".ogg", ".wav"}


def ensure_download_dir(path: Path | str | None = None) -> Path:
    target = Path(path) if path else DEFAULT_DOWNLOAD_DIR
    target.mkdir(parents=True, exist_ok=True)
    return target


def load_settings() -> dict:
    defaults = {
        "download_dir": str(DEFAULT_DOWNLOAD_DIR),
        "ask_save_location": not IS_CLOUD,
    }
    if SETTINGS_FILE.exists():
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                defaults.update(data)
        except Exception:
            pass
    if IS_CLOUD:
        defaults["download_dir"] = str(DEFAULT_DOWNLOAD_DIR)
        defaults["ask_save_location"] = False
    return defaults


def save_settings(updates: dict) -> dict:
    data = load_settings()
    data.update(updates)
    try:
        SETTINGS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass
    return data


def get_spotify_credentials() -> tuple[str | None, str | None]:
    return (
        os.getenv("SPOTIFY_CLIENT_ID") or None,
        os.getenv("SPOTIFY_CLIENT_SECRET") or None,
    )

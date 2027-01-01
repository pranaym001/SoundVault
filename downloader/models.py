"""Dataclasses representing tracks, playlists, download options, and job states."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class TrackInfo:
    title: str
    artists: list[str] = field(default_factory=list)
    album: str = ""
    album_artist: str = ""
    authors: list[str] = field(default_factory=list)        # Composers / lyricists / songwriters
    lyricists: list[str] = field(default_factory=list)
    genre: str = ""
    publisher: str = ""                                     # Record label / publisher
    copyright: str = ""
    release_date: str = ""                                  # YYYY-MM-DD or YYYY
    year: str = ""
    track_number: int | None = None
    total_tracks: int | None = None
    disc_number: int | None = None
    total_discs: int | None = None
    duration: int | None = None                             # Seconds
    isrc: str = ""
    language: str = ""
    cover_url: str = ""                                     # Individual song template / album art URL
    is_playlist_cover: bool = False                         # True if cover_url is only a playlist fallback
    lyrics: str = ""
    comment: str = ""
    source_url: str = ""
    platform: str = "generic"
    direct_audio_url: str | None = None                     # Set when yt-dlp can fetch directly
    search_query: str = ""                                  # Fallback query for matching audio
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def artist_display(self) -> str:
        return ", ".join(a for a in self.artists if a).strip() or "Unknown Artist"

    @property
    def author_display(self) -> str:
        combined = list(dict.fromkeys([a for a in self.authors if a] + [l for l in self.lyricists if l]))
        return ", ".join(combined).strip()

    def build_search_query(self) -> str:
        if self.search_query:
            return self.search_query
        primary_artist = self.artists[0] if self.artists else ""
        parts = [primary_artist, self.title]
        return " - ".join(p for p in parts if p).strip() or self.title

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["artist_display"] = self.artist_display
        d["author_display"] = self.author_display
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TrackInfo":
        valid_fields = cls.__dataclass_fields__.keys()
        cleaned = {k: v for k, v in (data or {}).items() if k in valid_fields}
        if not cleaned.get("title"):
            cleaned["title"] = "Untitled"
        if not isinstance(cleaned.get("artists"), list):
            cleaned["artists"] = []
        if not isinstance(cleaned.get("authors"), list):
            cleaned["authors"] = []
        if not isinstance(cleaned.get("lyricists"), list):
            cleaned["lyricists"] = []
        if not isinstance(cleaned.get("extra"), dict):
            cleaned["extra"] = {}
        return cls(**cleaned)


@dataclass
class PlaylistInfo:
    title: str
    platform: str
    source_url: str
    kind: str = "track"                                     # "track", "playlist", "album", "search"
    description: str = ""
    cover_url: str = ""
    author: str = ""
    tracks: list[TrackInfo] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "platform": self.platform,
            "source_url": self.source_url,
            "kind": self.kind,
            "description": self.description,
            "cover_url": self.cover_url,
            "author": self.author,
            "track_count": len(self.tracks),
            "tracks": [t.to_dict() for t in self.tracks],
        }


@dataclass
class DownloadOptions:
    audio_format: str = "mp3"                               # mp3, m4a, flac, opus, ogg, wav
    quality: str = "320"                                    # best, 320, 256, 192, 128, 96
    sample_rate: int | None = None                          # None (auto), 44100, 48000
    output_dir: str | None = None                           # Defaults to <repo>/downloaded music
    playlist_subfolder: bool = False                        # Default: flat in "downloaded music"
    enrich_metadata: bool = True                            # iTunes + MusicBrainz enrichment
    embed_cover: bool = True                                # Save cover art / song template
    embed_lyrics: bool = True                               # Fetch & embed lyrics via LRCLIB
    normalize_audio: bool = False                           # FFmpeg loudnorm filter
    skip_existing: bool = True
    save_m3u: bool = False                                  # Save .m3u playlist file for playlists
    save_json_sidecar: bool = False                         # Optional .json metadata beside song
    save_cover_file: bool = False                           # Optional .jpg template beside song
    concurrency: int = 2

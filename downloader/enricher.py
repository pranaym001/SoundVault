"""Metadata enrichment pipeline using public, zero-key music databases.

Sources (queried only when fields are missing):
1. iTunes Search API   -> genre, album, release date, copyright/publisher, track#, high-res cover art
2. MusicBrainz API     -> record label / publisher, composer / lyricist / author, ISRC, genre tags
3. LRCLIB API          -> plain/synced lyrics
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any
from urllib.parse import quote_plus

import requests

from .config import HTTP_HEADERS, MUSICBRAINZ_HEADERS
from .models import TrackInfo

_MB_LOCK = threading.Lock()
_MB_LAST_CALL = 0.0


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _similarity_score(track: TrackInfo, cand_title: str, cand_artist: str, cand_duration: int | None = None) -> float:
    t1, t2 = _norm(track.title), _norm(cand_title)
    a1, a2 = _norm(track.artists[0] if track.artists else ""), _norm(cand_artist)

    score = 0.0
    if t1 and t2:
        if t1 == t2:
            score += 50
        elif t1 in t2 or t2 in t1:
            score += 35
        else:
            words1, words2 = set(t1.split()), set(t2.split())
            overlap = len(words1 & words2) / max(len(words1), 1)
            score += overlap * 35

    if a1 and a2:
        if a1 == a2 or a1 in a2 or a2 in a1:
            score += 30
        else:
            w1, w2 = set(a1.split()), set(a2.split())
            score += (len(w1 & w2) / max(len(w1), 1)) * 20

    if track.duration and cand_duration:
        diff = abs(track.duration - cand_duration)
        if diff <= 3:
            score += 20
        elif diff <= 8:
            score += 12
        elif diff <= 15:
            score += 5
        else:
            score -= 10
    return score


def _enrich_from_itunes(track: TrackInfo) -> None:
    query = track.build_search_query()
    try:
        r = requests.get(
            f"https://itunes.apple.com/search?term={quote_plus(query)}&media=music&entity=song&limit=5",
            headers=HTTP_HEADERS,
            timeout=10,
        )
        if r.status_code != 200:
            return
        results = r.json().get("results") or []
    except Exception:
        return

    best: dict[str, Any] | None = None
    best_score = 0.0
    for item in results:
        dur = int((item.get("trackTimeMillis") or 0) // 1000) or None
        sc = _similarity_score(track, item.get("trackName", ""), item.get("artistName", ""), dur)
        if sc > best_score:
            best_score = sc
            best = item

    if not best or best_score < 50:
        return

    if not track.album and best.get("collectionName"):
        track.album = str(best["collectionName"]).strip()
    if not track.album_artist and best.get("collectionArtistName"):
        track.album_artist = str(best["collectionArtistName"]).strip()
    if not track.genre and best.get("primaryGenreName"):
        track.genre = str(best["primaryGenreName"]).strip()
    if not track.release_date and best.get("releaseDate"):
        track.release_date = str(best["releaseDate"])[:10]
    if not track.year and track.release_date:
        track.year = track.release_date[:4]
    if not track.track_number and best.get("trackNumber"):
        track.track_number = int(best["trackNumber"])
    if not track.total_tracks and best.get("trackCount"):
        track.total_tracks = int(best["trackCount"])
    if not track.disc_number and best.get("discNumber"):
        track.disc_number = int(best["discNumber"])
    if (not track.cover_url or track.is_playlist_cover) and best.get("artworkUrl100"):
        track.cover_url = re.sub(r"/\d+x\d+bb\.", "/600x600bb.", str(best["artworkUrl100"]))
        track.is_playlist_cover = False
    elif best.get("artworkUrl100") and "ytimg.com" in track.cover_url:
        # Upgrade widescreen YouTube thumbnails to crisp square album art when found
        track.cover_url = re.sub(r"/\d+x\d+bb\.", "/600x600bb.", str(best["artworkUrl100"]))
        track.is_playlist_cover = False

    # Try fetching collection copyright/publisher if still missing
    if (not track.publisher or not track.copyright) and best.get("collectionId"):
        try:
            cr = requests.get(
                f"https://itunes.apple.com/lookup?id={best['collectionId']}",
                headers=HTTP_HEADERS,
                timeout=8,
            )
            if cr.status_code == 200:
                items = cr.json().get("results") or []
                if items and items[0].get("copyright"):
                    c_text = str(items[0]["copyright"]).strip()
                    if not track.copyright:
                        track.copyright = c_text
                    if not track.publisher:
                        cleaned = re.sub(r"^[℗©\d\s,]+", "", c_text).strip()
                        if cleaned:
                            track.publisher = cleaned
        except Exception:
            pass


def _mb_get(url: str) -> dict[str, Any] | None:
    """Rate-limited polite request to MusicBrainz (1 req/sec)."""
    global _MB_LAST_CALL
    with _MB_LOCK:
        elapsed = time.monotonic() - _MB_LAST_CALL
        if elapsed < 1.05:
            time.sleep(1.05 - elapsed)
        try:
            r = requests.get(url, headers=MUSICBRAINZ_HEADERS, timeout=12)
            _MB_LAST_CALL = time.monotonic()
            if r.status_code == 200:
                return r.json()
        except Exception:
            _MB_LAST_CALL = time.monotonic()
    return None


def _enrich_from_musicbrainz(track: TrackInfo) -> None:
    needs = not (track.publisher and track.authors and track.genre and track.isrc)
    if not needs:
        return

    artist = track.artists[0] if track.artists else ""
    if artist:
        query = f'recording:"{track.title}" AND artist:"{artist}"'
    else:
        query = f'recording:"{track.title}"'

    data = _mb_get(f"https://musicbrainz.org/ws/2/recording/?query={quote_plus(query)}&limit=4&fmt=json")
    if not data:
        return

    recordings = data.get("recordings") or []
    best: dict[str, Any] | None = None
    best_score = 0.0
    for rec in recordings:
        rec_artists = " ".join(ac.get("name", "") for ac in (rec.get("artist-credit") or []))
        dur = int((rec.get("length") or 0) // 1000) or None
        sc = _similarity_score(track, rec.get("title", ""), rec_artists, dur)
        if sc > best_score:
            best_score = sc
            best = rec

    if not best or best_score < 55:
        return

    if not track.isrc and best.get("isrcs"):
        track.isrc = str(best["isrcs"][0]).strip()
    if not track.release_date and best.get("first-release-date"):
        track.release_date = str(best["first-release-date"]).strip()
    if not track.year and track.release_date:
        track.year = track.release_date[:4]
    if not track.genre and best.get("tags"):
        top_tags = sorted(best["tags"], key=lambda t: t.get("count", 0), reverse=True)
        if top_tags:
            track.genre = str(top_tags[0].get("name", "")).title()

    rec_id = best.get("id")
    release_id = None
    releases = best.get("releases") or []
    if releases:
        release_id = releases[0].get("id")
        if not track.album and releases[0].get("title"):
            track.album = str(releases[0]["title"]).strip()

    # Fetch label/publisher from release
    if not track.publisher and release_id:
        rel = _mb_get(f"https://musicbrainz.org/ws/2/release/{release_id}?inc=labels&fmt=json")
        if rel:
            label_info = rel.get("label-info") or []
            for li in label_info:
                lbl = (li.get("label") or {}).get("name")
                if lbl and lbl.lower() != "[no label]":
                    track.publisher = str(lbl).strip()
                    break

    # Fetch composer/lyricist/author from work relationships
    if not track.authors and rec_id:
        detail = _mb_get(
            f"https://musicbrainz.org/ws/2/recording/{rec_id}?inc=artist-rels+work-rels&fmt=json"
        )
        if detail:
            composers: list[str] = []
            lyricists: list[str] = []
            for rel in detail.get("relations") or []:
                rtype = (rel.get("type") or "").lower()
                artist_name = (rel.get("artist") or {}).get("name")
                if not artist_name:
                    continue
                if any(k in rtype for k in ("composer", "writer", "music")):
                    composers.append(artist_name)
                if "lyricist" in rtype:
                    lyricists.append(artist_name)
            if composers:
                track.authors = list(dict.fromkeys(track.authors + composers))
            if lyricists:
                track.lyricists = list(dict.fromkeys(track.lyricists + lyricists))


def _enrich_lyrics_lrclib(track: TrackInfo) -> None:
    if track.lyrics:
        return
    params = {
        "track_name": track.title,
        "artist_name": track.artists[0] if track.artists else "",
    }
    if track.album:
        params["album_name"] = track.album
    if track.duration:
        params["duration"] = str(track.duration)
    try:
        r = requests.get("https://lrclib.net/api/get", params=params, headers=HTTP_HEADERS, timeout=8)
        if r.status_code == 200:
            data = r.json()
            text = data.get("plainLyrics") or data.get("syncedLyrics") or ""
            if text:
                track.lyrics = str(text).strip()
                return
        # Fallback search endpoint
        sr = requests.get(
            "https://lrclib.net/api/search",
            params={"q": track.build_search_query()},
            headers=HTTP_HEADERS,
            timeout=8,
        )
        if sr.status_code == 200:
            items = sr.json() or []
            for item in items[:3]:
                text = item.get("plainLyrics") or ""
                if text:
                    track.lyrics = str(text).strip()
                    return
    except Exception:
        pass


def enrich_track(track: TrackInfo, fetch_metadata: bool = True, fetch_lyrics: bool = True) -> TrackInfo:
    """Enrich missing track metadata fields without overwriting platform-provided data."""
    if fetch_metadata:
        _enrich_from_itunes(track)
        _enrich_from_musicbrainz(track)
    if fetch_lyrics:
        _enrich_lyrics_lrclib(track)
    # Default album artist to primary artist if still missing
    if not track.album_artist and track.artists:
        track.album_artist = track.artists[0]
    if not track.year and track.release_date:
        track.year = track.release_date[:4]
    return track

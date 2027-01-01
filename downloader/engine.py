"""Core download engine powered by yt-dlp, FFmpeg, smart matching, and Mutagen."""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote_plus

import requests
import yt_dlp

from .config import (
    DEFAULT_DOWNLOAD_DIR,
    HTTP_HEADERS,
    IS_CLOUD,
    MAX_CONCURRENCY,
    SUPPORTED_FORMATS,
    ensure_download_dir,
)
from .enricher import enrich_track
from .models import DownloadOptions, PlaylistInfo, TrackInfo
from .resolvers import resolve_link
from .tagger import write_tags

ProgressCallback = Callable[[dict[str, Any]], None]

_INVALID_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_BAD_TITLE_HINTS = re.compile(
    r"\b(karaoke|instrumental|8d|slowed|reverb|sped up|nightcore|cover|remix|live|reaction|tutorial|1 hour|loop)\b",
    re.IGNORECASE,
)

# Detect Node.js once so yt-dlp can solve YouTube JS/n-challenges and avoid 403s
_NODE_AVAILABLE = bool(shutil.which("node"))


def sanitize_filename(name: str, max_len: int = 140) -> str:
    cleaned = _INVALID_WIN_CHARS.sub(" ", name or "Untitled")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "Untitled"
    return cleaned[:max_len].rstrip(" .")


def build_output_stem(track: TrackInfo) -> str:
    """Format filename with song name FIRST, then artist(s) and extra info."""
    artist = track.artist_display if track.artists else ""
    if artist and artist.lower() != "unknown artist":
        base = f"{track.title} - {artist}"
    else:
        base = track.title
    return sanitize_filename(base, max_len=140)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _clean_search_title(title: str) -> str:
    """Strip soundtrack/movie suffixes like '- From \"Kalyug\"' or '(feat. X)' for accurate matching."""
    t = html.unescape(title or "")
    t = re.sub(r'\s*[-–—]\s*from\s+["\'“”][^"\'“”]+["\'“”].*$', "", t, flags=re.IGNORECASE)
    t = re.sub(r'\s*[\(\[]\s*from\s+["\'“”][^"\'“”]+["\'“”]\s*[\)\]]', "", t, flags=re.IGNORECASE)
    t = re.sub(r'\s*[\(\[]\s*(?:from|original|remaster|feat\.?|ft\.?|version|soundtrack)[^\)\]]*[\)\]]', "", t, flags=re.IGNORECASE)
    t = re.sub(r'\s*[-–—]\s*(?:remastered|original|radio edit|single version|soundtrack).*$', "", t, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", t).strip(" -–—")


def _score_candidate(
    track: TrackInfo,
    cand_title: str,
    cand_artist: str,
    cand_dur: int | None,
    min_duration: int = 0,
) -> float:
    if min_duration and cand_dur and cand_dur < min_duration:
        return -999.0

    ct_clean_raw = html.unescape(cand_title or "")
    ca_clean_raw = html.unescape(cand_artist or "")
    t_norm = _norm(_clean_search_title(track.title))
    ct_norm = _norm(_clean_search_title(ct_clean_raw))
    ct_full_norm = _norm(ct_clean_raw)
    ca_norm = _norm(ca_clean_raw)
    t_has_bad_hint = bool(_BAD_TITLE_HINTS.search(track.title))

    score = 0.0
    if t_norm and (t_norm == ct_norm or t_norm == ct_full_norm):
        score += 55
    elif t_norm and t_norm in ct_full_norm:
        score += 42
    elif t_norm:
        tw = set(t_norm.split())
        cw = set(ct_full_norm.split())
        score += (len(tw & cw) / max(len(tw), 1)) * 38

    # Score against ALL track artists (handles composer-first vs singer-first differences!)
    best_artist_score = 0.0
    for art in (track.artists[:4] or []):
        a_norm = _norm(art)
        if not a_norm:
            continue
        if a_norm in ct_full_norm or a_norm in ca_norm:
            best_artist_score = max(best_artist_score, 30.0)
        else:
            aw = set(a_norm.split())
            all_w = set((ct_full_norm + " " + ca_norm).split())
            best_artist_score = max(best_artist_score, (len(aw & all_w) / max(len(aw), 1)) * 24.0)
    score += best_artist_score

    if not t_has_bad_hint and _BAD_TITLE_HINTS.search(ct_clean_raw):
        score -= 35
    if not t_has_bad_hint and re.search(r"\b(reprise|lofi|lo-fi|mashup|unplugged|dj\s)\b", ct_clean_raw, re.IGNORECASE):
        score -= 30

    if track.duration and cand_dur:
        diff = abs(track.duration - cand_dur)
        if diff <= 3:
            score += 28
        elif diff <= 8:
            score += 18
        elif diff <= 15:
            score += 8
        elif diff <= 35:
            score -= 5
        else:
            score -= 25
    return score


def _find_jiosaavn_matches(track: TrackInfo, max_results: int = 2) -> list[tuple[str, float]]:
    """Multi-query JioSaavn search returning top (perma_url, score) full-length studio matches.

    Also enriches missing publisher/author/lyricist/album/language tags when a strong match is found.
    """
    clean_title = _clean_search_title(track.title)
    queries: list[str] = []
    if track.artists:
        queries.append(f"{clean_title} {track.artists[0]}")
    if len(track.artists) > 1:
        queries.append(f"{clean_title} {track.artists[1]}")
    if track.album:
        clean_alb = _clean_search_title(track.album)
        if clean_alb:
            queries.append(f"{clean_title} {clean_alb}")
    queries.append(clean_title)

    seen_urls: set[str] = set()
    scored: list[tuple[float, str, dict[str, Any]]] = []
    best_sc_so_far = 0.0

    for q in dict.fromkeys(queries):
        if not q.strip():
            continue
        try:
            r = requests.get(
                "https://www.jiosaavn.com/api.php"
                f"?__call=search.getResults&_format=json&_marker=0&api_version=4&ctx=web6dot0"
                f"&q={quote_plus(q)}&n=10",
                headers=HTTP_HEADERS,
                timeout=10,
            )
            if r.status_code != 200:
                continue
            results = r.json().get("results") or []
        except Exception:
            continue

        for item in results:
            purl = str(item.get("perma_url") or "").strip()
            if not purl or "/song/" not in purl or purl in seen_urls:
                continue
            seen_urls.add(purl)
            more = item.get("more_info") or {}
            cand_title = html.unescape(str(item.get("title") or "").strip())
            artist_map = more.get("artistMap") or {}
            artist_names = html.unescape(" ".join(
                str(a.get("name") or "")
                for a in (artist_map.get("primary_artists") or artist_map.get("artists") or [])
            ))
            if not artist_names:
                artist_names = html.unescape(str(item.get("subtitle") or ""))
            cand_dur = int(more.get("duration") or 0) or None

            sc = _score_candidate(track, cand_title, artist_names, cand_dur, min_duration=45)
            if sc >= 52:
                scored.append((sc, purl, item))
                if sc > best_sc_so_far:
                    best_sc_so_far = sc

        if best_sc_so_far >= 88:
            break

    scored.sort(key=lambda x: x[0], reverse=True)
    if scored:
        best_item = scored[0][2]
        more = best_item.get("more_info") or {}
        if not track.publisher and more.get("label"):
            track.publisher = html.unescape(str(more["label"]).strip())
        if not track.copyright and more.get("copyright_text"):
            track.copyright = html.unescape(str(more["copyright_text"]).strip())
        if not track.album and more.get("album"):
            track.album = html.unescape(str(more["album"]).strip())
        if not track.language and best_item.get("language"):
            track.language = str(best_item["language"]).title()
        if not track.year and best_item.get("year"):
            track.year = str(best_item["year"]).strip()
        if not track.release_date and more.get("release_date"):
            track.release_date = str(more["release_date"]).strip()
        if not track.authors and more.get("music"):
            track.authors = [html.unescape(a.strip()) for a in str(more["music"]).split(",") if a.strip()]
        if not track.lyricists and more.get("lyricist"):
            track.lyricists = [html.unescape(a.strip()) for a in str(more["lyricist"]).split(",") if a.strip()]
        if not track.genre and best_item.get("language"):
            track.genre = f"{str(best_item['language']).title()} Music"

    return [(url, sc) for sc, url, _ in scored[:max_results]]


def _find_dailymotion_matches(track: TrackInfo, max_results: int = 3) -> list[str]:
    """Search Dailymotion's public REST API for non-DRM full-length song uploads."""
    clean_title = _clean_search_title(track.title)
    queries = []
    if len(track.artists) > 1:
        queries.append(f"{clean_title} {track.artists[1]}")
    if track.artists:
        queries.append(f"{clean_title} {track.artists[0]}")
    queries.append(f"{clean_title} full song")

    seen: set[str] = set()
    scored: list[tuple[float, str]] = []
    for q in dict.fromkeys(queries):
        try:
            r = requests.get(
                "https://api.dailymotion.com/videos",
                params={"search": q, "fields": "id,title,duration,url", "limit": 8},
                headers=HTTP_HEADERS,
                timeout=10,
            )
            if r.status_code != 200:
                continue
            items = r.json().get("list") or []
        except Exception:
            continue

        for item in items:
            url = str(item.get("url") or "").strip()
            dur = int(item.get("duration") or 0) or None
            if not url or url in seen or (dur is not None and (dur < 60 or dur > 660)):
                continue
            seen.add(url)
            sc = _score_candidate(track, str(item.get("title") or ""), "", dur, min_duration=60)
            if sc >= 38:
                scored.append((sc, url))
        if scored and max(s for s, _ in scored) >= 75:
            break

    scored.sort(key=lambda x: x[0], reverse=True)
    return [url for _, url in scored[:max_results]]


def _find_hearthis_matches(track: TrackInfo, max_results: int = 2) -> list[str]:
    """Search HearThisAt (public API + native yt-dlp extractor, non-DRM, zero bot check)."""
    clean_title = _clean_search_title(track.title)
    artist = track.artists[0] if track.artists else ""
    query = f"{clean_title} {artist}".strip()
    if not query:
        return []
    try:
        r = requests.get(
            f"https://api-v2.hearthis.at/search/?t={quote_plus(query)}&count=6",
            headers=HTTP_HEADERS,
            timeout=10,
        )
        if r.status_code != 200:
            return []
        items = r.json() if isinstance(r.json(), list) else []
    except Exception:
        return []

    scored: list[tuple[float, str]] = []
    for item in items:
        url = str(item.get("uri") or item.get("permalink_url") or "").strip()
        if not url:
            continue
        dur = int(item.get("duration") or 0) or None
        if dur is not None and (dur < 45 or dur > 720):
            continue
        user_obj = item.get("user") or {}
        sc = _score_candidate(
            track,
            str(item.get("title") or ""),
            str(user_obj.get("username") or ""),
            dur,
            min_duration=45,
        )
        if sc >= 35:
            scored.append((sc, url))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [url for _, url in scored[:max_results]]


def _find_archive_matches(track: TrackInfo, max_results: int = 2) -> list[str]:
    """Search Internet Archive (public non-DRM audio items)."""
    clean_title = _clean_search_title(track.title)
    if not clean_title:
        return []
    safe_title = clean_title.replace('"', "")
    try:
        r = requests.get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": f'title:("{safe_title}") AND mediatype:audio',
                "fl[]": ["identifier", "title"],
                "rows": 5,
                "output": "json",
            },
            headers=HTTP_HEADERS,
            timeout=10,
        )
        if r.status_code != 200:
            return []
        docs = (r.json().get("response") or {}).get("docs") or []
    except Exception:
        return []

    urls: list[str] = []
    t_norm = _norm(clean_title)
    for doc in docs:
        ident = str(doc.get("identifier") or "").strip()
        doc_title = str(doc.get("title") or "")
        dt_norm = _norm(doc_title)
        if not ident:
            continue
        if re.search(r"\b(nonstop|mashup|jukebox|hits\s+20\d\d|karaoke|instrumental|podcast)\b", doc_title, re.I):
            continue
        if t_norm and t_norm in dt_norm:
            urls.append(f"https://archive.org/details/{ident}")
        if len(urls) >= max_results:
            break
    return urls


def _find_soundcloud_matches(track: TrackInfo, max_results: int = 4) -> list[str]:
    """Search SoundCloud across cleaned title + artists and skip 30-second Go+ DRM previews."""
    clean_title = _clean_search_title(track.title)
    queries = []
    if len(track.artists) > 1:
        queries.append(f"{clean_title} {track.artists[1]}")
    if track.artists:
        queries.append(f"{clean_title} {track.artists[0]}")
    queries.append(clean_title)

    seen: set[str] = set()
    scored: list[tuple[float, str]] = []
    for q in dict.fromkeys(queries):
        try:
            with yt_dlp.YoutubeDL({
                "quiet": True,
                "no_warnings": True,
                "extract_flat": True,
                "skip_download": True,
                "socket_timeout": 15,
            }) as ydl:
                info = ydl.extract_info(f"scsearch8:{q}", download=False)
        except Exception:
            continue

        for entry in (info.get("entries") or []):
            if not entry:
                continue
            url = str(entry.get("url") or entry.get("webpage_url") or "").strip()
            dur = int(entry.get("duration") or 0) or None
            # Skip 30-second SoundCloud Go+ DRM preview clips
            if not url or url in seen or (dur is not None and dur <= 45):
                continue
            seen.add(url)
            sc = _score_candidate(
                track,
                str(entry.get("title") or ""),
                str(entry.get("uploader") or ""),
                dur,
                min_duration=46,
            )
            if sc >= 35:
                scored.append((sc, url))
        if scored and max(s for s, _ in scored) >= 75:
            break

    scored.sort(key=lambda x: x[0], reverse=True)
    return [url for _, url in scored[:max_results]]


def _find_best_youtube_matches(track: TrackInfo, max_results: int = 4) -> list[str]:
    """Search YouTube/YouTube Music and return ranked candidate URLs."""
    query = f"{track.title} {track.artists[0] if track.artists else ''} audio".strip()
    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "socket_timeout": 20,
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"ytsearch8:{query}", download=False)
    except Exception:
        return []

    entries = [e for e in (info.get("entries") or []) if e and e.get("url")]
    if not entries:
        return []

    t_norm = _norm(track.title)
    a_norm = _norm(track.artists[0] if track.artists else "")
    t_has_bad_hint = bool(_BAD_TITLE_HINTS.search(track.title))

    scored: list[tuple[float, str]] = []
    for entry in entries:
        cand_title = str(entry.get("title") or "")
        cand_channel = str(entry.get("channel") or entry.get("uploader") or "")
        cand_dur = int(entry.get("duration") or 0) or None
        ct_norm = _norm(cand_title)
        cc_norm = _norm(cand_channel)

        score = 0.0
        if t_norm and t_norm in ct_norm:
            score += 45
        elif t_norm:
            tw = set(t_norm.split())
            cw = set(ct_norm.split())
            score += (len(tw & cw) / max(len(tw), 1)) * 40

        if a_norm:
            if a_norm in ct_norm or a_norm in cc_norm:
                score += 25
            else:
                aw = set(a_norm.split())
                all_w = set((ct_norm + " " + cc_norm).split())
                score += (len(aw & all_w) / max(len(aw), 1)) * 20

        if "topic" in cc_norm:
            score += 18
        if "official audio" in ct_norm:
            score += 14
        elif "audio" in ct_norm:
            score += 8
        elif "official video" in ct_norm or "official music video" in ct_norm:
            score += 4

        if not t_has_bad_hint and _BAD_TITLE_HINTS.search(cand_title):
            score -= 30

        if track.duration and cand_dur:
            diff = abs(track.duration - cand_dur)
            if diff <= 3:
                score += 25
            elif diff <= 8:
                score += 16
            elif diff <= 15:
                score += 8
            elif diff <= 30:
                score -= 5
            else:
                score -= 25

        url = entry.get("url") or ""
        if url and not url.startswith("http") and entry.get("id"):
            url = f"https://www.youtube.com/watch?v={entry['id']}"
        if url:
            scored.append((score, url))

    scored.sort(key=lambda x: x[0], reverse=True)
    # Deduplicate preserving rank
    seen: set[str] = set()
    ranked: list[str] = []
    for _, url in scored:
        if url not in seen:
            seen.add(url)
            ranked.append(url)
        if len(ranked) >= max_results:
            break
    return ranked


def _resolve_target_folder(options: DownloadOptions, playlist: PlaylistInfo | None = None) -> Path:
    base = ensure_download_dir(options.output_dir or DEFAULT_DOWNLOAD_DIR)
    if options.playlist_subfolder and playlist and playlist.kind in ("playlist", "album") and len(playlist.tracks) > 1:
        sub = base / sanitize_filename(playlist.title, max_len=80)
        sub.mkdir(parents=True, exist_ok=True)
        return sub
    return base


def _build_ffmpeg_args(options: DownloadOptions, fmt: str) -> list[str]:
    args: list[str] = []
    if IS_CLOUD:
        # Prevent multiple FFmpeg encoders from oversubscribing a 1-vCPU cloud container
        args.extend(["-threads", "1"])
    if options.sample_rate:
        args.extend(["-ar", str(options.sample_rate)])
    if options.normalize_audio:
        args.extend(["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"])
    if fmt == "mp3":
        args.extend(["-id3v2_version", "3"])
    return args


def _build_download_strategies(source_url: str, track: TrackInfo) -> list[tuple[str, str, dict[str, Any]]]:
    """Build ordered list of (label, target_url, extra_ydl_opts) to bypass 403/SABR errors."""
    strategies: list[tuple[str, str, dict[str, Any]]] = []
    is_yt = "youtube.com" in source_url or "youtu.be" in source_url
    js_opts: dict[str, Any] = {"js_runtimes": {"node": {}}} if _NODE_AVAILABLE else {}

    if is_yt:
        # 1. Best audio with Node.js runtime (fixes YouTube n-challenge 403s)
        strategies.append((
            "primary audio stream",
            source_url,
            {"format": "bestaudio/best", **js_opts},
        ))
        # 2. High-quality HLS m3u8 audio stream (works when HTTPS SABR returns 403)
        strategies.append((
            "HLS audio stream",
            source_url,
            {"format": "234/233/bestaudio[protocol^=m3u8]/bestaudio[ext=m4a]/bestaudio/best", **js_opts},
        ))
        # 3. Safari / muxed fallback
        strategies.append((
            "alternate player client",
            source_url,
            {
                "format": "bestaudio/18/best",
                "extractor_args": {"youtube": {"player_client": ["web_safari", "android"]}},
                **js_opts,
            },
        ))
    else:
        strategies.append((
            "direct stream",
            source_url,
            {"format": "bestaudio/best", **js_opts},
        ))
    return strategies


def _attempt_download(
    target_url: str,
    extra_opts: dict[str, Any],
    temp_dir: Path,
    fmt_info: dict[str, Any],
    preferred_bitrate: str | None,
    postprocessor_args: list[str],
    ydl_hook: Callable[[dict[str, Any]], None],
) -> tuple[Path, dict[str, Any] | None]:
    """Run a single yt-dlp download + FFmpeg conversion attempt in temp_dir."""
    # Clean any stale partial files from a previous attempt
    for old in list(temp_dir.iterdir()):
        try:
            old.unlink()
        except Exception:
            pass

    pp_entry: dict[str, Any] = {
        "key": "FFmpegExtractAudio",
        "preferredcodec": fmt_info["ext"],
        "preferredquality": preferred_bitrate if preferred_bitrate else "0",
    }

    ydl_opts: dict[str, Any] = {
        "outtmpl": str(temp_dir / "track.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "progress_hooks": [ydl_hook],
        "postprocessors": [pp_entry],
        "retries": 3 if IS_CLOUD else 5,
        "fragment_retries": 3 if IS_CLOUD else 5,
        "extractor_retries": 2 if IS_CLOUD else 3,
        "concurrent_fragment_downloads": 4,
        "socket_timeout": 18 if IS_CLOUD else 25,
    }
    ydl_opts.update(extra_opts)
    if postprocessor_args:
        ydl_opts["postprocessor_args"] = {"ExtractAudio": postprocessor_args}

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(target_url, download=True)

    # If a search string like scsearch1:... was used, unwrap the first entry
    if info and isinstance(info.get("entries"), list) and info["entries"]:
        info = info["entries"][0]

    produced = list(temp_dir.glob(f"track.{fmt_info['ext']}"))
    if not produced:
        produced = [p for p in temp_dir.iterdir() if p.is_file() and p.suffix.lower() not in (".part", ".ytdl")]
    if not produced:
        raise RuntimeError("FFmpeg conversion produced no output file.")

    return produced[0], info


def download_single_track(
    track: TrackInfo,
    options: DownloadOptions,
    target_dir: Path,
    progress_cb: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    job_id: str | None = None,
    track_index: int = 0,
    track_total: int = 1,
) -> dict[str, Any]:
    """Download, convert, enrich, and fully tag a single track with automatic anti-403 fallbacks."""
    fmt = options.audio_format.lower().strip()
    if fmt not in SUPPORTED_FORMATS:
        fmt = "mp3"
    fmt_info = SUPPORTED_FORMATS[fmt]
    quality = str(options.quality).lower().strip()
    preferred_bitrate = None if (fmt_info["lossless"] or quality == "best") else quality

    stem = build_output_stem(track)
    final_path = target_dir / f"{stem}.{fmt_info['ext']}"

    def emit(stage: str, percent: float, message: str, extra: dict[str, Any] | None = None) -> None:
        if progress_cb:
            payload: dict[str, Any] = {
                "job_id": job_id,
                "track_index": track_index,
                "track_total": track_total,
                "title": track.title,
                "artist": track.artist_display,
                "platform": track.platform,
                "stage": stage,
                "percent": round(percent, 1),
                "message": message,
            }
            if extra:
                payload.update(extra)
            progress_cb(payload)

    if cancel_event and cancel_event.is_set():
        emit("cancelled", 0, "Cancelled")
        return {"status": "cancelled", "title": track.title, "path": None}

    if options.skip_existing and final_path.exists() and final_path.stat().st_size > 10_000:
        emit("skipped", 100, f"Already downloaded: {final_path.name}", {"filename": final_path.name, "path": str(final_path)})
        return {"status": "skipped", "title": track.title, "artist": track.artist_display, "path": str(final_path), "filename": final_path.name}

    # Step 1: Enrich missing metadata (genre, author/composer, publisher, cover, lyrics)
    if options.enrich_metadata or options.embed_lyrics:
        emit("metadata", 8, "Fetching full metadata (genre, author, publisher, cover art)...")
        try:
            enrich_track(track, fetch_metadata=options.enrich_metadata, fetch_lyrics=options.embed_lyrics)
        except Exception:
            pass

    if cancel_event and cancel_event.is_set():
        emit("cancelled", 0, "Cancelled")
        return {"status": "cancelled", "title": track.title, "path": None}

    # Step 2: Gather candidate audio sources in optimal order
    # - Direct URL (if user pasted a YouTube/SoundCloud/JioSaavn link)
    # - JioSaavn native yt-dlp extractor (320 kbps studio M4A, zero DRM, zero bot checks!)
    # - YouTube/YouTube Music ranked matches (skipped immediately if cloud IP hits bot check)
    # - Full-length SoundCloud matches (skipping 30s Go+ DRM previews)
    # - Dailymotion search fallback
    attempts: list[tuple[str, str, dict[str, Any]]] = []
    js_opts = {"js_runtimes": {"node": {}}} if _NODE_AVAILABLE else {}

    if track.direct_audio_url:
        attempts.extend(_build_download_strategies(track.direct_audio_url, track))

    emit("searching", 16, f"Finding best studio audio source for '{track.title}'...")

    # JioSaavn: fastest & cleanest source on BOTH cloud (Vercel) and local PC!
    jiosaavn_matches = _find_jiosaavn_matches(track, max_results=2)
    for idx, (js_url, _sc) in enumerate(jiosaavn_matches):
        attempts.append((
            "JioSaavn studio audio" if idx == 0 else f"JioSaavn alternate #{idx + 1}",
            js_url,
            {"format": "bestaudio/best"},
        ))

    # YouTube candidates (if not already tried as direct URL)
    if not track.direct_audio_url:
        yt_candidates = _find_best_youtube_matches(track, max_results=2 if IS_CLOUD else 3)
        for idx, cand_url in enumerate(yt_candidates):
            if idx == 0:
                attempts.extend(_build_download_strategies(cand_url, track))
            else:
                attempts.append((
                    f"backup YouTube match #{idx + 1}",
                    cand_url,
                    {"format": "234/233/bestaudio[protocol^=m3u8]/bestaudio/best", **js_opts},
                ))

    # Step 3: Download with multi-strategy anti-403 & anti-DRM fallback pipeline
    temp_dir = Path(tempfile.mkdtemp(prefix="umd_"))
    postprocessor_args = _build_ffmpeg_args(options, fmt)

    def ydl_hook(d: dict[str, Any]) -> None:
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("Download cancelled by user.")
        status = d.get("status")
        if status == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded = d.get("downloaded_bytes") or 0
            pct = (downloaded / total * 55.0) + 22.0 if total else 35.0
            speed = d.get("_speed_str") or ""
            eta = d.get("_eta_str") or ""
            msg = f"Downloading audio... {speed.strip()}" + (f" (ETA {eta.strip()})" if eta.strip() else "")
            emit("downloading", min(pct, 78.0), msg)
        elif status == "finished":
            emit("converting", 82, f"Converting to {fmt.upper()}" + (f" @ {preferred_bitrate} kbps" if preferred_bitrate else " (Best quality)") + "...")

    temp_audio: Path | None = None
    info: dict[str, Any] | None = None
    last_err = ""
    yt_bot_blocked = False
    added_late_fallbacks = False

    def _append_late_fallbacks() -> None:
        nonlocal added_late_fallbacks
        if added_late_fallbacks:
            return
        added_late_fallbacks = True
        # Full-length non-DRM SoundCloud uploads first (fast, skips 30s Go+ DRM previews)
        sc_matches = _find_soundcloud_matches(track, max_results=4)
        for s_i, sc_url in enumerate(sc_matches):
            attempts.append((f"SoundCloud non-DRM match #{s_i + 1}", sc_url, {"format": "bestaudio/best"}))
        # HearThisAt public search API (native yt-dlp extractor, zero DRM)
        ht_matches = _find_hearthis_matches(track, max_results=2)
        for h_i, ht_url in enumerate(ht_matches):
            attempts.append((f"HearThisAt audio #{h_i + 1}", ht_url, {"format": "bestaudio/best"}))
        # Internet Archive public audio fallback (zero DRM)
        ia_matches = _find_archive_matches(track, max_results=2)
        for a_i, ia_url in enumerate(ia_matches):
            attempts.append((f"Internet Archive audio #{a_i + 1}", ia_url, {"format": "bestaudio/best"}))
        # Dailymotion REST API fallback (tried last)
        dm_matches = _find_dailymotion_matches(track, max_results=2)
        for d_i, dm_url in enumerate(dm_matches):
            attempts.append((f"Dailymotion studio match #{d_i + 1}", dm_url, {"format": "bestaudio/best"}))

    try:
        if not attempts:
            _append_late_fallbacks()

        idx = 0
        while idx < len(attempts):
            if cancel_event and cancel_event.is_set():
                emit("cancelled", 0, "Cancelled")
                return {"status": "cancelled", "title": track.title, "path": None}

            label, target_url, extra_opts = attempts[idx]
            idx += 1

            is_yt_attempt = "youtube.com" in target_url or "youtu.be" in target_url
            if is_yt_attempt and yt_bot_blocked:
                if idx == len(attempts):
                    _append_late_fallbacks()
                continue

            if idx > 1:
                emit("searching", 20, f"Trying {label}...")
                time.sleep(0.2)

            try:
                temp_audio, info = _attempt_download(
                    target_url=target_url,
                    extra_opts=extra_opts,
                    temp_dir=temp_dir,
                    fmt_info=fmt_info,
                    preferred_bitrate=preferred_bitrate,
                    postprocessor_args=postprocessor_args,
                    ydl_hook=ydl_hook,
                )
                break
            except Exception as exc:
                last_err = str(exc)
                low = last_err.lower()
                if "cancelled" in low:
                    raise
                if is_yt_attempt and ("not a bot" in low or "sign in to confirm" in low):
                    yt_bot_blocked = True

            # Only query extra fallback search engines if primary sources all failed
            if idx == len(attempts):
                _append_late_fallbacks()

        if not temp_audio:
            raise RuntimeError(
                "No playable non-DRM audio source found for this song on the server right now. "
                "Try downloading it locally via `python app.py` for full YouTube access."
                if ("drm" in last_err.lower() or "not a bot" in last_err.lower())
                else (last_err or "All audio sources failed.")
            )

        # Backfill any missing metadata returned by yt-dlp itself
        if info:
            if not track.duration and info.get("duration"):
                track.duration = int(info["duration"])
            if (not track.cover_url or track.is_playlist_cover) and info.get("thumbnail"):
                track.cover_url = str(info["thumbnail"])
                track.is_playlist_cover = False
            if not track.publisher and (info.get("label") or info.get("publisher")):
                track.publisher = str(info.get("label") or info.get("publisher"))
            if not track.genre and info.get("genre"):
                track.genre = str(info["genre"])
            if not track.album and info.get("album"):
                track.album = str(info["album"])
            if not track.authors and info.get("composer"):
                track.authors = [str(info["composer"])]
            if not track.release_date and info.get("upload_date"):
                ud = str(info["upload_date"])
                if len(ud) == 8 and ud.isdigit():
                    track.release_date = f"{ud[:4]}-{ud[4:6]}-{ud[6:8]}"
                    if not track.year:
                        track.year = ud[:4]

        # Step 4: Embed full metadata & cover art (song template)
        emit("tagging", 92, "Embedding tags (genre, author, singer, publisher, cover art)...")
        write_tags(
            temp_audio,
            track,
            embed_cover=options.embed_cover,
            save_cover_file=False,
        )

        # Move to final location in chosen save directory atomically (avoids unlink/read 404 races)
        target_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(str(temp_audio), str(final_path))
        except OSError:
            # Cross-device fallback: copy into a unique temp file in target_dir, then atomically replace
            staged = target_dir / f".{uuid.uuid4().hex}.tmp"
            try:
                shutil.copy2(str(temp_audio), str(staged))
                os.replace(str(staged), str(final_path))
            finally:
                if staged.exists():
                    try:
                        staged.unlink()
                    except Exception:
                        pass

        if options.save_cover_file and track.cover_url:
            try:
                from .tagger import download_cover_bytes

                cov = download_cover_bytes(track.cover_url)
                if cov:
                    final_path.with_suffix(".jpg").write_bytes(cov[0])
            except Exception:
                pass

        if options.save_json_sidecar:
            meta_path = final_path.with_suffix(".json")
            meta_path.write_text(json.dumps(track.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")

        size_mb = round(final_path.stat().st_size / (1024 * 1024), 2)
        emit(
            "completed",
            100,
            f"Saved {final_path.name} ({size_mb} MB)",
            {
                "filename": final_path.name,
                "path": str(final_path),
                "size_mb": size_mb,
                "genre": track.genre,
                "publisher": track.publisher,
                "author": track.author_display,
                "cover_url": track.cover_url,
            },
        )
        return {
            "status": "completed",
            "title": track.title,
            "artist": track.artist_display,
            "album": track.album,
            "genre": track.genre,
            "author": track.author_display,
            "publisher": track.publisher,
            "year": track.year,
            "path": str(final_path),
            "filename": final_path.name,
            "size_mb": size_mb,
        }
    except Exception as exc:
        msg = str(exc)
        if "cancelled" in msg.lower():
            emit("cancelled", 0, "Cancelled")
            return {"status": "cancelled", "title": track.title, "error": msg}
        emit("error", 0, f"Failed: {msg}")
        return {"status": "error", "title": track.title, "artist": track.artist_display, "error": msg}
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def download_playlist_or_track(
    url_or_query: str | PlaylistInfo,
    options: DownloadOptions | None = None,
    progress_cb: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    selected_indices: list[int] | None = None,
    job_id: str | None = None,
) -> dict[str, Any]:
    """Resolve (if needed) and download a single track or full playlist/album."""
    opts = options or DownloadOptions()
    jid = job_id or uuid.uuid4().hex[:10]

    if isinstance(url_or_query, PlaylistInfo):
        playlist = url_or_query
    else:
        if progress_cb:
            progress_cb({"job_id": jid, "stage": "resolving", "percent": 2, "message": "Analyzing link & extracting track list..."})
        playlist = resolve_link(url_or_query)

    tracks = playlist.tracks
    if selected_indices is not None:
        idx_set = set(selected_indices)
        tracks = [t for i, t in enumerate(tracks) if i in idx_set]

    if not tracks:
        raise ValueError("No tracks selected to download.")

    target_dir = _resolve_target_folder(opts, playlist)
    results: list[dict[str, Any]] = []
    total = len(tracks)
    requested_workers = max(1, min(int(opts.concurrency or 2), MAX_CONCURRENCY))
    # Vercel Hobby containers have 1 vCPU / 2 GB RAM: running 20-50 FFmpeg encoders at once causes OOM crashes
    workers = min(requested_workers, 5) if IS_CLOUD else requested_workers

    if progress_cb:
        progress_cb({
            "job_id": jid,
            "stage": "playlist_resolved",
            "percent": 4,
            "playlist_title": playlist.title,
            "platform": playlist.platform,
            "track_total": total,
            "message": f"Queued {total} track{'s' if total != 1 else ''}" + (
                f" (running {workers} at a time on cloud server to prevent crashes)..."
                if IS_CLOUD and requested_workers > workers
                else f" ({workers} parallel)..."
            ),
        })

    if total == 1 or workers == 1:
        for i, track in enumerate(tracks):
            if cancel_event and cancel_event.is_set():
                break
            try:
                res = download_single_track(
                    track=track,
                    options=opts,
                    target_dir=target_dir,
                    progress_cb=progress_cb,
                    cancel_event=cancel_event,
                    job_id=jid,
                    track_index=i,
                    track_total=total,
                )
            except Exception as exc:
                err_msg = str(exc)
                if progress_cb:
                    progress_cb({
                        "job_id": jid,
                        "track_index": i,
                        "track_total": total,
                        "title": track.title,
                        "artist": track.artist_display,
                        "platform": track.platform,
                        "stage": "error",
                        "percent": 0,
                        "message": f"Skipped after error: {err_msg}",
                    })
                res = {"status": "error", "title": track.title, "artist": track.artist_display, "error": err_msg}
            results.append(res)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(
                    download_single_track,
                    track,
                    opts,
                    target_dir,
                    progress_cb,
                    cancel_event,
                    jid,
                    i,
                    total,
                ): i
                for i, track in enumerate(tracks)
            }
            ordered: dict[int, dict[str, Any]] = {}
            for fut in as_completed(futures):
                idx = futures[fut]
                try:
                    ordered[idx] = fut.result()
                except Exception as exc:
                    t = tracks[idx]
                    err_msg = str(exc)
                    if progress_cb:
                        progress_cb({
                            "job_id": jid,
                            "track_index": idx,
                            "track_total": total,
                            "title": t.title,
                            "artist": t.artist_display,
                            "platform": t.platform,
                            "stage": "error",
                            "percent": 0,
                            "message": f"Skipped after error: {err_msg}",
                        })
                    ordered[idx] = {"status": "error", "title": t.title, "artist": t.artist_display, "error": err_msg}
            results = [ordered[i] for i in sorted(ordered.keys())]

    m3u_path: Path | None = None
    if opts.save_m3u and len(results) > 1:
        saved_files = [Path(r["filename"]).name for r in results if r.get("filename")]
        if saved_files:
            m3u_lines = ["#EXTM3U", f"#PLAYLIST:{playlist.title}"]
            for r in results:
                if r.get("filename"):
                    m3u_lines.append(f"#EXTINF:-1,{r.get('title', '')} - {r.get('artist', '')}")
                    m3u_lines.append(r["filename"])
            m3u_path = target_dir / f"{sanitize_filename(playlist.title, 80)}.m3u"
            m3u_path.write_text("\n".join(m3u_lines) + "\n", encoding="utf-8")

    completed = sum(1 for r in results if r["status"] == "completed")
    skipped = sum(1 for r in results if r["status"] == "skipped")
    failed = sum(1 for r in results if r["status"] == "error")

    return {
        "job_id": jid,
        "playlist_title": playlist.title,
        "platform": playlist.platform,
        "output_dir": str(target_dir),
        "total": total,
        "completed": completed,
        "skipped": skipped,
        "failed": failed,
        "m3u_path": str(m3u_path) if m3u_path else None,
        "results": results,
    }

"""Multi-platform URL detection and track/playlist metadata resolvers.

Supports:
- YouTube & YouTube Music (native yt-dlp)
- Spotify (optional Web API credentials, or zero-config embed/oEmbed parser)
- JioSaavn (public web API + yt-dlp fallback)
- Gaana (page JSON-LD / NEXT_DATA / OpenGraph parser + audio matching)
- Apple Music (iTunes Lookup API + page metadata parser)
- Deezer (public Deezer REST API)
- SoundCloud, Bandcamp, Mixcloud, Vimeo & 1000+ sites (native yt-dlp)
- Generic song web pages (JSON-LD / OpenGraph)
- Plain text search queries
"""

from __future__ import annotations

import html
import json
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import requests
import yt_dlp
from bs4 import BeautifulSoup

from .config import HTTP_HEADERS, MAX_PLAYLIST_TRACKS, get_spotify_credentials
from .models import PlaylistInfo, TrackInfo


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update(HTTP_HEADERS)
    return s


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    text = html.unescape(str(value)).strip()
    text = re.sub(r"\s+", " ", text)
    return text


def _split_artists(raw: str | list[Any] | None) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        items: list[str] = []
        for entry in raw:
            if isinstance(entry, dict):
                name = _clean_text(entry.get("name") or entry.get("title"))
            else:
                name = _clean_text(entry)
            if name and name not in items:
                items.append(name)
        return items
    text = _clean_text(raw)
    if not text:
        return []
    parts = re.split(r"\s*(?:,|;|&|\bfeat\.?\b|\bft\.?\b|\bx\b)\s*", text, flags=re.IGNORECASE)
    seen: list[str] = []
    for p in parts:
        p = p.strip(" -–—")
        if p and p not in seen:
            seen.append(p)
    return seen


def _extract_year(date_str: str) -> str:
    if not date_str:
        return ""
    m = re.search(r"\b(19|20)\d{2}\b", str(date_str))
    return m.group(0) if m else ""


def _upgrade_jiosaavn_image(url: str) -> str:
    if not url:
        return ""
    return re.sub(r"-\d+x\d+\.", "-500x500.", url)


def _upgrade_itunes_image(url: str) -> str:
    if not url:
        return ""
    return re.sub(r"/\d+x\d+bb\.", "/600x600bb.", url)


def _clean_youtube_title(title: str) -> str:
    """Strip noisy YouTube suffixes like '(Official Video)' for cleaner tags."""
    patterns = [
        r"\s*[\(\[](?:official\s*(?:music\s*)?video|official\s*audio|lyric(?:s)?\s*video|"
        r"official\s*lyric(?:s)?|audio|video|hd|hq|4k|8d\s*audio|full\s*song|"
        r"full\s*video|music\s*video|mv|visualizer|explicit|clean)[\)\]]\s*",
    ]
    cleaned = title
    for pat in patterns:
        cleaned = re.sub(pat, " ", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip(" -–—|")


def _extract_json_ld(soup: BeautifulSoup) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        if isinstance(data, dict):
            results.append(data)
            if isinstance(data.get("@graph"), list):
                results.extend([x for x in data["@graph"] if isinstance(x, dict)])
        elif isinstance(data, list):
            results.extend([x for x in data if isinstance(x, dict)])
    return results


def _is_url(value: str) -> bool:
    v = value.strip()
    return v.startswith(("http://", "https://", "spotify:"))


def detect_platform(url_or_query: str) -> str:
    raw = url_or_query.strip()
    if raw.startswith("spotify:"):
        return "spotify"
    if not _is_url(raw):
        return "search"

    parsed = urlparse(raw)
    host = (parsed.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]

    if "music.youtube.com" in host:
        return "youtube_music"
    if host in ("youtube.com", "youtu.be", "m.youtube.com") or host.endswith(".youtube.com"):
        return "youtube"
    if "spotify.com" in host:
        return "spotify"
    if "jiosaavn.com" in host or "saavn.com" in host:
        return "jiosaavn"
    if "gaana.com" in host:
        return "gaana"
    if "music.apple.com" in host or "itunes.apple.com" in host:
        return "apple_music"
    if "deezer.com" in host:
        return "deezer"
    if "soundcloud.com" in host:
        return "soundcloud"
    if "bandcamp.com" in host:
        return "bandcamp"
    if "mixcloud.com" in host:
        return "mixcloud"
    if "audiomack.com" in host:
        return "audiomack"
    if "tidal.com" in host:
        return "tidal"
    if "wynk.in" in host:
        return "wynk"
    return "generic"


# ---------------------------------------------------------------------------
# Spotify resolver (API if configured, zero-config embed/oEmbed otherwise)
# ---------------------------------------------------------------------------

def _parse_spotify_target(url: str) -> tuple[str | None, str | None]:
    raw = url.strip()
    if raw.startswith("spotify:"):
        parts = raw.split(":")
        if len(parts) >= 3 and parts[1] in ("track", "playlist", "album", "artist"):
            return parts[1], parts[2]
        return None, None
    parsed = urlparse(raw)
    m = re.search(r"/(?:intl-[a-z]{2}/)?(track|playlist|album|artist)/([A-Za-z0-9]+)", parsed.path)
    if m:
        return m.group(1), m.group(2)
    return None, None


def _get_spotify_token() -> str | None:
    cid, secret = get_spotify_credentials()
    if not cid or not secret:
        return None
    try:
        resp = requests.post(
            "https://accounts.spotify.com/api/token",
            data={"grant_type": "client_credentials"},
            auth=(cid, secret),
            timeout=12,
        )
        if resp.status_code == 200:
            return resp.json().get("access_token")
    except Exception:
        pass
    return None


def _resolve_spotify_via_api(kind: str, item_id: str, url: str, token: str) -> PlaylistInfo | None:
    headers = {"Authorization": f"Bearer {token}"}
    s = requests.Session()
    s.headers.update(headers)
    try:
        if kind == "track":
            r = s.get(f"https://api.spotify.com/v1/tracks/{item_id}", timeout=12)
            if r.status_code != 200:
                return None
            t = r.json()
            album = t.get("album") or {}
            album_id = album.get("id")
            publisher = ""
            copyright_text = ""
            genre = ""
            if album_id:
                ar = s.get(f"https://api.spotify.com/v1/albums/{album_id}", timeout=12)
                if ar.status_code == 200:
                    ad = ar.json()
                    publisher = _clean_text(ad.get("label"))
                    genres = ad.get("genres") or []
                    genre = ", ".join(genres)
                    cr = ad.get("copyrights") or []
                    if cr:
                        copyright_text = _clean_text(cr[0].get("text"))
            if not genre and t.get("artists"):
                aid = t["artists"][0].get("id")
                if aid:
                    art_r = s.get(f"https://api.spotify.com/v1/artists/{aid}", timeout=10)
                    if art_r.status_code == 200:
                        g = art_r.json().get("genres") or []
                        genre = ", ".join(g[:2])

            images = album.get("images") or []
            cover = images[0]["url"] if images else ""
            release_date = _clean_text(album.get("release_date"))
            track = TrackInfo(
                title=_clean_text(t.get("name")),
                artists=[_clean_text(a.get("name")) for a in (t.get("artists") or []) if a.get("name")],
                album=_clean_text(album.get("name")),
                album_artist=", ".join(_clean_text(a.get("name")) for a in (album.get("artists") or [])),
                genre=genre,
                publisher=publisher,
                copyright=copyright_text,
                release_date=release_date,
                year=_extract_year(release_date),
                track_number=t.get("track_number"),
                total_tracks=album.get("total_tracks"),
                disc_number=t.get("disc_number"),
                duration=int((t.get("duration_ms") or 0) // 1000) or None,
                isrc=_clean_text((t.get("external_ids") or {}).get("isrc")),
                cover_url=cover,
                source_url=t.get("external_urls", {}).get("spotify", url),
                platform="spotify",
            )
            return PlaylistInfo(
                title=track.title,
                platform="spotify",
                source_url=url,
                kind="track",
                cover_url=cover,
                author=track.artist_display,
                tracks=[track],
            )

        if kind == "album":
            r = s.get(f"https://api.spotify.com/v1/albums/{item_id}", timeout=15)
            if r.status_code != 200:
                return None
            ad = r.json()
            publisher = _clean_text(ad.get("label"))
            genre = ", ".join((ad.get("genres") or [])[:2])
            cr = ad.get("copyrights") or []
            copyright_text = _clean_text(cr[0].get("text")) if cr else ""
            images = ad.get("images") or []
            cover = images[0]["url"] if images else ""
            release_date = _clean_text(ad.get("release_date"))
            album_name = _clean_text(ad.get("name"))
            album_artist = ", ".join(_clean_text(a.get("name")) for a in (ad.get("artists") or []))
            tracks: list[TrackInfo] = []
            items = (ad.get("tracks") or {}).get("items") or []
            next_url = (ad.get("tracks") or {}).get("next")
            while next_url:
                nr = s.get(next_url, timeout=15)
                if nr.status_code != 200:
                    break
                nd = nr.json()
                items.extend(nd.get("items") or [])
                next_url = nd.get("next")
            for idx, t in enumerate(items, 1):
                tracks.append(
                    TrackInfo(
                        title=_clean_text(t.get("name")),
                        artists=[_clean_text(a.get("name")) for a in (t.get("artists") or []) if a.get("name")],
                        album=album_name,
                        album_artist=album_artist,
                        genre=genre,
                        publisher=publisher,
                        copyright=copyright_text,
                        release_date=release_date,
                        year=_extract_year(release_date),
                        track_number=t.get("track_number") or idx,
                        total_tracks=ad.get("total_tracks") or len(items),
                        disc_number=t.get("disc_number"),
                        duration=int((t.get("duration_ms") or 0) // 1000) or None,
                        cover_url=cover,
                        source_url=t.get("external_urls", {}).get("spotify", url),
                        platform="spotify",
                    )
                )
            return PlaylistInfo(
                title=album_name,
                platform="spotify",
                source_url=url,
                kind="album",
                cover_url=cover,
                author=album_artist,
                tracks=tracks,
            )

        if kind == "playlist":
            r = s.get(f"https://api.spotify.com/v1/playlists/{item_id}", timeout=15)
            if r.status_code != 200:
                return None
            pd = r.json()
            images = pd.get("images") or []
            pl_cover = images[0]["url"] if images else ""
            raw_items = (pd.get("tracks") or {}).get("items") or []
            next_url = (pd.get("tracks") or {}).get("next")
            while next_url and len(raw_items) < MAX_PLAYLIST_TRACKS:
                nr = s.get(next_url, timeout=15)
                if nr.status_code != 200:
                    break
                nd = nr.json()
                raw_items.extend(nd.get("items") or [])
                next_url = nd.get("next")
            raw_items = raw_items[:MAX_PLAYLIST_TRACKS]
            tracks = []
            for idx, entry in enumerate(raw_items, 1):
                t = entry.get("track") if isinstance(entry, dict) else None
                if not t or not t.get("name"):
                    continue
                alb = t.get("album") or {}
                imgs = alb.get("images") or []
                cover = imgs[0]["url"] if imgs else ""
                rdate = _clean_text(alb.get("release_date"))
                tracks.append(
                    TrackInfo(
                        title=_clean_text(t.get("name")),
                        artists=[_clean_text(a.get("name")) for a in (t.get("artists") or []) if a.get("name")],
                        album=_clean_text(alb.get("name")),
                        album_artist=", ".join(_clean_text(a.get("name")) for a in (alb.get("artists") or [])),
                        release_date=rdate,
                        year=_extract_year(rdate),
                        track_number=idx,
                        total_tracks=len(raw_items),
                        duration=int((t.get("duration_ms") or 0) // 1000) or None,
                        isrc=_clean_text((t.get("external_ids") or {}).get("isrc")),
                        cover_url=cover,
                        source_url=t.get("external_urls", {}).get("spotify", url),
                        platform="spotify",
                    )
                )
            return PlaylistInfo(
                title=_clean_text(pd.get("name")) or "Spotify Playlist",
                platform="spotify",
                source_url=url,
                kind="playlist",
                description=_clean_text(pd.get("description")),
                cover_url=pl_cover,
                author=_clean_text((pd.get("owner") or {}).get("display_name")),
                tracks=tracks,
            )
    except Exception:
        return None
    return None


def _find_json_key(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            found = _find_json_key(v, key)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _find_json_key(item, key)
            if found is not None:
                return found
    return None


def _upgrade_spotify_cover(url: str) -> str:
    if not url:
        return ""
    # Upgrade 300x300 Spotify CDN thumbnails to crisp 640x640
    return url.replace("00001e02", "0000b273").replace("00004851", "0000b273")


def _fetch_spotify_oembed_cover(track_url: str) -> str:
    if not track_url or "/track/" not in track_url:
        return ""
    try:
        r = requests.get(
            f"https://open.spotify.com/oembed?url={quote_plus(track_url)}",
            headers=HTTP_HEADERS,
            timeout=8,
        )
        if r.status_code == 200:
            thumb = _clean_text(r.json().get("thumbnail_url"))
            return _upgrade_spotify_cover(thumb)
    except Exception:
        pass
    return ""


def _resolve_spotify_via_pathfinder(item_id: str, url: str, token: str, s: requests.Session) -> PlaylistInfo | None:
    """Fetch up to MAX_PLAYLIST_TRACKS (300) with individual 640x640 covers via Spotify Pathfinder."""
    if not token:
        return None
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    pf_url = "https://api-partner.spotify.com/pathfinder/v1/query"
    pl_name = "Spotify Playlist"
    pl_desc = ""
    pl_cover = ""
    pl_owner = ""
    total_count = 0
    raw_items: list[dict[str, Any]] = []
    offset = 0
    page_size = 100

    while offset < MAX_PLAYLIST_TRACKS:
        limit = min(page_size, MAX_PLAYLIST_TRACKS - offset)
        resp = s.post(
            pf_url,
            headers=headers,
            json={
                "variables": {
                    "uri": f"spotify:playlist:{item_id}",
                    "offset": offset,
                    "limit": limit,
                    "enableWatchFeedEntrypoint": False,
                },
                "operationName": "fetchPlaylist",
                "extensions": {
                    "persistedQuery": {
                        "version": 1,
                        "sha256Hash": "7982b11e21535cd2594badc40030b745671b61a1fa66766e569d45e6364f3422",
                    }
                },
            },
            timeout=15,
        )
        if resp.status_code != 200:
            break
        payload = resp.json()
        if payload.get("errors"):
            break
        pl = (payload.get("data") or {}).get("playlistV2") or {}
        if offset == 0:
            pl_name = _clean_text(pl.get("name")) or pl_name
            pl_desc = _clean_text(pl.get("description"))
            pl_owner = _clean_text(((pl.get("ownerV2") or {}).get("data") or {}).get("name"))
            img_items = ((pl.get("images") or {}).get("items")) or []
            if img_items:
                srcs = img_items[0].get("sources") or []
                if srcs:
                    best = max(srcs, key=lambda x: (x.get("width") or 0) * (x.get("height") or 0))
                    pl_cover = _clean_text(best.get("url"))

        content = pl.get("content") or {}
        total_count = int(content.get("totalCount") or 0)
        items = content.get("items") or []
        if not items:
            break
        raw_items.extend(items)
        offset += len(items)
        if offset >= total_count or len(items) < limit:
            break

    if not raw_items:
        return None

    tracks: list[TrackInfo] = []
    for idx, entry in enumerate(raw_items[:MAX_PLAYLIST_TRACKS], 1):
        data = ((entry.get("itemV2") or {}).get("data")) or {}
        title = _clean_text(data.get("name"))
        if not title:
            continue
        artists = [
            _clean_text((a.get("profile") or {}).get("name"))
            for a in ((data.get("artists") or {}).get("items") or [])
            if (a.get("profile") or {}).get("name")
        ]
        alb = data.get("albumOfTrack") or {}
        album_name = _clean_text(alb.get("name"))
        alb_sources = ((alb.get("coverArt") or {}).get("sources")) or []
        track_cover = ""
        if alb_sources:
            best_src = max(alb_sources, key=lambda x: (x.get("width") or 0) * (x.get("height") or 0))
            track_cover = _upgrade_spotify_cover(_clean_text(best_src.get("url")))

        dur_ms = (data.get("trackDuration") or {}).get("totalMilliseconds") or 0
        t_uri = _clean_text(data.get("uri"))
        t_url = url
        if t_uri.startswith("spotify:track:"):
            t_url = f"https://open.spotify.com/track/{t_uri.split(':')[-1]}"

        tracks.append(
            TrackInfo(
                title=title,
                artists=artists,
                album=album_name,
                track_number=idx,
                total_tracks=min(total_count or len(raw_items), MAX_PLAYLIST_TRACKS),
                disc_number=data.get("discNumber") or None,
                duration=int(dur_ms // 1000) or None,
                cover_url=track_cover,
                source_url=t_url,
                platform="spotify",
            )
        )

    if not tracks:
        return None

    return PlaylistInfo(
        title=pl_name,
        platform="spotify",
        source_url=url,
        kind="playlist",
        description=pl_desc,
        cover_url=pl_cover,
        author=pl_owner,
        tracks=tracks,
    )


def _resolve_spotify_embed(kind: str, item_id: str, url: str) -> PlaylistInfo:
    """Zero-config Spotify resolver using public embed __NEXT_DATA__ + Pathfinder for playlists."""
    s = _session()
    embed_url = f"https://open.spotify.com/embed/{kind}/{item_id}"
    resp = s.get(embed_url, timeout=15)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    next_script = soup.find("script", id="__NEXT_DATA__")
    if not next_script or not next_script.string:
        raise ValueError("Could not extract Spotify metadata from embed page.")

    payload = json.loads(next_script.string)

    # For playlists, use Spotify Pathfinder API with the anonymous embed accessToken:
    # returns up to 300 songs WITH individual 640x640 album covers!
    if kind == "playlist":
        anon_token = _find_json_key(payload, "accessToken")
        if anon_token:
            try:
                pf_result = _resolve_spotify_via_pathfinder(item_id, url, anon_token, s)
                if pf_result and pf_result.tracks:
                    return pf_result
            except Exception:
                pass

    entity = (
        payload.get("props", {})
        .get("pageProps", {})
        .get("state", {})
        .get("data", {})
        .get("entity", {})
    )
    if not entity:
        raise ValueError("Spotify returned empty metadata. Check if the link is public.")

    title = _clean_text(entity.get("name") or entity.get("title") or "Spotify")
    visual_sources = (
        entity.get("visualIdentity", {}).get("image")
        or entity.get("coverArt", {}).get("sources")
        or []
    )
    cover = ""
    if visual_sources:
        best = max(visual_sources, key=lambda x: x.get("maxWidth") or x.get("width") or 0)
        cover = _upgrade_spotify_cover(best.get("url", ""))

    if kind == "track":
        artists = _split_artists(entity.get("artists"))
        if not artists and entity.get("subtitle"):
            artists = _split_artists(entity.get("subtitle"))
        duration = int((entity.get("duration") or 0) // 1000) or None
        release_iso = _clean_text((entity.get("releaseDate") or {}).get("isoString"))
        release_date = release_iso[:10] if release_iso else ""
        track = TrackInfo(
            title=title,
            artists=artists,
            album=_clean_text(entity.get("albumName") or ""),
            release_date=release_date,
            year=_extract_year(release_date),
            duration=duration,
            cover_url=cover,
            source_url=url,
            platform="spotify",
        )
        return PlaylistInfo(
            title=track.title,
            platform="spotify",
            source_url=url,
            kind="track",
            cover_url=cover,
            author=track.artist_display,
            tracks=[track],
        )

    raw_tracks = (entity.get("trackList") or [])[:MAX_PLAYLIST_TRACKS]
    if not raw_tracks:
        raise ValueError(f"No tracks found in Spotify {kind}. Make sure it is public.")

    author = _clean_text(entity.get("subtitle") or "")
    release_iso = _clean_text((entity.get("releaseDate") or {}).get("isoString"))
    release_date = release_iso[:10] if release_iso else ""
    tracks: list[TrackInfo] = []
    for idx, t in enumerate(raw_tracks, 1):
        t_title = _clean_text(t.get("title") or t.get("name"))
        if not t_title:
            continue
        t_artists = _split_artists(t.get("subtitle") or t.get("artists"))
        t_uri = t.get("uri") or ""
        t_url = url
        if t_uri.startswith("spotify:track:"):
            t_url = f"https://open.spotify.com/track/{t_uri.split(':')[-1]}"
        duration = int((t.get("duration") or 0) // 1000) or None
        # Only albums legitimately share one cover; playlists must NOT reuse playlist cover!
        t_cover = cover if kind == "album" else ""
        tracks.append(
            TrackInfo(
                title=t_title,
                artists=t_artists or ([author] if kind == "album" and author else []),
                album=title if kind == "album" else "",
                album_artist=author if kind == "album" else "",
                release_date=release_date if kind == "album" else "",
                year=_extract_year(release_date) if kind == "album" else "",
                track_number=idx,
                total_tracks=len(raw_tracks),
                duration=duration,
                cover_url=t_cover,
                is_playlist_cover=(kind == "playlist" and not t_cover),
                source_url=t_url,
                platform="spotify",
            )
        )

    # Fallback: fetch individual track covers via Spotify oEmbed concurrently when Pathfinder was unavailable
    if kind == "playlist":
        missing = [tr for tr in tracks if not tr.cover_url and "/track/" in tr.source_url]
        if missing:
            def _fill(tr: TrackInfo) -> None:
                c = _fetch_spotify_oembed_cover(tr.source_url)
                if c:
                    tr.cover_url = c
                    tr.is_playlist_cover = False

            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(_fill, missing))

    return PlaylistInfo(
        title=title,
        platform="spotify",
        source_url=url,
        kind=kind,
        cover_url=cover,
        author=author,
        tracks=tracks,
    )


def resolve_spotify(url: str) -> PlaylistInfo:
    kind, item_id = _parse_spotify_target(url)
    if not kind or not item_id:
        raise ValueError("Unsupported Spotify link. Use a track, album, playlist, or artist URL.")

    token = _get_spotify_token()
    if token:
        result = _resolve_spotify_via_api(kind, item_id, url, token)
        if result and result.tracks:
            return result

    return _resolve_spotify_embed(kind, item_id, url)


# ---------------------------------------------------------------------------
# JioSaavn resolver (public API + yt-dlp fallback)
# ---------------------------------------------------------------------------

def _saavn_song_to_track(item: dict[str, Any], idx: int | None = None, total: int | None = None) -> TrackInfo:
    more = item.get("more_info") or {}
    title = _clean_text(item.get("title") or item.get("song"))
    artist_map = more.get("artistMap") or {}

    singers_raw = artist_map.get("primary_artists") or artist_map.get("artists") or []
    singers = _split_artists(singers_raw)
    if not singers:
        singers = _split_artists(more.get("music") or item.get("primary_artists") or item.get("subtitle"))

    authors: list[str] = []
    if more.get("music"):
        authors.extend(_split_artists(more.get("music")))
    for k in ("composers",):
        if artist_map.get(k):
            authors.extend(_split_artists(artist_map[k]))
    authors = list(dict.fromkeys(authors))

    lyricists = _split_artists(more.get("lyricist") or item.get("lyricist"))
    if artist_map.get("lyricists"):
        lyricists = list(dict.fromkeys(lyricists + _split_artists(artist_map["lyricists"])))

    publisher = _clean_text(more.get("label") or item.get("label") or "")
    copyright_text = _clean_text(more.get("copyright_text") or item.get("copyright_text") or "")
    album = _clean_text(more.get("album") or item.get("album") or "")
    language = _clean_text(item.get("language") or "")
    release_date = _clean_text(more.get("release_date") or item.get("release_date") or "")
    year = _clean_text(item.get("year") or _extract_year(release_date))
    duration = int(more.get("duration") or item.get("duration") or 0) or None
    cover = _upgrade_jiosaavn_image(item.get("image") or "")
    permalink = _clean_text(item.get("perma_url") or item.get("url") or "")

    return TrackInfo(
        title=title,
        artists=singers,
        album=album,
        authors=authors,
        lyricists=lyricists,
        genre=language.title() + " Music" if language else "",
        publisher=publisher,
        copyright=copyright_text,
        release_date=release_date,
        year=year,
        track_number=idx,
        total_tracks=total,
        duration=duration,
        language=language.title(),
        cover_url=cover,
        source_url=permalink,
        platform="jiosaavn",
    )


def resolve_jiosaavn(url: str) -> PlaylistInfo:
    s = _session()
    parsed = urlparse(url)
    parts = [p for p in parsed.path.split("/") if p]
    if not parts:
        raise ValueError("Invalid JioSaavn URL.")

    token = parts[-1]
    link_type = parts[0].lower()
    if link_type == "featured":
        api_type = "playlist"
    elif link_type in ("song", "album", "playlist"):
        api_type = link_type
    else:
        api_type = "song"

    api_url = (
        f"https://www.jiosaavn.com/api.php?__call=webapi.get"
        f"&token={quote_plus(token)}&type={api_type}&includeMetaTags=0"
        f"&ctx=web6dot0&api_version=4&_format=json&_marker=0"
    )
    resp = s.get(api_url, timeout=15)
    if resp.status_code == 200:
        data = resp.json()
        if api_type == "song":
            songs = data.get("songs") or ([data] if data.get("title") or data.get("song") else [])
            if songs:
                track = _saavn_song_to_track(songs[0])
                return PlaylistInfo(
                    title=track.title,
                    platform="jiosaavn",
                    source_url=url,
                    kind="track",
                    cover_url=track.cover_url,
                    author=track.artist_display,
                    tracks=[track],
                )
        else:
            songs = (data.get("list") or data.get("songs") or [])[:MAX_PLAYLIST_TRACKS]
            if isinstance(songs, list) and songs:
                tracks = [_saavn_song_to_track(item, i, len(songs)) for i, item in enumerate(songs, 1)]
                return PlaylistInfo(
                    title=_clean_text(data.get("title") or data.get("name") or f"JioSaavn {api_type.title()}"),
                    platform="jiosaavn",
                    source_url=url,
                    kind=api_type,
                    cover_url=_upgrade_jiosaavn_image(data.get("image") or ""),
                    author=_clean_text(data.get("subtitle") or (data.get("more_info") or {}).get("username") or ""),
                    tracks=tracks,
                )

    # Fallback: try yt-dlp directly on JioSaavn URL
    try:
        return resolve_with_ytdlp(url, platform="jiosaavn")
    except Exception:
        return resolve_generic_page(url, platform="jiosaavn")


# ---------------------------------------------------------------------------
# Gaana resolver (page JSON-LD / NEXT_DATA / OpenGraph)
# ---------------------------------------------------------------------------

def resolve_gaana(url: str) -> PlaylistInfo:
    s = _session()
    resp = s.get(url, timeout=15)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    # 1. Try JSON-LD structured data (often rich on Gaana pages)
    ld_blocks = _extract_json_ld(soup)
    for block in ld_blocks:
        btype = str(block.get("@type", "")).lower()
        if btype == "musicrecording":
            title = _clean_text(block.get("name"))
            artists = _split_artists(block.get("byArtist"))
            album_obj = block.get("inAlbum") or {}
            album = _clean_text(album_obj.get("name") if isinstance(album_obj, dict) else album_obj)
            genre = _clean_text(block.get("genre"))
            cover = _clean_text(block.get("image"))
            date_pub = _clean_text(block.get("datePublished"))
            publisher_obj = block.get("publisher") or block.get("recordLabel") or {}
            publisher = _clean_text(publisher_obj.get("name") if isinstance(publisher_obj, dict) else publisher_obj)
            if title:
                track = TrackInfo(
                    title=title,
                    artists=artists,
                    album=album,
                    genre=genre,
                    publisher=publisher,
                    release_date=date_pub,
                    year=_extract_year(date_pub),
                    cover_url=cover,
                    source_url=url,
                    platform="gaana",
                )
                return PlaylistInfo(
                    title=title,
                    platform="gaana",
                    source_url=url,
                    kind="track",
                    cover_url=cover,
                    author=track.artist_display,
                    tracks=[track],
                )

        if btype in ("musicalbum", "musicplaylist"):
            raw_tracks = block.get("track") or []
            if isinstance(raw_tracks, dict):
                raw_tracks = raw_tracks.get("itemListElement") or []
            if raw_tracks:
                album_title = _clean_text(block.get("name") or "Gaana Playlist")
                cover = _clean_text(block.get("image"))
                tracks: list[TrackInfo] = []
                raw_tracks = raw_tracks[:MAX_PLAYLIST_TRACKS]
                for idx, entry in enumerate(raw_tracks, 1):
                    item = entry.get("item", entry) if isinstance(entry, dict) else {}
                    t_title = _clean_text(item.get("name"))
                    if not t_title:
                        continue
                    t_cover = _clean_text(item.get("image")) or (cover if btype == "musicalbum" else "")
                    tracks.append(
                        TrackInfo(
                            title=t_title,
                            artists=_split_artists(item.get("byArtist")),
                            album=album_title if btype == "musicalbum" else "",
                            genre=_clean_text(item.get("genre") or block.get("genre")),
                            track_number=idx,
                            total_tracks=len(raw_tracks),
                            cover_url=t_cover,
                            is_playlist_cover=(btype != "musicalbum" and not t_cover),
                            source_url=_clean_text(item.get("url")) or url,
                            platform="gaana",
                        )
                    )
                if tracks:
                    return PlaylistInfo(
                        title=album_title,
                        platform="gaana",
                        source_url=url,
                        kind="album" if btype == "musicalbum" else "playlist",
                        cover_url=cover,
                        tracks=tracks,
                    )

    # 2. Try __NEXT_DATA__ or window.__INITIAL_STATE__
    next_script = soup.find("script", id="__NEXT_DATA__")
    if next_script and next_script.string:
        try:
            nd = json.loads(next_script.string)
            tracks = _deep_extract_gaana_tracks(nd, url)
            if tracks:
                return PlaylistInfo(
                    title=tracks[0].album or tracks[0].title,
                    platform="gaana",
                    source_url=url,
                    kind="track" if len(tracks) == 1 else "playlist",
                    cover_url=tracks[0].cover_url,
                    author=tracks[0].artist_display,
                    tracks=tracks,
                )
        except Exception:
            pass

    # 3. Fallback to OpenGraph / URL slug
    info = resolve_generic_page(url, platform="gaana", soup=soup)
    # Clean Gaana's typical title suffix
    if info.tracks:
        t = info.tracks[0]
        t.title = re.sub(r"\s*(?:MP3 Song|Song Download|Listen Online|Free Download).*$", "", t.title, flags=re.I).strip(" -|")
        m = re.match(r"^(.+?)\s+by\s+(.+?)(?:\s+on\s+Gaana.*)?$", t.title, flags=re.I)
        if m:
            t.title = _clean_text(m.group(1))
            if not t.artists:
                t.artists = _split_artists(m.group(2))
        if not t.title or t.title.lower() == "gaana":
            # Parse from URL slug
            slug = unquote(urlparse(url).path.rstrip("/").split("/")[-1])
            t.title = slug.replace("-", " ").title()
        info.title = t.title
    return info


def _deep_extract_gaana_tracks(obj: Any, source_url: str) -> list[TrackInfo]:
    tracks: list[TrackInfo] = []
    if isinstance(obj, dict):
        if "tracks" in obj and isinstance(obj["tracks"], list) and obj["tracks"] and isinstance(obj["tracks"][0], dict):
            sample = obj["tracks"][0]
            if any(k in sample for k in ("title", "track_title", "name")):
                for idx, t in enumerate(obj["tracks"], 1):
                    title = _clean_text(t.get("title") or t.get("track_title") or t.get("name"))
                    if not title:
                        continue
                    tracks.append(
                        TrackInfo(
                            title=title,
                            artists=_split_artists(t.get("artist") or t.get("artists")),
                            album=_clean_text(t.get("album_title") or t.get("album")),
                            genre=_clean_text(t.get("language") or t.get("genre")),
                            publisher=_clean_text(t.get("vendor_name") or t.get("label")),
                            release_date=_clean_text(t.get("release_date")),
                            year=_extract_year(_clean_text(t.get("release_date"))),
                            duration=int(t.get("duration") or 0) or None,
                            track_number=idx,
                            total_tracks=len(obj["tracks"]),
                            cover_url=_clean_text(t.get("artwork_large") or t.get("artwork") or t.get("atw")),
                            source_url=source_url,
                            platform="gaana",
                        )
                    )
                return tracks
        if "track_title" in obj and isinstance(obj.get("track_title"), str):
            title = _clean_text(obj.get("track_title"))
            if title:
                tracks.append(
                    TrackInfo(
                        title=title,
                        artists=_split_artists(obj.get("artist")),
                        album=_clean_text(obj.get("album_title")),
                        genre=_clean_text(obj.get("language") or obj.get("genre")),
                        publisher=_clean_text(obj.get("vendor_name") or obj.get("label")),
                        release_date=_clean_text(obj.get("release_date")),
                        year=_extract_year(_clean_text(obj.get("release_date"))),
                        duration=int(obj.get("duration") or 0) or None,
                        cover_url=_clean_text(obj.get("artwork_large") or obj.get("artwork")),
                        source_url=source_url,
                        platform="gaana",
                    )
                )
                return tracks
        for v in obj.values():
            found = _deep_extract_gaana_tracks(v, source_url)
            if found:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _deep_extract_gaana_tracks(item, source_url)
            if found:
                return found
    return tracks


# ---------------------------------------------------------------------------
# Apple Music resolver (public iTunes Lookup API)
# ---------------------------------------------------------------------------

def resolve_apple_music(url: str) -> PlaylistInfo:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    track_id = qs.get("i", [None])[0]
    m_country = re.search(r"^/([a-z]{2})/", parsed.path)
    country = m_country.group(1) if m_country else "us"
    m_album = re.search(r"/album/[^/]+/(\d+)", parsed.path)
    album_id = m_album.group(1) if m_album else None

    s = _session()
    lookup_id = track_id or album_id
    if lookup_id:
        r = s.get(
            f"https://itunes.apple.com/lookup?id={lookup_id}&entity=song&country={country}",
            timeout=15,
        )
        if r.status_code == 200:
            results = r.json().get("results") or []
            songs = [x for x in results if x.get("wrapperType") == "track" or x.get("kind") == "song"]
            collections = [x for x in results if x.get("wrapperType") == "collection"]
            copyright_text = _clean_text(collections[0].get("copyright")) if collections else ""
            if songs:
                tracks: list[TrackInfo] = []
                for s_item in songs:
                    rdate = _clean_text(s_item.get("releaseDate"))[:10]
                    tracks.append(
                        TrackInfo(
                            title=_clean_text(s_item.get("trackName")),
                            artists=_split_artists(s_item.get("artistName")),
                            album=_clean_text(s_item.get("collectionName")),
                            album_artist=_clean_text(s_item.get("collectionArtistName") or s_item.get("artistName")),
                            genre=_clean_text(s_item.get("primaryGenreName")),
                            copyright=copyright_text,
                            publisher=re.sub(r"^[℗©\d\s]+", "", copyright_text).strip() if copyright_text else "",
                            release_date=rdate,
                            year=_extract_year(rdate),
                            track_number=s_item.get("trackNumber"),
                            total_tracks=s_item.get("trackCount"),
                            disc_number=s_item.get("discNumber"),
                            total_discs=s_item.get("discCount"),
                            duration=int((s_item.get("trackTimeMillis") or 0) // 1000) or None,
                            cover_url=_upgrade_itunes_image(s_item.get("artworkUrl100") or ""),
                            source_url=_clean_text(s_item.get("trackViewUrl") or url),
                            platform="apple_music",
                        )
                    )
                if track_id:
                    tracks = tracks[:1]
                return PlaylistInfo(
                    title=tracks[0].title if len(tracks) == 1 else (collections[0].get("collectionName") if collections else tracks[0].album),
                    platform="apple_music",
                    source_url=url,
                    kind="track" if len(tracks) == 1 else "album",
                    cover_url=tracks[0].cover_url,
                    author=tracks[0].artist_display,
                    tracks=tracks,
                )

    return resolve_generic_page(url, platform="apple_music")


# ---------------------------------------------------------------------------
# Deezer resolver (public REST API — zero key required)
# ---------------------------------------------------------------------------

def resolve_deezer(url: str) -> PlaylistInfo:
    m = re.search(r"/(track|album|playlist)/(\d+)", url)
    if not m:
        return resolve_generic_page(url, platform="deezer")

    kind, item_id = m.group(1), m.group(2)
    s = _session()
    r = s.get(f"https://api.deezer.com/{kind}/{item_id}", timeout=15)
    r.raise_for_status()
    data = r.json()
    if data.get("error"):
        raise ValueError(data["error"].get("message", "Deezer lookup failed."))

    if kind == "track":
        alb = data.get("album") or {}
        rdate = _clean_text(data.get("release_date") or alb.get("release_date"))
        cover = alb.get("cover_xl") or alb.get("cover_big") or ""
        track = TrackInfo(
            title=_clean_text(data.get("title")),
            artists=_split_artists(data.get("contributors") or [(data.get("artist") or {}).get("name")]),
            album=_clean_text(alb.get("title")),
            release_date=rdate,
            year=_extract_year(rdate),
            track_number=data.get("track_position"),
            disc_number=data.get("disk_number"),
            duration=int(data.get("duration") or 0) or None,
            isrc=_clean_text(data.get("isrc")),
            cover_url=cover,
            source_url=data.get("link") or url,
            platform="deezer",
        )
        return PlaylistInfo(
            title=track.title,
            platform="deezer",
            source_url=url,
            kind="track",
            cover_url=cover,
            author=track.artist_display,
            tracks=[track],
        )

    raw_tracks = ((data.get("tracks") or {}).get("data") or [])
    # Paginate Deezer playlist/album tracks up to MAX_PLAYLIST_TRACKS (300)
    if kind in ("playlist", "album"):
        next_idx = len(raw_tracks)
        total_reported = int(data.get("nb_tracks") or len(raw_tracks))
        while next_idx < min(total_reported, MAX_PLAYLIST_TRACKS):
            pr = s.get(
                f"https://api.deezer.com/{kind}/{item_id}/tracks?limit=100&index={next_idx}",
                timeout=15,
            )
            if pr.status_code != 200:
                break
            page = pr.json().get("data") or []
            if not page:
                break
            raw_tracks.extend(page)
            next_idx += len(page)
    raw_tracks = raw_tracks[:MAX_PLAYLIST_TRACKS]

    cover = data.get("cover_xl") or data.get("picture_xl") or data.get("cover_big") or ""
    genres = ((data.get("genres") or {}).get("data") or [])
    genre = _clean_text(genres[0].get("name")) if genres else ""
    publisher = _clean_text(data.get("label") or "")
    rdate = _clean_text(data.get("release_date") or "")
    title = _clean_text(data.get("title") or f"Deezer {kind.title()}")
    author = _clean_text((data.get("artist") or data.get("creator") or {}).get("name"))
    tracks: list[TrackInfo] = []
    for idx, t in enumerate(raw_tracks, 1):
        alb = t.get("album") or {}
        t_cover = alb.get("cover_xl") or alb.get("cover_big") or (cover if kind == "album" else "")
        tracks.append(
            TrackInfo(
                title=_clean_text(t.get("title")),
                artists=_split_artists([(t.get("artist") or {}).get("name")]),
                album=title if kind == "album" else _clean_text(alb.get("title")),
                album_artist=author if kind == "album" else "",
                genre=genre,
                publisher=publisher,
                release_date=rdate if kind == "album" else "",
                year=_extract_year(rdate) if kind == "album" else "",
                track_number=idx,
                total_tracks=len(raw_tracks),
                duration=int(t.get("duration") or 0) or None,
                isrc=_clean_text(t.get("isrc")),
                cover_url=t_cover,
                is_playlist_cover=(kind == "playlist" and not t_cover),
                source_url=t.get("link") or url,
                platform="deezer",
            )
        )
    return PlaylistInfo(
        title=title,
        platform="deezer",
        source_url=url,
        kind=kind,
        cover_url=cover,
        author=author,
        tracks=tracks,
    )


# ---------------------------------------------------------------------------
# YouTube / YouTube Music / SoundCloud / Bandcamp / yt-dlp generic resolver
# ---------------------------------------------------------------------------

def _ytdlp_entry_to_track(entry: dict[str, Any], platform: str, idx: int | None = None, total: int | None = None) -> TrackInfo:
    raw_title = _clean_text(entry.get("track") or entry.get("title") or "Untitled")
    title = _clean_youtube_title(raw_title) if platform == "youtube" and not entry.get("track") else raw_title

    artists: list[str] = []
    if entry.get("artists"):
        artists = _split_artists(entry.get("artists"))
    elif entry.get("artist"):
        artists = _split_artists(entry.get("artist"))
    elif entry.get("creator"):
        artists = _split_artists(entry.get("creator"))

    # Parse "Artist - Title" from YouTube titles when artist is missing
    if not artists and " - " in title:
        left, right = title.split(" - ", 1)
        if 1 <= len(left) <= 60 and right.strip():
            artists = _split_artists(left)
            title = right.strip()

    if not artists:
        uploader = _clean_text(entry.get("uploader") or entry.get("channel") or "")
        uploader = re.sub(r"\s*-\s*Topic$", "", uploader, flags=re.I)
        if uploader:
            artists = [uploader]

    album = _clean_text(entry.get("album") or "")
    genre = _clean_text(entry.get("genre") or (", ".join(entry.get("genres") or [])))
    publisher = _clean_text(entry.get("label") or entry.get("publisher") or entry.get("uploader") or "")
    if re.search(r"\s*-\s*Topic$", publisher, flags=re.I):
        publisher = ""
    upload_date = _clean_text(entry.get("release_date") or entry.get("upload_date") or "")
    if len(upload_date) == 8 and upload_date.isdigit():
        upload_date = f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:8]}"
    year = _clean_text(entry.get("release_year") or _extract_year(upload_date))

    cover = _clean_text(entry.get("thumbnail") or "")
    if not cover and entry.get("thumbnails"):
        thumbs = entry["thumbnails"]
        best = max(thumbs, key=lambda x: (x.get("width") or 0) * (x.get("height") or 0))
        cover = _clean_text(best.get("url"))

    webpage_url = _clean_text(entry.get("webpage_url") or entry.get("url") or "")
    if webpage_url and not webpage_url.startswith("http") and entry.get("id"):
        if platform in ("youtube", "youtube_music"):
            prefix = "https://music.youtube.com/watch?v=" if platform == "youtube_music" else "https://www.youtube.com/watch?v="
            webpage_url = prefix + str(entry["id"])

    return TrackInfo(
        title=title,
        artists=artists,
        album=album,
        album_artist=_clean_text(entry.get("album_artist") or ""),
        authors=_split_artists(entry.get("composer")),
        genre=genre,
        publisher=publisher,
        release_date=upload_date,
        year=year,
        track_number=idx or entry.get("track_number"),
        total_tracks=total,
        duration=int(entry.get("duration") or 0) or None,
        cover_url=cover,
        source_url=webpage_url,
        platform=platform,
        direct_audio_url=webpage_url or None,
    )


def resolve_with_ytdlp(url: str, platform: str | None = None) -> PlaylistInfo:
    plat = platform or detect_platform(url)
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "ignoreerrors": True,
        "playlistend": MAX_PLAYLIST_TRACKS,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)

    if not info:
        raise ValueError(f"Could not extract media info from: {url}")

    entries = info.get("entries")
    if entries is not None:
        raw_list = [e for e in entries if e][:MAX_PLAYLIST_TRACKS]
        if not raw_list:
            raise ValueError("Playlist appears empty or private.")
        tracks = [
            _ytdlp_entry_to_track(e, plat, idx=i, total=len(raw_list))
            for i, e in enumerate(raw_list, 1)
        ]
        pl_cover = _clean_text(info.get("thumbnail") or "")
        if not pl_cover and info.get("thumbnails"):
            pl_cover = _clean_text(info["thumbnails"][-1].get("url"))
        if not pl_cover and tracks:
            pl_cover = tracks[0].cover_url
        return PlaylistInfo(
            title=_clean_text(info.get("title") or "Playlist"),
            platform=plat,
            source_url=url,
            kind="playlist",
            description=_clean_text(info.get("description") or "")[:300],
            cover_url=pl_cover,
            author=_clean_text(info.get("uploader") or info.get("channel") or ""),
            tracks=tracks,
        )

    track = _ytdlp_entry_to_track(info, plat)
    return PlaylistInfo(
        title=track.title,
        platform=plat,
        source_url=url,
        kind="track",
        cover_url=track.cover_url,
        author=track.artist_display,
        tracks=[track],
    )


def resolve_search(query: str) -> PlaylistInfo:
    """Resolve a plain song name query across JioSaavn (cloud-safe) and YouTube."""
    # 1. Try JioSaavn public API first (returns rich metadata, studio cover art, zero bot checks)
    try:
        r = requests.get(
            "https://www.jiosaavn.com/api.php"
            f"?__call=search.getResults&_format=json&_marker=0&api_version=4&ctx=web6dot0"
            f"&q={quote_plus(query)}&n=3",
            headers=HTTP_HEADERS,
            timeout=10,
        )
        if r.status_code == 200:
            items = r.json().get("results") or []
            if items:
                track = _saavn_song_to_track(items[0])
                if track.source_url:
                    track.direct_audio_url = track.source_url
                return PlaylistInfo(
                    title=track.title,
                    platform="jiosaavn",
                    source_url=track.source_url,
                    kind="search",
                    cover_url=track.cover_url,
                    author=track.artist_display,
                    tracks=[track],
                )
    except Exception:
        pass

    # 2. Try YouTube search
    try:
        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": True,
            "skip_download": True,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"ytsearch1:{query}", download=False)
        entries = [e for e in (info.get("entries") or []) if e]
        if entries:
            track = _ytdlp_entry_to_track(entries[0], "youtube_music")
            return PlaylistInfo(
                title=track.title,
                platform="youtube_music",
                source_url=track.source_url,
                kind="search",
                cover_url=track.cover_url,
                author=track.artist_display,
                tracks=[track],
            )
    except Exception:
        pass

    # 3. Last resort: return a synthetic TrackInfo so engine.py tries ALL backup services
    fallback_track = TrackInfo(
        title=query.strip(),
        artists=[],
        platform="search",
        search_query=query.strip(),
    )
    return PlaylistInfo(
        title=query.strip(),
        platform="search",
        source_url="",
        kind="search",
        tracks=[fallback_track],
    )


# ---------------------------------------------------------------------------
# Generic OpenGraph / JSON-LD fallback
# ---------------------------------------------------------------------------

def resolve_generic_page(url: str, platform: str = "generic", soup: BeautifulSoup | None = None) -> PlaylistInfo:
    if soup is None:
        resp = _session().get(url, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

    def og(prop: str) -> str:
        tag = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
        return _clean_text(tag.get("content")) if tag and tag.get("content") else ""

    title = og("og:title") or (_clean_text(soup.title.string) if soup.title and soup.title.string else "")
    title = re.sub(r"\s*[|\-–]\s*(?:Spotify|Gaana|JioSaavn|Wynk|Apple Music|Deezer|Tidal|SoundCloud).*$", "", title, flags=re.I).strip()
    cover = og("og:image") or og("twitter:image")
    description = og("og:description") or og("description")
    artist_hint = og("music:musician") or og("og:audio:artist") or ""

    artists: list[str] = []
    if artist_hint and not artist_hint.startswith("http"):
        artists = _split_artists(artist_hint)
    elif " - " in title:
        left, right = title.split(" - ", 1)
        artists = _split_artists(left)
        title = right.strip()

    if not title:
        slug = unquote(urlparse(url).path.rstrip("/").split("/")[-1])
        title = slug.replace("-", " ").replace("_", " ").title() or "Unknown Song"

    track = TrackInfo(
        title=title,
        artists=artists,
        comment=description[:200],
        cover_url=cover,
        source_url=url,
        platform=platform,
    )
    return PlaylistInfo(
        title=title,
        platform=platform,
        source_url=url,
        kind="track",
        description=description[:300],
        cover_url=cover,
        author=track.artist_display,
        tracks=[track],
    )


# ---------------------------------------------------------------------------
# Main entrypoint
# ---------------------------------------------------------------------------

def resolve_link(url_or_query: str) -> PlaylistInfo:
    """Resolve any supported song/playlist URL or search query into a PlaylistInfo."""
    raw = url_or_query.strip()
    if not raw:
        raise ValueError("Please enter a song link, playlist link, or search query.")

    platform = detect_platform(raw)

    if platform == "search":
        return resolve_search(raw)
    if platform == "spotify":
        return resolve_spotify(raw)
    if platform == "jiosaavn":
        return resolve_jiosaavn(raw)
    if platform == "gaana":
        return resolve_gaana(raw)
    if platform == "apple_music":
        return resolve_apple_music(raw)
    if platform == "deezer":
        return resolve_deezer(raw)
    if platform in ("youtube", "youtube_music", "soundcloud", "bandcamp", "mixcloud", "audiomack"):
        return resolve_with_ytdlp(raw, platform=platform)

    # Unknown site: try yt-dlp first (covers 1000+ sites), then OpenGraph fallback
    try:
        return resolve_with_ytdlp(raw, platform=platform)
    except Exception:
        return resolve_generic_page(raw, platform=platform)

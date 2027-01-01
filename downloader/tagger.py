"""Complete multi-format audio metadata tagger and reader.

Saves every available field (title, singer/artist, album artist, author/composer,
lyricist, album, genre, publisher/label, copyright, year/release date, track &
disc numbers, ISRC, language, lyrics, source URL/comment, and cover art / song
template image) into MP3, M4A, FLAC, OPUS, OGG, and WAV files.
"""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any

import requests
from mutagen import File as MutagenFile
from mutagen.flac import FLAC, Picture
from mutagen.id3 import (
    APIC,
    COMM,
    ID3,
    ID3NoHeaderError,
    TALB,
    TCOM,
    TCON,
    TCOP,
    TDRC,
    TEXT,
    TIT2,
    TLAN,
    TPE1,
    TPE2,
    TPOS,
    TPUB,
    TRCK,
    TSRC,
    TXXX,
    TYER,
    USLT,
    WOAS,
)
from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from mutagen.wave import WAVE
from PIL import Image

from .config import HTTP_HEADERS
from .models import TrackInfo


def download_cover_bytes(cover_url: str) -> tuple[bytes, str] | None:
    """Download cover art / song template image and normalize to crisp JPEG."""
    if not cover_url:
        return None
    try:
        r = requests.get(cover_url, headers=HTTP_HEADERS, timeout=15)
        if r.status_code != 200 or not r.content:
            return None
        img = Image.open(io.BytesIO(r.content))
        if img.mode in ("RGBA", "P", "LA"):
            bg = Image.new("RGB", img.size, (18, 18, 24))
            rgba = img.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[-1])
            img = bg
        else:
            img = img.convert("RGB")
        # Resize very large covers to max 1000x1000 for broad player compatibility
        if max(img.size) > 1000:
            img.thumbnail((1000, 1000), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue(), "image/jpeg"
    except Exception:
        return None


def _build_id3_tags(id3: ID3, track: TrackInfo, cover: tuple[bytes, str] | None) -> None:
    id3.delall("APIC")
    if track.title:
        id3.add(TIT2(encoding=3, text=track.title))
    if track.artists:
        id3.add(TPE1(encoding=3, text=track.artist_display))
    if track.album_artist:
        id3.add(TPE2(encoding=3, text=track.album_artist))
    if track.album:
        id3.add(TALB(encoding=3, text=track.album))
    if track.genre:
        id3.add(TCON(encoding=3, text=track.genre))
    if track.authors:
        id3.add(TCOM(encoding=3, text=", ".join(track.authors)))
    if track.lyricists:
        id3.add(TEXT(encoding=3, text=", ".join(track.lyricists)))
    if track.publisher:
        id3.add(TPUB(encoding=3, text=track.publisher))
    if track.copyright:
        id3.add(TCOP(encoding=3, text=track.copyright))
    date_val = track.release_date or track.year
    if date_val:
        id3.add(TDRC(encoding=3, text=date_val))
    if track.year:
        id3.add(TYER(encoding=3, text=track.year))
    if track.track_number:
        trck = f"{track.track_number}/{track.total_tracks}" if track.total_tracks else str(track.track_number)
        id3.add(TRCK(encoding=3, text=trck))
    if track.disc_number:
        tpos = f"{track.disc_number}/{track.total_discs}" if track.total_discs else str(track.disc_number)
        id3.add(TPOS(encoding=3, text=tpos))
    if track.isrc:
        id3.add(TSRC(encoding=3, text=track.isrc))
    if track.language:
        id3.add(TLAN(encoding=3, text=track.language))
    if track.source_url:
        id3.add(WOAS(url=track.source_url))
        id3.add(TXXX(encoding=3, desc="SOURCE_URL", text=track.source_url))
    if track.platform:
        id3.add(TXXX(encoding=3, desc="PLATFORM", text=track.platform))
    if track.author_display:
        id3.add(TXXX(encoding=3, desc="AUTHOR", text=track.author_display))
    comment_parts = []
    if track.platform:
        comment_parts.append(f"Platform: {track.platform}")
    if track.publisher:
        comment_parts.append(f"Publisher: {track.publisher}")
    if track.comment:
        comment_parts.append(track.comment)
    if comment_parts:
        id3.add(COMM(encoding=3, lang="eng", desc="", text=" | ".join(comment_parts)))
    if track.lyrics:
        id3.add(USLT(encoding=3, lang="eng", desc="", text=track.lyrics))
    if cover:
        data, mime = cover
        id3.add(APIC(encoding=3, mime=mime, type=3, desc="Cover", data=data))


def _tag_mp3(path: Path, track: TrackInfo, cover: tuple[bytes, str] | None) -> None:
    try:
        id3 = ID3(str(path))
    except ID3NoHeaderError:
        id3 = ID3()
    _build_id3_tags(id3, track, cover)
    id3.save(str(path), v2_version=3)  # ID3v2.3 maximizes Windows Explorer & player support


def _tag_wav(path: Path, track: TrackInfo, cover: tuple[bytes, str] | None) -> None:
    audio = WAVE(str(path))
    if audio.tags is None:
        audio.add_tags()
    _build_id3_tags(audio.tags, track, cover)
    audio.save(v2_version=3)


def _tag_mp4(path: Path, track: TrackInfo, cover: tuple[bytes, str] | None) -> None:
    audio = MP4(str(path))
    if audio.tags is None:
        audio.add_tags()
    tags = audio.tags

    if track.title:
        tags["\xa9nam"] = [track.title]
    if track.artists:
        tags["\xa9ART"] = [track.artist_display]
    if track.album_artist:
        tags["aART"] = [track.album_artist]
    if track.album:
        tags["\xa9alb"] = [track.album]
    if track.genre:
        tags["\xa9gen"] = [track.genre]
    if track.author_display:
        tags["\xa9wrt"] = [track.author_display]
    if track.publisher:
        tags["----:com.apple.iTunes:LABEL"] = [MP4FreeForm(track.publisher.encode("utf-8"))]
        tags["----:com.apple.iTunes:PUBLISHER"] = [MP4FreeForm(track.publisher.encode("utf-8"))]
    if track.copyright:
        tags["cprt"] = [track.copyright]
    if track.release_date or track.year:
        tags["\xa9day"] = [track.release_date or track.year]
    if track.track_number:
        tags["trkn"] = [(int(track.track_number), int(track.total_tracks or 0))]
    if track.disc_number:
        tags["disk"] = [(int(track.disc_number), int(track.total_discs or 0))]
    if track.isrc:
        tags["----:com.apple.iTunes:ISRC"] = [MP4FreeForm(track.isrc.encode("utf-8"))]
    if track.language:
        tags["----:com.apple.iTunes:LANGUAGE"] = [MP4FreeForm(track.language.encode("utf-8"))]
    if track.lyricists:
        tags["----:com.apple.iTunes:LYRICIST"] = [MP4FreeForm(", ".join(track.lyricists).encode("utf-8"))]
    if track.platform:
        tags["----:com.apple.iTunes:PLATFORM"] = [MP4FreeForm(track.platform.encode("utf-8"))]
    if track.source_url:
        tags["----:com.apple.iTunes:SOURCE_URL"] = [MP4FreeForm(track.source_url.encode("utf-8"))]
    if track.lyrics:
        tags["\xa9lyr"] = [track.lyrics]
    if track.comment or track.platform:
        parts = [p for p in [f"Platform: {track.platform}" if track.platform else "", track.comment] if p]
        tags["\xa9cmt"] = [" | ".join(parts)]
    if cover:
        data, mime = cover
        fmt = MP4Cover.FORMAT_PNG if "png" in mime else MP4Cover.FORMAT_JPEG
        tags["covr"] = [MP4Cover(data, imageformat=fmt)]
    audio.save()


def _make_flac_picture(cover: tuple[bytes, str]) -> Picture:
    data, mime = cover
    pic = Picture()
    pic.data = data
    pic.type = 3  # Front cover
    pic.mime = mime
    pic.desc = "Cover"
    try:
        img = Image.open(io.BytesIO(data))
        pic.width, pic.height = img.size
        pic.depth = 24
    except Exception:
        pass
    return pic


def _apply_vorbis_comments(audio: Any, track: TrackInfo) -> None:
    if track.title:
        audio["title"] = [track.title]
    if track.artists:
        audio["artist"] = [track.artist_display]
    if track.album_artist:
        audio["albumartist"] = [track.album_artist]
    if track.album:
        audio["album"] = [track.album]
    if track.genre:
        audio["genre"] = [track.genre]
    if track.authors:
        audio["composer"] = [", ".join(track.authors)]
    if track.author_display:
        audio["author"] = [track.author_display]
    if track.lyricists:
        audio["lyricist"] = [", ".join(track.lyricists)]
    if track.publisher:
        audio["publisher"] = [track.publisher]
        audio["organization"] = [track.publisher]
        audio["label"] = [track.publisher]
    if track.copyright:
        audio["copyright"] = [track.copyright]
    if track.release_date or track.year:
        audio["date"] = [track.release_date or track.year]
    if track.year:
        audio["year"] = [track.year]
    if track.track_number:
        audio["tracknumber"] = [str(track.track_number)]
    if track.total_tracks:
        audio["tracktotal"] = [str(track.total_tracks)]
    if track.disc_number:
        audio["discnumber"] = [str(track.disc_number)]
    if track.isrc:
        audio["isrc"] = [track.isrc]
    if track.language:
        audio["language"] = [track.language]
    if track.lyrics:
        audio["lyrics"] = [track.lyrics]
    if track.platform:
        audio["platform"] = [track.platform]
    if track.source_url:
        audio["source_url"] = [track.source_url]
    if track.comment:
        audio["comment"] = [track.comment]


def _tag_flac(path: Path, track: TrackInfo, cover: tuple[bytes, str] | None) -> None:
    audio = FLAC(str(path))
    _apply_vorbis_comments(audio, track)
    if cover:
        audio.clear_pictures()
        audio.add_picture(_make_flac_picture(cover))
    audio.save()


def _tag_ogg(path: Path, track: TrackInfo, cover: tuple[bytes, str] | None, is_opus: bool) -> None:
    audio = OggOpus(str(path)) if is_opus else OggVorbis(str(path))
    _apply_vorbis_comments(audio, track)
    if cover:
        pic = _make_flac_picture(cover)
        audio["metadata_block_picture"] = [base64.b64encode(pic.write()).decode("ascii")]
    audio.save()


def write_tags(
    file_path: Path | str,
    track: TrackInfo,
    embed_cover: bool = True,
    save_cover_file: bool = False,
) -> bytes | None:
    """Embed all metadata and cover art into the audio file. Returns JPEG cover bytes if fetched."""
    path = Path(file_path)
    ext = path.suffix.lower()
    cover: tuple[bytes, str] | None = None

    if embed_cover or save_cover_file:
        cover = download_cover_bytes(track.cover_url)
        if save_cover_file and cover:
            cover_path = path.with_suffix(".jpg")
            cover_path.write_bytes(cover[0])

    tag_cover = cover if embed_cover else None

    if ext == ".mp3":
        _tag_mp3(path, track, tag_cover)
    elif ext in (".m4a", ".mp4", ".aac"):
        _tag_mp4(path, track, tag_cover)
    elif ext == ".flac":
        _tag_flac(path, track, tag_cover)
    elif ext == ".opus":
        _tag_ogg(path, track, tag_cover, is_opus=True)
    elif ext == ".ogg":
        _tag_ogg(path, track, tag_cover, is_opus=False)
    elif ext == ".wav":
        _tag_wav(path, track, tag_cover)

    return cover[0] if cover else None


# ---------------------------------------------------------------------------
# Metadata Inspector / Reader
# ---------------------------------------------------------------------------

def _first(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, list):
        if not val:
            return ""
        v = val[0]
        if isinstance(v, (bytes, MP4FreeForm)):
            return bytes(v).decode("utf-8", errors="ignore").strip()
        if isinstance(v, tuple):
            return f"{v[0]}/{v[1]}" if len(v) == 2 and v[1] else str(v[0])
        return str(v).strip()
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="ignore").strip()
    return str(val).strip()


def read_tags(file_path: Path | str) -> dict[str, Any]:
    """Read back embedded metadata from any supported audio file."""
    path = Path(file_path)
    ext = path.suffix.lower()
    stat = path.stat()
    info: dict[str, Any] = {
        "filename": path.name,
        "format": ext.lstrip(".").upper(),
        "size_bytes": stat.st_size,
        "size_mb": round(stat.st_size / (1024 * 1024), 2),
        "modified": stat.st_mtime,
        "duration": 0,
        "bitrate_kbps": 0,
        "sample_rate": 0,
        "title": path.stem,
        "artist": "",
        "album_artist": "",
        "album": "",
        "author": "",
        "lyricist": "",
        "genre": "",
        "publisher": "",
        "copyright": "",
        "year": "",
        "release_date": "",
        "track_number": "",
        "disc_number": "",
        "isrc": "",
        "language": "",
        "platform": "",
        "source_url": "",
        "comment": "",
        "has_lyrics": False,
        "lyrics_preview": "",
        "has_cover": False,
    }

    try:
        audio = MutagenFile(str(path))
        if not audio:
            return info

        if audio.info:
            info["duration"] = int(getattr(audio.info, "length", 0) or 0)
            br = getattr(audio.info, "bitrate", 0) or 0
            info["bitrate_kbps"] = int(br // 1000) if br else 0
            info["sample_rate"] = int(getattr(audio.info, "sample_rate", 0) or 0)

        if ext in (".mp3", ".wav"):
            tags = audio.tags
            if tags:
                def id3_text(frame_id: str) -> str:
                    f = tags.get(frame_id)
                    return _first(getattr(f, "text", None)) if f else ""

                def txxx(desc: str) -> str:
                    f = tags.get(f"TXXX:{desc}")
                    return _first(getattr(f, "text", None)) if f else ""

                info["title"] = id3_text("TIT2") or info["title"]
                info["artist"] = id3_text("TPE1")
                info["album_artist"] = id3_text("TPE2")
                info["album"] = id3_text("TALB")
                info["author"] = id3_text("TCOM") or txxx("AUTHOR")
                info["lyricist"] = id3_text("TEXT")
                info["genre"] = id3_text("TCON")
                info["publisher"] = id3_text("TPUB")
                info["copyright"] = id3_text("TCOP")
                info["release_date"] = id3_text("TDRC")
                info["year"] = id3_text("TYER") or info["release_date"][:4]
                info["track_number"] = id3_text("TRCK")
                info["disc_number"] = id3_text("TPOS")
                info["isrc"] = id3_text("TSRC")
                info["language"] = id3_text("TLAN")
                info["platform"] = txxx("PLATFORM")
                info["source_url"] = txxx("SOURCE_URL")
                if not info["source_url"]:
                    for k, v in tags.items():
                        if k.startswith("WOAS"):
                            info["source_url"] = str(getattr(v, "url", ""))
                            break
                for k, v in tags.items():
                    if k.startswith("COMM"):
                        info["comment"] = _first(getattr(v, "text", None))
                        break
                for k, v in tags.items():
                    if k.startswith("USLT"):
                        lyr = str(getattr(v, "text", "") or "").strip()
                        if lyr:
                            info["has_lyrics"] = True
                            info["lyrics_preview"] = lyr[:240]
                        break
                info["has_cover"] = any(k.startswith("APIC") for k in tags.keys())

        elif ext in (".m4a", ".mp4"):
            tags = audio.tags or {}
            info["title"] = _first(tags.get("\xa9nam")) or info["title"]
            info["artist"] = _first(tags.get("\xa9ART"))
            info["album_artist"] = _first(tags.get("aART"))
            info["album"] = _first(tags.get("\xa9alb"))
            info["author"] = _first(tags.get("\xa9wrt"))
            info["lyricist"] = _first(tags.get("----:com.apple.iTunes:LYRICIST"))
            info["genre"] = _first(tags.get("\xa9gen"))
            info["publisher"] = (
                _first(tags.get("----:com.apple.iTunes:PUBLISHER"))
                or _first(tags.get("----:com.apple.iTunes:LABEL"))
            )
            info["copyright"] = _first(tags.get("cprt"))
            info["release_date"] = _first(tags.get("\xa9day"))
            info["year"] = info["release_date"][:4]
            info["track_number"] = _first(tags.get("trkn"))
            info["disc_number"] = _first(tags.get("disk"))
            info["isrc"] = _first(tags.get("----:com.apple.iTunes:ISRC"))
            info["language"] = _first(tags.get("----:com.apple.iTunes:LANGUAGE"))
            info["platform"] = _first(tags.get("----:com.apple.iTunes:PLATFORM"))
            info["source_url"] = _first(tags.get("----:com.apple.iTunes:SOURCE_URL"))
            info["comment"] = _first(tags.get("\xa9cmt"))
            lyr = _first(tags.get("\xa9lyr"))
            if lyr:
                info["has_lyrics"] = True
                info["lyrics_preview"] = lyr[:240]
            info["has_cover"] = bool(tags.get("covr"))

        elif ext in (".flac", ".opus", ".ogg"):
            tags = audio.tags or {}
            info["title"] = _first(tags.get("title")) or info["title"]
            info["artist"] = _first(tags.get("artist"))
            info["album_artist"] = _first(tags.get("albumartist"))
            info["album"] = _first(tags.get("album"))
            info["author"] = _first(tags.get("composer")) or _first(tags.get("author"))
            info["lyricist"] = _first(tags.get("lyricist"))
            info["genre"] = _first(tags.get("genre"))
            info["publisher"] = _first(tags.get("publisher")) or _first(tags.get("label")) or _first(tags.get("organization"))
            info["copyright"] = _first(tags.get("copyright"))
            info["release_date"] = _first(tags.get("date"))
            info["year"] = _first(tags.get("year")) or info["release_date"][:4]
            info["track_number"] = _first(tags.get("tracknumber"))
            info["disc_number"] = _first(tags.get("discnumber"))
            info["isrc"] = _first(tags.get("isrc"))
            info["language"] = _first(tags.get("language"))
            info["platform"] = _first(tags.get("platform"))
            info["source_url"] = _first(tags.get("source_url"))
            info["comment"] = _first(tags.get("comment"))
            lyr = _first(tags.get("lyrics"))
            if lyr:
                info["has_lyrics"] = True
                info["lyrics_preview"] = lyr[:240]
            if ext == ".flac":
                info["has_cover"] = bool(getattr(audio, "pictures", None))
            else:
                info["has_cover"] = bool(tags.get("metadata_block_picture"))
    except Exception:
        pass

    return info


def extract_cover(file_path: Path | str) -> tuple[bytes, str] | None:
    """Extract embedded cover art / song template image bytes from an audio file."""
    path = Path(file_path)
    ext = path.suffix.lower()
    try:
        audio = MutagenFile(str(path))
        if not audio:
            return None
        if ext in (".mp3", ".wav") and audio.tags:
            for k, v in audio.tags.items():
                if k.startswith("APIC"):
                    return bytes(v.data), v.mime or "image/jpeg"
        elif ext in (".m4a", ".mp4") and audio.tags:
            covers = audio.tags.get("covr")
            if covers:
                c = covers[0]
                mime = "image/png" if getattr(c, "imageformat", None) == MP4Cover.FORMAT_PNG else "image/jpeg"
                return bytes(c), mime
        elif ext == ".flac" and getattr(audio, "pictures", None):
            p = audio.pictures[0]
            return bytes(p.data), p.mime or "image/jpeg"
        elif ext in (".opus", ".ogg") and audio.tags:
            raw = audio.tags.get("metadata_block_picture")
            if raw:
                pic = Picture(base64.b64decode(raw[0]))
                return bytes(pic.data), pic.mime or "image/jpeg"
    except Exception:
        return None
    return None

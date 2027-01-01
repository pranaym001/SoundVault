"""Rich command-line interface for the Universal Music & Playlist Downloader."""

from __future__ import annotations

import argparse
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

from downloader.config import DEFAULT_DOWNLOAD_DIR, SUPPORTED_FORMATS, ensure_download_dir
from downloader.engine import download_playlist_or_track
from downloader.models import DownloadOptions
from downloader.tagger import read_tags

console = Console()


def cmd_download(args: argparse.Namespace) -> None:
    opts = DownloadOptions(
        audio_format=args.format,
        quality=args.quality,
        sample_rate=args.sample_rate,
        output_dir=args.output,
        playlist_subfolder=args.playlist_folder,
        enrich_metadata=not args.no_enrich,
        embed_cover=not args.no_cover,
        embed_lyrics=not args.no_lyrics,
        normalize_audio=args.normalize,
        skip_existing=not args.overwrite,
        save_m3u=args.m3u,
        save_json_sidecar=args.json_sidecar,
        save_cover_file=args.save_cover,
        concurrency=args.concurrency,
    )

    out_dir = ensure_download_dir(opts.output_dir or DEFAULT_DOWNLOAD_DIR)
    console.print(
        Panel.fit(
            f"[bold cyan]SoundVault CLI[/bold cyan]\n"
            f"Format: [green]{opts.audio_format.upper()}[/green] | "
            f"Quality: [green]{opts.quality}[/green] | "
            f"Folder: [yellow]{out_dir}[/yellow]",
            border_style="cyan",
        )
    )

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold]{task.description}[/bold]"),
        BarColumn(bar_width=32),
        TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        tasks: dict[str, int] = {}
        resolve_task = progress.add_task("Resolving link...", total=100)

        def on_progress(evt: dict) -> None:
            stage = evt.get("stage", "")
            if stage == "resolving":
                progress.update(resolve_task, description=evt.get("message", "Resolving link..."), completed=10)
                return
            progress.update(resolve_task, completed=100, visible=False)
            key = str(evt.get("track_index", 0))
            title = evt.get("title", "Track")[:38]
            msg = evt.get("message", stage)
            if key not in tasks:
                tasks[key] = progress.add_task(f"{title}: {msg}", total=100)
            progress.update(tasks[key], description=f"{title} — {msg}", completed=evt.get("percent", 0))

        summary = download_playlist_or_track(args.url, options=opts, progress_cb=on_progress)

    table = Table(title=f"Summary: {summary['playlist_title']} ({summary['platform']})")
    table.add_column("Song", style="bold white")
    table.add_column("Singer / Artist", style="cyan")
    table.add_column("Genre", style="green")
    table.add_column("Publisher", style="magenta")
    table.add_column("Status", style="yellow")

    for r in summary["results"]:
        table.add_row(
            r.get("title", ""),
            r.get("artist", ""),
            r.get("genre", "") or "-",
            r.get("publisher", "") or "-",
            r.get("status", "").upper(),
        )

    console.print(table)
    console.print(
        f"\n[bold green]Done![/bold green] Saved to [underline]{summary['output_dir']}[/underline] "
        f"(Completed: {summary['completed']}, Skipped: {summary['skipped']}, Failed: {summary['failed']})"
    )


def cmd_info(args: argparse.Namespace) -> None:
    path = Path(args.file)
    if not path.exists():
        console.print(f"[red]File not found:[/red] {path}")
        return
    tags = read_tags(path)
    table = Table(title=f"Embedded Metadata: {tags['filename']}")
    table.add_column("Field", style="cyan")
    table.add_column("Value", style="white")
    fields = [
        ("Title", tags["title"]),
        ("Singer / Artist", tags["artist"]),
        ("Album Artist", tags["album_artist"]),
        ("Album", tags["album"]),
        ("Author / Composer", tags["author"]),
        ("Lyricist", tags["lyricist"]),
        ("Genre", tags["genre"]),
        ("Publisher / Label", tags["publisher"]),
        ("Copyright", tags["copyright"]),
        ("Year / Release Date", tags["release_date"] or tags["year"]),
        ("Track #", tags["track_number"]),
        ("ISRC", tags["isrc"]),
        ("Language", tags["language"]),
        ("Platform", tags["platform"]),
        ("Source URL", tags["source_url"]),
        ("Format / Quality", f"{tags['format']} • {tags['bitrate_kbps']} kbps • {tags['sample_rate']} Hz"),
        ("Cover Art (Template)", "Embedded" if tags["has_cover"] else "None"),
        ("Lyrics", "Embedded" if tags["has_lyrics"] else "None"),
        ("File Size", f"{tags['size_mb']} MB"),
    ]
    for label, val in fields:
        table.add_row(label, str(val) if val else "-")
    console.print(table)


def run_cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="soundvault",
        description="Universal Music & Playlist Downloader (Spotify, YouTube Music, JioSaavn, Gaana, Apple Music, Deezer & more)",
    )
    sub = parser.add_subparsers(dest="command")

    p_dl = sub.add_parser("download", help="Download a song or playlist link")
    p_dl.add_argument("url", help="Song URL, playlist URL, or search query")
    p_dl.add_argument("-f", "--format", choices=list(SUPPORTED_FORMATS.keys()), default="mp3", help="Output audio format")
    p_dl.add_argument("-q", "--quality", choices=["best", "320", "256", "192", "128", "96"], default="320", help="Audio bitrate / quality")
    p_dl.add_argument("--sample-rate", type=int, choices=[44100, 48000], default=None, help="Output sample rate in Hz")
    p_dl.add_argument("-o", "--output", default=str(DEFAULT_DOWNLOAD_DIR), help="Target folder (default: downloaded music)")
    p_dl.add_argument("--playlist-folder", action="store_true", help="Put playlist songs in a subfolder")
    p_dl.add_argument("--no-enrich", action="store_true", help="Skip iTunes/MusicBrainz metadata enrichment")
    p_dl.add_argument("--no-cover", action="store_true", help="Do not embed cover art / song template")
    p_dl.add_argument("--no-lyrics", action="store_true", help="Do not fetch & embed lyrics")
    p_dl.add_argument("--normalize", action="store_true", help="Normalize audio loudness with FFmpeg")
    p_dl.add_argument("--overwrite", action="store_true", help="Overwrite existing files")
    p_dl.add_argument("--m3u", action="store_true", help="Generate .m3u playlist file")
    p_dl.add_argument("--json-sidecar", action="store_true", help="Save .json metadata alongside song")
    p_dl.add_argument("--save-cover", action="store_true", help="Save .jpg cover art alongside song")
    p_dl.add_argument("--concurrency", type=int, default=2, help="Parallel downloads for playlists (1-10)")
    p_dl.set_defaults(func=cmd_download)

    p_info = sub.add_parser("info", help="Inspect embedded metadata tags in a downloaded song")
    p_info.add_argument("file", help="Path to audio file")
    p_info.set_defaults(func=cmd_info)

    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return
    args.func(args)


if __name__ == "__main__":
    run_cli()

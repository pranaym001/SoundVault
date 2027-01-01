"""SoundVault — Universal Songs & Playlist Downloader.

Usage:
  python app.py                              -> Launches modern Web UI on http://127.0.0.1:8000
  python app.py download "<url>" -f mp3 -q 320  -> CLI download mode
  python app.py info "downloaded music/song.mp3" -> Inspect embedded metadata tags
"""

from __future__ import annotations

import socket
import sys
import threading
import time
import webbrowser

from dotenv import load_dotenv

load_dotenv()


def _get_lan_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return None


def start_web(host: str = "127.0.0.1", port: int = 8000, open_browser: bool = True) -> None:
    import uvicorn

    from downloader.config import DEFAULT_DOWNLOAD_DIR, ensure_download_dir

    folder = ensure_download_dir(DEFAULT_DOWNLOAD_DIR)
    url = f"http://127.0.0.1:{port}"
    print(f"\n  SoundVault Web UI running at: {url}")
    if host == "0.0.0.0":
        lan_ip = _get_lan_ip()
        if lan_ip:
            print(f"  Open on phone (same Wi-Fi):   http://{lan_ip}:{port}")
    print(f"  Default download folder:      {folder}\n")

    if open_browser:
        def _open() -> None:
            time.sleep(1.0)
            try:
                webbrowser.open(url)
            except Exception:
                pass

        threading.Thread(target=_open, daemon=True).start()

    uvicorn.run("web.server:app", host=host, port=port, reload=False, log_level="warning")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] in ("download", "info", "-h", "--help"):
        from cli import run_cli

        run_cli(args)
    else:
        lan_mode = "--lan" in args
        open_browser = "--no-browser" not in args
        start_web(host="0.0.0.0" if lan_mode else "127.0.0.1", open_browser=open_browser)

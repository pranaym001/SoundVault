<div align="center">

<img src="PM.png" alt="PM SoundVault Logo" width="110" style="border-radius: 22px;" />

# PM SoundVault

**Universal Songs & Playlist Downloader with a Live Sunset Ember Web UI & Rich CLI**

Download single songs or full playlists (up to **300 tracks**) with **individual high-res cover art**, customizable audio quality, **up to 10 parallel downloads**, and complete embedded metadata — saved directly to any folder you choose on your device.

[![Live Demo](https://img.shields.io/badge/Live_Demo-soundvault--service.vercel.app-FF6A00?style=for-the-badge&logo=vercel&logoColor=white)](https://soundvault-service.vercel.app)

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Web_UI-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![FFmpeg](https://img.shields.io/badge/FFmpeg-Audio_Engine-007808?style=for-the-badge&logo=ffmpeg&logoColor=white)](https://ffmpeg.org/)
[![yt-dlp](https://img.shields.io/badge/yt--dlp-Multi--Platform-FF6A00?style=for-the-badge)](https://github.com/yt-dlp/yt-dlp)
[![Theme: Sunset Ember](https://img.shields.io/badge/Theme-Sunset_Ember-FFB703?style=for-the-badge)](#live-sunset-ember-ui)

### [Open Live Web App → soundvault-service.vercel.app](https://soundvault-service.vercel.app)

</div>

---

## Supported Platforms

| Platform | Single Track | Playlist / Album | Zero API Keys Needed |
|---|:---:|:---:|:---:|
| **Spotify** | Yes | Yes (up to **300** tracks) | Yes (Pathfinder + oEmbed) |
| **YouTube Music** | Yes | Yes (up to **300** tracks) | Yes |
| **YouTube** | Yes | Yes (up to **300** tracks) | Yes |
| **JioSaavn** | Yes | Yes (up to **300** tracks) | Yes |
| **Gaana** | Yes | Yes (up to **300** tracks) | Yes |
| **Apple Music** | Yes | Yes (Albums) | Yes |
| **Deezer** | Yes | Yes (up to **300** tracks) | Yes |
| **SoundCloud, Bandcamp & 1,000+ sites** | Yes | Yes | Yes (`yt-dlp`) |
| **Plain Text Search** | Yes | — | Yes |

---

## Key Features

### Smart, Reliable Downloading
- **Individual Song Cover Art:** Resolves each track's real **640×640 album artwork** (never repeats the playlist cover across every song).
- **Large Playlist Support:** Handles playlists up to **300 tracks** with interactive **Preview & Selective Checkboxes**.
- **Anti-403 Multi-Strategy Fallback:** Automatically switches between Node.js-enabled primary audio streams, HLS (`m3u8`) streams, alternate player clients, backup YouTube matches, and **SoundCloud** fallback so songs finish smoothly without `HTTP 403` errors.
- **Up to 10 Parallel Downloads:** Choose `1` to `10` concurrent downloads from the UI or CLI.
- **Clean Filename Format:** Saves files as **`Song Name - Artist(s).ext`** (e.g., `Jhak Maar Ke - Pritam, Neeraj Shridhar, Harshdeep Kaur.mp3`).
- **Choose Where to Save:** Built-in in-app **Folder Browser Modal** with quick shortcuts (`downloaded music`, `Music`, `Downloads`, `Desktop`, `Documents`, drives), editable path bar, and **+ New Folder** support — asks before each download (toggleable).

### Full Audio Quality Customization
- **Formats:** `MP3`, `M4A (AAC)`, `FLAC`, `OPUS`, `OGG Vorbis`, `WAV`
- **Bitrates:** `Best / Lossless`, `320 kbps`, `256 kbps`, `192 kbps`, `128 kbps`, `96 kbps`
- **Sample Rate:** `Auto (Source)`, `48 kHz`, `44.1 kHz (CD)`
- **Extras:** Loudness normalization (`-14 LUFS`), skip already downloaded songs, playlist subfolders, `.m3u` playlist file, `.json` metadata sidecar, and standalone `.jpg` cover template file.

### Complete Metadata Embedding & Tag Inspector
Automatically enriches missing tags using public zero-key APIs (**iTunes Search**, **MusicBrainz**, and **LRCLIB**) and embeds all available metadata directly into every audio file (`ID3v2.3`, `MP4 atoms`, `Vorbis comments`, `WAV ID3`):

- Title, Singer / Artist, Album Artist, Album
- Author / Composer & Lyricist
- Genre, Publisher / Record Label & Copyright
- Release Date / Year, Track & Disc Numbers, ISRC, Language
- Synced/Plain Lyrics & Source Platform URL
- High-Resolution Cover Art (Song Template)

Click **Tags** on any song in the **Library** tab (or run `python app.py info <file>`) to inspect every embedded field read directly back from the file.

### Live Sunset Ember UI
- **Sunset Ember Palette:** Deep obsidian dark UI with warm **PM orange (`#ff6a00`)** & **amber (`#ffb703`)** accents.
- **Breathing PM Logo:** Smooth orange-to-amber breathing glow effect on the header logo.
- **Live Visuals:** Drifting aurora orbs, flowing bottom soundwave ribbons, floating ember & `♪` particles, shimmering progress bars, and pulsing active download cards.
- **Real-Time Audio Equalizer:** 22-bar Web Audio API frequency visualizer synced to the built-in Library player.
- **Custom Rose-Gold Lotus Cursor:** Lightweight SVG cursor (`26px`) with subtle hover scaling (keeps normal text I-beam on inputs, auto-hides on touch screens).
- **`LIVE / STATIC` Toggle:** Instant switch in the header (saved in `localStorage`).
- **Mobile Responsive:** Clean layouts for phones (`≤ 640px` / `≤ 390px`) plus optional **`--lan`** mode to open on your phone over Wi-Fi.

---

## Project Structure

```text
PM-SoundVault/
├── app.py                   # Entry point (Web UI, --lan mode, CLI dispatcher)
├── cli.py                   # Rich terminal CLI (download & info commands)
├── PM.png                   # Brand logo
├── requirements.txt         # Python dependencies
├── .env.example             # Optional Spotify Web API credentials
├── downloader/
│   ├── config.py            # Paths, format/quality presets, settings persistence
│   ├── models.py            # TrackInfo, PlaylistInfo, DownloadOptions dataclasses
│   ├── resolvers.py         # Multi-platform link resolvers (up to 300 tracks)
│   ├── enricher.py          # iTunes, MusicBrainz & LRCLIB metadata enrichment
│   ├── tagger.py            # Multi-format metadata writer, reader & cover extractor
│   ├── engine.py            # Anti-403 download engine & 1–10 parallel workers
│   └── library.py           # Local library scanner & safe file helpers
└── web/
    ├── server.py            # FastAPI REST + SSE backend & folder browser API
    └── static/
        ├── index.html       # Main interface, modals & Rose-Gold Lotus cursor
        ├── styles.css       # Sunset Ember live theme & mobile responsive styles
        ├── app.js           # Real-time queue, live canvas, equalizer & controls
        └── pm-logo.png      # Web header logo & favicon
```

---

## Getting Started

### Prerequisites
- **Python 3.10+**
- **FFmpeg** installed and available on `PATH`
- **Node.js** *(recommended — lets `yt-dlp` solve YouTube JS challenges cleanly)*

### Installation
```bash
git clone https://github.com/pranaym001/SoundVault.git
cd SoundVault
pip install -r requirements.txt
```

### Launch the Web UI
```bash
# Default (opens http://127.0.0.1:8000 on this PC)
python app.py

# Open on mobile/tablet on the same Wi-Fi network
python app.py --lan

# Start without auto-opening browser
python app.py --no-browser
```

### CLI Mode
```bash
# Download a song or playlist in 320 kbps MP3
python app.py download "https://open.spotify.com/playlist/..." -f mp3 -q 320 --concurrency 5

# Download from JioSaavn or Gaana in FLAC
python app.py download "https://www.jiosaavn.com/song/..." -f flac -q best --save-cover

# Save a YouTube Music playlist with an .m3u file and subfolder
python app.py download "https://music.youtube.com/playlist?list=..." -f m4a -q 256 --playlist-folder --m3u

# Inspect all embedded metadata inside a downloaded song
python app.py info "downloaded music/Jhak Maar Ke - Pritam.mp3"
```

### Optional Spotify API Credentials
Spotify links work out-of-the-box with zero API keys (using Spotify Pathfinder & oEmbed). If you prefer using your own Spotify Developer app, copy `.env.example` to `.env`:
```env
SPOTIFY_CLIENT_ID=your_client_id
SPOTIFY_CLIENT_SECRET=your_client_secret
```

---

## Author

Developed by **[pranaym001](https://github.com/pranaym001)**

> *Disclaimer: This tool is intended for personal, educational, and archival use only. Please respect the terms of service and copyright laws of each platform.*

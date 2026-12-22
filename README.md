# music-collection-scripts

Bash & Python scripts to download liked/saved music from Spotify, SoundCloud, and YouTube, then sync the collection to an iPod (Rockbox), a remote server (SFTP), or both.

## What it does

`main.sh` is the single entry point. It reads `.env` to decide which steps to run:

| Step | Toggle | What happens |
|---|---|---|
| **Spotify sync** | `ENABLE_SPOTIFY_LIKED_SYNC` | Mirrors your Liked Songs into a public/private playlist, then downloads each track via the configured backend (Sunnify/YouTube or Soulseek) |
| **SoundCloud sync** | `ENABLE_SOUNDCLOUD_SYNC` | Downloads your SoundCloud likes (or a playlist) with `yt-dlp` |
| **YouTube sync** | `ENABLE_YOUTUBE_SYNC` | Downloads a YouTube playlist with `yt-dlp` |
| **Cover fix** | `ENABLE_COVER_FIX` | Crops wide (16:9) cover art embedded in `.opus` files to 1:1 |
| **iPod sync** | `ENABLE_IPOD_SYNC` | `rsync` to a mounted Rockbox iPod |
| **SFTP sync** | `ENABLE_SFTP_SYNC` | `lftp mirror` to a remote server |

### Spotify download backends

Set `SPOTIFY_DOWNLOADER` in `.env`:

- `sunnify` (default): downloads from YouTube/YouTube Music via [Sunnify](https://github.com/AlirezaF80/Sunnify) and tags the result (Opus output, handled by `sunnify-opus.py`).
- `soulseek`: downloads from Soulseek via [slsk-batchdl](https://github.com/fiso64/slsk-batchdl) (`sldl`). Prefers lossless by default (`SLSKD_PREF_FORMAT=flac,wav,alac,aiff` as a soft ranking preference) and still falls back to lossy formats (`mp3`, `opus`, `m4a`, `ogg`, ...) when no lossless version exists. Do not use `--format` in `SLSKD_EXTRA_ARGS` if you want lossy fallback; `--format` is a hard filter.

When using `soulseek`, the script first runs `match_library.py` to scan your existing music library (default: `OUTPUT_FOLDER`) and match existing files by title, artist and duration. Matched Spotify track IDs are added to `spotify_likes.archive`, so those tracks are skipped entirely before `sldl` is called. It also passes `--skip-music-dir` to `sldl` as a secondary fallback (set `SLSKD_SKIP_MUSIC_DIR=none` to disable).

Automatic matching is quality-aware:

- By default (`SPOTIFY_MATCH_ALLOW_LOSSY=false`) only **lossless** files (`flac`, `wav`, `alac`, `aiff`, ...) count as already present. Lossy files such as old Sunnify `.opus` files do not block downloads, so Soulseek can replace them with lossless versions.
- Set `SPOTIFY_MATCH_ALLOW_LOSSY=true` to also skip tracks found as `mp3`/`opus`/`m4a`/etc.
- A report of matches is written to `<download dir>/library_match_report.tsv`. Use `SPOTIFY_MATCH_LIBRARY_DIR` to restrict scanning to a specific folder, or `SPOTIFY_MATCH_LIBRARY=false` to disable matching.

## Requirements

- bash, curl, jq
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) (SoundCloud & YouTube)
- One Spotify download backend:
  - [Sunnify](https://github.com/AlirezaF80/Sunnify) for `SPOTIFY_DOWNLOADER=sunnify` (the `sunnify-opus.py` wrapper expects it installed at `/opt/sunnify`)
  - [slsk-batchdl](https://github.com/fiso64/slsk-batchdl) (`sldl`) for `SPOTIFY_DOWNLOADER=soulseek`
- Python 3 with `mutagen` and `Pillow` (library matching, cover fix, Sunnify Opus tagging)
- rsync (iPod sync)
- lftp (SFTP sync)

## Setup

1. Copy `.env.example` to `.env` and fill in your values (see the section below).
2. Run `chmod +x main.sh`.
3. Run `./main.sh`.

### Spotify OAuth (first-time only)

1. Create an app at https://developer.spotify.com/dashboard.
2. Set the redirect URI to `http://127.0.0.1:9090`.
3. Put `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, and `SPOTIFY_REDIRECT_URI` in `.env`.
4. Run `bash build-url.sh` — it prints an authorization URL. Open it in a browser and grab the `code` parameter from the redirect.
5. Run `bash refresh-token.sh` with the code to exchange it for a refresh token. Put the `refresh_token` value in `.env` as `SPOTIFY_REFRESH_TOKEN`.

### `.env` reference

```
# Toggles
ENABLE_SPOTIFY_LIKED_SYNC=true
ENABLE_SOUNDCLOUD_SYNC=true
ENABLE_YOUTUBE_SYNC=true
ENABLE_COVER_FIX=true
ENABLE_IPOD_SYNC=false
ENABLE_SFTP_SYNC=false

# Spotify downloader: sunnify (default) | soulseek
SPOTIFY_DOWNLOADER=sunnify

# Sources
SOUNDCLOUD_LIKES_URL="https://soundcloud.com/you/likes"
YOUTUBE_PLAYLIST_URL="https://youtube.com/playlist?list=..."

# Spotify
SPOTIFY_CLIENT_ID=""
SPOTIFY_CLIENT_SECRET=""
SPOTIFY_REFRESH_TOKEN=""
SPOTIFY_REDIRECT_URI="http://127.0.0.1:9090"
SPOTIFY_SCOPES="user-library-read playlist-modify-private playlist-modify-public playlist-read-private"
SPOTIFY_PLAYLIST_NAME="Liked Songs (Mirror)"

# Soulseek (slsk-batchdl/sldl) - only for SPOTIFY_DOWNLOADER=soulseek
SLSKD_USER=""
SLSKD_PASS=""
SLSKD_PREF_FORMAT="flac,wav,alac,aiff"   # soft pref: lossless first, lossy fallback still allowed
SPOTIFY_SOULSEEK_DIR=""                  # auto: existing Spotify/flac/<playlist>, else Spotify/soulseek
SLSKD_SKIP_MUSIC_DIR=""                  # defaults to OUTPUT_FOLDER; set to "none" to disable
SLSKD_EXTRA_ARGS=""                      # optional extra args passed to sldl

# Automatic library matching (soulseek mode)
SPOTIFY_MATCH_LIBRARY="auto"             # auto|true|false
SPOTIFY_MATCH_LIBRARY_DIR=""             # default: OUTPUT_FOLDER
SPOTIFY_MATCH_ALLOW_LOSSY=false          # false = only lossless files count as present
SPOTIFY_MATCH_DURATION_TOL=10            # max duration difference in seconds

# Output
OUTPUT_FOLDER="/path/to/music"

# iPod (Rockbox)
IPOD_OUT="/mnt/iPod/Sync/"

# SFTP
SFTP_HOST="example.com"
SFTP_USER=""
SFTP_PASS=""
SFTP_DIR="/remote/path/"
SFTP_PORT=22
```

## Files

| File | Purpose |
|---|---|
| `main.sh` | Orchestrator — runs enabled steps in order |
| `spotify-likes-sync.sh` | Spotify liked songs mirror + download (Sunnify or Soulseek backend) |
| `soundcloud-likes-sync.sh` | SoundCloud likes download via yt-dlp |
| `youtube-sync.sh` | YouTube playlist download via yt-dlp |
| `match_library.py` | Matches Spotify liked tracks against an existing music library and updates the archive |
| `sunnify-opus.py` | Sunnify wrapper — adds Opus tagging and a YouTube Music search fallback |
| `fix_covers.py` | Crops wide cover art in .opus files to square |
| `build-url.sh` | Prints the Spotify OAuth authorization URL |
| `refresh-token.sh` | Exchanges a Spotify auth code for a refresh token |
| `tests/test_match_library.py` | Tests for library matching using synthetic FLAC/Opus files |

## Tests

Run the matcher tests with:

```bash
python3 -m unittest discover -s tests -v
```

The tests generate small fake FLAC files with `ffmpeg` when available (otherwise minimal placeholder files) and mock `mutagen` metadata, so they run without Spotify/Soulseek credentials.

## License

Do whatever you want with it.

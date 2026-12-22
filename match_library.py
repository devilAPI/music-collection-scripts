#!/usr/bin/env python3
"""Match Spotify liked tracks against an existing music library.

Reads a TSV of liked tracks (id, title, artists, duration_s), scans audio files
in the library, matches by normalized title, artist and duration, and appends
matched Spotify track IDs to the download archive so they are skipped.

By default only lossless files count as a match. Pass --allow-lossy to also
count lossy files (mp3/opus/m4a/...).
"""

import argparse
import os
import re
import sys
import unicodedata
from pathlib import Path

try:
    from mutagen import File as MutagenFile
except ImportError:
    MutagenFile = None

AUDIO_EXTS = {
    ".flac", ".wav", ".aiff", ".aif", ".alac", ".ape", ".wv", ".dsf",
    ".mp3", ".opus", ".m4a", ".mp4", ".ogg", ".oga", ".aac", ".wma",
}
LOSSLESS_EXTS = {
    ".flac", ".wav", ".aiff", ".aif", ".alac", ".ape", ".wv", ".dsf",
}

TITLE_KEYS = {"title", "tit2", "nam"}
ARTIST_PRIMARY_KEYS = {"artist", "tpe1", "art"}
ARTIST_FALLBACK_KEYS = {"albumartist", "aart"}

ARTIST_SPLIT_RE = re.compile(
    r"\s*(?:,|;|/|&|\bfeat\.?\b|\bft\.?\b|\bwith\b|\band\b)\s*",
    re.IGNORECASE,
)

TITLE_SUFFIX_RE = re.compile(
    r"\s*[\(\[\{]\s*(?:"
    r"feat\.?\b|ft\.?\b|with\b|remaster(?:ed)?\b|deluxe\b|explicit\b|"
    r"bonus\b|radio edit\b|single version\b|album version\b|"
    r"original mix\b|\b\d{4}\s+remaster(?:ed)?\b"
    r")[^\)\]\}]*[\)\]\}]\s*$",
    re.IGNORECASE,
)

TRAILING_SUFFIX_RE = re.compile(
    r"\s*-\s*(?:remaster(?:ed)?|deluxe|explicit|bonus|radio edit|"
    r"single version|album version|original mix).*$",
    re.IGNORECASE,
)

FEAT_RE = re.compile(r"\s+(?:feat\.?|ft\.?)\s+.*$", re.IGNORECASE)


def strip_diacritics(text):
    return "".join(
        c for c in unicodedata.normalize("NFKD", str(text))
        if not unicodedata.combining(c)
    )


def normalize(text):
    if not text:
        return ""
    text = strip_diacritics(text).lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def normalize_title(text):
    n = normalize(text)
    if n:
        return n
    # Titles that consist only of punctuation (e.g. "!", "#", "$").
    return re.sub(r"\s+", " ", str(text or "").lower()).strip()


def core_title(text):
    t = str(text or "").strip()
    prev = None
    while t != prev:
        prev = t
        t = TITLE_SUFFIX_RE.sub("", t).strip()
        t = TRAILING_SUFFIX_RE.sub("", t).strip()
        t = FEAT_RE.sub("", t).strip()
    return t or str(text or "")


def title_keys(text):
    keys = set()
    full = normalize_title(text)
    if full:
        keys.add(full)
    core = normalize_title(core_title(text))
    if core:
        keys.add(core)
    return keys


def artist_tokens(text):
    tokens = set()
    for part in ARTIST_SPLIT_RE.split(str(text or "")):
        n = normalize(part)
        if not n:
            continue
        tokens.add(n)
        if n.startswith("the ") and len(n) > 4:
            tokens.add(n[4:])
    return tokens


def artists_match(a_tokens, b_tokens):
    """Return True/False if artists can be compared, None if one side is unknown."""
    if not a_tokens or not b_tokens:
        return None
    if a_tokens & b_tokens:
        return True
    for a in a_tokens:
        for b in b_tokens:
            if a and b and (a in b or b in a):
                return True
    return False


def _tag_key(key):
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def _tag_value(value):
    if isinstance(value, (list, tuple)):
        parts = [_tag_value(item) for item in value]
        return ", ".join(p for p in parts if p)
    if hasattr(value, "text"):
        return _tag_value(value.text)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace").strip("\x00")
    return str(value).strip("\x00")


def read_tags(path):
    """Return (title, artist, duration_s, lossless) for an audio file."""
    title = artist = ""
    albumartist = ""
    duration = None

    audio = None
    if MutagenFile is not None:
        try:
            audio = MutagenFile(str(path))
        except Exception:
            audio = None

    if audio is not None:
        info = getattr(audio, "info", None)
        if info is not None:
            duration = getattr(info, "length", None)
        tags = getattr(audio, "tags", None)
        if tags is not None:
            for key, value in tags.items():
                k = _tag_key(key)
                if k in TITLE_KEYS and not title:
                    title = _tag_value(value)
                elif k in ARTIST_PRIMARY_KEYS and not artist:
                    artist = _tag_value(value)
                elif k in ARTIST_FALLBACK_KEYS and not albumartist:
                    albumartist = _tag_value(value)
    if not artist:
        artist = albumartist

    return title, artist, duration, Path(path).suffix.lower() in LOSSLESS_EXTS


def build_entry(path):
    title, artist, duration, lossless = read_tags(path)
    title_sources = []
    artist_sources = []

    if title:
        title_sources.append(title)
    if artist:
        artist_sources.append(artist)

    stem = path.stem
    if not title_sources:
        # Filename fallback; supports both "Title - Artist" and "Artist - Title".
        if " - " in stem:
            left, right = stem.split(" - ", 1)
            title_sources.extend([left.strip(), right.strip(), stem])
            artist_sources.extend([left.strip(), right.strip()])
        else:
            title_sources.append(stem)
    elif not artist_sources and " - " in stem:
        for part in stem.split(" - "):
            p = part.strip()
            if normalize(p) and normalize(p) != normalize(title):
                artist_sources.append(p)

    keys = set()
    for t in title_sources:
        keys |= title_keys(t)
    tokens = set()
    for a in artist_sources:
        tokens |= artist_tokens(a)

    return {
        "keys": keys,
        "artists": tokens,
        "duration": duration,
        "lossless": lossless,
        "path": str(path),
        "title": title or (title_sources[0] if title_sources else ""),
        "artist": artist or ", ".join(artist_sources),
    }


def load_tracks(path):
    tracks = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) < 4:
                continue
            tid = parts[0].strip()
            title = parts[1].strip()
            artists = parts[2].strip()
            try:
                duration = float(parts[3])
            except ValueError:
                duration = None
            if not tid:
                continue
            full_key = normalize_title(title)
            tracks.append({
                "id": tid,
                "title": title,
                "artists": artists,
                "duration": duration if duration and duration > 0 else None,
                "full_key": full_key,
                "title_keys": title_keys(title),
                "artist_tokens": artist_tokens(artists),
            })
    return tracks


def build_index(tracks):
    index = {}
    for track in tracks:
        for key in track["title_keys"]:
            index.setdefault(key, []).append(track)
    return index


def candidate_tracks(entry, index):
    seen = set()
    candidates = []
    for key in entry["keys"]:
        for track in index.get(key, []):
            tid = track["id"]
            if tid in seen:
                continue
            seen.add(tid)
            candidates.append(track)
    return candidates


def match_score(entry, track, duration_tol):
    """Return a score tuple if entry matches track, otherwise None."""
    artist_state = artists_match(entry["artists"], track["artist_tokens"])
    if artist_state is False:
        return None

    diff = None
    if entry["duration"] is not None and track["duration"] is not None:
        diff = abs(entry["duration"] - track["duration"])

    if artist_state is True:
        if diff is not None and diff > duration_tol:
            return None
        # Higher tier first, then smaller duration difference.
        return (2, -(diff if diff is not None else 100.0))

    # One side has no artist info: be conservative and require an exact title
    # match plus a close duration.
    if diff is None or diff > min(3.0, duration_tol):
        return None
    if track["full_key"] not in entry["keys"]:
        return None
    return (1, -diff)


def scan_library(library_dir):
    for root, dirs, files in os.walk(library_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(files):
            if name.startswith("."):
                continue
            path = Path(root) / name
            if path.suffix.lower() in AUDIO_EXTS:
                yield path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tracks", required=True, help="TSV: id,title,artists,duration_s")
    parser.add_argument("--archive", required=True, help="Archive file to append matched IDs to")
    parser.add_argument("--library", required=True, help="Music library directory to scan")
    parser.add_argument("--report", default="", help="Optional report TSV path")
    parser.add_argument("--duration-tol", type=float, default=10.0,
                        help="Max duration difference in seconds (default: 10)")
    parser.add_argument("--allow-lossy", action="store_true",
                        help="Also count lossy files as already present")
    parser.add_argument("--dry-run", action="store_true",
                        help="Do not modify the archive")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    if MutagenFile is None:
        print("Fehler: mutagen ist nicht installiert (pip install mutagen).", file=sys.stderr)
        return 2
    if not os.path.isdir(args.library):
        print(f"Fehler: Bibliotheksordner nicht gefunden: {args.library}", file=sys.stderr)
        return 1

    track_list = load_tracks(args.tracks)
    index = build_index(track_list)
    track_ids = {t["id"] for t in track_list}

    existing_archive = set()
    if os.path.exists(args.archive):
        with open(args.archive, "r", encoding="utf-8") as f:
            existing_archive = {line.strip() for line in f if line.strip()}

    # Best match per track id: (quality rank, entry, track, score)
    best_matches = {}
    file_count = 0
    for path in scan_library(args.library):
        file_count += 1
        entry = build_entry(path)
        if not entry["keys"]:
            continue
        for track in candidate_tracks(entry, index):
            score = match_score(entry, track, args.duration_tol)
            if score is None:
                continue
            quality = 2 if entry["lossless"] else 1
            rank = (quality, score)
            prev = best_matches.get(track["id"])
            if prev is None or rank > prev[0]:
                best_matches[track["id"]] = (rank, entry, track)

    to_archive = []
    lossy_only = []
    for tid, (rank, entry, track) in best_matches.items():
        if tid in existing_archive:
            continue
        quality = rank[0]
        if quality == 2 or args.allow_lossy:
            to_archive.append((tid, entry, track))
        else:
            lossy_only.append((tid, entry, track))

    to_archive.sort(key=lambda item: (item[2]["title"].lower(), item[0]))
    lossy_only.sort(key=lambda item: (item[2]["title"].lower(), item[0]))

    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        with open(report_path, "w", encoding="utf-8") as f:
            f.write("status\tspotify_id\ttitle\tartists\tpath\n")
            for tid, (rank, entry, track) in sorted(
                best_matches.items(), key=lambda kv: (kv[1][2]["title"].lower(), kv[0])
            ):
                if tid in existing_archive:
                    status = "already-archived"
                elif rank[0] == 2:
                    status = "matched-lossless"
                elif args.allow_lossy:
                    status = "matched-lossy"
                else:
                    status = "lossy-only-not-archived"
                f.write(
                    f"{status}\t{tid}\t{track['title']}\t"
                    f"{track['artists']}\t{entry['path']}\n"
                )

    if not args.dry_run and to_archive:
        with open(args.archive, "a", encoding="utf-8") as f:
            for tid, entry, track in to_archive:
                f.write(tid + "\n")

    print(f"Bibliothek gescannt: {file_count} Audiodateien")
    print(f"Spotify-Tracks: {len(track_list)}")
    print(f"Bereits im Archiv: {len(existing_archive & track_ids)}")
    label = "" if args.allow_lossy else " (nur lossless)"
    print(f"Neu als vorhanden erkannt: {len(to_archive)}{label}")
    if lossy_only:
        print(
            f"Nur als lossy gefunden (werden fuer ein Upgrade nicht "
            f"uebersprungen): {len(lossy_only)}"
        )

    if args.verbose:
        for tid, (rank, entry, track) in sorted(
            best_matches.items(), key=lambda kv: (kv[1][2]["title"].lower(), kv[0])
        ):
            status = "archived" if tid in existing_archive else "new"
            quality = "lossless" if rank[0] == 2 else "lossy"
            print(
                f"  [{status}/{quality}] {track['title']} - {track['artists']} "
                f"<- {entry['path']}"
            )

    return 0


if __name__ == "__main__":
    sys.exit(main())

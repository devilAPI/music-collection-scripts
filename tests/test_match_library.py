#!/usr/bin/env python3
"""Tests for match_library.py using synthetic ("fake") FLAC files."""

import contextlib
import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import match_library as ml  # noqa: E402


class FakeInfo:
    def __init__(self, length):
        self.length = length


class FakeAudio:
    def __init__(self, length, tags):
        self.info = FakeInfo(length)
        self.tags = tags


def make_fake_flac(path, title="", artist="", duration=180.0):
    """Create a real small FLAC file (silence) with tags via ffmpeg if available."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono",
            "-t", str(duration), "-c:a", "flac",
        ]
        if title:
            cmd += ["-metadata", f"title={title}"]
        if artist:
            cmd += ["-metadata", f"artist={artist}"]
        cmd.append(str(path))
        subprocess.run(cmd, check=True)
    else:
        # Minimal fake file: enough for filename/extension based matching.
        path.write_bytes(b"fLaC\x00\x00\x00\x22" + b"\x00" * 32)

    tags = {}
    if title:
        tags["title"] = title
    if artist:
        tags["artist"] = artist
    return {"length": duration, "tags": tags}


class MatchLibraryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="match_library_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.meta = {}

        original = ml.MutagenFile

        def fake_mutagen_file(path):
            data = self.meta.get(str(path))
            if data is None:
                return None
            return FakeAudio(data.get("length"), data.get("tags", {}))

        ml.MutagenFile = fake_mutagen_file
        self.addCleanup(setattr, ml, "MutagenFile", original)

    def create_flac(self, relpath, title="", artist="", duration=180.0):
        path = self.tmp / "music" / relpath
        info = make_fake_flac(path, title=title, artist=artist, duration=duration)
        self.meta[str(path)] = info
        return path

    def create_fake_opus(self, relpath, title="", artist="", duration=180.0):
        path = self.tmp / "music" / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"OggS\x00\x02" + b"\x00" * 16)
        self.meta[str(path)] = {
            "length": duration,
            "tags": {"title": title, "artist": artist},
        }
        return path

    def write_tracks(self, rows):
        path = self.tmp / "tracks.tsv"
        lines = [
            f"{tid}\t{title}\t{artists}\t{duration}"
            for tid, title, artists, duration in rows
        ]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def run_matcher(self, tracks, library=None, archive=None, report=None, extra=()):
        library = library or (self.tmp / "music")
        archive = archive or (self.tmp / "archive.txt")
        report = report or (self.tmp / "report.tsv")
        argv = [
            "match_library.py",
            "--tracks", str(tracks),
            "--archive", str(archive),
            "--library", str(library),
            "--report", str(report),
            *extra,
        ]
        saved = sys.argv
        sys.argv = argv
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                rc = ml.main()
        finally:
            sys.argv = saved
        return rc, archive, report, out.getvalue()

    def read_report(self, report):
        rows = {}
        for line in Path(report).read_text(encoding="utf-8").splitlines()[1:]:
            parts = line.split("\t")
            rows[parts[1]] = parts
        return rows

    def test_fake_flac_is_archived_as_lossless(self):
        self.create_flac("flac/04 30 - Ufo361.flac", title="04 30", artist="Ufo361")
        tracks = self.write_tracks([("id1", "04:30", "Ufo361", 180)])

        rc, archive, report, _ = self.run_matcher(tracks)

        self.assertEqual(rc, 0)
        self.assertEqual(archive.read_text().split(), ["id1"])
        row = self.read_report(report)["id1"]
        self.assertEqual(row[0], "matched-lossless")
        self.assertTrue(row[4].endswith("04 30 - Ufo361.flac"))

    def test_fake_flac_filename_fallback_without_tags(self):
        # No metadata returned for this fake FLAC; matcher must fall back to filename.
        path = self.create_flac("flac/No Tags Track - Filename Artist.flac")
        self.meta[str(path)] = {"length": None, "tags": {}}
        tracks = self.write_tracks([("id2", "No Tags Track", "Filename Artist", 150)])

        rc, archive, report, _ = self.run_matcher(tracks)

        self.assertEqual(rc, 0)
        self.assertEqual(archive.read_text().split(), ["id2"])
        self.assertEqual(self.read_report(report)["id2"][0], "matched-lossless")

    def test_lossy_only_is_not_archived_unless_allowed(self):
        self.create_fake_opus(
            "opus/Upgrade Me - Lossy Artist.opus",
            title="Upgrade Me", artist="Lossy Artist",
        )
        tracks = self.write_tracks([("id3", "Upgrade Me", "Lossy Artist", 180)])
        archive = self.tmp / "archive.txt"
        archive.touch()

        rc, archive, report, _ = self.run_matcher(tracks, archive=archive)
        self.assertEqual(rc, 0)
        self.assertEqual(archive.read_text().split(), [])
        self.assertEqual(
            self.read_report(report)["id3"][0], "lossy-only-not-archived"
        )

        archive2 = self.tmp / "archive2.txt"
        rc2, archive2, report2, _ = self.run_matcher(
            tracks, archive=archive2, report=self.tmp / "report2.tsv",
            extra=("--allow-lossy",),
        )
        self.assertEqual(rc2, 0)
        self.assertEqual(archive2.read_text().split(), ["id3"])
        self.assertEqual(self.read_report(report2)["id3"][0], "matched-lossy")

    def test_prefers_fake_flac_over_lossy_opus(self):
        self.create_fake_opus(
            "opus/04 30 - Ufo361.opus", title="04 30", artist="Ufo361",
        )
        flac = self.create_flac(
            "flac/04 30 - Ufo361.flac", title="04 30", artist="Ufo361",
        )
        tracks = self.write_tracks([("id4", "04:30", "Ufo361", 180)])

        rc, archive, report, _ = self.run_matcher(tracks)

        self.assertEqual(rc, 0)
        self.assertEqual(archive.read_text().split(), ["id4"])
        row = self.read_report(report)["id4"]
        self.assertEqual(row[0], "matched-lossless")
        self.assertEqual(row[4], str(flac))

    def test_requires_mutagen(self):
        saved = ml.MutagenFile
        ml.MutagenFile = None
        try:
            tracks = self.write_tracks([("id5", "Whatever", "Someone", 100)])
            rc, archive, _, out = self.run_matcher(tracks)
        finally:
            ml.MutagenFile = saved
        self.assertEqual(rc, 2)
        self.assertIn("mutagen", out)
        self.assertFalse(archive.exists())


if __name__ == "__main__":
    unittest.main()

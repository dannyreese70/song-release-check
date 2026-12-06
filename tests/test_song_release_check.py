#!/usr/bin/env python3
"""Unit tests and end-to-end checks for song-release-check.

End-to-end tests generate short synthetic tones with ffmpeg. They do not use
real songs, and generated audio is written to a temp directory, not the repo.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import song_release_check as src  # noqa: E402


HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None

EBUR128_SAMPLE = """
[Parsed_ebur128_0 @ 0x0] Summary:

  Integrated loudness:
    I:         -14.2 LUFS
    Threshold: -24.3 LUFS

  Loudness range:
    LRA:         1.5 LU
    Threshold: -34.2 LUFS
    LRA low:     -15.0 LUFS
    LRA high:    -13.5 LUFS

  True peak:
    Peak:        -1.12 dBFS
"""

VOLUMEDETECT_SAMPLE = """
[Parsed_volumedetect_0 @ 0x0] n_samples: 1764000
[Parsed_volumedetect_0 @ 0x0] mean_volume: -17.10 dB
[Parsed_volumedetect_0 @ 0x0] max_volume: -1.20 dB
"""

SILENCE_SAMPLE = """
[silencedetect @ 0x0] silence_start: 0
[silencedetect @ 0x0] silence_end: 0.30 | silence_duration: 0.30
[silencedetect @ 0x0] silence_start: 19.70
"""

LOUDNORM_SAMPLE = """
[Parsed_loudnorm_0 @ 0x0]
{
	"input_i" : "-9.10",
	"input_tp" : "0.21",
	"input_lra" : "0.00",
	"input_thresh" : "-19.10",
	"output_i" : "-14.00",
	"output_tp" : "-1.00",
	"output_lra" : "0.00",
	"output_thresh" : "-24.00",
	"normalization_type" : "dynamic",
	"target_offset" : "0.10"
}
"""


def _probe(**kwargs) -> src.Probe:
    defaults = dict(
        path="song.wav",
        format_name="wav",
        format_long_name="WAV / WAVE",
        codec_name="pcm_s16le",
        codec_long_name="PCM signed 16-bit little-endian",
        sample_rate=44100,
        channels=2,
        channel_layout="stereo",
        bit_depth=16,
        sample_fmt="s16",
        bit_rate=1411200,
        duration=180.0,
        size_bytes=3_000_000,
        is_lossy=False,
    )
    defaults.update(kwargs)
    return src.Probe(**defaults)


def _analysis(**kwargs) -> src.Analysis:
    defaults = dict(
        integrated_lufs=-14.2,
        true_peak_dbtp=-1.12,
        lra=1.5,
        max_volume_db=-1.20,
        mean_volume_db=-17.10,
        leading_silence_sec=0.30,
        trailing_silence_sec=0.30,
    )
    defaults.update(kwargs)
    return src.Analysis(**defaults)


class ParseTests(unittest.TestCase):
    def test_parse_ebur128(self):
        parsed = src.parse_ebur128(EBUR128_SAMPLE)
        self.assertAlmostEqual(parsed["integrated_lufs"], -14.2)
        self.assertAlmostEqual(parsed["true_peak_dbtp"], -1.12)
        self.assertAlmostEqual(parsed["lra"], 1.5)

    def test_parse_loudnorm_json(self):
        parsed = src.parse_loudnorm_json(LOUDNORM_SAMPLE)
        self.assertAlmostEqual(parsed["integrated_lufs"], -9.10)
        self.assertAlmostEqual(parsed["true_peak_dbtp"], 0.21)
        self.assertAlmostEqual(parsed["lra"], 0.0)

    def test_parse_volumedetect(self):
        parsed = src.parse_volumedetect(VOLUMEDETECT_SAMPLE)
        self.assertAlmostEqual(parsed["max_volume_db"], -1.20)
        self.assertAlmostEqual(parsed["mean_volume_db"], -17.10)

    def test_leading_trailing_silence(self):
        events = src.parse_silence_events(SILENCE_SAMPLE)
        leading, trailing = src.leading_trailing_silence(events, 20.0)
        self.assertAlmostEqual(leading, 0.30, places=2)
        self.assertAlmostEqual(trailing, 0.30, places=2)

    def test_no_silence_events(self):
        leading, trailing = src.leading_trailing_silence([], 20.0)
        self.assertEqual(leading, 0.0)
        self.assertEqual(trailing, 0.0)

    def test_whole_file_silence(self):
        events = [(0.0, None)]
        leading, trailing = src.leading_trailing_silence(events, 10.0)
        self.assertAlmostEqual(leading, 10.0)
        self.assertAlmostEqual(trailing, 10.0)


class HelperTests(unittest.TestCase):
    def test_format_duration(self):
        self.assertEqual(src.format_duration(0), "0:00")
        self.assertEqual(src.format_duration(65), "1:05")
        self.assertEqual(src.format_duration(420), "7:00")
        self.assertEqual(src.format_duration(3661), "1:01:01")

    def test_overall_status(self):
        def checks(*statuses):
            return [src.Check("x", s, "X", "") for s in statuses]

        self.assertEqual(src.overall_status(checks("PASS", "PASS")), "PASS")
        self.assertEqual(src.overall_status(checks("PASS", "WARN")), "WARN")
        self.assertEqual(src.overall_status(checks("WARN", "FAIL")), "FAIL")
        self.assertEqual(src.overall_status([]), "FAIL")

    def test_load_builtin_and_file_presets(self):
        presets = src.load_presets(ROOT / "presets.json")
        self.assertIn("streaming", presets)
        self.assertIn("live-show", presets)
        name, body = src.resolve_preset(presets, "LIVE-SHOW")
        self.assertEqual(name, "live-show")
        self.assertEqual(body["max_duration_sec"], 420.0)
        self.assertEqual(src.max_size_bytes(body), 24 * 1024 * 1024)
        with self.assertRaises(KeyError):
            src.resolve_preset(presets, "not-a-preset")

    def test_iter_audio_paths_folder(self):
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            (folder / "a.wav").write_bytes(b"x")
            (folder / "b.mp3").write_bytes(b"x")
            (folder / "notes.txt").write_bytes(b"x")
            nested = folder / "sub"
            nested.mkdir()
            (nested / "c.m4a").write_bytes(b"x")
            flat = src.iter_audio_paths([folder], recursive=False)
            names = sorted(p.name for p in flat)
            self.assertEqual(names, ["a.wav", "b.mp3"])
            deep = src.iter_audio_paths([folder], recursive=True)
            self.assertEqual(sorted(p.name for p in deep), ["a.wav", "b.mp3", "c.m4a"])


class EvaluateTests(unittest.TestCase):
    def test_streaming_good_wav(self):
        presets = src.load_presets(ROOT / "presets.json")
        checks = src.evaluate(
            _probe(),
            _analysis(),
            presets["streaming"],
            Path("song.wav"),
        )
        self.assertEqual(src.overall_status(checks), "PASS")
        by_id = {c.id: c for c in checks}
        self.assertEqual(by_id["format"].status, "PASS")
        self.assertEqual(by_id["loudness"].status, "PASS")
        self.assertEqual(by_id["true_peak"].status, "PASS")

    def test_live_show_too_long(self):
        presets = src.load_presets(ROOT / "presets.json")
        checks = src.evaluate(
            _probe(duration=430.0, path="song.mp3", format_name="mp3",
                   codec_name="mp3", is_lossy=True, bit_rate=192000),
            _analysis(),
            presets["live-show"],
            Path("song.mp3"),
        )
        by_id = {c.id: c for c in checks}
        self.assertEqual(by_id["duration"].status, "FAIL")
        self.assertEqual(src.overall_status(checks), "FAIL")

    def test_live_show_too_big(self):
        presets = src.load_presets(ROOT / "presets.json")
        checks = src.evaluate(
            _probe(size_bytes=25 * 1024 * 1024, duration=120.0),
            _analysis(),
            presets["live-show"],
            Path("song.wav"),
        )
        by_id = {c.id: c for c in checks}
        self.assertEqual(by_id["file_size"].status, "FAIL")
        self.assertEqual(src.overall_status(checks), "FAIL")

    def test_live_show_disallowed_format(self):
        presets = src.load_presets(ROOT / "presets.json")
        checks = src.evaluate(
            _probe(format_name="flac", codec_name="flac", is_lossy=False),
            _analysis(),
            presets["live-show"],
            Path("song.flac"),
        )
        by_id = {c.id: c for c in checks}
        self.assertEqual(by_id["format"].status, "FAIL")

    def test_too_loud_warns(self):
        presets = src.load_presets(ROOT / "presets.json")
        checks = src.evaluate(
            _probe(),
            _analysis(
                integrated_lufs=-3.0,
                true_peak_dbtp=0.20,
                max_volume_db=0.0,
            ),
            presets["streaming"],
            Path("song.wav"),
        )
        by_id = {c.id: c for c in checks}
        self.assertEqual(by_id["loudness"].status, "WARN")
        self.assertEqual(by_id["true_peak"].status, "WARN")
        self.assertEqual(by_id["clipping"].status, "WARN")
        self.assertEqual(src.overall_status(checks), "WARN")

    def test_low_bitrate_and_mono_warn(self):
        presets = src.load_presets(ROOT / "presets.json")
        checks = src.evaluate(
            _probe(
                format_name="mp3",
                codec_name="mp3",
                codec_long_name="MP3 (MPEG audio layer 3)",
                is_lossy=True,
                bit_rate=128000,
                channels=1,
                channel_layout="mono",
                bit_depth=None,
            ),
            _analysis(),
            presets["streaming"],
            Path("song.mp3"),
        )
        by_id = {c.id: c for c in checks}
        self.assertEqual(by_id["bit_depth_or_bitrate"].status, "WARN")
        self.assertEqual(by_id["channels"].status, "WARN")

    def test_report_contains_statuses_and_guidance(self):
        presets = src.load_presets(ROOT / "presets.json")
        checks = src.evaluate(_probe(), _analysis(), presets["streaming"], Path("song.wav"))
        report = src.FileReport(
            path="song.wav",
            result=src.overall_status(checks),
            file_size_bytes=3_000_000,
            checks=checks,
        )
        text = src.format_report(report, "streaming", presets["streaming"])
        self.assertIn("RESULT: PASS", text)
        self.assertIn("common guidance only", text.lower())
        self.assertIn("not an official requirement", text.lower())

    def test_exit_codes(self):
        def rep(result):
            return src.FileReport(path="x", result=result, file_size_bytes=1)

        self.assertEqual(src.exit_code([rep("PASS")]), 0)
        self.assertEqual(src.exit_code([rep("WARN")]), 2)
        self.assertEqual(src.exit_code([rep("FAIL")]), 1)
        self.assertEqual(src.exit_code([rep("PASS"), rep("FAIL")]), 1)


def _run_ffmpeg(args: list[str]) -> None:
    proc = subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr or proc.stdout or "ffmpeg failed")


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg/ffprobe not installed")
class EndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="song-release-check-e2e-"))
        # A clean stereo 16-bit 44.1 kHz WAV, about -14 LUFS, short pads of silence.
        # A 1 kHz sine at digital full scale is about -3 LUFS; -11 dB brings it
        # near the common -14 LUFS target.
        # This ffmpeg's sine source is not full scale, so we use aevalsrc
        # at a known amplitude. 0.20 on both channels lands near -14 LUFS.
        cls.good = cls.tmp / "good-tone.wav"
        _run_ffmpeg([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi",
            "-i", "aevalsrc=0.20*sin(2*PI*1000*t)|0.20*sin(2*PI*1000*t):s=44100:d=8",
            "-af", "adelay=300|300,apad=pad_dur=0.3",
            "-c:a", "pcm_s16le",
            str(cls.good),
        ])
        # Just over the 7-minute live-show limit, as a small MP3.
        cls.too_long = cls.tmp / "too-long.mp3"
        _run_ffmpeg([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi",
            "-i", "aevalsrc=0.20*sin(2*PI*440*t)|0.20*sin(2*PI*440*t):s=44100:d=425",
            "-c:a", "libmp3lame", "-b:a", "128k",
            str(cls.too_long),
        ])
        # A full-scale tone that should trip loudness, true peak, and clipping.
        cls.too_loud = cls.tmp / "too-loud.wav"
        _run_ffmpeg([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi",
            "-i", "aevalsrc=sin(2*PI*1000*t)|sin(2*PI*1000*t):s=44100:d=4",
            "-c:a", "pcm_s16le",
            str(cls.too_loud),
        ])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_good_tone_streaming_pass_or_mild_warn(self):
        code = src.main(["--preset", "streaming", "--json", str(self.good)])
        # Structural checks should pass; loudness is tuned near -14 LUFS.
        self.assertIn(code, (0, 2))

    def test_good_tone_human_report(self):
        # Capture stdout by calling check_one / format_report directly.
        presets = src.load_presets(ROOT / "presets.json")
        report = src.check_one(
            self.good,
            presets["streaming"],
            shutil.which("ffprobe"),
            shutil.which("ffmpeg"),
        )
        by_id = {c.id: c for c in report.checks}
        for key in (
            "format",
            "sample_rate",
            "bit_depth_or_bitrate",
            "channels",
            "duration",
            "file_size",
        ):
            self.assertEqual(by_id[key].status, "PASS", msg=by_id[key].detail)
        self.assertIsNotNone(report.analysis.get("integrated_lufs"))
        lufs = report.analysis["integrated_lufs"]
        self.assertTrue(-16.5 <= lufs <= -11.0, msg=f"LUFS was {lufs}")
        text = src.format_report(report, "streaming", presets["streaming"])
        self.assertIn("RESULT:", text)
        self.assertIn("LUFS", text)

    def test_too_long_fails_live_show(self):
        presets = src.load_presets(ROOT / "presets.json")
        report = src.check_one(
            self.too_long,
            presets["live-show"],
            shutil.which("ffprobe"),
            shutil.which("ffmpeg"),
        )
        by_id = {c.id: c for c in report.checks}
        self.assertEqual(by_id["duration"].status, "FAIL")
        self.assertEqual(report.result, "FAIL")
        self.assertEqual(by_id["file_size"].status, "PASS")
        self.assertEqual(by_id["format"].status, "PASS")

    def test_too_loud_warns_streaming(self):
        presets = src.load_presets(ROOT / "presets.json")
        report = src.check_one(
            self.too_loud,
            presets["streaming"],
            shutil.which("ffprobe"),
            shutil.which("ffmpeg"),
        )
        by_id = {c.id: c for c in report.checks}
        self.assertEqual(by_id["loudness"].status, "WARN", msg=by_id["loudness"].detail)
        self.assertIn(by_id["true_peak"].status, ("WARN", "PASS"))
        self.assertEqual(by_id["clipping"].status, "WARN", msg=by_id["clipping"].detail)
        self.assertEqual(report.result, "WARN")

    def test_folder_and_json_cli(self):
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "song_release_check.py"),
                "--preset",
                "streaming",
                "--json",
                str(self.tmp),
            ],
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["preset"], "streaming")
        names = sorted(Path(item["path"]).name for item in data["files"])
        self.assertEqual(names, ["good-tone.wav", "too-long.mp3", "too-loud.wav"])
        self.assertEqual(data["summary"]["checked"], 3)
        # Too-long is only a duration fail under live-show; under streaming it should not FAIL duration.
        self.assertGreaterEqual(data["summary"]["warn"] + data["summary"]["pass"], 1)

    def test_live_show_cli_exit_code_fail(self):
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "song_release_check.py"),
                "--preset",
                "live-show",
                str(self.too_long),
            ],
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("RESULT: FAIL", proc.stdout)
        self.assertIn("DANNYREESE70 LIVE", proc.stdout)
        # Wording guard: do not claim official company requirements.
        self.assertNotIn("DistroKid requires", proc.stdout)
        self.assertNotIn("official requirement of DistroKid", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)

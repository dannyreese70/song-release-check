#!/usr/bin/env python3
"""Check a song file before upload and print a PASS / WARN / FAIL report.

Uses only the Python 3 standard library, plus ffprobe/ffmpeg when installed.
Presets are common guidance, not official requirements of any company.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

__version__ = "1.0.0"

AUDIO_EXTENSIONS = {
    ".wav",
    ".mp3",
    ".m4a",
    ".aac",
    ".flac",
    ".ogg",
    ".oga",
    ".opus",
    ".aiff",
    ".aif",
    ".aifc",
    ".wma",
    ".caf",
    ".mp4",  # sometimes used as an audio container
}

SAMPLE_FMT_BITS = {
    "u8": 8,
    "u8p": 8,
    "s16": 16,
    "s16p": 16,
    "s16le": 16,
    "s16be": 16,
    "s24": 24,
    "s24le": 24,
    "s24be": 24,
    "s32": 32,
    "s32p": 32,
    "s32le": 32,
    "s32be": 32,
    "flt": 32,
    "fltp": 32,
    "dbl": 64,
    "dblp": 64,
}

LOSSY_CODECS = {"mp3", "aac", "opus", "vorbis", "wma", "wmav2", "wmapro"}

INTEGRATED_RE = re.compile(
    r"Integrated loudness:.*?I:\s*([+-]?\d+(?:\.\d+)?)\s*LUFS",
    re.IGNORECASE | re.DOTALL,
)
LRA_RE = re.compile(
    r"Loudness range:.*?LRA:\s*([+-]?\d+(?:\.\d+)?)\s*LU\b",
    re.IGNORECASE | re.DOTALL,
)
TRUE_PEAK_RE = re.compile(
    r"True peak:.*?Peak:\s*([+-]?\d+(?:\.\d+)?)\s*dB",
    re.IGNORECASE | re.DOTALL,
)
MAX_VOL_RE = re.compile(
    r"max_volume:\s*([+-]?\d+(?:\.\d+)?)\s*dB",
    re.IGNORECASE,
)
MEAN_VOL_RE = re.compile(
    r"mean_volume:\s*([+-]?\d+(?:\.\d+)?)\s*dB",
    re.IGNORECASE,
)
SILENCE_START_RE = re.compile(r"silence_start:\s*([+-]?\d+(?:\.\d+)?)")
SILENCE_END_RE = re.compile(
    r"silence_end:\s*([+-]?\d+(?:\.\d+)?)\s*\|\s*silence_duration:\s*([+-]?\d+(?:\.\d+)?)"
)
LOUDNORM_JSON_RE = re.compile(r"\{\s*\"input_i\".*?\}", re.DOTALL)

GUIDANCE_FOOTER = (
    "This preset is common guidance only. It is not an official requirement "
    "of any company or distributor."
)

LIVE_SHOW_FOOTER = (
    "The file size and length limits match the DANNYREESE70 LIVE submission "
    "form at https://liveonairradiomusicreview.com/submit/. Other checks in "
    "this preset are common guidance only, not official rules of any company."
)


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

@dataclass
class Check:
    id: str
    status: str
    label: str
    detail: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass
class Probe:
    path: str
    format_name: str = ""
    format_long_name: str = ""
    codec_name: str = ""
    codec_long_name: str = ""
    sample_rate: Optional[int] = None
    channels: Optional[int] = None
    channel_layout: str = ""
    bit_depth: Optional[int] = None
    sample_fmt: str = ""
    bit_rate: Optional[int] = None  # bits per second
    duration: Optional[float] = None
    size_bytes: Optional[int] = None
    is_lossy: bool = False


@dataclass
class Analysis:
    integrated_lufs: Optional[float] = None
    true_peak_dbtp: Optional[float] = None
    lra: Optional[float] = None
    max_volume_db: Optional[float] = None
    mean_volume_db: Optional[float] = None
    leading_silence_sec: Optional[float] = None
    trailing_silence_sec: Optional[float] = None
    error: Optional[str] = None


@dataclass
class FileReport:
    path: str
    result: str
    file_size_bytes: int
    checks: list[Check] = field(default_factory=list)
    probe: dict[str, Any] = field(default_factory=dict)
    analysis: dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "result": self.result,
            "file_size_bytes": self.file_size_bytes,
            "checks": [c.as_dict() for c in self.checks],
            "probe": self.probe,
            "analysis": self.analysis,
            "error": self.error,
        }


# ---------------------------------------------------------------------------
# Built-in presets (used if presets.json is missing; the JSON file wins)
# ---------------------------------------------------------------------------

BUILTIN_PRESETS: dict[str, Any] = {
    "streaming": {
        "description": (
            "Common guidance for sending a song to a streaming distributor. "
            "This is not an official requirement of any company."
        ),
        "allowed_extensions": [
            ".wav",
            ".aiff",
            ".aif",
            ".flac",
            ".mp3",
            ".m4a",
        ],
        "ok_sample_rates": [44100, 48000],
        "preferred_sample_rate": 44100,
        "min_bit_depth": 16,
        "preferred_bit_depth": 16,
        "min_mp3_bitrate_kbps": 192,
        "preferred_mp3_bitrate_kbps": 320,
        "max_channels": 2,
        "preferred_channels": 2,
        "lufs_target": -14.0,
        "lufs_warn_low": -16.0,
        "lufs_warn_high": -11.0,
        "true_peak_dbtp_max": -1.0,
        "max_leading_silence_sec": 3.0,
        "max_trailing_silence_sec": 3.0,
        "clipping_max_volume_db": -0.1,
        "min_duration_sec": 5.0,
        "max_duration_sec": None,
        "max_file_size_mb": None,
    },
    "live-show": {
        "description": (
            "Limits that match the DANNYREESE70 LIVE public submission form "
            "(MP3, WAV, or M4A, max 24 MB and 7 minutes). Other checks are "
            "common guidance only, not official rules of any company."
        ),
        "allowed_extensions": [".mp3", ".wav", ".m4a"],
        "ok_sample_rates": [44100, 48000],
        "preferred_sample_rate": 44100,
        "min_bit_depth": 16,
        "min_mp3_bitrate_kbps": 128,
        "preferred_mp3_bitrate_kbps": 192,
        "max_channels": 2,
        "preferred_channels": 2,
        "lufs_target": -14.0,
        "lufs_warn_low": -18.0,
        "lufs_warn_high": -10.0,
        "true_peak_dbtp_max": -1.0,
        "max_leading_silence_sec": 5.0,
        "max_trailing_silence_sec": 5.0,
        "clipping_max_volume_db": -0.1,
        "min_duration_sec": None,
        "max_duration_sec": 420.0,
        "max_file_size_mb": 24,
        "max_file_size_bytes": 24 * 1024 * 1024,
    },
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def script_dir() -> Path:
    return Path(__file__).resolve().parent


def which_tool(name: str) -> Optional[str]:
    return shutil.which(name)


def run_cmd(
    args: list[str],
    timeout: int = 180,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        check=False,
    )


def _to_int(value: Any) -> Optional[int]:
    if value is None or value == "N/A" or value == "":
        return None
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return None


def _to_float(value: Any) -> Optional[float]:
    if value is None or value == "N/A" or value == "":
        return None
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def format_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "unknown"
    if seconds < 0:
        seconds = 0.0
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_bytes(size: Optional[int]) -> str:
    if size is None:
        return "unknown"
    mb = size / (1024 * 1024)
    if mb >= 1:
        return f"{mb:.1f} MB ({size:,} bytes)"
    kb = size / 1024
    if kb >= 1:
        return f"{kb:.1f} KB ({size:,} bytes)"
    return f"{size} bytes"


def format_container(format_name: str) -> str:
    if not format_name:
        return "unknown"
    primary = format_name.split(",")[0].strip().upper()
    # ffprobe reports m4a as a QuickTime / MPEG-4 family name
    if "mp4" in format_name.lower() or "m4a" in format_name.lower() or "mov" in format_name.lower():
        if "wav" not in format_name.lower():
            return "M4A/MP4"
    aliases = {
        "WAV": "WAV",
        "MP3": "MP3",
        "FLAC": "FLAC",
        "AIFF": "AIFF",
        "OGG": "OGG",
        "MATROSKA": "Matroska",
    }
    return aliases.get(primary, primary)


def overall_status(checks: Iterable[Check]) -> str:
    statuses = [c.status for c in checks]
    if any(s == "FAIL" for s in statuses):
        return "FAIL"
    if any(s == "WARN" for s in statuses):
        return "WARN"
    if statuses:
        return "PASS"
    return "FAIL"


def max_size_bytes(preset: dict[str, Any]) -> Optional[int]:
    if preset.get("max_file_size_bytes") is not None:
        return int(preset["max_file_size_bytes"])
    if preset.get("max_file_size_mb") is not None:
        return int(preset["max_file_size_mb"] * 1024 * 1024)
    return None


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------

def default_presets_path() -> Path:
    return script_dir() / "presets.json"


def load_presets(path: Optional[Path] = None) -> dict[str, Any]:
    """Load presets from JSON, falling back to the built-in copies."""
    candidates = []
    if path is not None:
        candidates.append(Path(path))
    else:
        candidates.append(default_presets_path())
    for candidate in candidates:
        if candidate.is_file():
            with candidate.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict) or not data:
                raise ValueError(f"No presets found in {candidate}")
            return data
    return json.loads(json.dumps(BUILTIN_PRESETS))  # deep copy


def resolve_preset(
    presets: dict[str, Any],
    name: str,
) -> tuple[str, dict[str, Any]]:
    if name in presets:
        return name, presets[name]
    lowered = {key.lower(): key for key in presets}
    if name.lower() in lowered:
        key = lowered[name.lower()]
        return key, presets[key]
    known = ", ".join(sorted(presets))
    raise KeyError(f"Unknown preset {name!r}. Available: {known}")


# ---------------------------------------------------------------------------
# Probe and analysis
# ---------------------------------------------------------------------------

def probe_file(path: Path, ffprobe: str) -> Probe:
    args = [
        ffprobe,
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(path),
    ]
    proc = run_cmd(args, timeout=60)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "ffprobe failed").strip()
        raise RuntimeError(err.splitlines()[-1] if err else "ffprobe failed")
    data = json.loads(proc.stdout or "{}")
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if audio is None:
        raise RuntimeError("No audio stream found in this file")

    sample_fmt = str(audio.get("sample_fmt") or "")
    bit_depth = (
        _to_int(audio.get("bits_per_raw_sample"))
        or _to_int(audio.get("bits_per_sample"))
        or SAMPLE_FMT_BITS.get(sample_fmt)
    )
    bit_rate = _to_int(audio.get("bit_rate")) or _to_int(fmt.get("bit_rate"))
    codec_name = str(audio.get("codec_name") or "")
    size = _to_int(fmt.get("size")) or path.stat().st_size
    duration = _to_float(audio.get("duration")) or _to_float(fmt.get("duration"))

    return Probe(
        path=str(path),
        format_name=str(fmt.get("format_name") or ""),
        format_long_name=str(fmt.get("format_long_name") or ""),
        codec_name=codec_name,
        codec_long_name=str(audio.get("codec_long_name") or ""),
        sample_rate=_to_int(audio.get("sample_rate")),
        channels=_to_int(audio.get("channels")),
        channel_layout=str(audio.get("channel_layout") or ""),
        bit_depth=bit_depth,
        sample_fmt=sample_fmt,
        bit_rate=bit_rate,
        duration=duration,
        size_bytes=size,
        is_lossy=codec_name.lower() in LOSSY_CODECS,
    )


def parse_ebur128(text: str) -> dict[str, Optional[float]]:
    out: dict[str, Optional[float]] = {
        "integrated_lufs": None,
        "true_peak_dbtp": None,
        "lra": None,
    }
    match = INTEGRATED_RE.search(text)
    if match:
        out["integrated_lufs"] = float(match.group(1))
    match = TRUE_PEAK_RE.search(text)
    if match:
        out["true_peak_dbtp"] = float(match.group(1))
    match = LRA_RE.search(text)
    if match:
        out["lra"] = float(match.group(1))
    return out


def parse_loudnorm_json(text: str) -> dict[str, Optional[float]]:
    out: dict[str, Optional[float]] = {
        "integrated_lufs": None,
        "true_peak_dbtp": None,
        "lra": None,
    }
    match = LOUDNORM_JSON_RE.search(text)
    if not match:
        return out
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return out
    out["integrated_lufs"] = _to_float(data.get("input_i"))
    out["true_peak_dbtp"] = _to_float(data.get("input_tp"))
    out["lra"] = _to_float(data.get("input_lra"))
    return out


def parse_volumedetect(text: str) -> dict[str, Optional[float]]:
    out: dict[str, Optional[float]] = {
        "max_volume_db": None,
        "mean_volume_db": None,
    }
    match = MAX_VOL_RE.search(text)
    if match:
        out["max_volume_db"] = float(match.group(1))
    match = MEAN_VOL_RE.search(text)
    if match:
        out["mean_volume_db"] = float(match.group(1))
    return out


def parse_silence_events(text: str) -> list[tuple[float, Optional[float]]]:
    """Return (start, end) pairs. end is None if silence runs to EOF."""
    events: list[tuple[float, Optional[float]]] = []
    open_start: Optional[float] = None
    for line in text.splitlines():
        start_match = SILENCE_START_RE.search(line)
        if start_match:
            if open_start is not None:
                events.append((open_start, None))
            open_start = float(start_match.group(1))
            continue
        end_match = SILENCE_END_RE.search(line)
        if end_match and open_start is not None:
            events.append((open_start, float(end_match.group(1))))
            open_start = None
        elif end_match:
            end = float(end_match.group(1))
            dur = float(end_match.group(2))
            events.append((max(0.0, end - dur), end))
    if open_start is not None:
        events.append((open_start, None))
    return events


def leading_trailing_silence(
    events: list[tuple[float, Optional[float]]],
    duration: Optional[float],
    eps: float = 0.08,
) -> tuple[Optional[float], Optional[float]]:
    if duration is None or duration <= 0:
        return None, None
    leading = 0.0
    trailing = 0.0
    if not events:
        return leading, trailing
    first_start, first_end = events[0]
    if first_start <= eps:
        end = duration if first_end is None else first_end
        leading = min(max(0.0, end), duration)
    last_start, last_end = events[-1]
    if last_end is None or last_end >= duration - eps:
        trailing = max(0.0, duration - last_start)
        if trailing > duration:
            trailing = duration
    return leading, trailing


def analyze_file(
    path: Path,
    ffmpeg: str,
    duration: Optional[float],
) -> Analysis:
    filters = "ebur128=peak=true,volumedetect,silencedetect=noise=-50dB:d=0.25"
    args = [
        ffmpeg,
        "-hide_banner",
        "-nostats",
        "-i",
        str(path),
        "-af",
        filters,
        "-f",
        "null",
        "-",
    ]
    try:
        proc = run_cmd(args, timeout=180)
    except subprocess.TimeoutExpired:
        return Analysis(error="ffmpeg timed out while measuring this file")
    text = (proc.stderr or "") + "\n" + (proc.stdout or "")
    ebu = parse_ebur128(text)
    if ebu["integrated_lufs"] is None:
        # Second pass with loudnorm if ebur128 summary was missing.
        ln_args = [
            ffmpeg,
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-af",
            "loudnorm=i=-14:tp=-1:print_format=json",
            "-f",
            "null",
            "-",
        ]
        try:
            ln = run_cmd(ln_args, timeout=180)
            ebu = parse_loudnorm_json((ln.stderr or "") + "\n" + (ln.stdout or ""))
        except subprocess.TimeoutExpired:
            pass
    vol = parse_volumedetect(text)
    events = parse_silence_events(text)
    leading, trailing = leading_trailing_silence(events, duration)
    error = None
    if proc.returncode not in (0, None) and ebu["integrated_lufs"] is None and vol["max_volume_db"] is None:
        tail = (proc.stderr or "ffmpeg failed").strip().splitlines()
        error = tail[-1] if tail else "ffmpeg failed"
    return Analysis(
        integrated_lufs=ebu["integrated_lufs"],
        true_peak_dbtp=ebu["true_peak_dbtp"],
        lra=ebu["lra"],
        max_volume_db=vol["max_volume_db"],
        mean_volume_db=vol["mean_volume_db"],
        leading_silence_sec=leading,
        trailing_silence_sec=trailing,
        error=error,
    )


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def _fmt_hz(rate: Optional[int]) -> str:
    if rate is None:
        return "unknown"
    if rate % 1000 == 0:
        return f"{rate // 1000} kHz ({rate} Hz)"
    return f"{rate / 1000:.1f} kHz ({rate} Hz)"


def _fmt_kbps(bit_rate: Optional[int]) -> str:
    if bit_rate is None:
        return "unknown"
    kbps = bit_rate / 1000.0
    if abs(kbps - round(kbps)) < 0.6:
        return f"{int(round(kbps))} kbps"
    return f"{kbps:.1f} kbps"


def evaluate(
    probe: Probe,
    analysis: Analysis,
    preset: dict[str, Any],
    path: Path,
) -> list[Check]:
    checks: list[Check] = []
    ext = path.suffix.lower()
    allowed = [e.lower() for e in (preset.get("allowed_extensions") or [])]

    # Format / codec
    container = format_container(probe.format_name)
    codec = probe.codec_name or "unknown"
    long_name = probe.codec_long_name or ""
    if long_name and long_name.upper().startswith(container.upper()):
        format_detail = long_name
    elif long_name and codec.lower() in long_name.lower():
        format_detail = f"{container}, {long_name}"
    elif long_name:
        format_detail = f"{container}, {codec} ({long_name})"
    else:
        format_detail = f"{container}, {codec}"
    if allowed and ext not in allowed:
        pretty = ", ".join(sorted(set(allowed)))
        checks.append(
            Check(
                "format",
                "FAIL",
                "Format / codec",
                f"{format_detail}. Extension {ext or '(none)'} is not in this "
                f"preset's allowed types ({pretty}).",
            )
        )
    elif not probe.codec_name:
        checks.append(
            Check(
                "format",
                "FAIL",
                "Format / codec",
                "Could not read an audio codec from this file.",
            )
        )
    else:
        checks.append(Check("format", "PASS", "Format / codec", format_detail))

    # Sample rate
    ok_rates = [int(r) for r in (preset.get("ok_sample_rates") or [])]
    preferred_rate = preset.get("preferred_sample_rate")
    rate_detail = _fmt_hz(probe.sample_rate)
    if probe.sample_rate is None:
        checks.append(Check("sample_rate", "WARN", "Sample rate", "Could not read sample rate."))
    elif ok_rates and probe.sample_rate not in ok_rates:
        pretty = " or ".join(_fmt_hz(r) for r in ok_rates)
        checks.append(
            Check(
                "sample_rate",
                "WARN",
                "Sample rate",
                f"{rate_detail}. Common guidance is {pretty}.",
            )
        )
    else:
        if preferred_rate and probe.sample_rate != int(preferred_rate):
            rate_detail += f"; {int(preferred_rate) // 1000} kHz is a common preference"
        checks.append(Check("sample_rate", "PASS", "Sample rate", rate_detail))

    # Bit depth or bitrate
    if probe.is_lossy:
        kbps = (probe.bit_rate / 1000.0) if probe.bit_rate else None
        min_br = preset.get("min_mp3_bitrate_kbps")
        pref_br = preset.get("preferred_mp3_bitrate_kbps")
        detail = f"{_fmt_kbps(probe.bit_rate)} ({codec})"
        if kbps is None:
            checks.append(
                Check("bit_depth_or_bitrate", "WARN", "Bitrate", "Could not read bitrate.")
            )
        elif min_br is not None and kbps < float(min_br):
            checks.append(
                Check(
                    "bit_depth_or_bitrate",
                    "WARN",
                    "Bitrate",
                    f"{detail}. Common guidance is at least {int(min_br)} kbps"
                    + (f", often {int(pref_br)} kbps for MP3." if pref_br else "."),
                )
            )
        else:
            if pref_br and kbps < float(pref_br):
                detail += f"; {int(pref_br)} kbps is a common high-bitrate target"
            checks.append(Check("bit_depth_or_bitrate", "PASS", "Bitrate", detail))
    else:
        min_depth = preset.get("min_bit_depth")
        pref_depth = preset.get("preferred_bit_depth")
        if probe.bit_depth is None:
            detail = probe.sample_fmt or "Could not read bit depth."
            checks.append(
                Check("bit_depth_or_bitrate", "WARN", "Bit depth", detail)
            )
        elif min_depth is not None and probe.bit_depth < int(min_depth):
            checks.append(
                Check(
                    "bit_depth_or_bitrate",
                    "WARN",
                    "Bit depth",
                    f"{probe.bit_depth}-bit. Common guidance is at least "
                    f"{int(min_depth)}-bit PCM.",
                )
            )
        else:
            detail = f"{probe.bit_depth}-bit"
            if probe.sample_fmt:
                detail += f" ({probe.sample_fmt})"
            if pref_depth and probe.bit_depth != int(pref_depth):
                detail += f"; {int(pref_depth)}-bit is a common preference, and 24-bit is also widely used"
            checks.append(Check("bit_depth_or_bitrate", "PASS", "Bit depth", detail))

    # Channels
    ch = probe.channels
    max_ch = preset.get("max_channels")
    pref_ch = preset.get("preferred_channels")
    if ch is None:
        checks.append(Check("channels", "WARN", "Channels", "Could not read channel count."))
    else:
        layout = probe.channel_layout or ("mono" if ch == 1 else "stereo" if ch == 2 else f"{ch} channels")
        detail = f"{ch} ({layout})"
        if max_ch is not None and ch > int(max_ch):
            checks.append(
                Check(
                    "channels",
                    "WARN",
                    "Channels",
                    f"{detail}. Common releases use {int(max_ch)} channels (stereo).",
                )
            )
        elif pref_ch is not None and ch != int(pref_ch):
            checks.append(
                Check(
                    "channels",
                    "WARN",
                    "Channels",
                    f"{detail}. Stereo is more common for a release.",
                )
            )
        else:
            checks.append(Check("channels", "PASS", "Channels", detail))

    # Duration
    duration = probe.duration
    min_dur = preset.get("min_duration_sec")
    max_dur = preset.get("max_duration_sec")
    dur_detail = format_duration(duration)
    if duration is not None:
        dur_detail += f" ({duration:.2f} s)"
    if duration is None:
        checks.append(Check("duration", "WARN", "Duration", "Could not read duration."))
    elif max_dur is not None and duration > float(max_dur) + 0.05:
        checks.append(
            Check(
                "duration",
                "FAIL",
                "Duration",
                f"{dur_detail}. This preset's limit is {format_duration(float(max_dur))}.",
            )
        )
    elif min_dur is not None and duration < float(min_dur):
        checks.append(
            Check(
                "duration",
                "WARN",
                "Duration",
                f"{dur_detail}. This is shorter than {format_duration(float(min_dur))}, "
                "which is unusual for a finished song.",
            )
        )
    else:
        if max_dur is not None:
            dur_detail += f"; limit is {format_duration(float(max_dur))}"
        checks.append(Check("duration", "PASS", "Duration", dur_detail))

    # File size
    size = probe.size_bytes
    limit = max_size_bytes(preset)
    size_detail = format_bytes(size)
    if size is None:
        checks.append(Check("file_size", "WARN", "File size", "Could not read file size."))
    elif limit is not None and size > limit:
        checks.append(
            Check(
                "file_size",
                "FAIL",
                "File size",
                f"{size_detail}. This preset's limit is {format_bytes(limit)}.",
            )
        )
    else:
        if limit is not None:
            size_detail += f"; limit is {format_bytes(limit)}"
        checks.append(Check("file_size", "PASS", "File size", size_detail))

    # Loudness, true peak, silence, clipping — skip details if analysis failed
    if analysis.error and analysis.integrated_lufs is None:
        msg = f"Could not measure this file ({analysis.error})."
        for cid, label in (
            ("loudness", "Loudness"),
            ("true_peak", "True peak"),
            ("leading_silence", "Leading silence"),
            ("trailing_silence", "Trailing silence"),
            ("clipping", "Clipping"),
        ):
            checks.append(Check(cid, "WARN", label, msg))
        return checks

    # Loudness
    target = preset.get("lufs_target")
    low = preset.get("lufs_warn_low")
    high = preset.get("lufs_warn_high")
    lufs = analysis.integrated_lufs
    if lufs is None:
        checks.append(
            Check("loudness", "WARN", "Loudness", "Could not measure integrated loudness (LUFS).")
        )
    else:
        detail = f"{lufs:.1f} LUFS"
        if target is not None:
            detail += f" (common target around {float(target):.0f} LUFS)"
        if analysis.lra is not None:
            detail += f"; LRA {analysis.lra:.1f} LU"
        if (low is not None and lufs < float(low)) or (high is not None and lufs > float(high)):
            if high is not None and lufs > float(high):
                detail += ". This is hotter than common guidance."
            else:
                detail += ". This is quieter than common guidance."
            detail += " Loudness targets are recommendations, not a rule."
            checks.append(Check("loudness", "WARN", "Loudness", detail))
        else:
            checks.append(Check("loudness", "PASS", "Loudness", detail))

    # True peak
    tp = analysis.true_peak_dbtp
    tp_max = preset.get("true_peak_dbtp_max")
    if tp is None:
        checks.append(
            Check("true_peak", "WARN", "True peak", "Could not measure true peak.")
        )
    else:
        detail = f"{tp:.2f} dBTP"
        if tp_max is not None:
            detail += f" (common recommendation: at or below {float(tp_max):.0f} dBTP)"
        if tp_max is not None and tp > float(tp_max) + 0.01:
            detail += ". This is above that recommendation, not a hard rule."
            checks.append(Check("true_peak", "WARN", "True peak", detail))
        else:
            checks.append(Check("true_peak", "PASS", "True peak", detail))

    # Leading / trailing silence
    for cid, label, value, max_key in (
        (
            "leading_silence",
            "Leading silence",
            analysis.leading_silence_sec,
            "max_leading_silence_sec",
        ),
        (
            "trailing_silence",
            "Trailing silence",
            analysis.trailing_silence_sec,
            "max_trailing_silence_sec",
        ),
    ):
        limit_s = preset.get(max_key)
        if value is None:
            checks.append(Check(cid, "WARN", label, "Could not measure silence."))
        else:
            detail = f"{value:.2f} s"
            if limit_s is not None and value > float(limit_s) + 0.01:
                checks.append(
                    Check(
                        cid,
                        "WARN",
                        label,
                        f"{detail}. Longer than {float(limit_s):.0f} s, which is more padding than usual.",
                    )
                )
            else:
                checks.append(Check(cid, "PASS", label, detail))

    # Clipping hint
    max_vol = analysis.max_volume_db
    clip_thresh = preset.get("clipping_max_volume_db", -0.1)
    hints = []
    status = "PASS"
    if max_vol is None and tp is None:
        checks.append(Check("clipping", "WARN", "Clipping", "Could not check for clipping."))
    else:
        if max_vol is not None:
            hints.append(f"max volume {max_vol:.2f} dB")
            if clip_thresh is not None and max_vol >= float(clip_thresh):
                status = "WARN"
                hints.append("possible sample clipping")
        if tp is not None and tp > 0.01:
            status = "WARN"
            hints.append(f"true peak {tp:.2f} dBTP is above 0 dBTP (inter-sample clipping risk)")
        detail = "; ".join(hints) if hints else "no clipping hint"
        if status == "PASS":
            detail += "; no clipping hint"
        checks.append(Check("clipping", status, "Clipping", detail))

    return checks


# ---------------------------------------------------------------------------
# File discovery and reporting
# ---------------------------------------------------------------------------

def is_audio_path(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in AUDIO_EXTENSIONS


def iter_audio_paths(targets: list[Path], recursive: bool) -> list[Path]:
    found: list[Path] = []
    seen: set[str] = set()
    for target in targets:
        if target.is_file():
            key = str(target.resolve()) if target.exists() else str(target)
            if key not in seen:
                seen.add(key)
                found.append(target)
            continue
        if target.is_dir():
            iterator = target.rglob("*") if recursive else target.iterdir()
            for child in sorted(iterator):
                if is_audio_path(child):
                    key = str(child.resolve())
                    if key not in seen:
                        seen.add(key)
                        found.append(child)
            continue
        # Missing path — keep it so the report can say it was not found
        key = str(target)
        if key not in seen:
            seen.add(key)
            found.append(target)
    return found


def probe_as_dict(probe: Probe) -> dict[str, Any]:
    return asdict(probe)


def analysis_as_dict(analysis: Analysis) -> dict[str, Any]:
    return asdict(analysis)


def check_one(
    path: Path,
    preset: dict[str, Any],
    ffprobe: Optional[str],
    ffmpeg: Optional[str],
) -> FileReport:
    if not path.exists():
        return FileReport(
            path=str(path),
            result="FAIL",
            file_size_bytes=0,
            checks=[
                Check("exists", "FAIL", "File", f"Not found: {path}")
            ],
            error="not found",
        )
    if not path.is_file():
        return FileReport(
            path=str(path),
            result="FAIL",
            file_size_bytes=0,
            checks=[
                Check("exists", "FAIL", "File", f"Not a file: {path}")
            ],
            error="not a file",
        )
    size = path.stat().st_size
    if ffprobe is None:
        return FileReport(
            path=str(path),
            result="FAIL",
            file_size_bytes=size,
            checks=[
                Check(
                    "tools",
                    "FAIL",
                    "Tools",
                    "ffprobe was not found on PATH. Install ffmpeg (which includes ffprobe) and try again.",
                )
            ],
            error="ffprobe missing",
        )
    try:
        probe = probe_file(path, ffprobe)
    except Exception as exc:  # noqa: BLE001 — report any probe failure clearly
        return FileReport(
            path=str(path),
            result="FAIL",
            file_size_bytes=size,
            checks=[
                Check("format", "FAIL", "Format / codec", f"Could not read this file: {exc}")
            ],
            error=str(exc),
        )

    if ffmpeg is None:
        analysis = Analysis(error="ffmpeg was not found on PATH")
    else:
        analysis = analyze_file(path, ffmpeg, probe.duration)

    checks = evaluate(probe, analysis, preset, path)
    return FileReport(
        path=str(path),
        result=overall_status(checks),
        file_size_bytes=probe.size_bytes or size,
        checks=checks,
        probe=probe_as_dict(probe),
        analysis=analysis_as_dict(analysis),
    )


def format_report(
    report: FileReport,
    preset_name: str,
    preset: dict[str, Any],
) -> str:
    lines: list[str] = []
    lines.append(f"song-release-check  v{__version__}  —  preset: {preset_name}")
    size = format_bytes(report.file_size_bytes) if report.file_size_bytes else ""
    header = f"File: {report.path}"
    if size and report.file_size_bytes:
        header += f"  ({size})"
    lines.append(header)
    lines.append("")
    width = max((len(c.label) for c in report.checks), default=10)
    for check in report.checks:
        lines.append(
            f"  {check.status:<4}  {check.label:<{width}}  {check.detail}"
        )
    lines.append("")
    lines.append(f"RESULT: {report.result}")
    lines.append("")
    if preset_name == "live-show":
        lines.append(LIVE_SHOW_FOOTER)
    else:
        lines.append(GUIDANCE_FOOTER)
    return "\n".join(lines)


def format_summary(reports: list[FileReport]) -> str:
    counts = {"PASS": 0, "WARN": 0, "FAIL": 0}
    for report in reports:
        counts[report.result] = counts.get(report.result, 0) + 1
    return (
        f"Checked {len(reports)} file(s): "
        f"{counts['PASS']} PASS, {counts['WARN']} WARN, {counts['FAIL']} FAIL"
    )


def exit_code(reports: list[FileReport]) -> int:
    results = [r.result for r in reports]
    if not results or any(r == "FAIL" for r in results):
        return 1
    if any(r == "WARN" for r in results):
        return 2
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="song_release_check.py",
        description=(
            "Check a song file (or a folder of songs) before upload and print "
            "a PASS / WARN / FAIL report. Presets are common guidance, not "
            "official requirements of any company."
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="Audio file(s) or folder(s) to check",
    )
    parser.add_argument(
        "--preset",
        default="streaming",
        help="Preset name (default: streaming). Use --list-presets to see them.",
    )
    parser.add_argument(
        "--presets",
        type=Path,
        default=None,
        help="Path to a presets JSON file (default: presets.json next to this script).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print machine-readable JSON instead of a text report.",
    )
    parser.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="When a folder is given, also check audio files in subfolders.",
    )
    parser.add_argument(
        "--list-presets",
        action="store_true",
        help="List available presets and exit.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"song-release-check {__version__}",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        presets = load_presets(args.presets)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"error: could not load presets: {exc}", file=sys.stderr)
        return 1

    if args.list_presets:
        for name, body in presets.items():
            desc = (body or {}).get("description") or ""
            print(f"{name}")
            if desc:
                print(f"  {desc}")
        return 0

    if not args.paths:
        parser.print_help(sys.stderr)
        print("\nerror: pass at least one audio file or folder.", file=sys.stderr)
        return 1

    try:
        preset_name, preset = resolve_preset(presets, args.preset)
    except KeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    ffprobe = which_tool("ffprobe")
    ffmpeg = which_tool("ffmpeg")
    if ffprobe is None:
        print(
            "error: ffprobe was not found on PATH. Install ffmpeg "
            "(https://ffmpeg.org/download.html) and try again.",
            file=sys.stderr,
        )
        return 1

    files = iter_audio_paths(list(args.paths), recursive=args.recursive)
    # If the user passed a folder that had no audio, say so.
    only_dirs = [p for p in args.paths if p.is_dir()]
    if not files:
        print(
            "error: no audio files found in the given path(s). "
            "Looked for common types such as .wav, .mp3, .m4a, .flac, .aiff.",
            file=sys.stderr,
        )
        return 1
    if only_dirs and not any(is_audio_path(p) or p.is_file() for p in files):
        # files is empty already handled; this is just a safety net
        pass

    reports = [check_one(path, preset, ffprobe, ffmpeg) for path in files]

    if args.as_json:
        payload = {
            "preset": preset_name,
            "preset_description": preset.get("description") or "",
            "version": __version__,
            "files": [r.as_dict() for r in reports],
            "summary": {
                "checked": len(reports),
                "pass": sum(1 for r in reports if r.result == "PASS"),
                "warn": sum(1 for r in reports if r.result == "WARN"),
                "fail": sum(1 for r in reports if r.result == "FAIL"),
            },
        }
        print(json.dumps(payload, indent=2))
    else:
        blocks = [format_report(r, preset_name, preset) for r in reports]
        text = "\n\n".join(blocks)
        if len(reports) > 1:
            text += "\n\n" + format_summary(reports)
        print(text)

    return exit_code(reports)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)

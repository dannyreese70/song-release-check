# song-release-check

A small, free command-line tool that checks a song file **before you upload it** and prints a clear **PASS / WARN / FAIL** report.

It looks at format and codec, sample rate, bit depth or bitrate, channels, duration, file size, integrated loudness (LUFS), true peak, leading and trailing silence, and a simple clipping hint. There are no paid APIs and no Python packages to install — just Python 3 and ffmpeg.

Two built-in presets are included, and you can edit or add presets in a small JSON file:

- **`streaming`** — common distributor guidance, such as 16-bit / 44.1 kHz WAV or a high-bitrate MP3, a loudness target around **-14 LUFS**, and a true peak at or below **-1 dBTP**. These are recommendations, not a rule.
- **`live-show`** — the file limits that match the [DANNYREESE70 LIVE](https://liveonairradiomusicreview.com/submit/) submission form: **MP3, WAV, or M4A**, **max 24 MB**, and **max 7 minutes**. Other checks in this preset are still common guidance only.

**This tool does not claim official requirements of DistroKid, Spotify, or any other company.** Presets are common guidance, plus the live-show form limits above.

## Why I built this

I'm Danny Reese, an independent outlaw country artist who records as DANNYREESE70. I write and release my own singles, and I also run the DANNYREESE70 LIVE show at [https://liveonairradiomusicreview.com](https://liveonairradiomusicreview.com). Before I upload a song, I want to know the file will meet common format and loudness guidance, and that it will fit the show's submission form. I built this with help from my Grok Bot assistant, Bo, and I'm putting it out free so other artists can check their files the same way.

## What you need

- [Python 3](https://www.python.org/downloads/) (3.8 or newer)
- [ffmpeg](https://ffmpeg.org/download.html) (this also installs `ffprobe`)

That is all. The script uses only the Python standard library.

On Debian or Ubuntu:

```bash
sudo apt install python3 ffmpeg
```

On macOS with Homebrew:

```bash
brew install python ffmpeg
```

On Windows, install Python from python.org and ffmpeg from [ffmpeg.org](https://ffmpeg.org/download.html), then run the script with `python`.

## Quick start

Clone this repo, then point the script at a song:

```bash
python3 song_release_check.py --preset streaming my-song.wav
```

Check a song against the DANNYREESE70 LIVE submission limits:

```bash
python3 song_release_check.py --preset live-show my-song.mp3
```

Check every audio file in a folder:

```bash
python3 song_release_check.py --preset streaming ./masters
```

Add `--recursive` (or `-r`) to include subfolders. Print machine-readable JSON with `--json`.

## Sample output

A short 16-bit / 44.1 kHz stereo WAV, measured at about -14 LUFS:

```
song-release-check  v1.0.0  —  preset: streaming
File: my-song.wav  (1.4 MB (1,517,118 bytes))

  PASS  Format / codec    WAV, pcm_s16le (PCM signed 16-bit little-endian)
  PASS  Sample rate       44.1 kHz (44100 Hz)
  PASS  Bit depth         16-bit (s16)
  PASS  Channels          2 (stereo)
  PASS  Duration          0:09 (8.60 s)
  PASS  File size         1.4 MB (1,517,118 bytes)
  PASS  Loudness          -14.1 LUFS (common target around -14 LUFS); LRA 0.1 LU
  PASS  True peak         -14.00 dBTP (common recommendation: at or below -1 dBTP)
  PASS  Leading silence   0.30 s
  PASS  Trailing silence  0.30 s
  PASS  Clipping          max volume -14.00 dB; no clipping hint

RESULT: PASS

This preset is common guidance only. It is not an official requirement of any company or distributor.
```

A file that is just over the live-show time limit fails only on duration:

```
  FAIL  Duration          7:05 (425.04 s). This preset's limit is 7:00.
...
RESULT: FAIL
```

More complete reports are in [`examples/sample-report.txt`](examples/sample-report.txt), [`examples/sample-report-streaming-warn.txt`](examples/sample-report-streaming-warn.txt), and [`examples/sample-report-live-show-fail.txt`](examples/sample-report-live-show-fail.txt). Those reports were produced from short synthetic test tones, not from released songs.

## Options

| Option | Default | What it does |
| --- | --- | --- |
| `paths` | *required* | One or more audio files or folders |
| `--preset` | `streaming` | Preset name (`streaming`, `live-show`, or a name from your JSON file) |
| `--presets` | `presets.json` next to the script | Path to a presets JSON file |
| `--json` | off | Print a JSON report instead of text |
| `-r`, `--recursive` | off | When a folder is given, also check audio files in subfolders |
| `--list-presets` | off | List available presets and exit |
| `--version` | | Print the version and exit |

Exit codes: `0` if every file PASSes, `2` if any file is WARN and none FAIL, `1` if any file FAILs or the tool cannot run.

## Presets

The built-in presets live in [`presets.json`](presets.json). You can edit that file or point `--presets` at your own. See [`examples/custom-preset.json`](examples/custom-preset.json) for a small example.

### `streaming` (common guidance, not official rules)

- Common types: WAV, AIFF, FLAC, MP3, M4A
- Sample rate 44.1 kHz or 48 kHz (44.1 kHz is a common preference)
- PCM at least 16-bit; for MP3, at least 192 kbps, with 320 kbps a common high-bitrate target
- Stereo preferred
- Integrated loudness around **-14 LUFS** (a warning if you are clearly quieter than -16 or hotter than -11)
- True peak at or below **-1 dBTP** as a recommendation, not a rule
- Warns on more than about 3 seconds of leading or trailing silence, and on a clipping hint

### `live-show` (form limits + guidance)

- **FAIL** if the file is not MP3, WAV, or M4A
- **FAIL** if the file is larger than **24 MB** (24 × 1024 × 1024 bytes)
- **FAIL** if the song is longer than **7:00**
- Other checks (loudness, true peak, silence, clipping, and so on) are guidance only

```bash
python3 song_release_check.py --list-presets
```

## More examples

JSON output, useful if you want to script around the result:

```bash
python3 song_release_check.py --preset streaming --json my-song.wav
```

Use a custom preset file:

```bash
python3 song_release_check.py --presets examples/custom-preset.json --preset streaming-hot my-song.wav
```

Check a folder of mixes for the live show:

```bash
python3 song_release_check.py --preset live-show -r ./submissions
```

## How it works

1. `ffprobe` reads the container, codec, sample rate, bit depth or bitrate, channels, duration, and file size.
2. `ffmpeg` runs one measuring pass with `ebur128=peak=true` (integrated LUFS and true peak), `volumedetect` (a clipping hint from max volume), and `silencedetect` (leading and trailing silence). If the ebur128 summary is missing, the script falls back to `loudnorm=print_format=json`.
3. The script compares those measurements to the selected preset and prints PASS, WARN, or FAIL for each check.

Measuring loudness means decoding the whole file, so a long song can take a few seconds.

## Tests

The unit tests include a few end-to-end runs against short **synthetic** tones generated with ffmpeg (a sine near -14 LUFS, a file longer than 7 minutes, and a full-scale tone). No real songs are in this repository.

```bash
python3 tests/test_song_release_check.py
```

## License

[MIT](LICENSE) © 2026 Danny Reese

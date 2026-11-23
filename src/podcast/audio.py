"""Stage 5b: add intro/outro music (and leading/trailing silence) to a built episode before it is uploaded (ffmpeg).

The upload id is the SHA-256 of the audio file, so stitching is a one-way step: it runs once per episode folder, the
result is kept (a failed upload resumes with the very same file) and an episode that was already published is never
touched again (a new file would be published as a second episode). The NotebookLM audio is kept as ``voice.<ext>``.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

from .config import MusicConfig
from .publish import AUDIO_NAMES, PublishError, find_audio

log = logging.getLogger(__name__)

VOICE_STEM = "voice"
OUTPUT_NAME = "episode.m4a"
SAMPLE_RATE = 44100


def _tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise PublishError(f"intro/outro music is configured but {name} is not installed (e.g. apt install ffmpeg)")
    return path


def probe_duration(path: Path) -> float:
    out = subprocess.run([_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                          str(path)], capture_output=True, text=True, check=True).stdout.strip()
    return float(out)


def _find_voice(directory: Path) -> Path | None:
    found = sorted(directory.glob(f"{VOICE_STEM}.*"))
    return found[0] if found else None


def _filter_graph(gains_db: list[float], fades: list[float], lead: float = 0, tail: float = 0) -> str:
    """Bring every input to the same format, apply its own volume change, join them (crossfading if asked), then pad
    the whole with ``lead``/``tail`` seconds of silence (outside the music, or around the voices without music)."""
    parts = []
    n_inputs = len(gains_db)
    for i, gain_db in enumerate(gains_db):
        gain = f",volume={gain_db:g}dB" if gain_db else ""
        parts.append(f"[{i}:a]aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo{gain}[a{i}]")
    current = "a0"
    for i in range(1, n_inputs):
        fade = fades[i - 1]
        join = (f"[{current}][a{i}]acrossfade=d={fade:.3f}:c1=tri:c2=tri" if fade > 0
                else f"[{current}][a{i}]concat=n=2:v=0:a=1")
        current = f"j{i}"
        parts.append(f"{join}[{current}]")
    pad = []
    if lead > 0:
        pad.append(f"adelay={round(lead * 1000)}:all=1")
    if tail > 0:
        pad.append(f"apad=pad_dur={tail:.3f}")
    return ";".join(parts) + f";[{current}]{','.join(pad) or 'anull'}[out]"


def stitch(inputs: list[Path], voice_index: int, output: Path, music: MusicConfig,
           excerpt: float | None = None) -> None:
    """Join the inputs into ``output``. With ``excerpt``, the voice is cut to its first and last ``excerpt`` seconds
    (a quick preview of the music settings; never used for publishing)."""
    # (input options, path, duration, is_voice, gain): music before the voice is the intro, after it the outro
    gain = lambda i: 0.0 if i == voice_index else music.intro_gain_db if i < voice_index else music.outro_gain_db  # noqa: E731
    parts = [([], p, probe_duration(p), i == voice_index, gain(i)) for i, p in enumerate(inputs)]
    voice_len = parts[voice_index][2]
    if excerpt and voice_len > 2 * excerpt:
        voice = inputs[voice_index]
        parts[voice_index:voice_index + 1] = [
            (["-t", f"{excerpt:.3f}"], voice, excerpt, True, 0.0),
            (["-ss", f"{voice_len - excerpt:.3f}"], voice, excerpt, True, 0.0)]
    # acrossfade fails when an input is shorter than the fade: keep the fade within half of the shorter neighbour;
    # the cut between the two voice excerpts is never crossfaded
    fades = [0.0 if a[3] and b[3] else max(0.0, min(music.crossfade_seconds, a[2] / 2, b[2] / 2))
             for a, b in zip(parts, parts[1:])]
    cmd = [_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    for opts, p, *_ in parts:
        cmd += [*opts, "-i", str(p)]
    cmd += ["-filter_complex", _filter_graph([part[4] for part in parts], fades,
                                                music.intro_silence_seconds, music.outro_silence_seconds), "-map", "[out]",
            "-c:a", "aac", "-b:a", music.bitrate, "-ar", str(SAMPLE_RATE),
            # deterministic output, so a re-run after a crash gives the same bytes (same upload id)
            "-map_metadata", "-1", "-fflags", "+bitexact", "-flags:a", "+bitexact",
            "-movflags", "+faststart", "-f", "mp4", str(output)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        output.unlink(missing_ok=True)
        raise PublishError(f"ffmpeg could not add the intro/outro music: {r.stderr.strip()[-500:]}")


def _check_music_files(music: MusicConfig) -> tuple[Path | None, Path | None]:
    intro, outro = music.intro_path(), music.outro_path()
    for p in (intro, outro):
        if p and not p.is_file():
            raise PublishError(f"music file not found: {p}")
    return intro, outro


def source_audio(path: Path) -> Path:
    """The voice-only audio for ``path``: the file itself, or for an episode folder its original NotebookLM audio."""
    if path.is_dir():
        return _find_voice(path) or find_audio(path)
    if not path.is_file():
        raise PublishError(f"no such file or folder: {path}")
    return path


def render(voice: Path, output: Path, music: MusicConfig, excerpt: float | None = None) -> float:
    """Write ``voice`` with the configured music/silence to ``output`` (.m4a) without touching anything else
    (for trying settings by ear). ``excerpt`` keeps only the first and last seconds of the voice.
    Returns the duration in seconds."""
    if output.resolve() == voice.resolve():
        raise PublishError("the output would overwrite the input audio")
    if output.name in AUDIO_NAMES:
        raise PublishError(f"refusing to write {output.name}: that name is reserved for the audio that gets published")
    if output.suffix.lower() != ".m4a":
        raise PublishError("the output is AAC in an MPEG-4 container; give it an .m4a name")
    intro, outro = _check_music_files(music)
    inputs = [p for p in (intro, voice, outro) if p]
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(f".{output.name}.tmp")
    stitch(inputs, inputs.index(voice), tmp, music, excerpt)
    os.replace(tmp, output)
    return probe_duration(output)


def add_music(directory: Path, music: MusicConfig) -> bool:
    """Prepend/append the configured music to ``directory``'s episode audio. Returns True if a new file was made.

    Idempotent: does nothing without music, for a folder already published, or when the music is already in.
    """
    if not music.enabled:
        return False
    if (directory / "published.json").exists():
        log.info("%s is already published; leaving its audio unchanged", directory)
        return False
    voice = _find_voice(directory)
    if voice and (directory / OUTPUT_NAME).is_file():
        return False  # stitched earlier (maybe before a failed upload): keep the same file so the upload resumes
    intro, outro = _check_music_files(music)
    if voice is None:
        original = find_audio(directory)
        voice = original.with_name(VOICE_STEM + original.suffix)
        original.rename(voice)
    inputs = [p for p in (intro, voice, outro) if p]
    tmp = directory / f".{OUTPUT_NAME}.tmp"
    stitch(inputs, inputs.index(voice), tmp, music)
    os.replace(tmp, directory / OUTPUT_NAME)

    meta_path = directory / "episode.json"
    if meta_path.is_file():  # the feed's <itunes:duration> must include the music
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["duration_seconds"] = round(probe_duration(directory / OUTPUT_NAME), 2)
        meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    log.info("added music to %s (intro: %s, outro: %s, silence: %gs/%gs)", directory, intro and intro.name,
             outro and outro.name, music.intro_silence_seconds, music.outro_silence_seconds)
    return True

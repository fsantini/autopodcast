import json
import shutil
import subprocess

import pytest

from podcast import audio
from podcast.audio import add_music, probe_duration
from podcast.config import MusicConfig
from podcast.pipeline import publish_dir
from podcast.publish import PublishError
from podcast.state import State

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")


def tone(path, seconds, freq=440, rate=22050, channels=1, codec=None):
    """A short sine tone in a deliberately different format than the output (rate, channels, codec)."""
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi",
           "-i", f"sine=frequency={freq}:sample_rate={rate}:duration={seconds}", "-ac", str(channels)]
    if codec:
        cmd += ["-c:a", codec]
    subprocess.run(cmd + [str(path)], check=True)
    return path


@pytest.fixture
def episode(tmp_path):
    d = tmp_path / "ep"
    d.mkdir()
    tone(d / "episode.m4a", 3.0, rate=24000, channels=1, codec="aac")
    (d / "episode.json").write_text(json.dumps({"title": "T", "duration_seconds": 3.0}))
    return d


@pytest.fixture
def music(tmp_path):
    return {"intro": tone(tmp_path / "intro.mp3", 1.0, freq=660, rate=44100, channels=2),
            "outro": tone(tmp_path / "outro.wav", 0.5, freq=880, rate=48000)}


def test_no_music_configured_is_a_noop(episode):
    before = (episode / "episode.m4a").read_bytes()
    assert add_music(episode, MusicConfig()) is False
    assert (episode / "episode.m4a").read_bytes() == before
    assert not list(episode.glob("voice.*"))


def test_intro_and_outro_are_stitched_and_duration_updated(episode, music):
    assert add_music(episode, MusicConfig(intro=music["intro"], outro=music["outro"])) is True
    out = episode / "episode.m4a"
    assert out.read_bytes()[4:8] == b"ftyp"  # upload.php sniffs this to accept the file as m4a
    assert probe_duration(out) == pytest.approx(4.5, abs=0.15)
    assert probe_duration(episode / "voice.m4a") == pytest.approx(3.0, abs=0.1)  # original kept
    assert json.loads((episode / "episode.json").read_text())["duration_seconds"] == pytest.approx(4.5, abs=0.15)
    assert not list(episode.glob(".*tmp"))


def test_intro_only_with_crossfade(episode, music):
    add_music(episode, MusicConfig(intro=music["intro"], crossfade_seconds=0.4))
    assert probe_duration(episode / "episode.m4a") == pytest.approx(3.6, abs=0.15)


def test_crossfade_longer_than_the_music_is_clamped(episode, music):
    add_music(episode, MusicConfig(outro=music["outro"], crossfade_seconds=10))
    assert probe_duration(episode / "episode.m4a") == pytest.approx(3.25, abs=0.15)


def test_silence_goes_outside_the_music(episode, music):
    add_music(episode, MusicConfig(intro=music["intro"], outro=music["outro"],
                                   intro_silence_seconds=1.0, outro_silence_seconds=2.0))
    out = episode / "episode.m4a"
    assert probe_duration(out) == pytest.approx(7.5, abs=0.15)
    assert _max_volume(out, 0, 0.9) < -60  # silent before the intro
    assert _max_volume(out, 1.1, 1.8) > -30  # intro starts after the silence
    assert _max_volume(out, 5.6, 7.4) < -60  # silent after the outro


def test_silence_without_music_pads_the_voices(episode):
    assert MusicConfig(outro_silence_seconds=2).enabled
    assert add_music(episode, MusicConfig(intro_silence_seconds=0.5, outro_silence_seconds=2)) is True
    out = episode / "episode.m4a"
    assert probe_duration(out) == pytest.approx(5.5, abs=0.15)
    assert _max_volume(out, 0, 0.4) < -60 and _max_volume(out, 0.6, 3.4) > -30 and _max_volume(out, 3.6, 5.4) < -60


def _max_volume(path, start, end):
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-ss", str(start), "-to", str(end), "-i", str(path),
                        "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True, check=True)
    line = next(l for l in r.stderr.splitlines() if "max_volume" in l)
    return float(line.split("max_volume:")[1].split("dB")[0])


def test_second_call_keeps_the_same_file(episode, music):
    cfg = MusicConfig(intro=music["intro"])
    add_music(episode, cfg)
    first = (episode / "episode.m4a").read_bytes()
    assert add_music(episode, cfg) is False  # an interrupted upload must resume with identical bytes
    assert (episode / "episode.m4a").read_bytes() == first


def test_restitching_after_a_crash_gives_identical_bytes(episode, music):
    cfg = MusicConfig(intro=music["intro"])
    add_music(episode, cfg)
    first = (episode / "episode.m4a").read_bytes()
    (episode / "episode.m4a").unlink()  # crash after the original was renamed, before the output was in place
    assert add_music(episode, cfg) is True
    assert (episode / "episode.m4a").read_bytes() == first


def test_published_folder_is_never_touched(episode, music):
    (episode / "published.json").write_text("{}")
    before = (episode / "episode.m4a").read_bytes()
    assert add_music(episode, MusicConfig(intro=music["intro"])) is False
    assert (episode / "episode.m4a").read_bytes() == before


def test_missing_music_file_fails_before_touching_the_audio(episode, tmp_path):
    with pytest.raises(PublishError, match="not found"):
        add_music(episode, MusicConfig(intro=tmp_path / "nope.mp3"))
    assert (episode / "episode.m4a").is_file() and not list(episode.glob("voice.*"))


def test_missing_ffmpeg_is_a_clear_error(episode, music, monkeypatch):
    monkeypatch.setattr(audio.shutil, "which", lambda name: None)
    with pytest.raises(PublishError, match="ffmpeg"):
        add_music(episode, MusicConfig(intro=music["intro"]))


def test_relative_music_paths_are_taken_relative_to_the_data_dir(tmp_path):
    from podcast.config import load_config
    (tmp_path / "config.yaml").write_text("music: {intro: music/intro.mp3, outro: /abs/outro.mp3}\n"
                                          "topics: [{name: T, keywords: [x]}]\n")
    cfg = load_config(tmp_path)
    assert cfg.music.intro_path() == tmp_path / "music" / "intro.mp3"
    assert str(cfg.music.outro_path()) == "/abs/outro.mp3"


def test_publish_dir_skips_music_for_episodes_published_in_the_state(episode, music, tmp_path, monkeypatch):
    from types import SimpleNamespace
    cfg = SimpleNamespace(site=None, music=MusicConfig(intro=music["intro"]), summary_footer="")

    state = State(tmp_path / "state.db")
    state.record_episode("r1", "T", episode.resolve(), "published")
    monkeypatch.setattr("podcast.pipeline.publish_episode", lambda site, d, metadata=None: {"status": "exists"})
    before = (episode / "episode.m4a").read_bytes()
    publish_dir(cfg, state, episode)
    assert (episode / "episode.m4a").read_bytes() == before

    state.record_episode("r1", "T", episode.resolve(), "built")
    publish_dir(cfg, state, episode)
    assert (episode / "voice.m4a").is_file()


def _cli_config(tmp_path, music_yaml=""):
    """A data dir with a minimal config.yaml; returns it for --data-dir."""
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "config.yaml").write_text(f"{music_yaml}topics: [{{name: T, keywords: [x]}}]\n")
    return str(data)


def test_music_command_uses_config_and_overrides(episode, music, tmp_path, capsys):
    from podcast.cli import main
    cfg = _cli_config(tmp_path, f"music: {{intro: {music['intro']}, outro_silence_seconds: 2}}\n")
    before = (episode / "episode.m4a").read_bytes()
    assert main(["--data-dir", cfg, "music", str(episode / "episode.m4a")]) == 0
    default_out = tmp_path / "data" / "music_test.m4a"
    assert probe_duration(default_out) == pytest.approx(6.0, abs=0.15)  # 1 intro + 3 voice + 2 silence
    out = tmp_path / "try.m4a"
    assert main(["--data-dir", cfg, "music", str(episode), "-o", str(out), "--intro", "none",
                 "--outro", str(music["outro"]), "--outro-silence", "0"]) == 0
    assert probe_duration(out) == pytest.approx(3.5, abs=0.15)
    assert (episode / "episode.m4a").read_bytes() == before and not list(episode.glob("voice.*"))
    assert "try.m4a" in capsys.readouterr().out


def test_music_command_prefers_the_original_voice_in_an_episode_folder(episode, music, tmp_path):
    from podcast.cli import main
    add_music(episode, MusicConfig(intro=music["intro"]))  # episode.m4a now has music; voice.m4a is the original
    out = tmp_path / "try.m4a"
    assert main(["--data-dir", _cli_config(tmp_path), "music", str(episode), "-o", str(out),
                 "--outro-silence", "1"]) == 0
    assert probe_duration(out) == pytest.approx(4.0, abs=0.15)


@pytest.mark.parametrize("name", ["episode.m4a", "episode.mp3", "x.mp3", "same-as-input"])
def test_music_command_refuses_dangerous_outputs(episode, tmp_path, name):
    from podcast.cli import main
    target = episode / ("episode.m4a" if name == "same-as-input" else name)
    before = (episode / "episode.m4a").read_bytes()
    assert main(["--data-dir", _cli_config(tmp_path), "music", str(episode / "episode.m4a"), "-o", str(target)]) == 1
    assert (episode / "episode.m4a").read_bytes() == before


def test_short_preview_keeps_both_ends_of_the_voice(tmp_path, music):
    from podcast.audio import render
    voice = tone(tmp_path / "voice.m4a", 5.0, codec="aac")
    out = tmp_path / "short.m4a"
    cfg = MusicConfig(intro=music["intro"], outro=music["outro"], outro_silence_seconds=1, crossfade_seconds=0.2)
    render(voice, out, cfg, excerpt=1.5)
    # intro 1 + voice 1.5 + 1.5 + outro 0.5 - two crossfades with the music (0.2 each, none at the cut) + silence 1
    assert probe_duration(out) == pytest.approx(5.1, abs=0.15)
    assert probe_duration(voice) == pytest.approx(5.0, abs=0.1)


def test_short_preview_of_a_short_voice_uses_all_of_it(tmp_path, music):
    from podcast.audio import render
    voice = tone(tmp_path / "voice.m4a", 2.0, codec="aac")
    render(voice, tmp_path / "short.m4a", MusicConfig(intro=music["intro"]), excerpt=1.5)
    assert probe_duration(tmp_path / "short.m4a") == pytest.approx(3.0, abs=0.15)


def test_music_command_short_option(episode, tmp_path, monkeypatch):
    from podcast import cli
    monkeypatch.setattr(cli, "SHORT_EXCERPT", 1.0)
    out = tmp_path / "s.m4a"
    assert cli.main(["--data-dir", _cli_config(tmp_path), "music", str(episode), "-o", str(out), "--short"]) == 0
    assert probe_duration(out) == pytest.approx(2.0, abs=0.15)


def test_intro_and_outro_gains_are_separate(tmp_path, music):
    from podcast.audio import render
    voice = tone(tmp_path / "voice.m4a", 1.0, codec="aac")
    out = tmp_path / "g.m4a"
    render(voice, out, MusicConfig(intro=music["intro"], outro=music["outro"], intro_gain_db=-20, outro_gain_db=0))
    intro, voice_part, outro = _max_volume(out, 0.1, 0.9), _max_volume(out, 1.1, 1.9), _max_volume(out, 2.1, 2.4)
    assert intro == pytest.approx(voice_part - 20, abs=1.5)  # the tones have equal level before the gain
    assert outro == pytest.approx(voice_part, abs=1.5)


def test_old_shared_gain_option_is_rejected():
    with pytest.raises(ValueError, match="intro_gain_db"):
        MusicConfig(gain_db=-6)


def test_music_command_gain_options(tmp_path, music, capsys):
    from podcast.cli import main
    voice = tone(tmp_path / "voice.m4a", 1.0, codec="aac")
    out = tmp_path / "g.m4a"
    assert main(["--data-dir", _cli_config(tmp_path), "music", str(voice), "-o", str(out), "--intro", str(music["intro"]),
                 "--outro", str(music["outro"]), "--intro-gain-db", "0", "--outro-gain-db", "-20"]) == 0
    assert _max_volume(out, 2.1, 2.4) == pytest.approx(_max_volume(out, 1.1, 1.9) - 20, abs=1.5)
    assert "gain=0/-20dB" in capsys.readouterr().out

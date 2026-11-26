from __future__ import annotations

import argparse
import logging
import os
import sys
import uuid

from .audio import render, source_audio
from .config import ConfigError, MusicConfig, load_config
from pathlib import Path

from .pipeline import publish_dir, run_topic
from .publish import PublishError
from .state import State


def _print_table(papers, chosen_keys):
    for p in sorted(papers, key=lambda p: p.screening.score if p.screening else -1, reverse=True):
        s = p.screening
        mark = "*" if p.key in chosen_keys else " "
        sc = s.summary() if s else "unscreened".ljust(33)
        print(f"{mark} {sc} {p.license or '?':<10} {p.title[:70]}")


def _publish_one(cfg, state, directory: Path) -> bool:
    log = logging.getLogger("podcast")
    try:
        result = publish_dir(cfg, state, directory)
    except (PublishError, OSError, RuntimeError) as e:
        log.error("publishing %s failed: %s", directory, e)
        return False
    print(f"  PUBLISHED ({result.get('status')}): {result.get('page_url')}")
    return True


def _publish_command(cfg, state, args) -> int:
    if args.dirs:
        targets = [d.resolve() for d in args.dirs]
    else:
        targets = [d for _run, topic, d in state.pending_episodes() if args.topic in (None, topic)]
        if not targets:
            print("Nothing to publish: no built episodes are waiting.")
            return 0
    ok = [_publish_one(cfg, state, d) for d in targets]
    return 0 if all(ok) else 1


SHORT_EXCERPT = 30.0  # seconds of voice kept at each end by `podcast music --short`


def _music_command(cfg, args) -> int:
    """Stitch music onto one audio file with config.yaml's settings, overridden by the command-line options."""
    over = {k: v for k, v in {
        "intro": args.intro, "outro": args.outro, "intro_gain_db": args.intro_gain_db,
        "outro_gain_db": args.outro_gain_db, "crossfade_seconds": args.crossfade,
        "intro_silence_seconds": args.intro_silence, "outro_silence_seconds": args.outro_silence,
        "bitrate": args.bitrate}.items() if v is not None}
    for k in ("intro", "outro"):
        if k in over:  # a path typed on the command line is relative to the current folder
            over[k] = None if over[k].lower() in ("none", "off") else Path(over[k]).resolve()
    music = MusicConfig.model_validate(cfg.music.model_dump() | over)
    output = args.output or cfg.data_dir / "music_test.m4a"
    try:
        voice = source_audio(args.input)
        duration = render(voice, output, music, SHORT_EXCERPT if args.short else None)
    except (PublishError, OSError) as e:
        logging.getLogger("podcast").error("%s", e)
        return 1
    print(f"input:    {voice}")
    print(f"settings: intro={music.intro} outro={music.outro} gain={music.intro_gain_db:g}/{music.outro_gain_db:g}dB "
          f"crossfade={music.crossfade_seconds:g}s silence={music.intro_silence_seconds:g}s/"
          f"{music.outro_silence_seconds:g}s bitrate={music.bitrate}")
    print(f"output:   {output.resolve()} ({duration:.2f}s{', short preview' if args.short else ''})")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="podcast")
    ap.add_argument("-d", "--data-dir", default=None, type=Path,
                    help="the podcast's folder: config.yaml, secrets.yaml/.env, music, state and episodes "
                         "(relative to the current folder; default: data/ in the project)")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("screen", help="discover + screen papers (stages 1-2), no side effects beyond state db")
    s.add_argument("--topic", default=None, help="topic name (default: all)")
    s.add_argument("--no-state", action="store_true", help="do not record results (dry run)")
    f = sub.add_parser("fetch", help="stages 1-3: discover, screen, download PDFs of the top papers")
    f.add_argument("--topic", default=None)
    f.add_argument("--no-state", action="store_true")
    r = sub.add_parser("run", help="full pipeline (stages 1-4): discover, screen, download, build the episode")
    r.add_argument("--topic", default=None)
    r.add_argument("--until", choices=["screen", "fetch", "build"], default="build")
    r.add_argument("--no-state", action="store_true")
    r.add_argument("--publish", action="store_true", help="upload each built episode to the site right away")
    pb = sub.add_parser("publish", help="upload built episodes to the site (default: all that are not published yet)")
    pb.add_argument("dirs", nargs="*", type=Path, help="episode folders (containing episode.json); default: pending ones")
    pb.add_argument("--topic", default=None, help="only pending episodes of this topic")
    m = sub.add_parser("music", help="try intro/outro settings: stitch music onto an audio file (writes only --output)",
                       description="Defaults come from the music: section of config.yaml; options override them. "
                                   "Nothing is published and the input is never changed.")
    m.add_argument("input", type=Path, help="an audio file, or an episode folder (its original NotebookLM audio)")
    m.add_argument("-o", "--output", type=Path, default=None, help="output .m4a (default: <data_dir>/music_test.m4a)")
    m.add_argument("--intro", help="intro file (relative to the current folder), or 'none'")
    m.add_argument("--outro", help="outro file (relative to the current folder), or 'none'")
    m.add_argument("--intro-gain-db", type=float, help="volume change of the intro")
    m.add_argument("--outro-gain-db", type=float, help="volume change of the outro")
    m.add_argument("--crossfade", type=float, help="overlap between music and voices, seconds")
    m.add_argument("--intro-silence", type=float, help="silence at the start, seconds")
    m.add_argument("--outro-silence", type=float, help="silence at the end, seconds")
    m.add_argument("--bitrate", help="AAC bitrate, e.g. 128k")
    m.add_argument("--short", action="store_true",
                   help=f"quick preview: only the first and last {SHORT_EXCERPT:g} s of the voice between the music")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    try:
        cfg = load_config(args.data_dir)
    except (ConfigError, ValueError) as e:  # pydantic's ValidationError is a ValueError
        sys.exit(f"configuration error: {e}")
    logging.getLogger("podcast").info("data dir: %s; NotebookLM login: %s", cfg.data_dir,
                                      os.environ.get("NOTEBOOKLM_HOME") or "~/.notebooklm")
    if args.cmd == "music":
        return _music_command(cfg, args)
    topics = [t for t in cfg.topics if args.topic in (None, t.name)]
    if not topics:
        sys.exit(f"no such topic: {args.topic}")
    state = State(cfg.data_dir / "state.db" if not getattr(args, "no_state", False) else ":memory:")
    if args.cmd == "publish":
        return _publish_command(cfg, state, args)
    until = getattr(args, "until", None) or {"screen": "screen", "fetch": "fetch"}[args.cmd]
    failures = 0
    built: list[Path] = []
    for t in topics:
        print(f"\n=== {t.name} ===")
        try:
            screened, chosen, episode = run_topic(cfg, t, state, uuid.uuid4().hex[:8], until)
        except Exception as e:  # one failing topic must not stop the others
            logging.getLogger("podcast").exception("topic %r failed: %s", t.name, e)
            failures += 1
            continue
        _print_table(screened, {p.key for p in chosen})
        if chosen:
            print(f"\n  Selected for the podcast ({len(chosen)}):")
            for i, p in enumerate(chosen, 1):
                print(f"  {i}. {p.title}\n     {p.screening.summary().strip()} (score {p.screening.score:.2f})\n     PDF: {p.pdf_path}")
        if episode:
            print(f"\n  EPISODE: {episode.title}\n  audio:   {episode.audio_path} ({episode.duration_seconds}s)\n  {episode.summary}")
            built.append(Path(episode.audio_path).parent.resolve())
    if getattr(args, "publish", False):
        # this run's episodes plus any left over from earlier failed uploads (a failed upload stays 'built')
        pending = [d for _run, topic, d in state.pending_episodes() if args.topic in (None, topic)]
        targets = list(dict.fromkeys(built + pending))
        if targets:
            print("\n=== publishing ===")
        failures += sum(not _publish_one(cfg, state, d) for d in targets)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

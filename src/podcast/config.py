from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field, model_validator

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = ROOT / "data"  # used when no --data-dir is given (the cron setup relies on it)
CONFIG_NAME, SECRETS_NAME, DOTENV_NAME = "config.yaml", "secrets.yaml", ".env"
NOTEBOOKLM_DIR = "notebooklm"  # optional login folder in the data dir (else the library's ~/.notebooklm)

log = logging.getLogger(__name__)


class ConfigError(RuntimeError):
    """The data dir, config.yaml or secrets.yaml is missing or invalid."""


class PodcastOptions(BaseModel):
    format: str = "deep_dive"  # deep_dive | brief | critique | debate
    length: str = "default"  # short | default | long
    language: str = "en"
    instructions: str = ""


class AiScreening(BaseModel):
    """An extra question the decision model answers about every paper of a topic (beyond keyword relevance)."""

    prompt: str
    # level descriptions from lowest to highest (>= 2), rescaled to 0-10 like relevance and quality;
    # the default is a plain no/yes question
    levels: list[str] = Field(default_factory=lambda: ["no", "yes"], min_length=2)
    acceptance: float = Field(5, ge=0, le=10)  # minimum on the 0-10 scale; with no/yes, 5 means "at least halfway to yes"


class Topic(BaseModel):
    name: str
    keywords: list[str]  # any keyword may match; all words of a keyword must occur (any order), "quoted" = exact phrase
    exclude: list[str] = Field(default_factory=list)
    ai_screening: AiScreening | None = None  # optional extra graded check (default no/yes) by the decision model
    podcast: PodcastOptions = Field(default_factory=PodcastOptions)


class ScreeningConfig(BaseModel):
    model: str = "~perplexity/pplx-decider-latest"
    min_relevance: float = 6.0  # 0-10
    min_quality: float = 5.0  # 0-10
    min_engaging: float = 0.5  # probability
    top_n: int = 6
    concurrency: int = 4
    allow_preprints: bool = True


class NotebookLMConfig(BaseModel):
    profile: str | None = None  # notebooklm-py auth profile (default: active profile)
    source_timeout: float = 300  # per-PDF processing wait, seconds
    generation_timeout: float = 1800  # audio generation wait, seconds
    generation_attempts: int = 2
    min_sources: int = 2  # an episode needs at least this many accepted papers
    delete_notebook: bool = True  # delete the notebook once audio + description are saved (also if the build fails)


class SiteConfig(BaseModel):
    upload_url: str | None = None  # https://.../upload.php ; SITE_UPLOAD_URL in .env is the fallback
    chunk_mb: float = 8  # upper bound for one request; the server's advertised limit can lower it
    timeout: float = 120
    retries: int = 4  # attempts per request for network errors / 429 / 5xx

    @property
    def chunk_bytes(self) -> int:
        return int(self.chunk_mb * 1024 * 1024)

    def resolved_url(self) -> str:
        return self.upload_url or require_env("SITE_UPLOAD_URL")


class MusicConfig(BaseModel):
    """Intro/outro music and leading/trailing silence added to each episode right before it is uploaded (ffmpeg)."""

    intro: Path | None = None  # in config.yaml relative to the data dir (load_config makes it absolute)
    outro: Path | None = None
    crossfade_seconds: float = Field(0, ge=0)  # 0 = play one after the other
    intro_silence_seconds: float = Field(0, ge=0)  # silence at the very start (before the intro, or the voices)
    outro_silence_seconds: float = Field(0, ge=0)  # silence at the very end (after the outro, or the voices)
    intro_gain_db: float = 0  # volume change of the intro only (e.g. -6 if it is much louder than the voices)
    outro_gain_db: float = 0  # volume change of the outro only
    bitrate: str = "128k"  # AAC bitrate of the stitched episode

    @model_validator(mode="before")
    @classmethod
    def _no_shared_gain(cls, data):
        if isinstance(data, dict) and "gain_db" in data:  # would otherwise be ignored silently
            raise ValueError("music.gain_db was split into intro_gain_db and outro_gain_db")
        return data

    @property
    def enabled(self) -> bool:
        return bool(self.intro or self.outro or self.intro_silence_seconds or self.outro_silence_seconds)

    def relative_to(self, base: Path) -> MusicConfig:
        """A copy whose relative music paths are taken relative to ``base``."""
        fix = lambda p: None if p is None else (p if p.is_absolute() else base / p)  # noqa: E731
        return self.model_copy(update={"intro": fix(self.intro), "outro": fix(self.outro)})

    def intro_path(self) -> Path | None:
        return self.intro

    def outro_path(self) -> Path | None:
        return self.outro


class Config(BaseModel):
    window_days: int = 7
    licenses: list[str] | None = None  # None = any open-access paper; else e.g. [cc0, cc-by]
    sources: list[str] = Field(default_factory=lambda: ["europepmc", "openalex", "arxiv", "biorxiv"])
    max_results_per_source: int = 300
    fuzzy_dedupe: bool = True  # also merge near-identical titles (preprint vs published) and skip works already seen
    carryover_days: int = 28  # screened papers wait this long for an episode when too few were found; 0 = drop them
    contact_email: str | None = None
    data_dir: Path = DEFAULT_DATA_DIR  # set by load_config to the folder config.yaml was read from
    screening: ScreeningConfig = Field(default_factory=ScreeningConfig)
    notebooklm: NotebookLMConfig = Field(default_factory=NotebookLMConfig)
    site: SiteConfig = Field(default_factory=SiteConfig)
    music: MusicConfig = Field(default_factory=MusicConfig)
    summary_footer: str = ""  # fixed text appended to every episode's AI summary when uploading (e.g. music credits)
    topics: list[Topic]


def resolve_data_dir(data_dir: Path | str | None = None) -> Path:
    """The podcast's data dir: as given (relative to the current folder), else the project's data/."""
    return Path(data_dir).expanduser().resolve() if data_dir else DEFAULT_DATA_DIR


def load_secrets(path: Path) -> dict[str, str]:
    """secrets.yaml: a flat mapping NAME: "value". Names are case-insensitive (stored upper case, like env vars)."""
    if not path.is_file():
        return {}
    if path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        log.warning("%s can be read by other users; restrict it with: chmod 600 %s", path, path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ConfigError(f"{path} is not valid YAML: {e}") from None
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must be a mapping of NAME: value")
    out = {}
    for key, value in raw.items():
        # YAML silently turns unquoted 0123 into 83, digits into ints and yes/on into booleans: refuse to guess
        if not isinstance(value, str):
            raise ConfigError(f"{path}: the value of {key} is not text; put it in quotes")
        out[str(key).upper()] = value
    return out


def load_config(data_dir: Path | str | None = None) -> Config:
    """Read ``<data dir>/config.yaml``. Secrets: secrets.yaml beats the environment, which beats .env.
    Relative paths in the config are relative to the data dir."""
    data_dir = resolve_data_dir(data_dir)
    path = data_dir / CONFIG_NAME
    if not path.is_file():
        raise ConfigError(f"no {CONFIG_NAME} in {data_dir}; copy config.example.yaml there "
                          f"(or pass the right --data-dir)")
    load_dotenv(data_dir / DOTENV_NAME)  # does not override variables already set in the environment
    os.environ.update(load_secrets(data_dir / SECRETS_NAME))
    # same convention as deploy/common.sh, so manual runs and cron use the same login; an explicit setting wins
    if not os.environ.get("NOTEBOOKLM_HOME") and (data_dir / NOTEBOOKLM_DIR).is_dir():
        os.environ["NOTEBOOKLM_HOME"] = str(data_dir / NOTEBOOKLM_DIR)
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if "data_dir" in raw:
        raise ConfigError(f"{path}: data_dir is no longer an option; the data dir is the folder that holds "
                          f"{CONFIG_NAME} (pass it with --data-dir)")
    cfg = Config.model_validate(raw | {"data_dir": data_dir})
    cfg.music = cfg.music.relative_to(data_dir)
    cfg.contact_email = cfg.contact_email or os.environ.get("CONTACT_EMAIL")
    return cfg


def require_env(name: str) -> str:
    val = os.environ.get(name)
    if not val:
        raise RuntimeError(f"Missing secret {name} (set it in secrets.yaml or .env in the data dir, "
                           f"or in the environment)")
    return val

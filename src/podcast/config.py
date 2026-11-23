from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field, model_validator

ROOT = Path(__file__).resolve().parents[2]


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

    intro: Path | None = None  # relative paths are resolved against the project root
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

    @staticmethod
    def _resolve(p: Path | None) -> Path | None:
        return None if p is None else (p if p.is_absolute() else ROOT / p)

    def intro_path(self) -> Path | None:
        return self._resolve(self.intro)

    def outro_path(self) -> Path | None:
        return self._resolve(self.outro)


class Config(BaseModel):
    window_days: int = 7
    licenses: list[str] | None = None  # None = any open-access paper; else e.g. [cc0, cc-by]
    sources: list[str] = Field(default_factory=lambda: ["europepmc", "openalex", "arxiv", "biorxiv"])
    max_results_per_source: int = 300
    fuzzy_dedupe: bool = True  # also merge near-identical titles (preprint vs published) and skip works already seen
    carryover_days: int = 28  # screened papers wait this long for an episode when too few were found; 0 = drop them
    contact_email: str | None = None
    data_dir: Path = ROOT / "data"
    screening: ScreeningConfig = Field(default_factory=ScreeningConfig)
    notebooklm: NotebookLMConfig = Field(default_factory=NotebookLMConfig)
    site: SiteConfig = Field(default_factory=SiteConfig)
    music: MusicConfig = Field(default_factory=MusicConfig)
    topics: list[Topic]


def load_config(path: Path | str | None = None) -> Config:
    load_dotenv(ROOT / ".env")
    path = Path(path) if path else ROOT / "config.yaml"
    cfg = Config.model_validate(yaml.safe_load(path.read_text()))
    cfg.contact_email = cfg.contact_email or os.environ.get("CONTACT_EMAIL")
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    return cfg


def require_env(name: str) -> str:
    val = os.environ.get(name)
    if not val:
        raise RuntimeError(f"Missing environment variable {name} (set it in .env)")
    return val

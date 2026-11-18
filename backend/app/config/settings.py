"""Application settings.

Values come from (lowest to highest priority): built-in defaults, backend/.env,
process environment variables, and runtime overrides saved by PATCH /api/settings
(DATA_DIR/settings.json, tunables only).
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from dotenv import dotenv_values

BACKEND_DIR = Path(__file__).resolve().parents[2]

# Tunables the UI may change at runtime (PATCH /api/settings).
TUNABLE_KEYS = (
    "similarity_threshold",
    "same_file_links",
    "same_file_threshold",
    "relevance_floor",
    "seed_chunks",
    "chunks_per_file",
    "auto_accept",
    "query_mode",
)


def _strip_comment(value: str | None) -> str:
    if value is None:
        return ""
    # .env.example uses trailing "# comment" annotations; drop them.
    if " #" in value:
        value = value.split(" #", 1)[0]
    return value.strip()


def _as_bool(value: str | bool) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    kb_dir: Path = BACKEND_DIR / "../knowledge_base"
    data_dir: Path = BACKEND_DIR / "../data"
    llm_provider: str = "openai"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_reasoning_effort: str = "high"
    # Effort for the simple steps (pulling names from the question, matching, entity/property/class checks).
    # Empty = use llm_reasoning_effort for everything.
    llm_reasoning_effort_light: str = "low"
    embedding_provider: str = "openai"
    embedding_base_url: str = "https://api.openai.com/v1"
    embedding_api_key: str = ""
    embedding_model: str = "text-embedding-3-small"
    vector_backend: str = "local"
    similarity_threshold: float = 0.55
    same_file_links: bool = False
    same_file_threshold: float = 0.75
    relevance_floor: float = 0.35
    seed_chunks: int = 3
    chunks_per_file: int = 5
    auto_accept: bool = True
    # hybrid = graph and text searched in parallel, one answer from both (default);
    # graph_first = the v1 flow (graph, then text only when the graph cannot answer).
    query_mode: str = "hybrid"
    # Optional tracing to a self-hosted Langfuse: on only when the three LANGFUSE_* values are set.
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = ""
    # Environment name (e.g. preprod, prod): the Langfuse environment and a tag on every trace.
    app_env: str = ""
    # Not from .env: test hooks.
    extra: dict = field(default_factory=dict)

    # ---- derived -------------------------------------------------------
    @property
    def offline(self) -> bool:
        return self.llm_provider == "offline"

    @property
    def tracing(self) -> bool:
        """Tracing is configured (keys and host set); never exposes the keys."""
        return bool(self.langfuse_public_key.strip() and self.langfuse_secret_key.strip() and self.langfuse_host.strip())

    @property
    def store_path(self) -> Path:
        return self.data_dir / "graph"

    @property
    def vector_path(self) -> Path:
        return self.data_dir / "vectors"

    @property
    def questions_path(self) -> Path:
        return self.data_dir / "questions"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def overrides_path(self) -> Path:
        return self.data_dir / "settings.json"

    def problems(self) -> list[str]:
        """Human-readable configuration problems (empty list = all good)."""
        out: list[str] = []
        if self.llm_provider not in {"openai", "offline"}:
            out.append(f"LLM_PROVIDER={self.llm_provider!r} is not supported (use openai or offline).")
        if self.llm_provider == "openai":
            if not self.llm_model:
                out.append("LLM_PROVIDER=openai but LLM_MODEL is empty: set it in backend/.env.")
            if not self.llm_api_key:
                out.append("LLM_PROVIDER=openai but LLM_API_KEY is empty: set it in backend/.env.")
            if not self.llm_base_url:
                out.append("LLM_PROVIDER=openai but LLM_BASE_URL is empty: set it in backend/.env.")
        if self.embedding_provider not in {"openai", "offline"}:
            out.append(f"EMBEDDING_PROVIDER={self.embedding_provider!r} is not supported (use openai or offline).")
        if self.embedding_provider == "openai":
            if not (self.embedding_api_key or self.llm_api_key):
                out.append("EMBEDDING_PROVIDER=openai but EMBEDDING_API_KEY is empty: set it in backend/.env.")
            if not self.embedding_model:
                out.append("EMBEDDING_PROVIDER=openai but EMBEDDING_MODEL is empty.")
        if self.vector_backend != "local":
            out.append(f"VECTOR_BACKEND={self.vector_backend!r} is not supported (use local).")
        return out

    # ---- runtime overrides --------------------------------------------
    def tunables(self) -> dict:
        return {k: getattr(self, k) for k in TUNABLE_KEYS}

    def public(self) -> dict:
        """Settings as returned by GET /api/settings (never includes keys)."""
        out = self.tunables()
        out.update(
            kb_dir=str(self.kb_dir),
            llm_provider=self.llm_provider,
            llm_model=self.llm_model,
            llm_base_url=self.llm_base_url,
            llm_reasoning_effort=self.llm_reasoning_effort,
            llm_reasoning_effort_light=self.llm_reasoning_effort_light,
            embedding_provider=self.embedding_provider,
            embedding_model=self.embedding_model,
            vector_backend=self.vector_backend,
            offline=self.offline,
            tracing=self.tracing,
            app_env=self.app_env,
            problems=self.problems(),
        )
        return out

    def apply(self, patch: dict, persist: bool = True) -> None:
        for key, value in patch.items():
            if key not in TUNABLE_KEYS:
                raise ValueError(f"Setting {key!r} cannot be changed at runtime")
            current = getattr(self, key)
            if isinstance(current, bool):
                value = _as_bool(value)
            elif isinstance(current, int):
                value = int(value)
            elif isinstance(current, float):
                value = float(value)
            if key == "query_mode" and value not in ("hybrid", "graph_first"):
                raise ValueError("query_mode must be 'hybrid' or 'graph_first'")
            setattr(self, key, value)
        if persist:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            self.overrides_path.write_text(json.dumps(self.tunables(), indent=2))

    def load_overrides(self) -> None:
        if self.overrides_path.exists():
            try:
                self.apply(json.loads(self.overrides_path.read_text()), persist=False)
            except (ValueError, json.JSONDecodeError):
                pass


def load_settings(env_file: Path | None = None, **overrides) -> Settings:
    """Build Settings from .env + environment (+ keyword overrides for tests)."""
    env_file = env_file or BACKEND_DIR / ".env"
    raw: dict[str, str] = {}
    if env_file.exists():
        raw.update({k: _strip_comment(v) for k, v in dotenv_values(env_file).items()})
    for f in fields(Settings):
        env_key = f.name.upper()
        if env_key in os.environ:
            raw[env_key] = _strip_comment(os.environ[env_key])

    s = Settings()
    for f in fields(Settings):
        if f.name == "extra":
            continue
        env_key = f.name.upper()
        if env_key not in raw:
            continue
        value = raw[env_key]
        default = getattr(s, f.name)
        if value == "" and not isinstance(default, str):
            continue  # empty numeric/bool/path -> keep the default
        if isinstance(default, Path):
            p = Path(value)
            value = p if p.is_absolute() else (BACKEND_DIR / p)
        elif isinstance(default, bool):
            value = _as_bool(value)
        elif isinstance(default, int):
            value = int(value)
        elif isinstance(default, float):
            value = float(value)
        setattr(s, f.name, value)
    for key, value in overrides.items():
        setattr(s, key, value)
    s.kb_dir = Path(s.kb_dir).resolve()
    s.data_dir = Path(s.data_dir).resolve()
    s.load_overrides()
    return s


__all__ = ["Settings", "load_settings", "TUNABLE_KEYS", "asdict"]

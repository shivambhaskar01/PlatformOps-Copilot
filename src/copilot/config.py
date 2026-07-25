"""Configuration loading.

Settings come from ``config/settings.yaml`` with a small set of environment
overrides so the same artifact runs on a laptop, in CI and in a container
without editing YAML.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

_ENV_OVERRIDES: dict[str, str] = {
    "OLLAMA_BASE_URL": "llm.base_url",
    "COPILOT_LLM_MODEL": "llm.model",
    "COPILOT_LLM_PROVIDER": "llm.provider",
    "COPILOT_EMBED_MODEL": "embeddings.ollama_model",
    "COPILOT_EMBED_PROVIDER": "embeddings.provider",
    "COPILOT_VECTOR_PROVIDER": "vector_store.provider",
    "COPILOT_RERANK_PROVIDER": "rerank.provider",
    "COPILOT_DATA_DIR": "_data_dir",
}


def project_root() -> Path:
    """Locate the repository root by walking up until ``config/settings.yaml``."""
    env = os.environ.get("COPILOT_HOME")
    if env:
        return Path(env).resolve()
    here = Path(__file__).resolve()
    for candidate in (here, *here.parents):
        if (candidate / "config" / "settings.yaml").is_file():
            return candidate
    # Installed as a wheel without the config tree: fall back to CWD.
    return Path.cwd()


@dataclass
class Settings:
    """Dotted-path view over the merged configuration tree."""

    data: dict[str, Any] = field(default_factory=dict)
    root: Path = field(default_factory=project_root)

    def get(self, path: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def require(self, path: str) -> Any:
        value = self.get(path, _MISSING)
        if value is _MISSING:
            raise KeyError(f"missing required setting: {path}")
        return value

    def path(self, dotted: str, default: str | None = None) -> Path:
        """Resolve a configured relative path against the project root."""
        raw = self.get(dotted, default)
        if raw is None:
            raise KeyError(f"missing required path setting: {dotted}")
        p = Path(str(raw))
        return p if p.is_absolute() else (self.root / p)

    # Convenience accessors used across the codebase -----------------------
    @property
    def corpus_roots(self) -> list[Path]:
        roots = self.get("corpus.roots", []) or []
        return [self.root / r if not Path(r).is_absolute() else Path(r) for r in roots]

    @property
    def simulate_override(self) -> bool | None:
        """Explicit COPILOT_SIMULATE setting, or None to let adapters probe binaries."""
        raw = os.environ.get("COPILOT_SIMULATE")
        if raw is None or raw.strip() == "":
            return None
        return raw.strip().lower() in {"1", "true", "yes", "on"}


_MISSING = object()


def _set_dotted(tree: dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    node = tree
    for part in parts[:-1]:
        node = node.setdefault(part, {})
        if not isinstance(node, dict):  # pragma: no cover - defensive
            return
    node[parts[-1]] = value


def _apply_env_overrides(tree: dict[str, Any]) -> None:
    for env_key, dotted in _ENV_OVERRIDES.items():
        raw = os.environ.get(env_key)
        if raw is None or raw == "" or dotted.startswith("_"):
            continue
        _set_dotted(tree, dotted, raw)

    data_dir = os.environ.get("COPILOT_DATA_DIR")
    if data_dir:
        base = Path(data_dir)
        _set_dotted(tree, "vector_store.path", str(base / "vectors"))
        _set_dotted(tree, "keyword_index.path", str(base / "index" / "bm25.json"))
        _set_dotted(tree, "audit.path", str(base / "audit" / "audit.jsonl"))


def load_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"configuration file not found: {path}")
    with path.open("r", encoding="utf-8") as fh:
        loaded = yaml.safe_load(fh) or {}
    if not isinstance(loaded, dict):
        raise ValueError(f"expected a mapping at the top level of {path}")
    return loaded


@lru_cache(maxsize=8)
def _load_settings_cached(root_str: str, settings_file: str) -> Settings:
    root = Path(root_str)
    tree = load_yaml(Path(settings_file))
    _apply_env_overrides(tree)
    return Settings(data=tree, root=root)


def load_settings(settings_file: str | Path | None = None) -> Settings:
    root = project_root()
    path = Path(settings_file) if settings_file else root / "config" / "settings.yaml"
    if not path.is_absolute():
        path = root / path
    return _load_settings_cached(str(root), str(path))


@lru_cache(maxsize=8)
def _load_policy_cached(policy_file: str) -> dict[str, Any]:
    return load_yaml(Path(policy_file))


def load_policy(policy_file: str | Path | None = None) -> dict[str, Any]:
    root = project_root()
    path = Path(policy_file) if policy_file else root / "config" / "policy.yaml"
    if not path.is_absolute():
        path = root / path
    return _load_policy_cached(str(path))


def reset_config_cache() -> None:
    """Drop cached YAML. Used by tests that mutate config on disk."""
    _load_settings_cached.cache_clear()
    _load_policy_cached.cache_clear()

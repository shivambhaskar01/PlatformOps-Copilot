"""Ollama client over stdlib HTTP.

Deliberately dependency-free: one POST to ``/api/generate`` with streaming off.
Inference stays on the operator's machine, which is the reason a local model is
used at all - runbooks and RCAs routinely contain customer names, internal
hostnames and account ids that must not leave the network.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

from copilot.config import Settings, load_settings
from copilot.logging_setup import get_logger

_LOG = get_logger(__name__)


class LLM(Protocol):
    name: str
    available: bool

    def generate(self, prompt: str, system: str = "", **options: Any) -> str: ...


@dataclass
class OllamaClient:
    base_url: str = "http://localhost:11434"
    model: str = "llama3.1:8b"
    temperature: float = 0.1
    num_ctx: int = 8192
    timeout: int = 120
    name: str = "ollama"

    def __post_init__(self) -> None:
        self.base_url = self.base_url.rstrip("/")
        self.name = f"ollama:{self.model}"

    # ------------------------------------------------------------------ probes
    def _get(self, path: str, timeout: float) -> dict[str, Any]:
        with urllib.request.urlopen(f"{self.base_url}{path}", timeout=timeout) as response:  # noqa: S310
            return json.loads(response.read().decode("utf-8"))

    @property
    def available(self) -> bool:
        try:
            self._get("/api/tags", 2.0)
            return True
        except (urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError):
            return False

    def list_models(self) -> list[str]:
        try:
            body = self._get("/api/tags", 5.0)
        except (urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError):
            return []
        return [str(m.get("name", "")) for m in body.get("models", []) if m.get("name")]

    def model_present(self) -> bool:
        models = self.list_models()
        if not models:
            return False
        wanted = self.model.split(":")[0]
        return any(m == self.model or m.split(":")[0] == wanted for m in models)

    # --------------------------------------------------------------- inference
    def generate(self, prompt: str, system: str = "", **options: Any) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": options.pop("temperature", self.temperature),
                "num_ctx": options.pop("num_ctx", self.num_ctx),
                **options,
            },
        }
        if system:
            payload["system"] = system
        request = urllib.request.Request(
            f"{self.base_url}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
            raise RuntimeError(f"ollama HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"ollama unreachable at {self.base_url}: {exc}") from exc
        return str(body.get("response", "")).strip()


class UnavailableLLM:
    """Placeholder used when no local model is reachable."""

    name = "extractive"
    available = False

    def generate(self, prompt: str, system: str = "", **options: Any) -> str:  # noqa: ARG002
        raise RuntimeError("no LLM backend available; the RAG pipeline uses its extractive generator")


def get_llm(settings: Settings | None = None, provider: str | None = None) -> LLM:
    settings = settings or load_settings()
    provider = (provider or settings.get("llm.provider", "auto")).lower()
    if provider == "extractive":
        return UnavailableLLM()

    client = OllamaClient(
        base_url=str(settings.get("llm.base_url", "http://localhost:11434")),
        model=str(settings.get("llm.model", "llama3.1:8b")),
        temperature=float(settings.get("llm.temperature", 0.1)),
        num_ctx=int(settings.get("llm.num_ctx", 8192)),
        timeout=int(settings.get("llm.timeout_seconds", 120)),
    )
    if not client.available:
        if provider == "ollama":
            _LOG.warning("llm.provider=ollama but %s is unreachable; answers will be extractive", client.base_url)
        return UnavailableLLM()
    if not client.model_present():
        _LOG.warning("ollama is up but model %s is not pulled (`ollama pull %s`)", client.model, client.model)
        return UnavailableLLM()
    _LOG.info("llm backend: %s", client.name)
    return client

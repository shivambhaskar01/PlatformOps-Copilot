"""Local LLM access (Ollama) and prompt templates."""

from copilot.llm.ollama_client import OllamaClient, get_llm
from copilot.llm.prompts import ANSWER_SYSTEM_PROMPT, build_answer_prompt

__all__ = ["ANSWER_SYSTEM_PROMPT", "OllamaClient", "build_answer_prompt", "get_llm"]

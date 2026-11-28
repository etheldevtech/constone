"""
Connection to the language model.

OllamaLLM talks to the local Ollama server. FakeLLM gives scripted answers so
the tests run without Ollama. The rest of the code only calls get_llm().
"""

from __future__ import annotations

import time
from typing import Callable

from backend import config


class LLMError(RuntimeError):
    """Ollama is not running, too slow, or the model is not pulled. The API answers 503."""


class OllamaLLM:
    def __init__(self, model: str | None = None, num_ctx: int = 8192,
                 timeout: float = 180, retries: int = 2):
        from ollama import Client      # imported here so the tests do not need Ollama
        self.name = model or config.OLLAMA_MODEL
        self.client = Client(host=config.OLLAMA_HOST, timeout=timeout)
        self.num_ctx = num_ctx
        self.retries = retries
        self.calls = 0

    def generate(self, system: str, prompt: str, temperature: float = 0.1) -> str:
        error: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                resp = self.client.chat(
                    model=self.name,
                    messages=[{"role": "system", "content": system},
                              {"role": "user", "content": prompt}],
                    options={"temperature": temperature, "num_ctx": self.num_ctx},
                )
                self.calls += 1
                return resp.message.content or ""
            except Exception as e:      # connection refused, timeout, model not pulled...
                error = e
                time.sleep(1 + attempt)
        raise LLMError(f"Ollama call failed ({self.name}): {error}")


class FakeLLM:
    """For tests: responder(system, prompt, temperature) returns each reply."""

    def __init__(self, responder: Callable[[str, str, float], str], name: str = "fake"):
        self.responder = responder
        self.name = name
        self.calls = 0
        self.prompts: list[str] = []

    def generate(self, system: str, prompt: str, temperature: float = 0.1) -> str:
        self.calls += 1
        self.prompts.append(prompt)
        return self.responder(system, prompt, temperature)


_shared: OllamaLLM | None = None
_override = None


def get_llm(model: str | None = None):
    """The model to use: the test override if set, otherwise one shared Ollama client."""
    global _shared
    if _override is not None:
        return _override
    if _shared is None or (model and _shared.name != model):
        _shared = OllamaLLM(model)
    return _shared


def set_llm(llm) -> None:
    """Make every get_llm() return this model. set_llm(None) goes back to Ollama."""
    global _override
    _override = llm

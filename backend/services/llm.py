"""
llm.py
Thin wrapper around the local Ollama model so the rest of the code does not depend
on Ollama directly (tests use FakeLLM; a hosted model could be added later).
"""

from __future__ import annotations

import time
from typing import Callable, Protocol

from backend import config


class LLM(Protocol):
    name: str

    def generate(self, system: str, prompt: str, temperature: float = 0.1) -> str: ...


class LLMError(RuntimeError):
    pass


class OllamaLLM:
    def __init__(self, model: str | None = None, host: str | None = None,
                 num_ctx: int = 8192, timeout: float = 180, retries: int = 2):
        from ollama import Client  # imported lazily so tests do not need Ollama
        self.name = model or config.OLLAMA_MODEL
        self.client = Client(host=host or config.OLLAMA_HOST, timeout=timeout)
        self.num_ctx = num_ctx
        self.retries = retries
        self.calls = 0

    def generate(self, system: str, prompt: str, temperature: float = 0.1) -> str:
        last_err: Exception | None = None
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
            except Exception as e:  # connection refused, timeout, model not pulled ...
                last_err = e
                time.sleep(1 + attempt)
        raise LLMError(f"Ollama call failed ({self.name}): {last_err}")


class FakeLLM:
    """Deterministic stand-in for tests: a function decides the reply."""

    def __init__(self, responder: Callable[[str, str, float], str], name: str = "fake"):
        self.responder = responder
        self.name = name
        self.calls = 0
        self.prompts: list[str] = []

    def generate(self, system: str, prompt: str, temperature: float = 0.1) -> str:
        self.calls += 1
        self.prompts.append(prompt)
        return self.responder(system, prompt, temperature)


_default: LLM | None = None
_override: LLM | None = None


def get_llm(model: str | None = None) -> LLM:
    global _default
    if _override is not None:            # tests / experiments inject their own model
        return _override
    if _default is None or (model and getattr(_default, "name", None) != model):
        _default = OllamaLLM(model=model)
    return _default


def set_llm(llm: LLM | None) -> None:
    global _override
    _override = llm

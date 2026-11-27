"""The one place the tutor talks to a language model.

A local model (Ollama, vLLM) later means adding one class with a `complete` method and a branch in
get_provider. Nothing that identifies a student (name, email, ids) is ever passed in.
"""

import re
from collections.abc import Callable
from functools import lru_cache
from typing import Protocol

from app.config import get_settings

NOT_IN_MATERIALS = "NOT_IN_MATERIALS"
# How long one tutor answer may take, in seconds, and how often the client retries a failed call.
# A student waits for the answer, so a stuck call must end with a clear "unavailable" instead.
PROVIDER_TIMEOUT_SECONDS = 30
PROVIDER_RETRIES = 1


class ProviderUnavailable(Exception):
    """The model could not be reached or returned an error. The tutor records the question and
    tells the student it is unavailable right now."""


class ModelProvider(Protocol):
    def complete(self, system: str, user_message: str) -> str:
        """Raises ProviderUnavailable when the model cannot answer (timeout, network, API error)."""
        ...


class FakeProvider:
    """Used in tests and when no API key is set. Answers from the first source, with a citation."""

    def __init__(self, responder: Callable[[str, str], str] | None = None):
        self.responder = responder
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user_message: str) -> str:
        self.calls.append((system, user_message))
        if self.responder:
            return self.responder(system, user_message)
        match = re.search(r'<source id="S1"[^>]*>\s*(.*?)\s*</source>', user_message, re.S)
        if not match:
            return NOT_IN_MATERIALS
        first_sentence = match.group(1).split("\n")[0][:300]
        return f"Your course materials say: {first_sentence} [S1]"


class ClaudeProvider:
    def __init__(self, api_key: str | None, model: str):
        import anthropic

        self.anthropic = anthropic
        options = {"timeout": PROVIDER_TIMEOUT_SECONDS, "max_retries": PROVIDER_RETRIES}
        if api_key:
            options["api_key"] = api_key
        self.client = anthropic.Anthropic(**options)
        self.model = model

    def complete(self, system: str, user_message: str) -> str:
        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=4096,
                system=system,
                messages=[{"role": "user", "content": user_message}],
                output_config={"effort": "low"},
            )
        except self.anthropic.APIError as error:  # timeouts, connection errors, 4xx and 5xx
            raise ProviderUnavailable(type(error).__name__) from error
        if response.stop_reason == "refusal":
            return NOT_IN_MATERIALS
        return "".join(block.text for block in response.content if block.type == "text").strip()


@lru_cache
def get_provider() -> ModelProvider:
    settings = get_settings()
    if settings.model_provider == "claude":
        return ClaudeProvider(settings.anthropic_api_key, settings.tutor_model)
    return FakeProvider()

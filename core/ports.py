"""core 需要外部提供的能力。"""
from typing import Protocol

from core.models import Classification, Doc, Draft, Hit


class Retriever(Protocol):
    def search(self, query: str, docs: list[Doc], k: int = 3) -> list[Hit]:
        """只回傳達到門檻的結果，依分數由高到低。"""
        ...


class LLM(Protocol):
    def classify(self, text: str) -> Classification: ...

    def draft(self, text: str, evidence: list[Doc]) -> Draft: ...


class AgentLLM(Protocol):
    def next_action(self, role: str, state: dict, tools: list[dict]) -> dict: ...

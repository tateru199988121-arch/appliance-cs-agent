"""案件與對話記憶體儲存：提供 TTL 過期清除、容量上限淘汰與 per-conversation 細粒度鎖。"""
from threading import RLock
import time
from typing import Callable


class InMemoryStore:
    def __init__(
        self,
        *,
        max_cases: int = 1000,
        max_conversations: int = 1000,
        ttl_seconds: float | None = 86400.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.max_cases = max_cases
        self.max_conversations = max_conversations
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self.cases: dict[str, dict] = {}
        self.conversations: dict[str, dict] = {}
        self.conv_locks: dict[str, RLock] = {}
        self._case_touched: dict[str, float] = {}
        self._conv_touched: dict[str, float] = {}

    def now(self) -> float:
        return self._clock()

    def prune_expired(self) -> None:
        if self.ttl_seconds is None:
            return
        cutoff = self.now() - self.ttl_seconds
        expired_cases = [cid for cid, ts in list(self._case_touched.items()) if ts < cutoff]
        for cid in expired_cases:
            self.cases.pop(cid, None)
            self._case_touched.pop(cid, None)
        expired_convs = [cid for cid, ts in list(self._conv_touched.items()) if ts < cutoff]
        for cid in expired_convs:
            self.conversations.pop(cid, None)
            self.conv_locks.pop(cid, None)
            self._conv_touched.pop(cid, None)

    def touch_case(self, case_id: str) -> None:
        self._case_touched[case_id] = self.now()

    def touch_conversation(self, conversation_id: str) -> None:
        self._conv_touched[conversation_id] = self.now()

    def put_case(self, case_id: str, case: dict) -> None:
        self.prune_expired()
        while len(self.cases) >= self.max_cases and self.cases:
            victim = self._pick_case_victim()
            self.cases.pop(victim, None)
            self._case_touched.pop(victim, None)
        self.cases[case_id] = case
        self.touch_case(case_id)

    def _pick_case_victim(self) -> str:
        # 優先淘汰已結案且非急件的最舊案件；否則淘汰最舊案件
        def sort_key(cid: str) -> tuple[int, int, float]:
            case = self.cases[cid]
            is_open = 0 if case.get("status") == "closed" else 1
            route = case.get("route")
            is_urgent = 1 if (route is not None and getattr(route, "priority", "") == "urgent") else 0
            return (is_open, is_urgent, self._case_touched.get(cid, 0.0))

        return min(self.cases, key=sort_key)

    def get_case(self, case_id: str) -> dict:
        self.prune_expired()
        case = self.cases[case_id]
        self.touch_case(case_id)
        return case

    def all_cases(self) -> list[tuple[str, dict]]:
        self.prune_expired()
        return list(self.cases.items())

    def put_conversation(self, conversation_id: str, conversation: dict) -> RLock:
        self.prune_expired()
        while len(self.conversations) >= self.max_conversations and self.conversations:
            victim = min(self.conversations, key=lambda cid: self._conv_touched.get(cid, 0.0))
            self.conversations.pop(victim, None)
            self.conv_locks.pop(victim, None)
            self._conv_touched.pop(victim, None)
        lock = RLock()
        self.conversations[conversation_id] = conversation
        self.conv_locks[conversation_id] = lock
        self.touch_conversation(conversation_id)
        return lock

    def get_conversation(self, conversation_id: str) -> tuple[dict, RLock]:
        self.prune_expired()
        conversation = self.conversations[conversation_id]
        lock = self.conv_locks.setdefault(conversation_id, RLock())
        self.touch_conversation(conversation_id)
        return conversation, lock

    def delete_conversation(self, conversation_id: str) -> None:
        self.conversations.pop(conversation_id, None)
        self.conv_locks.pop(conversation_id, None)
        self._conv_touched.pop(conversation_id, None)

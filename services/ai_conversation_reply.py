"""Decision helpers for the conversation-quality reply rollout.

This module does not send messages and does not call a model.  It turns the
existing keyword/FAQ results into scoped candidates so the formal dispatcher
can ask the configured model to compose one answer when the rollout is on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional

from services.ai_conversation_state import quality_mode


ELIGIBILITY_REPLY = (
    "只要不是免费版，也不是 Business/Team 团队版，就可以。"
)
QUOTA_EQUIVALENTS = {"250": "10", "500": "20", "1000": "40"}


@dataclass(frozen=True)
class ReplyCandidates:
    keyword: Optional[str]
    faq: Optional[str]
    faq_entry: Optional[Dict[str, Any]]
    compound: bool

    @property
    def available(self) -> bool:
        return bool(self.keyword or self.faq)

    @property
    def fallback(self) -> Optional[str]:
        values = []
        for value in (self.keyword, self.faq):
            if value and value not in values:
                values.append(value)
        return "\n".join(values) if values else None

    def hint(self, message: str) -> Optional[Dict[str, Any]]:
        answers = []
        if self.keyword:
            answers.append(f"关键词候选：{self.keyword}")
        if self.faq and self.faq != self.keyword:
            answers.append(f"FAQ候选：{self.faq}")
        if not answers:
            return None
        entry = self.faq_entry or {}
        return {
            "question": str(entry.get("question") or message or "")[:300],
            "answer": "\n".join(answers)[:1200],
            "intent": str(entry.get("intent") or "default")[:32],
            "score": float(entry.get("score") or 1.0),
            "source": "keyword_faq_candidates",
            "compound": self.compound,
        }


class ConversationReplyCoordinator:
    """Keep rollout decisions explicit and independently testable."""

    @staticmethod
    def mode(cookie_id: str) -> str:
        return quality_mode(cookie_id)

    @staticmethod
    def _question_topics(message: str) -> set[str]:
        text = re.sub(r"\s+", "", str(message or "")).lower()
        topics: set[str] = set()
        patterns = {
            "eligibility": r"免费版|团队版|企业版|business|team|订阅版|能用|可以用",
            "quota_value": r"(?:250|500|1000).{0,8}(?:美元|美金|刀|等值|多少钱)|额度.{0,8}(?:等值|美元)",
            "validity": r"有效期|多久过期|会过期|永久",
            "stacking": r"叠加|累加|清零|覆盖",
            "periodic": r"周额度|每周额度|5小时|周期额度",
            "process": r"怎么操作|怎么用|流程|下一步|然后呢|之后呢",
            "location": r"在哪里看|哪看|位置|页面|入口",
            "order": r"订单|发货|付款|退款|物流|什么时候到",
            "diagnosis": r"没到账|未到账|没刷新|点数异常|额度异常",
        }
        for name, pattern in patterns.items():
            if re.search(pattern, text, re.IGNORECASE):
                topics.add(name)
        return topics

    @classmethod
    def is_compound(cls, message: str) -> bool:
        text = str(message or "")
        topics = cls._question_topics(text)
        if len(topics) >= 2:
            return True
        question_count = len(re.findall(r"[?？]", text))
        joins = len(re.findall(r"(?:还有|以及|另外|顺便|同时|并且|然后|和|、)", text))
        return question_count >= 2 or (question_count >= 1 and joins >= 1)

    @staticmethod
    def _faq_text(faq_result: Optional[Dict[str, Any]]) -> Optional[str]:
        if not isinstance(faq_result, dict):
            return None
        value = faq_result.get("reply") or faq_result.get("answer") or faq_result.get("hint")
        if isinstance(value, dict):
            value = value.get("answer")
        text = value.strip() if isinstance(value, str) else ""
        return text or None

    @classmethod
    def candidates(
        cls,
        message: str,
        keyword_reply: Optional[str],
        faq_result: Optional[Dict[str, Any]],
    ) -> ReplyCandidates:
        keyword = str(keyword_reply or "").strip() or None
        faq = cls._faq_text(faq_result)
        return ReplyCandidates(
            keyword=cls.canonicalize(message, keyword),
            faq=cls.canonicalize(message, faq),
            faq_entry=faq_result if isinstance(faq_result, dict) else None,
            compound=cls.is_compound(message),
        )

    @staticmethod
    def canonicalize(message: str, reply: Optional[str]) -> Optional[str]:
        """Preserve scoped source content; message keywords are not business facts."""

        if not reply:
            return None
        return str(reply).strip()

    @staticmethod
    def scoped_faq_entries(
        entries: Iterable[Dict[str, Any]],
        item_id: str,
        *,
        include_global: bool = True,
    ) -> list[Dict[str, Any]]:
        """Keep entries for the current item, optionally including global FAQ."""

        normalized_item = str(item_id or "").strip()
        allowed_items = {normalized_item}
        if include_global:
            allowed_items.add("")
        return [
            dict(entry)
            for entry in entries or ()
            if str(entry.get("item_id") or "").strip() in allowed_items
        ]

    @staticmethod
    def should_model_compose(
        cookie_id: str,
        *,
        message: str = "",
        ai_enabled: bool,
        image_refs: Optional[Iterable[str]],
        candidates: ReplyCandidates,
    ) -> bool:
        if quality_mode(cookie_id) != "on" or not ai_enabled:
            return False
        if any(str(value).strip() for value in (image_refs or ())):
            return True
        if candidates.compound:
            return True
        text = re.sub(r"\s+", "", str(message or ""))
        if re.search(r"^(?:这个|那个|它|这样|那|然后|之后|还有|那这个|那如果)|(?:呢|然后呢|之后呢)$", text):
            return True
        return False


__all__ = [
    "ConversationReplyCoordinator",
    "ELIGIBILITY_REPLY",
    "QUOTA_EQUIVALENTS",
    "ReplyCandidates",
]

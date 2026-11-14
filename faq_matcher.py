"""FAQ 直答匹配（任务书 7 任务 3）：纯函数，不碰数据库、不调模型。

买家消息先归一化（去空白与标点、小写），再与已发布条目的 question / phrasings 匹配：
1. 精确匹配 → score 1.0；
2. 否则对每条 phrasing 算字符二元组 Dice 相似度，取最高；
3. score ≥ DIRECT_THRESHOLD 直答，HINT_THRESHOLD ≤ score < DIRECT_THRESHOLD 只作 faq_hint 交给 AI，
   归一化后 ≤ SHORT_MESSAGE_MAX_CHARS 字的短消息只许精确匹配（「在吗」「好的」这类不能靠相似度硬答）。
选答：answers[当前阶段] → answers["*"] → 都没有则不直答、只给 hint（宁可不答，不误答）。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

DIRECT_THRESHOLD = 0.75
HINT_THRESHOLD = 0.5
SHORT_MESSAGE_MAX_CHARS = 2
FALLBACK_STAGE_KEY = '*'


def normalize_text(text: Any) -> str:
    """去空白、去标点符号（Unicode P*/S* 类）、小写；空值返回空串。"""
    result = []
    for ch in str(text or '').lower():
        if ch.isspace():
            continue
        if unicodedata.category(ch).startswith(('P', 'S')):
            continue
        result.append(ch)
    return ''.join(result)


def _bigrams(text: str) -> List[str]:
    if len(text) < 2:
        return [text] if text else []
    return [text[i:i + 2] for i in range(len(text) - 1)]


def bigram_dice(a: str, b: str) -> float:
    """字符二元组 Dice 系数：2·|A∩B| / (|A|+|B|)，多重集计数；任一为空返回 0。"""
    left = _bigrams(a)
    right = _bigrams(b)
    if not left or not right:
        return 0.0
    counts: Dict[str, int] = {}
    for gram in left:
        counts[gram] = counts.get(gram, 0) + 1
    overlap = 0
    for gram in right:
        remaining = counts.get(gram, 0)
        if remaining > 0:
            overlap += 1
            counts[gram] = remaining - 1
    return 2.0 * overlap / (len(left) + len(right))


@dataclass
class FaqMatch:
    entry: Dict[str, Any]
    score: float
    mode: str  # 'exact' | 'similar'
    matched_text: str = ''


@dataclass
class FaqDecision:
    reply: Optional[str] = None
    hint: Optional[Dict[str, Any]] = None
    match: Optional[FaqMatch] = None
    stage: Optional[str] = None
    reason: str = 'no_match'
    extras: Dict[str, Any] = field(default_factory=dict)


def _entry_texts(entry: Dict[str, Any]) -> List[str]:
    texts = [str(entry.get('question') or '')]
    phrasings = entry.get('phrasings')
    if isinstance(phrasings, (list, tuple)):
        texts.extend(str(value or '') for value in phrasings)
    return [text for text in texts if text.strip()]


def match_faq(message: Any, entries: Iterable[Dict[str, Any]],
              direct_threshold: float = DIRECT_THRESHOLD,
              hint_threshold: float = HINT_THRESHOLD,
              short_max_chars: int = SHORT_MESSAGE_MAX_CHARS) -> Optional[FaqMatch]:
    """返回得分最高的匹配（精确优先）；低于 hint_threshold 或短消息非精确 → None。"""
    normalized = normalize_text(message)
    if not normalized:
        return None
    exact_only = len(normalized) <= short_max_chars
    best: Optional[FaqMatch] = None
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for text in _entry_texts(entry):
            candidate_norm = normalize_text(text)
            if not candidate_norm:
                continue
            if candidate_norm == normalized:
                return FaqMatch(entry=entry, score=1.0, mode='exact', matched_text=text)
            if exact_only:
                continue
            score = bigram_dice(normalized, candidate_norm)
            if score >= hint_threshold and (best is None or score > best.score):
                best = FaqMatch(entry=entry, score=score, mode='similar', matched_text=text)
    if best is not None and best.score >= 1.0:
        best.mode = 'exact'
    return best


def select_answer(entry: Dict[str, Any], stage: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """answers[stage] → answers['*'] → (None, None)。返回 (答案, 命中的阶段键)。"""
    answers = entry.get('answers')
    if not isinstance(answers, dict):
        return None, None
    stage_key = str(stage or '').strip()
    if stage_key and str(answers.get(stage_key) or '').strip():
        return str(answers[stage_key]).strip(), stage_key
    fallback = str(answers.get(FALLBACK_STAGE_KEY) or '').strip()
    if fallback:
        return fallback, FALLBACK_STAGE_KEY
    return None, None


def decide(message: Any, entries: Iterable[Dict[str, Any]], stage: Optional[str],
           direct_threshold: float = DIRECT_THRESHOLD,
           hint_threshold: float = HINT_THRESHOLD,
           short_max_chars: int = SHORT_MESSAGE_MAX_CHARS) -> FaqDecision:
    """把匹配与选答合起来：

    - score ≥ direct_threshold 且选到答案 → reply（直答）；
    - 选不到答案（该阶段和 '*' 都没有）→ 不直答也不给 hint（其它阶段的答案不能拿来暗示模型）；
    - hint_threshold ≤ score < direct_threshold → 只给 hint（question/answer/intent/score）；
    - 其它 → 空决策。
    """
    match = match_faq(message, entries, direct_threshold, hint_threshold, short_max_chars)
    if match is None:
        return FaqDecision(stage=stage, reason='no_match')
    entry = match.entry
    answer, answer_stage = select_answer(entry, stage)
    hint = None
    if answer:
        hint = {
            'question': str(entry.get('question') or ''),
            'answer': answer,
            'intent': str(entry.get('intent') or 'default'),
            'score': round(float(match.score), 4),
            'entry_id': entry.get('id'),
            'answer_stage': answer_stage,
        }
    if match.score >= direct_threshold:
        if answer:
            return FaqDecision(reply=answer, hint=hint, match=match, stage=stage, reason='direct',
                               extras={'answer_stage': answer_stage})
        return FaqDecision(reply=None, hint=None, match=match, stage=stage, reason='no_answer_for_stage')
    return FaqDecision(reply=None, hint=hint, match=match, stage=stage, reason='hint')

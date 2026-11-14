"""AI 回复提示词 v1/v2 对拍报告脚本（只读，不发送任何消息、不写库）。

用途：转正提示词 v2（买家问题优先、订单状态只作回答条件）前，用真实历史买家消息生成对比报告。
- v1 实发回复：直接取历史里紧随买家消息的已发出 assistant 记录（当前生产管线的真实输出）；
- v2 候选：以 `AI_REPLY_PROMPT_V2=shadow` 走 `generate_shadow_reply`（只读、不写库、不发送）。

用法（在生产容器或本机仓库根目录）：
    AI_REPLY_PROMPT_V2=shadow python ops/compare_reply_pipelines.py --limit 60 --out /tmp/reply_compare.md
    python ops/compare_reply_pipelines.py --limit 60 --dry-run   # 只抽样、标注阶段，不调模型，不要求开关

注意：
- 非 dry-run 会按账号配置调用模型（每条样本 1-2 次），请控制 --limit；env 只影响本进程，服务开关不受影响。
- 样本剔除：非文本占位符（[卡片消息]/[图片]/[语音]/[视频]）、方括号系统事件、≤2 字的消息。
- 回放保真：生成候选时上下文只保留该买家消息之前的记录（不让模型看到当时还不存在的对话）。
"""

import argparse
import os
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Export before importing the application: DBManager initialization is not read-only.
if __name__ == '__main__' and '--export-replay' in sys.argv:
    from ops.export_order_replay import main as export_main
    sys.argv.remove('--export-replay')
    export_main()
    raise SystemExit(0)

from db_manager import db_manager  # noqa: E402
from ai_reply_engine import AIReplyEngine, ai_reply_engine  # noqa: E402

STAGE_LABELS = ai_reply_engine.TRADE_STAGE_LABELS
PLACEHOLDERS = (*AIReplyEngine.NON_TEXT_PLACEHOLDERS, AIReplyEngine.IMAGE_PLACEHOLDER)
SYSTEM_EVENTS = tuple(AIReplyEngine.SYSTEM_EVENT_REPLIES)
MIN_MESSAGE_CHARS = 3


def is_excluded_message(content: str) -> bool:
    """占位符 / 系统事件 / ≤2 字 一律不进对拍样本。"""
    stripped = re.sub(r"\s+", "", str(content or ""))
    if len(stripped) < MIN_MESSAGE_CHARS:
        return True
    if stripped in SYSTEM_EVENTS:
        return True
    pattern = "|".join(re.escape(value) for value in PLACEHOLDERS)
    if re.fullmatch(f"(?:{pattern})+", stripped):
        return True
    return False


def collect_samples(limit: int, cookie_id: str = "") -> list:
    """抽最近的真实买家消息及其后紧随的已发出回复（按 chat+内容去重）。"""
    where = "c.role IN ('user', 'buyer')"
    params: list = []
    if cookie_id:
        where += " AND c.cookie_id = ?"
        params.append(cookie_id)
    with db_manager.lock:
        rows = db_manager.conn.execute(
            f"""
            SELECT c.id, c.cookie_id, c.chat_id, c.user_id, c.item_id,
                   c.content, c.created_at
            FROM ai_conversations c
            WHERE {where}
            ORDER BY c.created_at DESC, c.id DESC
            LIMIT ?
            """,
            (*params, limit * 8),
        ).fetchall()

    samples = []
    seen = set()
    for row in rows:
        record_id, cookie, chat_id, user_id, item_id, content, created_at = row
        content = str(content or "").strip()
        if not content or len(content) > 300 or is_excluded_message(content):
            continue
        key = (chat_id, content)
        if key in seen:
            continue
        seen.add(key)
        with db_manager.lock:
            reply_row = db_manager.conn.execute(
                """
                SELECT content, source FROM ai_conversations
                WHERE cookie_id = ? AND chat_id = ? AND item_id = ?
                  AND role IN ('assistant', 'assistant_generated') AND id > ?
                ORDER BY id ASC LIMIT 1
                """,
                (cookie, chat_id, item_id, record_id),
            ).fetchone()
        samples.append({
            "record_id": int(record_id),
            "cookie_id": cookie,
            "chat_id": chat_id,
            "user_id": user_id,
            "item_id": item_id,
            "message": content,
            "created_at": created_at,
            "v1_reply": str(reply_row[0]).strip() if reply_row else "（历史无回复）",
            "v1_source": str(reply_row[1] or "") if reply_row else "",
        })
        if len(samples) >= limit:
            break
    return samples


def annotate_stage(sample: dict) -> None:
    scope_info = ai_reply_engine.resolve_order_scope(
        sample["chat_id"], sample["cookie_id"], sample["item_id"],
        user_id=sample["user_id"],
    )
    scope = scope_info.get("scope") or "legacy"
    order_id = scope_info.get("order_id") or ""
    summary = ""
    if scope in {"exact", "unique"} and order_id:
        summary = ai_reply_engine._get_verified_order_summary(
            scope, order_id, sample["cookie_id"], sample["item_id"], sample["user_id"],
        )
    stage = ai_reply_engine.resolve_trade_stage(scope, summary)
    sample["scope"] = scope
    sample["stage"] = stage or "legacy"
    sample["stage_label"] = STAGE_LABELS.get(stage, "（未注入阶段）") if stage else "（未注入阶段）"
    sample["intent_v1"] = ai_reply_engine.detect_intent(sample["message"], sample["cookie_id"])
    sample["intent_v2"] = ai_reply_engine.detect_intent(sample["message"], sample["cookie_id"], version=2)


class _AsOfContext:
    """回放时把上下文截到该买家消息之前，避免模型看到当时还不存在的记录。"""

    def __init__(self, record_id: int):
        self.record_id = record_id
        self._original = ai_reply_engine.get_conversation_context

    def __enter__(self):
        original = self._original
        record_id = self.record_id

        def as_of(*args, **kwargs):
            context = original(*args, **kwargs)
            return [
                value for value in context
                if value.get("id") is None or int(value.get("id")) < record_id
            ]

        ai_reply_engine.get_conversation_context = as_of
        return self

    def __exit__(self, *exc):
        ai_reply_engine.get_conversation_context = self._original
        return False


def generate_candidate(sample: dict) -> str:
    item_info_raw = db_manager.get_item_info(sample["cookie_id"], sample["item_id"]) or {}
    item_info = {
        "title": item_info_raw.get("item_title", "未知商品"),
        "price": item_info_raw.get("item_price", "未知"),
        "desc": item_info_raw.get("item_detail", "暂无商品描述"),
    }
    try:
        with _AsOfContext(sample["record_id"]):
            candidate = ai_reply_engine.generate_shadow_reply(
                message=sample["message"],
                item_info=item_info,
                chat_id=sample["chat_id"],
                cookie_id=sample["cookie_id"],
                user_id=sample["user_id"],
                item_id=sample["item_id"],
            )
        if candidate is None:
            sample["candidate_failed"] = True
            return "（生成失败/账号未启用AI）"
        return candidate
    except Exception as exc:  # 对拍报告不中断
        sample["candidate_failed"] = True
        return f"（生成异常: {type(exc).__name__}）"


def _cell(value: str) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_report(samples: list, dry_run: bool) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    mode = ai_reply_engine.prompt_v2_mode()
    failed = sum(1 for sample in samples if sample.get("candidate_failed"))
    lines = [
        "# AI 回复提示词 v1 / v2 对拍报告",
        "",
        f"- 生成时间：{now}",
        f"- 样本数：{len(samples)}（真实历史买家消息；已剔除占位符/系统事件/≤2 字）",
        f"- 本进程提示词开关：{mode}（服务本身的开关不受本脚本影响）",
        "- v1 实发回复：历史上生产管线真实发出的回复（来源列标 assistant_generated/keyword/system）",
        "- v2 候选：买家问题优先、订单状态只作回答条件的新提示词（shadow 只读生成，未发送）",
        f"- v2 生成失败：{failed if not dry_run else '（dry-run 未生成）'}",
        "",
        "| # | 买家问题 | 阶段 | 意图 v1→v2 | v1 实发回复（来源） | v2 候选（未发送） |",
        "|---|----------|------|-----------|---------------------|-------------------|",
    ]
    for index, sample in enumerate(samples, start=1):
        candidate = sample.get("candidate", "（dry-run 未生成）" if dry_run else "")
        intent = sample["intent_v1"]
        if sample["intent_v2"] != sample["intent_v1"]:
            intent = f"{sample['intent_v1']}→{sample['intent_v2']}"
        v1_reply = sample["v1_reply"]
        if sample.get("v1_source"):
            v1_reply = f"{v1_reply}（{sample['v1_source']}）"
        lines.append(
            "| {} | {} | {} | {} | {} | {} |".format(
                index,
                _cell(sample["message"]),
                sample["stage_label"],
                intent,
                _cell(v1_reply),
                _cell(candidate),
            )
        )
    lines += [
        "",
        "## 阶段分布",
        "",
    ]
    stage_counts: dict = {}
    for sample in samples:
        stage_counts[sample["stage_label"]] = stage_counts.get(sample["stage_label"], 0) + 1
    for label, count in sorted(stage_counts.items(), key=lambda pair: -pair[1]):
        lines.append(f"- {label}：{count} 条")
    lines += [
        "",
        "## 评审说明",
        "",
        "- 重点看：v2 候选是否先直接回应买家问的事；订单状态是否只在买家问到时才出现；有没有虚构订单事实。",
        "- 「存在多笔订单待确认」阶段的候选应是追问订单号，而不是硬答。",
        "- 报告通过后转正：系统设置 ai_reply_prompt_v2=on（或环境变量 AI_REPLY_PROMPT_V2=on），",
        "  不需要重启；回退把它改回 off。shadow 值只影响旁路候选，不影响正式回复。",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="AI 回复提示词 v1/v2 对拍（只读）")
    parser.add_argument("--limit", type=int, default=20, help="样本条数上限")
    parser.add_argument("--cookie-id", default="", help="仅对拍指定账号")
    parser.add_argument("--out", default="", help="报告输出路径（默认打印到 stdout）")
    parser.add_argument("--dry-run", action="store_true", help="只抽样与标注阶段，不调用模型")
    args = parser.parse_args()

    if not args.dry_run and ai_reply_engine.prompt_v2_mode() != "shadow":
        print(
            "警告：提示词 v2 开关不是 shadow，generate_shadow_reply 会直接返回 None。"
            f"请以 {AIReplyEngine.PROMPT_V2_ENV}=shadow 运行本脚本（只影响本进程）。"
        )
        return 2

    samples = collect_samples(max(1, min(args.limit, 100)), args.cookie_id)
    if not samples:
        print("0 样本：没有可用的历史买家消息（已剔除占位符/系统事件/≤2 字）。")
        return 1

    for sample in samples:
        annotate_stage(sample)
        if not args.dry_run:
            sample["candidate"] = generate_candidate(sample)

    report = render_report(samples, args.dry_run)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report, encoding="utf-8")
        try:
            os.chmod(out_path, 0o600)
        except OSError:
            pass
        print(f"报告已写入 {out_path}（{len(samples)} 组）")
    else:
        print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""只读导出近 N 天对话 / 订单 / 商品标题为 JSONL（任务书 6 任务 1）。

在生产容器内运行（只依赖标准库），以 `mode=ro` 打开 SQLite，绝不写库：

    docker exec -i -w /app app-a-cloud-app-a-1 python3 - --days 30 < tools/faq_mining/export_conversations.py > /tmp/faq-mining/export.jsonl

stdout 每行一个 JSON 对象，`table` 字段区分三段：
- ai_conversations（近 N 天）：id, cookie_id, chat_id, item_id, order_id, role, source, content, intent, created_at
- orders：order_id, order_status, item_id, cookie_id
- item_info：item_id, cookie_id, title

实现要点：每张表用一条短连接一次 fetchall 读进内存再输出，不让只读事务跨越整个 stdout 写出过程
（线上服务同时在写库；长读事务会撞 SQLITE_BUSY，也可能拖住服务写入）。遇 `database is locked` 退避重试。

导出内容含真实买家消息与人工回复，只能落在本机 `/tmp/faq-mining/`（chmod 600），不进仓库、outputs 或聊天。
"""

import argparse
import json
import sqlite3
import sys
import time

RETRY_ATTEMPTS = 6
RETRY_SLEEP_SECONDS = 2.0


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
    conn.execute("PRAGMA query_only = 1")
    return conn


def _columns(db_path: str, table: str) -> list:
    conn = _connect(db_path)
    try:
        return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
    finally:
        conn.close()


def fetch_all(db_path: str, sql: str, params: tuple = ()) -> list:
    """短连接 + 一次 fetchall；database is locked 时退避重试，绝不写库。"""
    last_error = None
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        conn = _connect(db_path)
        try:
            return conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            last_error = exc
            if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                raise
            print(f"retry {attempt}/{RETRY_ATTEMPTS}: {exc}", file=sys.stderr)
            time.sleep(RETRY_SLEEP_SECONDS * attempt)
        finally:
            conn.close()
    raise last_error


def export(db_path: str, days: int, out) -> dict:
    conv_columns = ["id", "cookie_id", "chat_id", "item_id", "role", "content", "intent", "created_at"]
    existing = set(_columns(db_path, "ai_conversations"))
    optional = [name for name in ("order_id", "source") if name in existing]
    selected = conv_columns + optional
    conversations = fetch_all(
        db_path,
        f"SELECT {', '.join(selected)} FROM ai_conversations "
        "WHERE created_at >= datetime('now', ?) ORDER BY id ASC",
        (f"-{int(days)} days",),
    )
    orders = fetch_all(db_path, "SELECT order_id, order_status, item_id, cookie_id FROM orders")
    title_column = "item_title" if "item_title" in _columns(db_path, "item_info") else "title"
    items = fetch_all(db_path, f"SELECT item_id, cookie_id, {title_column} FROM item_info")

    counts = {"ai_conversations": 0, "orders": 0, "item_info": 0}
    for row in conversations:
        record = dict(zip(selected, row))
        record.setdefault("order_id", "")
        record.setdefault("source", "")
        record["table"] = "ai_conversations"
        out.write(json.dumps(record, ensure_ascii=False) + "\n")
        counts["ai_conversations"] += 1
    for order_id, order_status, item_id, cookie_id in orders:
        out.write(json.dumps({
            "table": "orders", "order_id": order_id, "order_status": order_status,
            "item_id": item_id, "cookie_id": cookie_id,
        }, ensure_ascii=False) + "\n")
        counts["orders"] += 1
    for item_id, cookie_id, title in items:
        out.write(json.dumps({
            "table": "item_info", "item_id": item_id, "cookie_id": cookie_id, "title": title or "",
        }, ensure_ascii=False) + "\n")
        counts["item_info"] += 1
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="只读导出对话/订单/商品标题 JSONL")
    parser.add_argument("--db", default="/app/data/xianyu_data.db")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument(
        "--out", default="-",
        help="输出路径；默认 '-' 为 stdout。经 docker exec 直出 stdout 时尾部可能被截断，"
             "建议先写容器内临时文件再 docker cp 取回并删除。",
    )
    args = parser.parse_args()
    if args.out == "-":
        counts = export(args.db, args.days, sys.stdout)
        sys.stdout.flush()
    else:
        with open(args.out, "w", encoding="utf-8") as handle:
            counts = export(args.db, args.days, handle)
    print(f"export done: {counts} total_lines={sum(counts.values())}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

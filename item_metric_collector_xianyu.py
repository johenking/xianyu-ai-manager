"""Verified item traffic collector backed by the Xianyu PC item-detail endpoint.

Exposure is deliberately absent from every row this module emits. Exposure counts
only exist inside the Xianyu app (`我的 → 我发布的 → 今日曝光`); the PC detail
endpoint cannot observe them, so `exposure_count` stays NULL instead of being
estimated from anything else.
"""

from __future__ import annotations

import asyncio
import random
import time
from typing import Any, Dict, List, Optional

from loguru import logger

from session_registry import sanitize_runtime_error

ITEM_METRIC_SOURCE = "seller_backend_api"
MAX_ITEMS = 200
LIST_PAGE_SIZE = 20
MAX_LIST_PAGES = 10
DETAIL_CONCURRENCY = 3
DETAIL_TIMEOUT_SECONDS = 8.0
# item_metric_service 对整个适配器设了 30 秒硬超时，这里留 5 秒余量交还控制权，
# 让部分结果得以入库，而不是被 wait_for 取消后整批丢失。
COLLECT_BUDGET_SECONDS = 25.0
DETAIL_JITTER_SECONDS = (0.3, 0.8)


def _build_live(cookie_id: str, cookie_string: str) -> Any:
    """Short-lived HTTP client. register_instance=False keeps the WebSocket listener."""
    from XianyuAutoAsync import XianyuLive

    return XianyuLive(
        cookie_string,
        cookie_id=cookie_id,
        register_instance=False,
    )


def _coerce_counter(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _extract_counters(payload: Any) -> Optional[Dict[str, int]]:
    """Pull browse/want counters out of a mtop.taobao.idle.pc.detail response."""
    if not isinstance(payload, dict) or payload.get("error"):
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    item = data.get("itemDO")
    if not isinstance(item, dict):
        item = data.get("item")
    if not isinstance(item, dict):
        return None

    counters: Dict[str, int] = {}
    view_count = _coerce_counter(item.get("browseCnt"))
    want_count = _coerce_counter(item.get("wantCnt"))
    if view_count is not None:
        counters["view_count"] = view_count
    if want_count is not None:
        counters["want_count"] = want_count
    return counters or None


async def _list_on_sale_item_ids(live: Any, cookie_id: str) -> List[str]:
    item_ids: List[str] = []
    seen: set[str] = set()
    for page_number in range(1, MAX_LIST_PAGES + 1):
        result = await live.get_item_list_info(
            page_number=page_number,
            page_size=LIST_PAGE_SIZE,
            save_to_db=False,
        )
        if not isinstance(result, dict) or not result.get("success"):
            logger.warning(
                "商品指标列表分页中断: account={}, page={}, code={}",
                cookie_id,
                page_number,
                (result or {}).get("error_code", "unknown"),
            )
            break
        for item in result.get("items") or []:
            item_id = str((item or {}).get("id") or "").strip()
            if item_id and item_id not in seen:
                seen.add(item_id)
                item_ids.append(item_id)
        if len(item_ids) >= MAX_ITEMS or not result.get("has_next_page"):
            break
    return item_ids[:MAX_ITEMS]


async def collect(*, cookie_id: str, cookie_string: str) -> List[Dict[str, Any]]:
    """Return one verified browse/want snapshot per on-sale item, exposure omitted."""
    deadline = time.monotonic() + COLLECT_BUDGET_SECONDS
    live = _build_live(cookie_id, cookie_string)
    rows: List[Dict[str, Any]] = []
    skipped = 0
    try:
        item_ids = await _list_on_sale_item_ids(live, cookie_id)
        if not item_ids:
            return []

        semaphore = asyncio.Semaphore(DETAIL_CONCURRENCY)
        lock = asyncio.Lock()

        async def fetch_one(item_id: str) -> None:
            nonlocal skipped
            async with semaphore:
                if time.monotonic() >= deadline:
                    return
                await asyncio.sleep(random.uniform(*DETAIL_JITTER_SECONDS))
                try:
                    payload = await asyncio.wait_for(
                        live.get_item_info(item_id),
                        timeout=DETAIL_TIMEOUT_SECONDS,
                    )
                except asyncio.TimeoutError:
                    async with lock:
                        skipped += 1
                    return
                except Exception as exc:
                    logger.warning(
                        "商品指标详情失败: account={}, item={}, error={}",
                        cookie_id,
                        item_id,
                        sanitize_runtime_error(type(exc).__name__),
                    )
                    async with lock:
                        skipped += 1
                    return
                counters = _extract_counters(payload)
                if counters is None:
                    async with lock:
                        skipped += 1
                    return
                async with lock:
                    rows.append({
                        "item_id": item_id,
                        "observed_at": time.time(),
                        "source": ITEM_METRIC_SOURCE,
                        **counters,
                    })

        await asyncio.gather(*(fetch_one(item_id) for item_id in item_ids))
        logger.info(
            "商品指标采集完成: account={}, items={}, collected={}, skipped={}",
            cookie_id,
            len(item_ids),
            len(rows),
            skipped,
        )
        return rows[:MAX_ITEMS]
    finally:
        try:
            await live.close_session()
        except Exception as exc:
            logger.warning(
                "商品指标临时会话关闭失败: account={}, error={}",
                cookie_id,
                sanitize_runtime_error(type(exc).__name__),
            )

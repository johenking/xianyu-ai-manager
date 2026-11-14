#!/usr/bin/env python3
"""用合成接口在真实前端构建中验证商品档案双向搬运，阻断所有外部请求。"""

from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
import mimetypes
from pathlib import Path
import re
from typing import Any
from urllib.parse import unquote, urlsplit


PROJECT = Path(__file__).resolve().parents[1]
ORIGIN = "https://item-knowledge.local.test"
OUTPUT_ROOT = PROJECT / "outputs/item-knowledge-restore-20260915/ui"

ACCOUNT_A = "synthetic-account-a"
ACCOUNT_B = "synthetic-account-b"
CURRENT_ITEM = "synthetic-current-empty"
SAME_ACCOUNT_TARGET = "synthetic-target-a"
CROSS_ACCOUNT_SOURCE = "synthetic-source-b"
CROSS_ACCOUNT_TARGET = "synthetic-target-b"

CURRENT_TITLE = "合成当前商品（无档案）"
SAME_TARGET_TITLE = "同账号目标商品"
SOURCE_TITLE = "跨账号来源商品"
CROSS_TARGET_TITLE = "跨账号已有档案目标"
IMPORTED_OVERVIEW = "跨账号导入后的合成档案"
REVISED_OVERVIEW = "跨账号导入后人工修订"


def _knowledge(overview: str) -> dict[str, Any]:
    return {
        "overview": {
            "id": "synthetic-overview",
            "text": overview,
            "source": "user",
            "status": "confirmed",
        },
        "pricing": [],
        "process": [],
        "after_sales": [],
        "forbidden": [],
        "faqs": [],
        "notes": [],
    }


def _item(
    row_id: int,
    cookie_id: str,
    item_id: str,
    title: str,
    price: str,
    *,
    has_draft: bool = False,
    published_version: int = 0,
) -> dict[str, Any]:
    return {
        "id": row_id,
        "cookie_id": cookie_id,
        "item_id": item_id,
        "item_title": title,
        "item_price": price,
        "item_image": "",
        "item_desc": f"{title}的合成商品详情",
        "is_multi_spec": False,
        "multi_quantity_delivery": False,
        "invite_auto_fulfillment": False,
        "delivery_card_id": None,
        "knowledge_has_draft": has_draft,
        "knowledge_published_version": published_version,
    }


def _profile(
    cookie_id: str,
    item_id: str,
    title: str,
    price: str,
    *,
    draft: dict[str, Any] | None = None,
    published_version: int = 0,
) -> dict[str, Any]:
    current_draft = deepcopy(draft or {})
    return {
        "cookie_id": cookie_id,
        "item_id": item_id,
        "draft": current_draft,
        "published": deepcopy(current_draft) if published_version else {},
        "source_detail_hash": "synthetic-source-hash",
        "current_source_hash": "synthetic-source-hash",
        "source_changed": False,
        "published_version": published_version,
        "item": {
            "item_id": item_id,
            "title": title,
            "price": price,
            "detail": f"{title}的合成商品详情",
        },
    }


def _dashboard_summary() -> dict[str, Any]:
    analytics = {
        "revenue_stats": {"total_orders": 0, "total_amount": 0},
        "status_stats": [],
        "item_stats": [],
        "account_stats": [],
        "daily_stats": [],
        "hourly_stats": [],
        "time_coverage": {"total_orders": 0, "with_ordered_at": 0, "coverage_rate": 1},
    }
    return {
        "range": {"start_date": "2026-09-15", "end_date": "2026-09-15"},
        "stats": {"total_cookies": 0, "active_cookies": 0, "total_cards": 0},
        "current": deepcopy(analytics),
        "previous": deepcopy(analytics),
        "item_names": {},
        "trend_granularity": "hour",
    }


class SyntheticKnowledgeFixture:
    """只在 Playwright 路由中提供内存响应，并记录档案写请求。"""

    def __init__(self) -> None:
        self.accounts = [
            {
                "id": ACCOUNT_A,
                "remark": "合成账号 A",
                "xianyu_nick": "合成账号 A",
                "enabled": True,
            },
            {
                "id": ACCOUNT_B,
                "remark": "合成账号 B",
                "xianyu_nick": "合成账号 B",
                "enabled": True,
            },
        ]
        self.items = [
            _item(1, ACCOUNT_A, CURRENT_ITEM, CURRENT_TITLE, "9.90"),
            _item(2, ACCOUNT_A, SAME_ACCOUNT_TARGET, SAME_TARGET_TITLE, "19.90"),
            _item(
                3,
                ACCOUNT_B,
                CROSS_ACCOUNT_SOURCE,
                SOURCE_TITLE,
                "199.00",
                has_draft=True,
                published_version=2,
            ),
            _item(
                4,
                ACCOUNT_B,
                CROSS_ACCOUNT_TARGET,
                CROSS_TARGET_TITLE,
                "29.90",
                has_draft=True,
            ),
        ]
        self.profiles: dict[tuple[str, str], dict[str, Any]] = {
            (ACCOUNT_A, CURRENT_ITEM): _profile(
                ACCOUNT_A,
                CURRENT_ITEM,
                CURRENT_TITLE,
                "9.90",
            ),
            (ACCOUNT_B, CROSS_ACCOUNT_SOURCE): _profile(
                ACCOUNT_B,
                CROSS_ACCOUNT_SOURCE,
                SOURCE_TITLE,
                "199.00",
                draft=_knowledge(IMPORTED_OVERVIEW),
                published_version=2,
            ),
            (ACCOUNT_B, CROSS_ACCOUNT_TARGET): _profile(
                ACCOUNT_B,
                CROSS_ACCOUNT_TARGET,
                CROSS_TARGET_TITLE,
                "29.90",
                draft=_knowledge("目标商品已有的旧草稿"),
            ),
        }
        self.requests: list[dict[str, Any]] = []
        self.import_requests: list[dict[str, Any]] = []
        self.copy_requests: list[dict[str, Any]] = []
        self.draft_requests: list[dict[str, Any]] = []
        self.unknown_requests: list[dict[str, Any]] = []

    def _record(self, method: str, path: str, body: Any) -> dict[str, Any]:
        entry = {
            "sequence": len(self.requests) + 1,
            "method": method,
            "path": path,
            "body": deepcopy(body),
        }
        self.requests.append(entry)
        return entry

    def _find_item(self, cookie_id: str, item_id: str) -> dict[str, Any]:
        for candidate in self.items:
            if candidate["cookie_id"] == cookie_id and candidate["item_id"] == item_id:
                return candidate
        raise KeyError((cookie_id, item_id))

    def _mark_item(self, cookie_id: str, item_id: str, *, published: bool) -> None:
        candidate = self._find_item(cookie_id, item_id)
        candidate["knowledge_has_draft"] = True
        if published:
            candidate["knowledge_published_version"] = max(
                1,
                int(candidate.get("knowledge_published_version") or 0) + 1,
            )

    def _json_response(self, value: Any, status: int = 200) -> tuple[int, Any]:
        return status, value

    def handle(self, method: str, path: str, body: Any) -> tuple[int, Any] | None:
        method = method.upper()
        entry = self._record(method, path, body)

        if method == "GET" and path == "/verify":
            return self._json_response({
                "authenticated": True,
                "user_id": 9001,
                "username": "合成验收用户",
                "is_admin": False,
            })
        if method == "GET" and path == "/api/dashboard/summary":
            return self._json_response(_dashboard_summary())
        if method == "GET" and path == "/analytics/orders/valid":
            return self._json_response({"orders": []})
        if method == "GET" and path == "/cookies/details":
            return self._json_response(deepcopy(self.accounts))
        if method == "GET" and path == "/cards":
            return self._json_response([])
        if method == "GET" and path == "/items":
            return self._json_response(deepcopy(self.items))
        if method == "GET" and path.startswith("/items/cookie/"):
            cookie_id = unquote(path.removeprefix("/items/cookie/"))
            return self._json_response([
                deepcopy(candidate)
                for candidate in self.items
                if candidate["cookie_id"] == cookie_id
            ])

        match = re.fullmatch(r"/ai-item-knowledge/([^/]+)/([^/]+)", path)
        if method == "GET" and match:
            key = (unquote(match.group(1)), unquote(match.group(2)))
            profile = self.profiles.get(key)
            if profile is None:
                return self._json_response({"detail": "合成档案不存在"}, 404)
            return self._json_response(deepcopy(profile))

        match = re.fullmatch(r"/ai-item-knowledge/([^/]+)/([^/]+)/draft", path)
        if method == "PUT" and match:
            cookie_id, item_id = unquote(match.group(1)), unquote(match.group(2))
            if not isinstance(body, dict) or not isinstance(body.get("profile"), dict):
                return self._json_response({"detail": "合成草稿请求无效"}, 400)
            profile = deepcopy(self.profiles[(cookie_id, item_id)])
            profile["draft"] = deepcopy(body["profile"])
            self.profiles[(cookie_id, item_id)] = profile
            self._mark_item(cookie_id, item_id, published=False)
            self.draft_requests.append(deepcopy(entry))
            return self._json_response({
                "message": "合成草稿已保存",
                **deepcopy(profile),
            })

        match = re.fullmatch(r"/ai-item-knowledge/([^/]+)/([^/]+)/import", path)
        if method == "POST" and match:
            cookie_id, item_id = unquote(match.group(1)), unquote(match.group(2))
            if not isinstance(body, dict):
                return self._json_response({"detail": "合成导入请求无效"}, 400)
            expected_source = {
                "source_cookie_id": ACCOUNT_B,
                "source_item_id": CROSS_ACCOUNT_SOURCE,
            }
            if any(body.get(key) != value for key, value in expected_source.items()):
                return self._json_response({"detail": "合成导入来源不正确"}, 400)
            publish = body.get("publish") is True
            imported = _profile(
                cookie_id,
                item_id,
                CURRENT_TITLE,
                "9.90",
                draft=_knowledge(IMPORTED_OVERVIEW),
                published_version=1 if publish else 0,
            )
            self.profiles[(cookie_id, item_id)] = imported
            self._mark_item(cookie_id, item_id, published=publish)
            self.import_requests.append(deepcopy(entry))
            return self._json_response({
                "message": (
                    "已导入并发布为当前商品档案"
                    if publish
                    else "已导入为当前商品草稿，确认无误后再发布"
                ),
                "source_kind": "published",
                **deepcopy(imported),
            })

        match = re.fullmatch(r"/ai-item-knowledge/([^/]+)/([^/]+)/copy", path)
        if method == "POST" and match:
            if not isinstance(body, dict) or not isinstance(body.get("targets"), list):
                return self._json_response({"detail": "合成分发请求无效"}, 400)
            targets = body["targets"]
            publish = body.get("publish") is True
            for target in targets:
                if isinstance(target, dict):
                    target_cookie = str(target.get("cookie_id") or "")
                    target_item = str(target.get("item_id") or "")
                    if target_cookie and target_item:
                        self._mark_item(target_cookie, target_item, published=publish)
            self.copy_requests.append(deepcopy(entry))
            copied_ids = [
                str(target.get("item_id"))
                for target in targets
                if isinstance(target, dict) and target.get("item_id")
            ]
            return self._json_response({
                "message": (
                    f"已覆盖并发布 {len(copied_ids)} 个商品档案"
                    if publish
                    else f"已覆盖 {len(copied_ids)} 个商品草稿"
                ),
                "copied_item_ids": copied_ids,
                "skipped_item_ids": [],
                "missing_item_ids": [],
                "source_kind": "draft",
                "copied_count": len(copied_ids),
                "published_count": len(copied_ids) if publish else 0,
                "skipped_count": 0,
                "missing_count": 0,
                "skipped_reasons": {},
            })

        if method == "GET" and re.fullmatch(
            r"/ai-item-knowledge/[^/]+/[^/]+/versions",
            path,
        ):
            return self._json_response({"versions": []})

        self.unknown_requests.append(deepcopy(entry))
        return None


def _parse_body(raw: str | None) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _is_api_path(path: str) -> bool:
    return path == "/verify" or path.startswith((
        "/api/",
        "/analytics/",
        "/ai-item-knowledge/",
        "/cookies/",
        "/items",
        "/cards",
    ))


def _layout_metrics(page: Any) -> dict[str, Any]:
    return page.evaluate(
        """() => ({
          viewport: window.innerWidth,
          document: document.documentElement.scrollWidth,
          modals: [...document.querySelectorAll('.modal-container')]
            .filter((node) => {
              const style = getComputedStyle(node);
              const rect = node.getBoundingClientRect();
              return style.display !== 'none' && style.visibility !== 'hidden'
                && rect.width > 0 && rect.height > 0;
            })
            .map((node) => {
              const rect = node.getBoundingClientRect();
              return {
                left: rect.left,
                right: rect.right,
                width: rect.width,
                clientWidth: node.clientWidth,
                scrollWidth: node.scrollWidth,
              };
            }),
          alertDialogs: [...document.querySelectorAll('[role="alertdialog"]')]
            .map((node) => {
              const rect = node.getBoundingClientRect();
              return {left: rect.left, right: rect.right, width: rect.width};
            }),
        })"""
    )


def _assert_no_horizontal_overflow(metrics: dict[str, Any]) -> None:
    assert metrics["document"] <= metrics["viewport"] + 1, metrics
    for modal in metrics["modals"]:
        assert modal["left"] >= -1, metrics
        assert modal["right"] <= metrics["viewport"] + 1, metrics
        assert modal["scrollWidth"] <= modal["clientWidth"] + 1, metrics
    for dialog in metrics["alertDialogs"]:
        assert dialog["left"] >= -1, metrics
        assert dialog["right"] <= metrics["viewport"] + 1, metrics


def _expected_targets() -> list[dict[str, str]]:
    return [
        {"cookie_id": ACCOUNT_A, "item_id": SAME_ACCOUNT_TARGET},
        {"cookie_id": ACCOUNT_B, "item_id": CROSS_ACCOUNT_TARGET},
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--static-dir", required=True, type=Path)
    args = parser.parse_args()
    static = args.static_dir.resolve()
    if not (static / "index.html").is_file():
        raise SystemExit(f"静态构建不存在：{static}")

    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    run_dir = OUTPUT_ROOT / datetime.now(timezone.utc).strftime("run-%Y%m%dT%H%M%SZ")
    run_dir.mkdir(parents=True, exist_ok=False)

    from playwright.sync_api import expect, sync_playwright

    fixture = SyntheticKnowledgeFixture()
    report: dict[str, Any] = {
        "status": "FAIL",
        "recorded_utc": datetime.now(timezone.utc).isoformat(),
        "static_dir": str(static),
        "evidence_dir": str(run_dir),
        "synthetic_data_only": True,
        "synthetic_origin": ORIGIN,
        "external_requests_blocked": True,
    }
    page_errors: list[str] = []
    console_errors: list[str] = []
    request_failures: list[dict[str, str]] = []
    blocked_external: list[str] = []
    browser = None
    context = None
    page = None

    def route_request(route: Any) -> None:
        request = route.request
        parsed = urlsplit(request.url)
        path = unquote(parsed.path)
        if parsed.netloc != urlsplit(ORIGIN).netloc:
            blocked_external.append(request.url)
            route.abort("blockedbyclient")
            return

        if _is_api_path(path):
            response = fixture.handle(request.method, path, _parse_body(request.post_data))
            if response is None:
                route.fulfill(
                    status=501,
                    content_type="application/json",
                    body=json.dumps({"detail": f"未声明的合成接口：{request.method} {path}"}),
                )
                return
            status, payload = response
            route.fulfill(
                status=status,
                content_type="application/json",
                body=json.dumps(payload, ensure_ascii=False),
            )
            return

        relative = "index.html" if path in ("/", "/login") else path.removeprefix("/static/").lstrip("/")
        asset = (static / relative).resolve()
        if not asset.is_relative_to(static) or not asset.is_file():
            route.fulfill(status=404, body="Not found")
            return
        content_type = (
            "application/javascript"
            if asset.suffix == ".js"
            else mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
        )
        route.fulfill(status=200, content_type=content_type, body=asset.read_bytes())

    try:
        with sync_playwright() as engine:
            browser = engine.chromium.launch(
                headless=True,
                args=["--disable-background-networking", "--disable-component-update"],
            )
            context = browser.new_context(
                viewport={"width": 1440, "height": 1000},
                device_scale_factor=1,
                locale="zh-CN",
            )
            context.route("**/*", route_request)
            context.add_init_script(
                "localStorage.setItem('auth_token','synthetic-item-knowledge-verification');"
            )
            page = context.new_page()
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.on(
                "console",
                lambda message: console_errors.append(message.text)
                if message.type == "error"
                else None,
            )
            page.on(
                "requestfailed",
                lambda request: request_failures.append({
                    "url": request.url,
                    "error": (request.failure or "request_failed"),
                }),
            )

            page.goto(ORIGIN, wait_until="domcontentloaded")
            page.get_by_role("button", name="商品管理", exact=True).click()
            expect(page.get_by_role("heading", name="商品管理", exact=True)).to_be_visible()

            current_card = page.locator(".ios-card").filter(
                has=page.get_by_text(CURRENT_TITLE, exact=True)
            )
            expect(current_card).to_have_count(1)
            current_card.get_by_role(
                "button",
                name="知识档案 · 未建档",
                exact=True,
            ).click()
            expect(page.get_by_role("heading", name="商品知识档案", exact=True)).to_be_visible()
            page.get_by_role("button", name=re.compile("档案搬运")).click()
            expect(page.get_by_role("tab", name="从其他商品导入", exact=True)).to_be_visible()
            expect(page.get_by_role("tab", name="复制到其他商品", exact=True)).to_be_visible()
            source_radio = page.get_by_role(
                "radio",
                name=re.compile(re.escape(SOURCE_TITLE)),
            )
            expect(source_radio).to_be_visible()

            desktop_metrics = _layout_metrics(page)
            _assert_no_horizontal_overflow(desktop_metrics)
            page.screenshot(
                path=str(run_dir / "desktop-dual-tabs.png"),
                full_page=True,
                animations="disabled",
            )

            source_radio.click()
            page.get_by_role(
                "button",
                name="导入为当前商品草稿",
                exact=True,
            ).click()
            parent_overview = page.get_by_placeholder(
                re.compile("用自己的话描述这个商品")
            )
            expect(parent_overview).to_have_value(IMPORTED_OVERVIEW)
            assert len(fixture.import_requests) == 1, fixture.import_requests
            assert fixture.import_requests[0]["body"] == {
                "source_cookie_id": ACCOUNT_B,
                "source_item_id": CROSS_ACCOUNT_SOURCE,
                "publish": False,
            }, fixture.import_requests

            parent_overview.fill(REVISED_OVERVIEW)
            page.get_by_role("button", name=re.compile("档案搬运")).click()
            page.get_by_role("tab", name="复制到其他商品", exact=True).click()
            page.get_by_role(
                "checkbox",
                name=re.compile(re.escape(SAME_TARGET_TITLE)),
            ).check()
            page.get_by_role(
                "checkbox",
                name=re.compile(re.escape(CROSS_TARGET_TITLE)),
            ).check()
            page.screenshot(
                path=str(run_dir / "desktop-multi-target.png"),
                full_page=True,
                animations="disabled",
            )
            page.get_by_role(
                "button",
                name="保存草稿并覆盖所选 2 个商品草稿",
                exact=True,
            ).click()
            overwrite_dialog = page.get_by_role(
                "alertdialog",
                name="覆盖已有档案",
                exact=True,
            )
            expect(overwrite_dialog).to_be_visible()
            overwrite_dialog.get_by_role(
                "button",
                name="继续覆盖",
                exact=True,
            ).click()
            expect(page.get_by_text(re.compile("已覆盖 2 个商品草稿")).last).to_be_visible()

            assert len(fixture.draft_requests) == 1, fixture.draft_requests
            assert fixture.draft_requests[0]["body"]["profile"]["overview"]["text"] == REVISED_OVERVIEW
            assert len(fixture.copy_requests) == 1, fixture.copy_requests
            assert fixture.copy_requests[0]["body"] == {
                "targets": _expected_targets(),
                "publish": False,
            }, fixture.copy_requests
            assert fixture.draft_requests[0]["sequence"] < fixture.copy_requests[0]["sequence"]

            page.set_viewport_size({"width": 390, "height": 844})
            page.get_by_role("tab", name="从其他商品导入", exact=True).click()
            page.get_by_role("radio", name=re.compile(re.escape(SOURCE_TITLE))).click()
            page.get_by_role("checkbox", name="导入后直接发布", exact=True).check()
            page.get_by_role(
                "button",
                name="导入并发布为当前档案",
                exact=True,
            ).click()
            import_publish_dialog = page.get_by_role(
                "alertdialog",
                name="导入并直接发布",
                exact=True,
            )
            expect(import_publish_dialog).to_contain_text("AI 立即按新档案回复买家")
            mobile_import_metrics = _layout_metrics(page)
            _assert_no_horizontal_overflow(mobile_import_metrics)
            page.screenshot(
                path=str(run_dir / "mobile-import-publish-confirm.png"),
                full_page=False,
                animations="disabled",
            )
            import_publish_dialog.get_by_role(
                "button",
                name="导入并发布",
                exact=True,
            ).click()
            expect(page.get_by_placeholder(
                re.compile("用自己的话描述这个商品")
            )).to_have_value(IMPORTED_OVERVIEW)
            assert len(fixture.import_requests) == 2, fixture.import_requests
            assert fixture.import_requests[-1]["body"] == {
                "source_cookie_id": ACCOUNT_B,
                "source_item_id": CROSS_ACCOUNT_SOURCE,
                "publish": True,
            }, fixture.import_requests

            page.get_by_role("button", name=re.compile("档案搬运")).click()
            page.get_by_role("tab", name="复制到其他商品", exact=True).click()
            page.get_by_role("checkbox", name="覆盖后直接发布", exact=True).check()
            page.get_by_role(
                "checkbox",
                name=re.compile(re.escape(SAME_TARGET_TITLE)),
            ).check()
            page.get_by_role(
                "checkbox",
                name=re.compile(re.escape(CROSS_TARGET_TITLE)),
            ).check()
            page.get_by_role(
                "button",
                name="覆盖并发布所选 2 个商品档案",
                exact=True,
            ).click()
            copy_publish_dialog = page.get_by_role(
                "alertdialog",
                name="覆盖并直接发布",
                exact=True,
            )
            expect(copy_publish_dialog).to_contain_text("AI 立即按新档案回复买家")
            mobile_copy_metrics = _layout_metrics(page)
            _assert_no_horizontal_overflow(mobile_copy_metrics)
            page.screenshot(
                path=str(run_dir / "mobile-copy-publish-confirm.png"),
                full_page=False,
                animations="disabled",
            )
            copy_publish_dialog.get_by_role(
                "button",
                name="覆盖并发布",
                exact=True,
            ).click()
            expect(page.get_by_text(re.compile("已覆盖并发布 2 个商品档案")).last).to_be_visible()

            assert len(fixture.copy_requests) == 2, fixture.copy_requests
            assert fixture.copy_requests[-1]["body"] == {
                "targets": _expected_targets(),
                "publish": True,
            }, fixture.copy_requests
            mobile_final_metrics = _layout_metrics(page)
            _assert_no_horizontal_overflow(mobile_final_metrics)
            page.screenshot(
                path=str(run_dir / "mobile-transfer-result.png"),
                full_page=False,
                animations="disabled",
            )

            assert not fixture.unknown_requests, fixture.unknown_requests
            assert not page_errors, page_errors
            assert not console_errors, console_errors
            assert not blocked_external, blocked_external
            unexpected_failures = [
                failure
                for failure in request_failures
                if urlsplit(failure["url"]).netloc == urlsplit(ORIGIN).netloc
            ]
            assert not unexpected_failures, unexpected_failures

            report.update({
                "status": "PASS",
                "dual_tabs_visible": True,
                "import_returned_to_parent": True,
                "cross_account_import": True,
                "save_before_multi_target_copy": True,
                "multi_target_tuple_contract": True,
                "import_direct_publish_confirmed": True,
                "copy_direct_publish_confirmed": True,
                "desktop_metrics": desktop_metrics,
                "mobile_import_metrics": mobile_import_metrics,
                "mobile_copy_metrics": mobile_copy_metrics,
                "mobile_final_metrics": mobile_final_metrics,
            })
    except Exception as error:
        report["error_type"] = type(error).__name__
        report["error"] = str(error)
        if page is not None:
            try:
                page.screenshot(
                    path=str(run_dir / "failure.png"),
                    full_page=True,
                    timeout=5000,
                )
                (run_dir / "failure-page.txt").write_text(
                    page.locator("body").inner_text(timeout=5000),
                    encoding="utf-8",
                )
            except Exception:
                pass
    finally:
        if context is not None:
            try:
                context.close()
            except Exception:
                pass
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        report.update({
            "requests": fixture.requests,
            "import_requests": fixture.import_requests,
            "draft_requests": fixture.draft_requests,
            "copy_requests": fixture.copy_requests,
            "unknown_requests": fixture.unknown_requests,
            "page_errors": page_errors,
            "console_errors": console_errors,
            "request_failures": request_failures,
            "blocked_external": blocked_external,
            "screenshots": sorted(path.name for path in run_dir.glob("*.png")),
        })
        serialized = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        (run_dir / "result.json").write_text(serialized, encoding="utf-8")
        (OUTPUT_ROOT / "result.json").write_text(serialized, encoding="utf-8")
        print(json.dumps({
            "status": report["status"],
            "evidence": str(run_dir),
            "result": str(OUTPUT_ROOT / "result.json"),
        }, ensure_ascii=False))

    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())

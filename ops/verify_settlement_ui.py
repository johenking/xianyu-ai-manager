#!/usr/bin/env python3
"""Exercise the built settlement page against the real API and a disposable DB.

Every browser request is intercepted: assets come from the supplied local build
and settlement requests run through an in-process FastAPI TestClient. There is
no server, login profile, production account, or external platform connection.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import importlib.util
import json
import mimetypes
import sys
from pathlib import Path
import tempfile
from urllib.parse import urlsplit


PROJECT = Path(__file__).resolve().parents[1]
ORIGIN = "https://settlement.local.test"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--static-dir", required=True, type=Path)
    args = parser.parse_args()
    static = args.static_dir.resolve()
    if not (static / "index.html").is_file():
        parser.error("The supplied directory must contain the built index.html")
    evidence = PROJECT / "outputs/settlement-center-20260915" / datetime.now(timezone.utc).strftime("ui-%Y%m%dT%H%M%S%fZ")
    evidence.mkdir(parents=True, exist_ok=False)
    import pytest
    from loguru import logger
    from playwright.sync_api import sync_playwright, expect

    logger.remove()
    logger.add(sys.stderr, level="WARNING")

    spec = importlib.util.spec_from_file_location("settlement_integration_fixture", PROJECT / "tests/test_settlement_integration.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("The integration fixture could not be loaded")
    fixture_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture_module)
    responses: list[dict] = []
    errors: list[str] = []
    report: dict = {"status": "FAIL", "synthetic_data_only": True, "external_browser_requests_blocked": True}

    with tempfile.TemporaryDirectory(prefix="settlement-ui-") as temporary, pytest.MonkeyPatch.context() as patch:
        patch.setenv("PYTHONDONTWRITEBYTECODE", "1")
        generator = fixture_module.stack.__wrapped__(Path(temporary), patch)
        fixture = next(generator)
        client, db = fixture["client"], fixture["db"]
        with db.lock, db.conn:
            db.conn.execute("UPDATE cookies SET remark='示例账号 A' WHERE id='integration-a'")
            db.conn.execute("UPDATE cookies SET remark='示例账号 B' WHERE id='integration-b'")
        fixture_module.add_order(fixture, "demo-a-sale", 160000)
        fixture_module.add_order(fixture, "demo-a-other", 20000, item="unrelated")
        fixture_module.add_order(fixture, "demo-b-sale", 85000, account="integration-b")
        fixture_module.add_order(fixture, "demo-b-other", 5000, account="integration-b", item="unrelated")
        first = fixture_module.confirm(fixture, fixture_module.draft(
            fixture, polish_fee_cents=10000, exclusion={"mode": "auto", "item_ids": ["unrelated"]},
        ))
        second = fixture_module.draft(
            fixture, "integration-b", polish_fee_cents=5000, exclusion={"mode": "auto", "item_ids": ["unrelated"]},
        )
        payment = client.post(f"/api/settlements/periods/{first['id']}/receipts", json={
            "idempotency_key": "demo-initial-payment", "amount_cents": 30000, "note": "示例：第一笔转款",
        })
        if payment.status_code not in (200, 201):
            raise AssertionError(payment.text)

        def route_request(route):
            request = route.request
            url = urlsplit(request.url)
            path = url.path
            if url.netloc != "settlement.local.test":
                route.abort("blockedbyclient")
                return
            if path.startswith("/api/settlements"):
                response = client.request(request.method, path + ("?" + url.query if url.query else ""),
                                          content=request.post_data, headers={"Content-Type": "application/json"})
                responses.append({"method": request.method, "path": path, "status": response.status_code})
                route.fulfill(status=response.status_code, content_type="application/json", body=response.content)
                return
            if path == "/verify":
                route.fulfill(json={"authenticated": True, "user_id": fixture["owner"], "username": "验收演示", "is_admin": False})
                return
            if path.startswith("/api/") or path.startswith("/analytics/"):
                # The initial dashboard is not under test. Navigation remains
                # available while its deliberately disconnected data is shown.
                route.fulfill(status=503, json={"detail": "离线验收仅连接结算数据"})
                return
            relative = "index.html" if path in ("/", "/login") else path.removeprefix("/static/").lstrip("/")
            asset = (static / relative).resolve()
            if not asset.is_relative_to(static) or not asset.is_file():
                route.fulfill(status=404, body="Not found")
                return
            content_type = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
            if asset.suffix == ".js":
                content_type = "application/javascript"
            route.fulfill(status=200, content_type=content_type, body=asset.read_bytes())

        page = None
        try:
            with sync_playwright() as engine:
                browser = engine.chromium.launch(headless=True, args=["--disable-background-networking", "--disable-component-update"])
                context = browser.new_context(viewport={"width": 1440, "height": 1000}, device_scale_factor=1, locale="zh-CN", accept_downloads=True)
                context.route("**/*", route_request)
                context.add_init_script("localStorage.setItem('auth_token', 'synthetic-settlement-verification');")
                page = context.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(ORIGIN, wait_until="domcontentloaded")
                page.get_by_role("button", name="结算中心", exact=True).click()
                expect(page.get_by_role("heading", name="结算中心", exact=True)).to_be_visible()
                page.get_by_role("button", name="上一期", exact=True).click()
                expect(page.get_by_text("示例账号 A", exact=True).first).to_be_visible()
                expect(page.get_by_text("示例账号 B", exact=True).first).to_be_visible()
                page.screenshot(path=str(evidence / "desktop-current.png"), full_page=True, animations="disabled")
                desktop_widths = page.evaluate("({viewport: innerWidth, document: document.documentElement.scrollWidth})")
                if desktop_widths["document"] > desktop_widths["viewport"]:
                    raise AssertionError(f"Desktop page overflows: {desktop_widths}")

                page.get_by_role("tab", name="合作与规则", exact=True).click()
                expect(page.get_by_role("button", name="编辑模板 独立验收四六三七", exact=True)).to_be_visible()
                page.screenshot(path=str(evidence / "desktop-rules.png"), full_page=True, animations="disabled")
                page.get_by_role("tab", name="历史账单", exact=True).click()
                expect(page.get_by_text("示例账号 A", exact=True).first).to_be_visible()
                page.screenshot(path=str(evidence / "desktop-history.png"), full_page=True, animations="disabled")
                page.get_by_role("tab", name="本期结算", exact=True).click()
                second_row = page.get_by_role("row").filter(has=page.get_by_text("示例账号 B", exact=True))
                second_row.get_by_role("button", name="详情", exact=True).click()
                # Saving changed fees and confirming are deliberately separate
                # user actions. The browser talks to the real strict API model.
                fee = page.get_by_label("对方自付擦亮费（元）")
                expect(fee).to_be_visible()
                fee.fill("60.00")
                expect(page.get_by_role("button", name="确认冻结", exact=True)).to_be_disabled()
                page.get_by_role("button", name="保存并重新核算", exact=True).click()
                expect(page.get_by_role("button", name="确认冻结", exact=True)).to_be_enabled()
                changed_bill = client.get(f"/api/settlements/periods/{second['id']}").json()["bill"]
                if changed_bill["polish_fee_cents"] != 6000 or changed_bill["owner_share_cents"] != 31600:
                    raise AssertionError("The UI fee edit did not produce the expected 316.00 share")
                fee.fill("50.00")
                page.get_by_role("button", name="保存并重新核算", exact=True).click()
                expect(page.get_by_role("button", name="确认冻结", exact=True)).to_be_enabled()
                page.screenshot(path=str(evidence / "desktop-bill-draft.png"), animations="disabled")
                page.get_by_role("button", name="确认冻结", exact=True).click()
                confirmation = page.get_by_role("alertdialog", name="确认并冻结本期账单", exact=True)
                expect(confirmation).to_contain_text("320")
                confirmation.get_by_role("button", name="确认冻结", exact=True).click()
                expect(page.get_by_text("分次收款", exact=True)).to_be_visible()
                page.get_by_label("本次收款金额").fill("120.00")
                page.get_by_label("收款备注").fill("界面验收：第一笔")
                page.get_by_role("button", name="记一笔收款", exact=True).click()
                expect(page.get_by_text("界面验收", exact=False)).to_be_visible()
                collected_bill = client.get(f"/api/settlements/periods/{second['id']}").json()["bill"]
                if collected_bill["received_cents"] != 12000 or collected_bill["outstanding_cents"] != 20000:
                    raise AssertionError("The UI partial receipt did not leave 200.00 outstanding")
                with page.expect_download() as downloaded:
                    page.get_by_role("button", name="导出 CSV", exact=True).click()
                downloaded.value.save_as(str(evidence / "example-bill.csv"))
                page.screenshot(path=str(evidence / "desktop-bill-confirmed.png"), animations="disabled")
                page.get_by_role("button", name="关闭弹窗", exact=True).click()
                page.set_viewport_size({"width": 390, "height": 844})
                expect(page.get_by_text("示例账号 A", exact=True).first).to_be_visible()
                page.evaluate("window.scrollTo(0, 0)")
                page.wait_for_function("document.querySelector('aside').getBoundingClientRect().right <= 1", timeout=5000)
                page.screenshot(path=str(evidence / "mobile-current.png"), full_page=True, animations="disabled")
                mobile_widths = page.evaluate("({viewport: innerWidth, document: document.documentElement.scrollWidth})")
                if mobile_widths["document"] > mobile_widths["viewport"]:
                    raise AssertionError(f"Mobile page overflows: {mobile_widths}")
                first_row = page.get_by_role("row").filter(has=page.get_by_text("示例账号 A", exact=True))
                first_row.get_by_role("button", name="详情", exact=True).click()
                expect(page.get_by_text("分次收款", exact=True)).to_be_visible()
                page.screenshot(path=str(evidence / "mobile-bill.png"), animations="disabled")
                mobile_dialog_widths = page.evaluate("({viewport: innerWidth, document: document.documentElement.scrollWidth})")
                if mobile_dialog_widths["document"] > mobile_dialog_widths["viewport"]:
                    raise AssertionError(f"Mobile dialog overflows: {mobile_dialog_widths}")
                failed_requests = [response for response in responses if response["status"] >= 400]
                if errors or failed_requests:
                    raise AssertionError({"page_errors": errors, "failed_settlement_requests": failed_requests})
                report.update(status="PASS", desktop_widths=desktop_widths, mobile_widths=mobile_widths,
                              mobile_dialog_widths=mobile_dialog_widths,
                              fee_edit_round_trip=True, separate_review_and_confirm=True,
                              partial_receipt_round_trip=True, csv_export=True,
                              fixture_owner_share_cents=first["owner_share_cents"] + second["owner_share_cents"])
                context.close()
                browser.close()
        except Exception as exc:
            report["error"] = str(exc)
            if page is not None and not page.is_closed():
                try:
                    page.screenshot(path=str(evidence / "failure.png"), full_page=True, timeout=5000)
                    (evidence / "failure-page.txt").write_text(page.locator("body").inner_text(timeout=5000), encoding="utf-8")
                except Exception:
                    pass
            raise
        finally:
            report.update(requests=responses, page_errors=errors)
            (evidence / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            try:
                next(generator)
            except StopIteration:
                pass
            print(json.dumps({"status": report["status"], "evidence": str(evidence)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

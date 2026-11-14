#!/usr/bin/env python3
"""Clone the current designated fixed-reply behavior to the France account.

The source account is read live from production and must already satisfy the
fixed-reply contract. Only the target account's default-reply fields, AI switch,
and the reply text of an already-identical 10-keyword trigger set may change.
No messages are sent and the application is not reloaded.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

CONTAINER = "app-a-cloud-app-a-1"
RELEASE = Path("/opt/app-suite-cloud/releases/cutover-20260827")
SOURCE_LABELS = ("小小杂货铺", "小小炸货铺")
TARGET_PRIMARY_LABEL = "法国鱼"
TARGET_FALLBACK_LABEL = "法国"
NEW_SHARE = "【闲鱼】https://m.tb.cn/h.8tbmIB6?tk=QbiQTjEwlgK HU591 「快来捡漏【助力好友重置服务】」\n点击链接直接打开"
PREFIX = "到这个商品询问："
SUFFIX = "哦，原支付方式失效。"
REQUIRED_RUNTIME_MARKERS = (
    "async def get_default_reply(",
    "force_default = bool(default_reply.get('enabled')) and not ai_reply_engine.is_ai_enabled(self.cookie_id)",
    "if '确认收货' in raw_event or '交易成功' in raw_event:",
    "if not settings.get('enabled') or not settings.get('reply_content'):",
)


def require(ok: bool, code: str) -> None:
    if not ok:
        raise RuntimeError(code)


def sha(value: object) -> str:
    return hashlib.sha256(str(value).encode()).hexdigest()


def file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def private_json(path: Path, value: object) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _matches(rows, labels):
    return [row for row in rows if any(label in "|".join(str(v or "") for v in row[2:]) for label in labels)]


def identities(conn):
    rows = conn.execute("SELECT id,user_id,remark,xianyu_nick FROM cookies").fetchall()
    source = _matches(rows, SOURCE_LABELS)
    require(len(source) == 1, "source_account_not_unique")
    target = _matches(rows, (TARGET_PRIMARY_LABEL,))
    if not target:
        target = _matches(rows, (TARGET_FALLBACK_LABEL,))
    require(len(target) == 1, "target_account_not_unique")
    require(source[0][0] != target[0][0], "source_and_target_same_account")
    require(source[0][1] is not None and target[0][1] is not None, "account_owner_missing")
    return source[0], target[0]


def default_state(conn, cid):
    row = conn.execute(
        "SELECT enabled,reply_content,reply_image_url,reply_once FROM default_replies WHERE cookie_id=?",
        (cid,),
    ).fetchone()
    ai = conn.execute("SELECT ai_enabled FROM ai_reply_settings WHERE cookie_id=?", (cid,)).fetchone()
    require(row is not None and ai is not None, "account_settings_missing")
    return {"enabled": row[0], "reply": row[1] or "", "image": row[2], "once": row[3], "ai": ai[0]}


def keyword_rows(conn, cid):
    rows = conn.execute(
        "SELECT keyword,reply,item_id,type,image_url FROM keywords WHERE cookie_id=? ORDER BY keyword,item_id,type,image_url",
        (cid,),
    ).fetchall()
    return [tuple(row) for row in rows]


def source_contract(conn, source_id):
    state = default_state(conn, source_id)
    require((state["enabled"], state["ai"], state["once"]) == (1, 0, 0), "source_switch_contract_changed")
    require(not state["image"], "source_default_image_changed")
    rows = keyword_rows(conn, source_id)
    require(len(rows) == 10, "source_keyword_count_changed")
    require(all(row[1] == state["reply"] and row[3] == "text" and not row[4] for row in rows),
            "source_keyword_contract_changed")
    text = state["reply"]
    start = text.find("【闲鱼】")
    end_marker = "点击链接直接打开"
    end = text.find(end_marker)
    require(start >= 0 and end >= start, "source_share_block_missing")
    end += len(end_marker)
    require(text[:start] == PREFIX and text[end:] == SUFFIX, "source_copy_structure_changed")
    wanted = text[:start] + NEW_SHARE + text[end:]
    require(wanted.startswith(PREFIX + "【闲鱼】https://"), "new_link_not_raw_https")
    require(wanted.endswith(SUFFIX), "new_copy_suffix_changed")
    return state, rows, wanted


def target_contract(conn, target_id):
    state = default_state(conn, target_id)
    require(not state["image"], "target_default_image_requires_manual_review")
    rows = keyword_rows(conn, target_id)
    require(all(row[3] == "text" and not row[4] for row in rows), "target_keyword_type_or_image_differs")
    status = conn.execute("SELECT enabled FROM cookie_status WHERE cookie_id=?", (target_id,)).fetchone()
    require(status is None or status[0] == 1, "target_listener_disabled")
    return state, rows


def protected_hash(conn, target_id):
    snapshot = {}
    for table in ("default_replies", "keywords", "ai_reply_settings", "cookie_status",
                  "ai_provider_profiles", "system_settings", "item_info", "delivery_rules"):
        try:
            cursor = conn.execute("SELECT * FROM " + table)
        except sqlite3.OperationalError:
            if table == "delivery_rules":
                continue
            raise
        columns = [d[0] for d in cursor.description]
        rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
        if table == "default_replies":
            for row in rows:
                if row.get("cookie_id") == target_id:
                    for key in ("enabled", "reply_content", "reply_image_url", "reply_once"):
                        if key in row:
                            row[key] = "<authorized-target-default>"
        elif table == "ai_reply_settings":
            for row in rows:
                if row.get("cookie_id") == target_id:
                    row["ai_enabled"] = "<authorized-target-ai-switch>"
        elif table == "keywords":
            rows = [row for row in rows if row.get("cookie_id") != target_id]
        snapshot[table] = sorted(json.dumps(row, ensure_ascii=False, sort_keys=True, default=str) for row in rows)
    return sha(json.dumps(snapshot, ensure_ascii=False, sort_keys=True))


def sanitized_state(conn, source_id, target_id):
    src, _src_keywords, wanted = source_contract(conn, source_id)
    tgt, tgt_keywords = target_contract(conn, target_id)
    return {
        "source_fixed_contract": True,
        "source_content_sha256": sha(src["reply"]),
        "target_default_enabled": int(bool(tgt["enabled"])),
        "target_ai_enabled": int(bool(tgt["ai"])),
        "target_reply_once": int(bool(tgt["once"])),
        "target_keyword_count": len(tgt_keywords),
        "target_keywords_preserved": True,
        "target_keywords_text_only_no_image": True,
        "target_content_sha256": sha(tgt["reply"]),
        "wanted_content_sha256": sha(wanted),
        "raw_https_link_preserved": "https://m.tb.cn/h.8tbmIB6?tk=QbiQTjEwlgK" in wanted,
    }


def mutate(conn, mode: str, backup: Path):
    conn.execute("BEGIN IMMEDIATE")
    try:
        source, target = identities(conn)
        source_id, target_id = source[0], target[0]
        source_state, source_keywords, wanted = source_contract(conn, source_id)
        target_state, target_keywords = target_contract(conn, target_id)
        protected_before = protected_hash(conn, target_id)
        source_before = sha(json.dumps([source_state, source_keywords], ensure_ascii=False, default=str))

        if mode == "apply":
            already = (
                (target_state["enabled"], target_state["ai"], target_state["once"]) == (1, 0, 0)
                and target_state["reply"] == wanted
                and all(row[1] == wanted for row in target_keywords)
            )
            if already:
                conn.rollback()
                return {"status": "ALREADY_SET", **sanitized_state(conn, source_id, target_id)}
            private_json(backup, {
                "source_account_hash": sha(source_id),
                "target_account_hash": sha(target_id),
                "target_default": target_state,
                "target_keywords": target_keywords,
                "wanted_content_sha256": sha(wanted),
                "protected_hash": protected_before,
                "source_state_hash": source_before,
            })
            wanted_enabled, wanted_ai, wanted_once = 1, 0, 0
            wanted_reply = wanted
        else:
            saved = json.loads(backup.read_text())
            require(saved["source_account_hash"] == sha(source_id) and saved["target_account_hash"] == sha(target_id),
                    "restore_account_scope_changed")
            require(saved["wanted_content_sha256"] == sha(wanted), "restore_wanted_content_changed")
            require(saved["protected_hash"] == protected_before, "restore_protected_configuration_drift")
            require(saved["source_state_hash"] == source_before, "restore_source_fixed_reply_changed")
            require((target_state["enabled"], target_state["ai"], target_state["once"]) == (1, 0, 0),
                    "restore_target_switches_changed")
            require(target_state["reply"] == wanted and all(row[1] == wanted for row in target_keywords),
                    "restore_target_content_changed")
            previous = saved["target_default"]
            wanted_enabled, wanted_ai, wanted_once = previous["enabled"], previous["ai"], previous["once"]
            wanted_reply = previous["reply"]

        changes_before = conn.total_changes
        one = conn.execute(
            "UPDATE default_replies SET enabled=?,reply_content=?,reply_once=? WHERE cookie_id=?",
            (wanted_enabled, wanted_reply, wanted_once, target_id),
        ).rowcount
        two = conn.execute(
            "UPDATE ai_reply_settings SET ai_enabled=? WHERE cookie_id=?",
            (wanted_ai, target_id),
        ).rowcount
        keyword_count = len(target_keywords)
        if mode == "apply":
            keyword_updates = conn.execute(
                "UPDATE keywords SET reply=? WHERE cookie_id=?", (wanted_reply, target_id)
            ).rowcount
            require(keyword_updates == keyword_count, "unexpected_keyword_write_scope")
        else:
            saved_rows = json.loads(backup.read_text())["target_keywords"]
            require(len(saved_rows) == keyword_count, "restore_backup_keyword_count_changed")
            deleted = conn.execute("DELETE FROM keywords WHERE cookie_id=?", (target_id,)).rowcount
            require(deleted == keyword_count, "restore_keyword_delete_scope_changed")
            for keyword, reply, item_id, kind, image_url in saved_rows:
                conn.execute(
                    "INSERT INTO keywords(cookie_id,keyword,reply,item_id,type,image_url) VALUES(?,?,?,?,?,?)",
                    (target_id, keyword, reply, item_id, kind, image_url),
                )
            keyword_updates = keyword_count
        require(one == 1 and two == 1, "unexpected_switch_write_scope")
        expected_changes = (2 + keyword_count) if mode == "apply" else (2 + 2 * keyword_count)
        require(conn.total_changes - changes_before == expected_changes, "unexpected_total_change_count")
        require(protected_hash(conn, target_id) == protected_before, "unrelated_configuration_changed")
        require(sha(json.dumps([source_contract(conn, source_id)[0], source_contract(conn, source_id)[1]],
                               ensure_ascii=False, default=str)) == source_before,
                "source_fixed_reply_changed_during_transaction")

        after = default_state(conn, target_id)
        rows_after = keyword_rows(conn, target_id)
        require((after["enabled"], after["ai"], after["once"]) == (wanted_enabled, wanted_ai, wanted_once),
                "target_switch_readback_failed")
        if mode == "apply":
            require(after["reply"] == wanted_reply and all(row[1] == wanted_reply for row in rows_after),
                    "target_content_readback_failed")
        else:
            require(after["reply"] == wanted_reply and rows_after == [tuple(row) for row in saved_rows],
                    "target_restore_readback_failed")
        conn.commit()
        return {
            "status": "APPLIED" if mode == "apply" else "RESTORED",
            "default_rows_updated": one,
            "ai_rows_updated": two,
            "keyword_rows_updated": keyword_updates,
            "protected_settings_unchanged": True,
            "source_account_unchanged": True,
            "content_sha256": sha(wanted_reply),
        }
    except Exception:
        conn.rollback()
        raise


def runtime_guard():
    xianyu = Path("/app/XianyuAutoAsync.py")
    db = Path("/app/db_manager.py")
    require(xianyu.is_file() and db.is_file(), "runtime_source_missing")
    source = xianyu.read_text()
    db_source = db.read_text()
    require(all(marker in source for marker in REQUIRED_RUNTIME_MARKERS), "fixed_reply_runtime_contract_changed")
    require("def get_default_reply(" in db_source and "def get_keywords_with_type(" in db_source,
            "fixed_reply_db_contract_changed")
    return {"XianyuAutoAsync.py": file_sha(xianyu), "db_manager.py": file_sha(db)}


def container_action(mode: str, unit: str):
    source_before = runtime_guard()
    path = Path(os.getenv("DB_PATH") or "/app/data/xianyu_data.db").resolve()
    require(path.is_file(), "database_missing")
    backup = Path("/app/data/backups") / (unit + ".json")
    require(backup.parent.is_dir(), "persistent_backup_directory_missing")
    if mode == "verify":
        conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
        try:
            source, target = identities(conn)
            result = {"status": "VERIFIED", **sanitized_state(conn, source[0], target[0])}
        finally:
            conn.close()
    else:
        conn = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=10)
        try:
            result = mutate(conn, mode, backup)
        finally:
            conn.close()
        readback = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
        try:
            source, target = identities(readback)
            result.update(sanitized_state(readback, source[0], target[0]))
            if mode == "apply":
                require(result["target_default_enabled"] == 1 and result["target_ai_enabled"] == 0
                        and result["target_reply_once"] == 0, "postcommit_switch_readback_failed")
                require(result["target_content_sha256"] == result["wanted_content_sha256"],
                        "postcommit_content_readback_failed")
        finally:
            readback.close()
    require(runtime_guard() == source_before, "runtime_source_changed_during_action")
    if mode in ("apply", "restore") and result["status"] != "ALREADY_SET":
        require(backup.is_file() and backup.stat().st_mode & 0o777 == 0o600, "private_backup_missing")
        result["private_backup_created"] = True
    result["runtime_source_unchanged"] = True
    print(json.dumps(result, ensure_ascii=False))


def run(args, data=None, timeout=70):
    response = subprocess.run(args, input=data, text=True, capture_output=True, timeout=timeout)
    if response.returncode:
        codes = [line for line in response.stderr.splitlines() if line.startswith("FRANCE_FIXED_REPLY_ERROR:")]
        raise RuntimeError(codes[-1] if codes else "command_exit_" + str(response.returncode))
    return response.stdout


def server_action(mode: str, unit: str, source: str):
    with (RELEASE / ".ai-quality-release.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        before = json.loads(run(["docker", "inspect", CONTAINER]))[0]
        require(before["State"].get("Health", {}).get("Status") == "healthy", "container_not_healthy")
        result = json.loads(run([
            "docker", "exec", "-i", "-w", "/app", before["Id"], "python3", "-", mode,
            "--container", "--unit", unit,
        ], source))
        after = json.loads(run(["docker", "inspect", CONTAINER]))[0]
        require((before["Id"], before["State"]["StartedAt"], before["RestartCount"]) ==
                (after["Id"], after["State"]["StartedAt"], after["RestartCount"]), "container_changed")
        require(after["State"].get("Health", {}).get("Status") == "healthy", "postcheck_unhealthy")
        ready = json.loads(run(["docker", "exec", before["Id"], "python3", "-c",
            "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=8).read().decode())"]))
        require(ready.get("status") == "ready", "readiness_failed")
        result.update(
            unit=unit,
            container_unchanged=True,
            healthy=True,
            ready=True,
            application_reloads=0,
            test_messages_sent=0,
            verified_at_utc=datetime.now(timezone.utc).isoformat(),
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("apply", "verify", "restore"))
    parser.add_argument("--unit")
    parser.add_argument("--container", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--server", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    unit = args.unit or ("france-fixed-reply-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    require(re.fullmatch(r"france-fixed-reply-\d{8}T\d{12}Z", unit), "invalid_unit")
    require(args.mode != "restore" or args.unit is not None, "restore_requires_original_unit")
    if args.container:
        container_action(args.mode, unit)
        return
    source = globals().get("_SOURCE") or Path(__file__).read_text()
    if args.server:
        server_action(args.mode, unit, source)
        return
    sys.dont_write_bytecode = True
    project = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("france_transport", project / "ops/settlement_workspace_prepare.py")
    transport = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(transport)
    payload = "_SOURCE=" + repr(source) + "\nexec(compile(_SOURCE,'<france-fixed-reply>','exec'))\n"
    command = "sudo -n python3 - " + args.mode + " --server --unit " + unit
    destination = project / "outputs/france-fixed-reply-20260917" / unit / (args.mode + "-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    destination.mkdir(parents=True, exist_ok=False)
    private_json(destination / "attempt.json", {"unit": unit, "mode": args.mode, "source_sha256": sha(source)})
    result = json.loads(run(transport.ssh_command() + [command], payload))
    private_json(destination / "result.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        detail = str(exc) if isinstance(exc, RuntimeError) else f"{type(exc).__name__}:{exc}"
        print("FRANCE_FIXED_REPLY_ERROR:" + detail, file=sys.stderr)
        raise SystemExit(1)

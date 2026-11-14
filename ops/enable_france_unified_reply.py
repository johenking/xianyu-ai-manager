#!/usr/bin/env python3
"""把唯一“法国”账号切为固定回复；精确备份、事务写入、独立回读与定点恢复。"""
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


TARGET_SHA = "239981e1aff3c75aa03e7be784648d4c5a8bfb15873005a3f54acf05e893aeb8"
TARGET_LABEL = "法国"
EXPECTED_SOURCE_SHA = "d205f2dd44c6262ce302fb24a83d9834ef20b04fb091ee41af87a753c8865e14"
PRIOR_SOURCE_SHA = "a26e030a4b9e48b090ccaf718b01b187ed4f72b568791d334286a5e7213427c0"
SHARE_BLOCK = (
    "【闲鱼】https://m.tb.cn/h.8tbmIB6?tk=QbiQTjEwlgK HU591 "
    "「快来捡漏【助力好友重置服务】」\n点击链接直接打开"
)
FIXED_TEXT = "到这个商品询问：" + SHARE_BLOCK + "哦，原支付方式失效。"
CONTAINER = "app-a-cloud-app-a-1"
RELEASE = Path("/opt/app-suite-cloud/releases/cutover-20260827")
EXPECTED_SCHEMA = "2026091602"


def require(ok, code):
    if not ok:
        raise RuntimeError(code)


def sha(value):
    data = value if isinstance(value, bytes) else str(value).encode()
    return hashlib.sha256(data).hexdigest()


def private_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def identify(conn):
    matches = [
        row
        for row in conn.execute("SELECT id,user_id,remark,xianyu_nick FROM cookies")
        if sha(row[0]) == TARGET_SHA
    ]
    require(len(matches) == 1, "target_not_unique")
    cid, owner, remark, nick = matches[0]
    require(
        owner is not None and any(TARGET_LABEL in str(value or "") for value in (remark, nick)),
        "target_identity_changed",
    )
    return cid, owner


def table_exists(conn, table):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def protected_hash(conn, cid):
    """授权字段归一化后，其他配置必须逐字保持。"""
    tables = (
        "cookies",
        "default_replies",
        "keywords",
        "ai_reply_settings",
        "cookie_status",
        "system_settings",
        "ai_provider_profiles",
        "item_replay",
        "ai_faq_entries",
        "ai_training_rules",
    )
    snapshot = {}
    for table in tables:
        if not table_exists(conn, table):
            snapshot[table] = "<absent>"
            continue
        cursor = conn.execute("SELECT rowid,* FROM " + table)
        columns = [item[0] for item in cursor.description]
        rows = [dict(zip(columns, row)) for row in cursor]
        normalized = []
        for row in rows:
            if table == "default_replies" and row.get("cookie_id") == cid:
                continue
            if table == "keywords" and row.get("cookie_id") == cid:
                row["reply"] = "<authorized-fixed-reply>"
            if table == "ai_reply_settings" and row.get("cookie_id") == cid:
                row["ai_enabled"] = "<authorized-ai-switch>"
            normalized.append(json.dumps(row, ensure_ascii=False, sort_keys=True, default=str))
        snapshot[table] = sorted(normalized)
    return sha(json.dumps(snapshot, ensure_ascii=False, sort_keys=True))


def read_state(conn, cid):
    default = conn.execute(
        "SELECT enabled,reply_content,reply_image_url,reply_once FROM default_replies WHERE cookie_id=?",
        (cid,),
    ).fetchone()
    ai = conn.execute(
        "SELECT ai_enabled FROM ai_reply_settings WHERE cookie_id=?", (cid,)
    ).fetchone()
    require(ai is not None, "ai_settings_missing")
    keywords = [
        {
            "rowid": row[0],
            "keyword": row[1],
            "reply": row[2],
            "item_id": row[3],
            "type": row[4],
            "image_url": row[5],
        }
        for row in conn.execute(
            "SELECT rowid,keyword,reply,item_id,type,image_url FROM keywords "
            "WHERE cookie_id=? ORDER BY rowid",
            (cid,),
        )
    ]
    return {
        "default": list(default) if default is not None else None,
        "ai_enabled": ai[0],
        "keywords": keywords,
    }


def require_before(state):
    require(state["default"] is None, "unexpected_existing_default_reply")
    require(state["ai_enabled"] == 1, "unexpected_ai_switch_before")
    require(len(state["keywords"]) == 5, "unexpected_keyword_count_before")
    require(
        all(
            (row["type"] in (None, "text"))
            and not row["item_id"]
            and not row["image_url"]
            for row in state["keywords"]
        ),
        "keyword_scope_before_changed",
    )


def require_after(state, backup_keywords=None):
    require(
        state["default"] == [1, FIXED_TEXT, None, 0]
        or state["default"] == [1, FIXED_TEXT, "", 0],
        "fixed_default_readback_failed",
    )
    require(state["ai_enabled"] == 0, "ai_disable_readback_failed")
    require(len(state["keywords"]) == 5, "keyword_count_after_changed")
    require(all(row["reply"] == FIXED_TEXT for row in state["keywords"]), "keyword_reply_readback_failed")
    if backup_keywords is not None:
        before = [{key: row[key] for key in ("rowid", "keyword", "item_id", "type", "image_url")}
                  for row in backup_keywords]
        after = [{key: row[key] for key in ("rowid", "keyword", "item_id", "type", "image_url")}
                 for row in state["keywords"]]
        require(after == before, "keyword_identity_changed")


def state_fingerprint(state):
    sanitized = {
        "default": state["default"],
        "ai_enabled": state["ai_enabled"],
        "keywords": [
            {
                "rowid": row["rowid"],
                "keyword_sha256": sha(row["keyword"]),
                "reply_sha256": sha(row["reply"] or ""),
                "item_id_present": bool(row["item_id"]),
                "type": row["type"],
                "image_present": bool(row["image_url"]),
            }
            for row in state["keywords"]
        ],
    }
    return sha(json.dumps(sanitized, ensure_ascii=False, sort_keys=True))


def mutate(conn, mode, backup_path):
    conn.execute("BEGIN IMMEDIATE")
    try:
        cid, owner = identify(conn)
        current = read_state(conn, cid)
        protected = protected_hash(conn, cid)
        if mode == "apply":
            require_before(current)
            backup = {
                "cookie_id": cid,
                "owner_id": owner,
                "target_sha256": TARGET_SHA,
                "before": current,
                "after_content_sha256": sha(FIXED_TEXT),
                "protected_hash": protected,
            }
            private_json(backup_path, backup)
            changes = conn.total_changes
            one = conn.execute(
                "INSERT INTO default_replies"
                "(cookie_id,enabled,reply_content,reply_image_url,reply_once,updated_at) "
                "VALUES(?,1,?,NULL,0,CURRENT_TIMESTAMP)",
                (cid, FIXED_TEXT),
            ).rowcount
            ai = conn.execute(
                "UPDATE ai_reply_settings SET ai_enabled=0 WHERE cookie_id=? AND ai_enabled=1",
                (cid,),
            ).rowcount
            keyword_updates = 0
            for row in current["keywords"]:
                keyword_updates += conn.execute(
                    "UPDATE keywords SET reply=? WHERE rowid=? AND cookie_id=? AND reply IS ?",
                    (FIXED_TEXT, row["rowid"], cid, row["reply"]),
                ).rowcount
            require(
                (one, ai, keyword_updates, conn.total_changes - changes) == (1, 1, 5, 7),
                "unexpected_apply_write_scope",
            )
            after = read_state(conn, cid)
            require_after(after, current["keywords"])
            status = "APPLIED"
        else:
            backup = json.loads(Path(backup_path).read_text())
            require(
                (backup.get("cookie_id"), backup.get("owner_id"), backup.get("target_sha256"))
                == (cid, owner, TARGET_SHA),
                "restore_identity_changed",
            )
            require_after(current, backup["before"]["keywords"])
            require(protected == backup["protected_hash"], "restore_protected_configuration_drift")
            changes = conn.total_changes
            one = conn.execute(
                "DELETE FROM default_replies WHERE cookie_id=? AND enabled=1 AND reply_content=? "
                "AND reply_once=0 AND (reply_image_url IS NULL OR reply_image_url='')",
                (cid, FIXED_TEXT),
            ).rowcount
            ai = conn.execute(
                "UPDATE ai_reply_settings SET ai_enabled=1 WHERE cookie_id=? AND ai_enabled=0",
                (cid,),
            ).rowcount
            keyword_updates = 0
            for row in backup["before"]["keywords"]:
                keyword_updates += conn.execute(
                    "UPDATE keywords SET reply=? WHERE rowid=? AND cookie_id=? AND reply=?",
                    (row["reply"], row["rowid"], cid, FIXED_TEXT),
                ).rowcount
            require(
                (one, ai, keyword_updates, conn.total_changes - changes) == (1, 1, 5, 7),
                "unexpected_restore_write_scope",
            )
            after = read_state(conn, cid)
            require(after == backup["before"], "restore_readback_failed")
            status = "RESTORED"
        require(protected_hash(conn, cid) == protected, "protected_configuration_changed")
        conn.commit()
        return {
            "status": status,
            "default_rows_changed": one,
            "ai_rows_changed": ai,
            "keyword_rows_changed": keyword_updates,
            "content_sha256": sha(FIXED_TEXT) if status == "APPLIED" else None,
            "protected_settings_sha256": protected,
            "state_sha256": state_fingerprint(after),
            "other_settings_unchanged": True,
        }
    except Exception:
        conn.rollback()
        raise


def independent_readback(path, expect_fixed):
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
    try:
        conn.execute("BEGIN")
        cid, _ = identify(conn)
        state = read_state(conn, cid)
        if expect_fixed:
            require_after(state)
        else:
            require_before(state)
        return {
            "state_sha256": state_fingerprint(state),
            "default_enabled": 1 if expect_fixed else None,
            "ai_enabled": state["ai_enabled"],
            "keyword_count": len(state["keywords"]),
            "keyword_replies_fixed": sum(row["reply"] == FIXED_TEXT for row in state["keywords"]),
        }
    finally:
        conn.rollback()
        conn.close()


def container_action(mode, unit):
    source = Path("/app/XianyuAutoAsync.py")
    source_sha = sha(source.read_bytes()) if source.is_file() else ""
    allowed_sources = {PRIOR_SOURCE_SHA, EXPECTED_SOURCE_SHA} if mode == "preflight" else {EXPECTED_SOURCE_SHA}
    require(source_sha in allowed_sources, "production_source_changed")
    path = Path(os.getenv("DB_PATH") or "/app/data/xianyu_data.db").resolve()
    require(path.is_file(), "database_missing")
    backup = Path("/app/data/backups") / (unit + ".json")
    if mode in ("apply", "restore"):
        conn = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=10)
        try:
            result = mutate(conn, mode, backup)
        finally:
            conn.close()
    elif mode == "preflight":
        result = {"status": "PREFLIGHT"}
    else:
        result = {"status": "VERIFIED"}
    expect_fixed = mode in ("apply", "verify")
    result.update(independent_readback(path, expect_fixed))
    require(sha(source.read_bytes()) == source_sha, "postcheck_source_changed")
    if mode in ("apply", "restore"):
        require(backup.is_file() and backup.stat().st_mode & 0o777 == 0o600, "backup_not_private")
        result["backup"] = str(backup)
    result.update(source_sha256=source_sha, independent_readback=True)
    print(json.dumps(result, ensure_ascii=False))


def run(args, data=None, timeout=75):
    response = subprocess.run(args, input=data, text=True, capture_output=True, timeout=timeout)
    if response.returncode:
        messages = [line for line in response.stderr.splitlines() if line.startswith("FRANCE_REPLY_ERROR:")]
        raise RuntimeError(messages[-1] if messages else "command_exit_" + str(response.returncode))
    return response.stdout


def server_action(mode, unit, source):
    with (RELEASE / ".ai-quality-release.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        before = json.loads(run(["docker", "inspect", CONTAINER]))[0]
        require(before["State"].get("Health", {}).get("Status") == "healthy", "container_not_healthy")
        result = json.loads(
            run(
                ["docker", "exec", "-i", "-w", "/app", before["Id"], "python3", "-", mode,
                 "--container", "--unit", unit],
                source,
            )
        )
        after = json.loads(run(["docker", "inspect", CONTAINER]))[0]
        require(
            (before["Id"], before["State"]["StartedAt"], before["RestartCount"])
            == (after["Id"], after["State"]["StartedAt"], after["RestartCount"]),
            "container_changed_during_configuration",
        )
        require(after["State"].get("Health", {}).get("Status") == "healthy", "postcheck_unhealthy")
        ready = json.loads(
            run(
                ["docker", "exec", before["Id"], "python3", "-c",
                 "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=8).read().decode())"],
                timeout=20,
            )
        )
        require(
            ready.get("status") == "ready" and ready.get("migration_version") == EXPECTED_SCHEMA,
            "readiness_failed",
        )
        result.update(
            unit=unit,
            container_id_sha256=sha(before["Id"]),
            container_unchanged=True,
            healthy=True,
            ready=True,
            migration_version=EXPECTED_SCHEMA,
            application_reloads=0,
            test_messages_sent=0,
            verified_at_utc=datetime.now(timezone.utc).isoformat(),
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("preflight", "apply", "verify", "restore"))
    parser.add_argument("--unit")
    parser.add_argument("--container", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--server", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    unit = args.unit or ("france-unified-reply-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    require(re.fullmatch(r"france-unified-reply-\d{8}T\d{12}Z", unit), "invalid_unit")
    require(args.mode != "restore" or args.unit is not None, "restore_requires_original_unit")
    if args.container:
        container_action(args.mode, unit)
        return
    source = globals().get("_SOURCE") or Path(__file__).read_text()
    if args.server:
        server_action(args.mode, unit, source)
        return
    project = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        "france_reply_transport", project / "ops/settlement_workspace_prepare.py"
    )
    transport = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(transport)
    payload = "_SOURCE=" + repr(source) + "\nexec(compile(_SOURCE,'<france-unified-reply>','exec'))\n"
    command = "sudo -n python3 - " + args.mode + " --server --unit " + unit
    action = args.mode + "-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    destination = project / "outputs/france-unified-reply-20260916/config" / unit / action
    destination.mkdir(parents=True, exist_ok=False)
    private_json(destination / "attempt.json", {
        "unit": unit, "mode": args.mode, "source_sha256": sha(source),
        "fixed_content_sha256": sha(FIXED_TEXT),
    })
    result = json.loads(run(transport.ssh_command() + [command], payload, timeout=90))
    private_json(destination / "result.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(
            "FRANCE_REPLY_ERROR:" + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__),
            file=sys.stderr,
        )
        raise SystemExit(1)

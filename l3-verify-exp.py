"""L3 合并污染修复·实弹判决实验（只读探测，绝不 CAS / 不交接 / 不写库）。

对小梅跑一次 passwordless_refresh 换发全新档案 jar，然后用同一个 device_id 分别探测：
  A  incoming 单独       （换发出来的干净档案 jar）
  B  修复前 old∪incoming （含 csg/siv20 等旧残留，复现 bug）
  C  修复后 old∪incoming 剔除会话绑定残留（本次修复的产物）
抓每一路的 production 判定（probe_message_session_sync）+ 原始 mtop ret。

判定：
  C=success 且 B=session_expired  → H4 坐实、修复闭环、H1 排除
  C 也 session_expired            → H1（web 会话结构性不被 mtop IM 接受），修复不足以闭环
"""
import sqlite3
import sys
import traceback

if "/app" not in sys.path:
    sys.path.insert(0, "/app")

RESIDUE = {"csg", "siv20", "jsessionid", "ivactiontype", "tmp0"}


def main():
    from db_manager import db_manager
    from utils.xianyu_l3_memory import passwordless_refresh
    from utils.xianyu_session_probe import (
        probe_message_session_sync,
        parse_cookie_string,
        cookies_to_string,
        build_probe_request,
    )
    from utils.xianyu_utils import generate_device_id

    # 1) 定位小梅（只读）
    con = sqlite3.connect("file:/app/data/xianyu_data.db?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    row = con.execute(
        "SELECT id, remark, xianyu_unb, value FROM cookies WHERE remark LIKE '%小梅%'"
    ).fetchone()
    if not row:
        print("NO_ACCOUNT: 找不到小梅")
        return
    cookie_id = row["id"]
    unb = str(row["xianyu_unb"]).strip()
    live_value = row["value"] or ""
    live_jar = parse_cookie_string(live_value)
    print(f"account cookie_id={cookie_id} unb={unb} live_cookie_names={len(live_jar)}")

    proxy = db_manager.get_account_proxy_config(cookie_id)
    print(f"proxy={'yes' if proxy else 'none'}")

    # 2) 换发全新档案 jar（活体浏览器动作，不交接、不写库）
    result = passwordless_refresh(unb, live_value, proxy=proxy)
    print(
        f"refresh succeeded={getattr(result, 'succeeded', False)} "
        f"code={getattr(result, 'error_code', '') or '-'} "
        f"has_l3={getattr(result, 'has_l3_memory', False)}"
    )
    if not getattr(result, "succeeded", False):
        print("REFRESH_FAILED: 换发未成功，实验无法继续（小梅未受影响）")
        return

    incoming = dict(result.cookies or {})
    ua = getattr(result, "browser_user_agent", "") or ""
    inc_c2 = str(incoming.get("cookie2") or "").strip()
    old_c2 = str(live_jar.get("cookie2") or "").strip()
    print(f"cookie2 rotated={bool(inc_c2 and inc_c2 != old_c2)} incoming_names={len(incoming)}")
    print(f"live独有(old-only)={sorted(set(live_jar) - set(incoming))}")

    # 3) 三个变体
    A = dict(incoming)
    B = {**live_jar, **incoming}
    C = dict(B)
    if inc_c2 and inc_c2 != old_c2:
        for name in list(C):
            if name.lower() in RESIDUE and name not in incoming:
                C.pop(name, None)
    print(f"被剔除(B→C)={sorted(set(B) - set(C))}")

    # 4) 同一 device_id，唯一变量=cookie jar
    did = generate_device_id(unb)

    def raw_ret(cs):
        try:
            import httpx
            from utils.xianyu_session_probe import httpx_proxy_url
            url, params, data, headers = build_probe_request(cs, ua, device_id=did)
            with httpx.Client(timeout=25, follow_redirects=False, proxy=httpx_proxy_url(proxy)) as c:
                r = c.post(url, params=params, data=data, headers=headers)
                return r.json().get("ret")
        except Exception as exc:
            return f"raw_err:{type(exc).__name__}:{exc}"

    print("=== 探测结果（status / code / raw ret）===")
    for label, jar in (("A incoming单独", A), ("B 修复前含残留", B), ("C 修复后剔残留", C)):
        cs = cookies_to_string(jar)
        res = probe_message_session_sync(cs, ua, device_id=did, proxy=proxy)
        print(f"[{label}] status={res.status} code={res.error_code or '-'} ret={raw_ret(cs)}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("EXP_EXCEPTION:")
        traceback.print_exc()

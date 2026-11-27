#!/bin/sh
# 在云主机上以 root 运行：用候选镜像 + 数据库副本跑真模型试跑，不启动主程序、不连闲鱼、不推送。
# 用法：sh qa_host.sh <候选镜像> <商品编号> <qa_real_model.py 路径>
set -eu
IMAGE="$1"; ITEMS="$2"; QA_PY="$3"
APP=app-a-cloud-app-a-1
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
Q=/root/cad-qa-$STAMP
umask 077
mkdir -m 700 "$Q"
cleanup() { docker rm -f cad-qa-$STAMP >/dev/null 2>&1 || true; docker exec "$APP" rm -f /tmp/cad-qa.sqlite3 >/dev/null 2>&1 || true; rm -rf "$Q"; }
trap cleanup EXIT
# 在线备份出一份副本（不停服），再拷出来；密钥文件只读拷贝到临时目录
docker exec -i "$APP" python3 - <<'PY'
import sqlite3, os
p = os.environ.get('DB_PATH') or '/app/data/xianyu_data.db'
s = sqlite3.connect(p, timeout=30); d = sqlite3.connect('/tmp/cad-qa.sqlite3'); s.backup(d); d.close()
print('copy', sqlite3.connect('file:/tmp/cad-qa.sqlite3?mode=ro', uri=True).execute('PRAGMA quick_check').fetchone()[0])
PY
docker cp -q "$APP":/tmp/cad-qa.sqlite3 "$Q/q.sqlite3"
docker exec "$APP" rm -f /tmp/cad-qa.sqlite3
docker cp -q "$APP":/app/data/.ai_provider_key "$Q/.ai_provider_key"
cp "$QA_PY" "$Q/qa_real_model.py"
# 试跑用户型示意图（与试跑脚本同目录时一并带上）
D="$(dirname "$QA_PY")/qa_drawing.png"
if [ -f "$D" ]; then cp "$D" "$Q/qa_drawing.png"; fi
ENV_FILE=/opt/app-suite-cloud/releases/cutover-20260827/env/app-a.env
docker run --rm --pull=never --name cad-qa-$STAMP -w /app \
  --cpus 1 --memory 1g --pids-limit 256 \
  --env-file "$ENV_FILE" \
  -e DB_PATH=/qa/q.sqlite3 -e AI_PROVIDER_KEY_FILE=/qa/.ai_provider_key \
  -e SQL_LOG_ENABLED=false -e LOGURU_LEVEL=ERROR -e PYTHONDONTWRITEBYTECODE=1 \
  -e AI_REPLY_QUOTE_INTAKE_ITEMS="$ITEMS" -e QA_ITEM="${QA_ITEM:-}" \
  -v "$Q":/qa --entrypoint python3 "$IMAGE" /qa/qa_real_model.py 2>&1 | grep -E '^QA_JSON |Error|Traceback' | cut -c1-200000

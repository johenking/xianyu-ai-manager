#!/bin/zsh
# 组装发布目录：只放本次改动的文件，记录改动后与线上原版的哈希。
# 用法：release/make_bundle.sh <输出父目录> <商品编号>
set -eu
cd "${0:A:h}/.."
out_parent="${1:?输出父目录}"
items="${2:?商品编号}"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
rid="cad-quote-intake-$stamp"
root="$out_parent/$rid"
mkdir -p "$root/candidate"
changed=(XianyuAutoAsync.py ai_reply_engine.py support_api.py support_handoff.py services/ai_reply_recovery_runtime.py)
added=(services/cad_quote_intake.py static/quote-tasks.html)
for f in $changed $added; do
  mkdir -p "$root/candidate/${f:h}"
  cp "$f" "$root/candidate/$f"
done
cp release/release.py "$root/release.py"
python3 - "$root" "$rid" "$items" "${changed[@]}" -- "${added[@]}" <<'PY'
import hashlib, json, subprocess, sys
root, rid, items, *rest = sys.argv[1:]
sep = rest.index('--'); changed, added = rest[:sep], rest[sep + 1:]
sha = lambda b: hashlib.sha256(b).hexdigest()
files = {f: sha(open(f"{root}/candidate/{f}", 'rb').read()) for f in changed + added}
base = {f: sha(subprocess.run(['git', 'show', f'master:{f}'], capture_output=True, check=True).stdout) for f in changed}
manifest = {
    'release_id': rid,
    'image': f'xianyu-ai-manager:{rid}',
    'base_image': 'xianyu-ai-manager:france-login-alert-20261001T025717Z',
    'base_image_id': 'sha256:364d94da8fd5a52cd807e7b7267d87f68e6861f69eefcd2cf1cc5e020b7905e9',
    'files': files, 'base_files': base, 'new_files': added,
    'unchanged_check': ['db_manager.py', 'reply_server.py', 'cookie_manager.py', 'static/index.html'],
    'env_value': items,
    'git_commit': subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip(),
    'scope': '仅名单内商品走 CAD 谈单；其他商品、账号、前端入口与数据库结构不变',
}
open(f'{root}/release.json', 'w').write(json.dumps(manifest, ensure_ascii=False, indent=2))
print(root)
PY

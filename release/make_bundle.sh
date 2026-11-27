#!/bin/zsh
# 组装发布目录：只放本次改动的文件，全部从同一个已提交的提交对象里取，记录改动后与线上原版的哈希。
# 用法：release/make_bundle.sh <输出父目录> <商品编号> [提交号，默认 HEAD]
set -eu
cd "${0:A:h}/.."
out_parent="${1:?输出父目录}"
items="${2:?商品编号}"
sha=$(git rev-parse --verify "${3:-HEAD}^{commit}")
# 工作区有未提交改动时停下：避免以为打的是工作区、实际打的是提交。
if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  echo "工作区有未提交改动，先提交或还原再打包" >&2
  exit 2
fi
stamp=$(date -u +%Y%m%dT%H%M%SZ)
rid="cad-quote-intake-$stamp"
root="$out_parent/$rid"
mkdir -p "$root/candidate"
changed=(XianyuAutoAsync.py ai_reply_engine.py support_api.py support_handoff.py services/ai_reply_recovery_runtime.py)
added=(services/cad_quote_intake.py static/quote-tasks.html)
for f in $changed $added; do
  mkdir -p "$root/candidate/${f:h}"
  git show "${sha}:$f" > "$root/candidate/$f"
done
git show "${sha}:release/release.py" > "$root/release.py"
# 清单之外的源码改动必须为零，否则说明打包清单漏了文件。
extra=$(git diff --name-only "master...${sha}" | grep -vE '^(docs|tests|release)/|^\.gitignore$' | grep -vxF -f <(printf '%s\n' $changed $added) || true)
if [[ -n "$extra" ]]; then
  echo "发布清单漏了这些改动文件：$extra" >&2
  exit 3
fi
python3 - "$root" "$rid" "$items" "$sha" "${changed[@]}" -- "${added[@]}" <<'PY'
import hashlib, json, subprocess, sys
root, rid, items, sha, *rest = sys.argv[1:]
sep = rest.index('--'); changed, added = rest[:sep], rest[sep + 1:]
digest = lambda b: hashlib.sha256(b).hexdigest()
files = {f: digest(open(f"{root}/candidate/{f}", 'rb').read()) for f in changed + added}
base = {f: digest(subprocess.run(['git', 'show', f'master:{f}'], capture_output=True, check=True).stdout) for f in changed}
manifest = {
    'release_id': rid,
    'image': f'xianyu-ai-manager:{rid}',
    'base_image': 'xianyu-ai-manager:france-login-alert-20261001T025717Z',
    'base_image_id': 'sha256:364d94da8fd5a52cd807e7b7267d87f68e6861f69eefcd2cf1cc5e020b7905e9',
    'files': files, 'base_files': base, 'new_files': added,
    'unchanged_check': ['db_manager.py', 'reply_server.py', 'cookie_manager.py', 'static/index.html'],
    'env_value': items,
    'git_commit': sha,
    'scope': '仅名单内商品走 CAD 谈单；其他商品、账号、前端入口与数据库结构不变',
}
open(f'{root}/release.json', 'w').write(json.dumps(manifest, ensure_ascii=False, indent=2))
print(root)
PY

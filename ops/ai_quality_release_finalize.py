#!/usr/bin/env python3
"""Freeze and validate a review candidate without changing production or source.

Reuse the production-derived assembler and the already reconstructed frontend
baseline. Each invocation creates new directories and refuses overwrites.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
REVIEW = ROOT / 'outputs/ai-conversation-quality-20260914/release-review'
BACKEND = (
    'XianyuAutoAsync.py', 'ai_reply_engine.py', 'schema_migrations.py', 'support_handoff.py',
    'reply_server.py', 'ai_reply_feedback_api.py', 'services/ai_conversation_state.py',
    'services/ai_conversation_reply.py', 'services/ai_reply_feedback.py',
)
FRONTEND = (
    'components/ReplyFeedback.tsx', 'components/ReplyFeedbackReview.tsx',
    'components/Keywords.tsx', 'components/FaqReview.tsx', 'services/api/ai.ts',
    'components/ReplyFeedback.test.tsx', 'components/ReplyFeedbackReview.test.tsx',
    'components/Keywords.test.tsx', 'components/FaqReview.test.tsx',
)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(command: list[str], cwd: Path, logfile: Path) -> None:
    with logfile.open('w') as output:
        result = subprocess.run(command, cwd=cwd, stdout=output, stderr=subprocess.STDOUT, check=False)
    if result.returncode:
        raise RuntimeError(f'Validation exited {result.returncode}; see {logfile}')


def main() -> int:
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    frozen = REVIEW / ('frozen-final-' + stamp)
    candidate = REVIEW / ('candidate-final-' + stamp)
    frontend_root = REVIEW / ('frontend-final-' + stamp)
    frozen.mkdir()
    hashes = {}
    for relative in (*BACKEND, *(str(Path('frontend') / name) for name in FRONTEND)):
        source, target = ROOT / relative, frozen / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        before = sha(source)
        shutil.copy2(source, target)
        if sha(target) != before or sha(source) != before:
            raise RuntimeError('Concurrent source edit during freeze: ' + relative)
        hashes[relative] = before
    run([sys.executable, str(ROOT / 'ops/ai_quality_release_assemble.py'),
         '--freeze', frozen.name, '--candidate', candidate.name], ROOT, frozen / 'assembly.log')

    # The earlier reconstruction reproduced every served file; the sole
    # .asset-generations.json mismatch was generation-history metadata.
    source_frontend = REVIEW / 'frontend-candidate-20260914T102630Z/frontend'
    shutil.copytree(source_frontend, frontend_root / 'frontend',
                    ignore=shutil.ignore_patterns('node_modules', '.git', '*.log', '.env', '.env.*'))
    frontend = frontend_root / 'frontend'
    for relative in FRONTEND:
        target = frontend / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(frozen / 'frontend' / relative, target)
    (frontend / 'node_modules').symlink_to(ROOT / 'frontend/node_modules', target_is_directory=True)
    run(['./node_modules/.bin/tsc', '--noEmit'], frontend, frozen / 'typecheck.log')
    run(['./node_modules/.bin/vitest', 'run', '--maxWorkers=1',
         'components/ReplyFeedback.test.tsx', 'components/ReplyFeedbackReview.test.tsx',
         'components/Keywords.test.tsx', 'components/FaqReview.test.tsx'],
        frontend, frozen / 'frontend-tests.log')
    run(['./node_modules/.bin/vite', 'build'], frontend, frozen / 'frontend-build.log')
    built_static = frontend_root / 'static'
    if not (built_static / 'index.html').is_file():
        raise RuntimeError('The build did not create the expected isolated static/index.html')
    production_static = REVIEW / 'production-static/ai-quality-prod-static-20260914'
    shutil.copytree(production_static, candidate / 'static')
    shutil.copytree(built_static, candidate / 'static', dirs_exist_ok=True)
    shutil.copy2(REVIEW / 'candidate-20260914T103201Z-r2/Dockerfile.smoke', candidate / 'Dockerfile.smoke')

    drift = [relative for relative, digest in hashes.items() if sha(ROOT / relative) != digest]
    report = {
        'checked_at_utc': datetime.now(timezone.utc).isoformat(),
        'frozen': str(frozen.relative_to(ROOT)), 'candidate': str(candidate.relative_to(ROOT)),
        'source_sha256': hashes, 'source_changed_during_validation': drift,
        'frontend_typecheck': 'passed', 'frontend_targeted_tests': 'passed',
        'frontend_build': 'passed', 'static_index_sha256': sha(candidate / 'static/index.html'),
        'candidate_file_sha256': {str(path.relative_to(candidate)): sha(path)
                                  for path in sorted(candidate.rglob('*')) if path.is_file()},
        'production_write': False, 'production_release': False, 'gray_enabled': False,
    }
    (frozen / 'FINALIZE.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({key: value for key, value in report.items()
                      if key not in ('source_sha256', 'candidate_file_sha256')}, ensure_ascii=False))
    return 1 if drift else 0


if __name__ == '__main__':
    raise SystemExit(main())

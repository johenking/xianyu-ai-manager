#!/usr/bin/env python3
"""Build inputs for frontend production-baseline reproduction and quality UI.

The running image's ``/app/frontend`` directory is stale (it lacks FaqReview),
so it cannot be trusted as the source baseline.  Instead this tool takes the
frozen maintenance frontend, removes only the current reply-feedback feature,
and creates two isolated source trees:

* ``frontend-baseline-reconstruction``: prior FAQ UI retained, feedback UI
  removed.  Its Vite output must reproduce the live production static bundle
  before the candidate bundle is accepted.
* ``frontend-candidate``: the frozen frontend with the feedback UI present.

No maintenance source is edited.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil


ROOT = Path(__file__).resolve().parents[1]
REVIEW = ROOT / "outputs/ai-conversation-quality-20260914/release-review"
SNAPSHOT = REVIEW / "frontend-maintenance-snapshot-20260914T100956Z"
BASE_ROOT = REVIEW / "frontend-baseline-reconstruction-20260914T100956Z"
CANDIDATE_ROOT = REVIEW / "frontend-candidate-20260914T100956Z"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise ValueError(f"{label}: expected exactly one match, found {count}")
    return text.replace(old, new, 1)


def strip_feedback_from_keywords(path: Path) -> None:
    text = path.read_text()
    text = replace_once(
        text,
        "import ReplyFeedbackReview from './ReplyFeedbackReview';\n",
        "",
        "feedback import",
    )
    text = replace_once(
        text,
        "type TabType = 'reply' | 'delivery' | 'default' | 'faq' | 'feedback';",
        "type TabType = 'reply' | 'delivery' | 'default' | 'faq';",
        "feedback tab type",
    )
    text = replace_once(
        text,
        "  const [feedbackCount, setFeedbackCount] = useState(0);\n"
        "  const [feedbackRefreshToken, setFeedbackRefreshToken] = useState(0);\n",
        "",
        "feedback state",
    )
    text = replace_once(
        text,
        "    { key: 'feedback', label: '回复纠错', icon: <AlertCircle className=\"h-4 w-4\" />, count: feedbackCount },\n",
        "",
        "feedback tab",
    )
    text = replace_once(
        text,
        "                  else if (activeTab === 'feedback') setFeedbackRefreshToken((value) => value + 1);\n",
        "",
        "feedback refresh",
    )
    text = replace_once(
        text,
        "              {activeTab !== 'faq' && activeTab !== 'feedback' && (",
        "              {activeTab !== 'faq' && (",
        "feedback add-button gate",
    )
    text = replace_once(
        text,
        "        ) : activeTab === 'feedback' ? (\n"
        "          <ReplyFeedbackReview cookieId={selectedAccount} refreshToken={feedbackRefreshToken} onCountChange={setFeedbackCount} />\n",
        "",
        "feedback panel",
    )
    path.write_text(text)


def strip_feedback_api(path: Path) -> None:
    text = path.read_text()
    marker = "// ---- 已送达 AI 回复反馈 / 人工审核学习闭环 ----"
    if text.count(marker) != 1:
        raise ValueError("feedback API marker changed")
    prefix = text.split(marker, 1)[0].rstrip() + "\n"
    path.write_text(prefix)


def copy_snapshot(destination_root: Path) -> Path:
    if destination_root.exists():
        raise FileExistsError(destination_root)
    frontend = destination_root / "frontend"
    shutil.copytree(SNAPSHOT, frontend)
    # Snapshot metadata is evidence, not frontend source.
    (frontend / "SNAPSHOT.json").unlink(missing_ok=True)
    return frontend


def manifest(root: Path, mode: str) -> None:
    rows = {}
    for path in sorted(value for value in root.rglob("*") if value.is_file()):
        rows[str(path.relative_to(root))] = sha256(path)
    (root / "SOURCE_MANIFEST.json").write_text(
        json.dumps({"mode": mode, "production_writes": False, "files": rows}, ensure_ascii=False, indent=2) + "\n"
    )


def main() -> int:
    baseline = copy_snapshot(BASE_ROOT)
    (baseline / "components/ReplyFeedback.tsx").unlink(missing_ok=True)
    (baseline / "components/ReplyFeedbackReview.tsx").unlink(missing_ok=True)
    (baseline / "components/ReplyFeedback.test.tsx").unlink(missing_ok=True)
    (baseline / "components/ReplyFeedbackReview.test.tsx").unlink(missing_ok=True)
    strip_feedback_from_keywords(baseline / "components/Keywords.tsx")
    strip_feedback_api(baseline / "services/api/ai.ts")
    manifest(BASE_ROOT, "production_baseline_reconstruction")

    copy_snapshot(CANDIDATE_ROOT)
    manifest(CANDIDATE_ROOT, "quality_ui_candidate")

    print(BASE_ROOT)
    print(CANDIDATE_ROOT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""读取本轮最新生产基线；不修改云端业务、配置或进程。"""
from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
UNIT = ROOT / 'outputs/delivery-ai-reliability-20260916/completion-20260916'


def constant(path: Path, name: str) -> str:
    for node in ast.parse(path.read_bytes()).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise RuntimeError(f'冻结辅助脚本缺少常量: {name}')


def capture() -> None:
    spec = importlib.util.spec_from_file_location('reliability_baseline_reader', ROOT / 'ops/ai_reply_repair_prepare.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.UNIT = UNIT
    frozen = ROOT / 'outputs/ai-reply-repair-20260915/releases/ai-reply-repair-20260916T010158Z'
    inventory = constant(frozen / 'runtime_support.py', 'INVENTORY')
    report = constant(frozen / 'support.py', 'DATABASE_REPORT')
    extra = (
        "value['full_inventory']=json.loads(run(['docker','exec','-i',container,'python3','-'],"
        + repr(inventory.encode()) + "))\n"
        + "value['database_report']=json.loads(run(['docker','exec','-i','-w','/app',container,'python3','-'],"
        + repr(report.encode()) + "))\n"
        + "value['release_files']={n:hashlib.sha256((Path('/opt/app-suite-cloud/releases/cutover-20260827')/n).read_bytes()).hexdigest() for n in ['manifest.env','env/app-a.env','env/global_config.yml','compose/app-a.cloud.yml']}\n"
    )
    needle = "value['recorded_utc']=datetime.now(timezone.utc).isoformat()"
    assert module.REMOTE_SOURCE.count(needle) == 1
    module.REMOTE_SOURCE = module.REMOTE_SOURCE.replace(needle, extra + needle)
    module.baseline()
    baseline = json.loads((UNIT / 'production-baseline.json').read_text())
    print(json.dumps({'full_inventory_files': len(baseline['full_inventory']),
                      'schema': baseline['database_report']['schema'],
                      'production_changed': False}, ensure_ascii=False))


if __name__ == '__main__':
    capture()

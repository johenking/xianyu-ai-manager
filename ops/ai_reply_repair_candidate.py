#!/usr/bin/env python3
"""从已捕获的线上原件叠加任务差异，并封装独立可复核发布单元。"""

from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import difflib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import tarfile

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT / 'outputs/ai-reply-repair-20260915'
MODIFIED = ['ai_reply_engine.py', 'XianyuAutoAsync.py', 'services/ai_conversation_state.py', 'schema_migrations.py', 'reply_server.py']
NEW = ['services/ai_reply_policy.py', 'services/ai_reply_delivery.py', 'ai_reply_delivery_api.py']
TESTS = [
    'tests/test_ai_conversation_state_20260914.py',
    'tests/test_conversation_live_output_regressions.py',
    'tests/test_ai_prompt_v2.py',
    'tests/test_conversation_quality_independent_review.py',
    'tests/test_conversation_customer_journey_review.py',
    'tests/test_conversation_quality_dispatch.py',
    'tests/test_ai_reply_delivery_api.py',
    'tests/test_application_architecture.py',
    'tests/test_ai_reply_repair_release.py',
    'tests/test_ai_reply_policy_amount_binding.py',
    'tests/test_ai_reply_repair_formal_checks.py',
]
PYTEST_DEPS = Path('/Users/mac/.cache/uv/archive-v0/v4F9nSNsovMLO9bYfYpYN/lib/python3.11/site-packages')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')


def copy(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(src.read_bytes())


def tree_copy(src, dst):
    for directory, folders, files in os.walk(src, followlinks=False):
        folders[:] = [p for p in folders if p not in {'__pycache__', '.git', 'node_modules', '.vite'}]
        for name in files:
            path = Path(directory) / name
            if path.is_file() and not path.is_symlink() and not name.endswith(('.pyc', '.pyo')):
                copy(path, dst / path.relative_to(src))


def functions(text):
    result = {}
    def walk(nodes, prefix=''):
        for node in nodes:
            if isinstance(node, ast.ClassDef):
                walk(node.body, prefix + node.name + '.')
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                result[prefix + node.name] = ast.dump(node, include_attributes=False)
    walk(ast.parse(text).body)
    return result


def separate_new_methods(original: str, final: str):
    """新增方法按完整 AST 边界追加，避免上下文恰好落在生产独有相邻实现上。"""
    old_classes = {node.name: node for node in ast.parse(original).body if isinstance(node, ast.ClassDef)}
    lines = final.splitlines(True)
    removed, additions = [], {}
    for node in ast.parse(final).body:
        if not isinstance(node, ast.ClassDef) or node.name not in old_classes:
            continue
        old_names = {member.name for member in old_classes[node.name].body
                     if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for member in node.body:
            if not isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) or member.name in old_names:
                continue
            start = min([member.lineno] + [decorator.lineno for decorator in member.decorator_list]) - 1
            additions.setdefault(node.name, []).append(''.join(lines[start:member.end_lineno]))
            if start and not lines[start - 1].strip():
                start -= 1
            removed.append((start, member.end_lineno))
    for start, stop in sorted(removed, reverse=True):
        del lines[start:stop]
    return ''.join(lines), additions


def append_new_methods(candidate: str, additions: dict[str, list[str]]) -> str:
    classes = {node.name: node for node in ast.parse(candidate).body if isinstance(node, ast.ClassDef)}
    lines = candidate.splitlines(True)
    for name in sorted(additions, key=lambda value: classes[value].end_lineno, reverse=True):
        lines[classes[name].end_lineno:classes[name].end_lineno] = ['\n' + '\n'.join(additions[name])]
    return ''.join(lines)


def connection():
    spec = importlib.util.spec_from_file_location('repair_candidate_connection', PROJECT / 'ops/ai_reply_repair_prepare.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.ssh_command()


def assemble(extra_tests, inputs_root=None):
    inputs = Path(inputs_root).resolve() if inputs_root else ROOT
    assert inputs.is_relative_to(ROOT), '候选输入必须位于本任务目录'
    baseline = json.loads((inputs / 'production-baseline.json').read_text())
    current_frontend = json.loads((PROJECT / 'outputs/frontend-current-release.json').read_text())
    assert baseline['frontend_release_record'] == current_frontend, '发布来源已更新，先重新核验最新完整源'
    front = inputs / 'frontend'
    assert (front / 'cloud-checks-navigation-result/checks/navigation/summary.json').is_file(), '最终前端尚未通过'
    release_id = 'ai-reply-repair-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    unit = ROOT / 'releases' / release_id
    unit.mkdir(parents=True, exist_ok=False)
    # 先导入已实际构建的最新静态，再恢复所有旧代资源。
    tree_copy(front / 'cloud-checks-navigation-result/static', front / 'static')
    spec = importlib.util.spec_from_file_location('repair_front_history', PROJECT / 'ops/ai_reply_repair_frontend.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ROOT, module.UNIT, module.STATIC = inputs, front, front / 'static'
    module.restore_static_history()
    metadata = {}
    for name in MODIFIED:
        original = (inputs / 'original' / name).read_text()
        production = (inputs / 'production' / name).read_text()
        final = (PROJECT / name).read_text()
        ast.parse(final, filename=name)
        patch_source, added_methods = separate_new_methods(original, final)
        diff = ''.join(difflib.unified_diff(original.splitlines(True), patch_source.splitlines(True),
                                           fromfile='a/' + name, tofile='b/' + name, n=3))
        assert diff, '本次文件无修改：' + name
        path = unit / 'candidate' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(production)
        patch = unit / 'patches' / (name.replace('/', '--') + '.patch')
        patch.parent.mkdir(exist_ok=True)
        patch.write_text(diff)
        if name == 'reply_server.py':
            addition = ('from ai_reply_delivery_api import install as install_reply_delivery_routes\n'
                        'install_reply_delivery_routes(ai_router, get_current_user, lambda: db_manager)\n')
            assert final.count(addition) == 1 and final.replace(addition, '', 1) == original
            anchor = 'include_domain_routers(app)\n'
            assert production.count(anchor) == 1 and 'install_reply_delivery_routes' not in production
            candidate = production.replace(anchor, addition + anchor, 1)
            patch.with_suffix('.log').write_text('在include_domain_routers前登记新增只读路由；现网反馈/结算路由保持原样。\n')
        elif name == 'schema_migrations.py':
            # 现网1501是独立追加登记，维护源则在前一元组内；保持现网登记顺序与原句不变。
            final_tree, production_tree = ast.parse(final), ast.parse(production)
            function = next(node for node in final_tree.body if isinstance(node, ast.FunctionDef) and node.name == '_ai_reply_repair_v1')
            calls = [node for node in ast.walk(final_tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                     and node.func.id == 'Migration' and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == '2026091502']
            assert len(calls) == 1 and '2026091502' not in production
            runner = next(node for node in production_tree.body if isinstance(node, ast.ClassDef) and node.name == 'MigrationRunner')
            addition = ('from services.ai_reply_delivery import migrate as _ai_reply_delivery_v1\n\n'
                        + ast.get_source_segment(final, function) + '\n\nMIGRATIONS = (*MIGRATIONS, '
                        + ast.unparse(calls[0]) + ')\n\n')
            lines = production.splitlines(True)
            lines[runner.lineno - 1:runner.lineno - 1] = [addition]
            candidate = ''.join(lines)
            patch.with_suffix('.log').write_text('在既有1501之后追加1502；旧迁移登记和实现保持原样。\n')
        else:
            result = subprocess.run(['patch', '--batch', '--fuzz=0', '--no-backup-if-mismatch', '-p1'], input=diff.encode(),
                                    cwd=unit / 'candidate', capture_output=True, timeout=12)
            (patch.with_suffix('.log')).write_bytes(result.stdout + result.stderr)
            assert result.returncode == 0, '任务补丁与线上接缝冲突：' + name
            candidate = append_new_methods(path.read_text(), added_methods)
        path.write_text(candidate)
        (patch.parent / (name.replace('/', '--') + '.production.patch')).write_text(''.join(difflib.unified_diff(
            production.splitlines(True), candidate.splitlines(True), fromfile='production/' + name, tofile='candidate/' + name)))
        old_fn, new_fn, prod_fn, cand_fn = map(functions, (original, final, production, candidate))
        changed = {key for key in old_fn.keys() | new_fn.keys() if old_fn.get(key) != new_fn.get(key)}
        for key in prod_fn.keys() | cand_fn.keys():
            expected = new_fn.get(key) if key in changed else prod_fn.get(key)
            assert cand_fn.get(key) == expected, '函数差异越界或任务变更丢失：' + name + ':' + key
        metadata[name] = {'original_sha256': sha(original.encode()), 'production_sha256': sha(production.encode()),
                          'maintenance_sha256': sha(final.encode()), 'candidate_sha256': sha(candidate.encode()),
                          'changed_functions': sorted(changed)}
    for name in NEW:
        ast.parse((PROJECT / name).read_text(), filename=name)
        copy(PROJECT / name, unit / 'candidate' / name)
    actual_backend = {p.relative_to(unit / 'candidate').as_posix() for p in (unit / 'candidate').rglob('*') if p.is_file()}
    assert actual_backend == set(MODIFIED + NEW), '候选包含未审查的额外文件'
    generations = json.loads((front / 'static/.asset-generations.json').read_text())['generations']
    static_files = {'index.html', '.asset-generations.json'} | {name for group in generations for name in group}
    for name in sorted(static_files):
        source = front / 'static' / name
        assert source.resolve().is_relative_to((front / 'static').resolve())
        copy(source, unit / 'candidate/static' / name)
    tree_copy(inputs / 'production/static', unit / 'rollback-static')
    for file in (unit / 'candidate').rglob('*'):
        assert not file.is_symlink()
    qa = unit / 'qa'
    qa.mkdir()
    tests = list(dict.fromkeys(TESTS + extra_tests))
    for name in tests:
        assert name.startswith('tests/test_') and name.endswith('.py') and '..' not in Path(name).parts
        copy(PROJECT / name, qa / name)
    for name in ['tests/__init__.py', 'tests/fixtures/conversation_quality_20260914.json',
                 'tests/snapshots/openapi_methods.json', 'ops/replay_conversation_quality.py',
                 'ops/replay_quality_live_provider.py', 'ops/ai_reply_repair_release.py']:
        if (PROJECT / name).exists():
            copy(PROJECT / name, qa / name)
    routes = json.loads((inputs / 'production-route-comparison.json').read_text())
    assert routes['missing'] == [] and routes['extra'] == [['GET', '/api/ai-replies/processing']]
    expected_routes = sorted(routes['live'] + [['GET', '/api/ai-replies/processing']])
    save(qa / 'tests/snapshots/reply_repair_runtime_routes.json', expected_routes)
    architecture = qa / 'tests/test_application_architecture.py'
    content = architecture.read_text()
    assertion = '        self.assertEqual(len(signatures), 299)'
    assert content.count(assertion) == 1
    content = 'import json\n' + content.replace(assertion,
        "        expected = json.loads((Path(__file__).parent / 'snapshots/reply_repair_runtime_routes.json').read_text())\n"
        "        self.assertEqual(signatures, {tuple(value) for value in expected})", 1)
    architecture.write_text(content)
    save(unit / 'candidate-test-baseline.json', {
        'reason': '维护分支含未发布接口，生产候选按现场完整接口集合加唯一任务接口验收，不使用维护分支的计数。',
        'live_route_count': len(routes['live']), 'expected_route_count': len(expected_routes),
        'removed_live_routes': [], 'added_routes': routes['extra'],
        'maintenance_test_unchanged': True,
    })
    (qa / 'ops/__init__.py').write_text('')
    tree_copy(PROJECT / 'tools/ai_quality_eval', qa / 'tools/ai_quality_eval')
    (qa / 'tools/__init__.py').write_text('')
    save(qa / 'test-files.json', tests)
    copy(PROJECT / 'ops/ai_reply_repair_check.py', qa / 'check.py')
    copy(ROOT / 'formal_quota_replay_candidate.py', qa / 'formal_quota_replay_candidate.py')
    # 测试依赖只在只读 QA 挂载中使用，不加入生产镜像。
    dependencies = ['pytest', '_pytest', 'pluggy', 'iniconfig', 'packaging', 'pygments']
    for name in dependencies:
        assert (PYTEST_DEPS / name).is_dir(), '本机已安装测试依赖缺失：' + name
        tree_copy(PYTEST_DEPS / name, qa / 'deps' / name)
        for info in PYTEST_DEPS.glob(name + '-*.dist-info'):
            tree_copy(info, qa / 'deps' / info.name)
    for name in ['typing_extensions.py', 'py.py']:
        if (PYTEST_DEPS / name).exists():
            copy(PYTEST_DEPS / name, qa / 'deps' / name)
    copy(PROJECT / 'ops/ai_reply_repair_release.py', unit / 'release.py')
    copy(PROJECT / 'ops/settlement_release.py', unit / 'support.py')
    copy(PROJECT / 'ops/qr_login_activate_once.py', unit / 'runtime_support.py')
    tree_copy(front / 'source', unit / 'frontend-source')
    copy(front / 'source-delta.json', unit / 'frontend-delta.json')
    (unit / 'Dockerfile').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY candidate/ /app/\n')
    (unit / 'Dockerfile.rollback').write_text('ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nCOPY rollback-static/ /app/static/\n')
    task_files = {p.relative_to(unit / 'candidate').as_posix(): sha(p.read_bytes()) for p in (unit / 'candidate').rglob('*') if p.is_file()}
    qa_files = {p.relative_to(qa).as_posix(): sha(p.read_bytes()) for p in qa.rglob('*') if p.is_file()}
    source_hashes = {p.relative_to(unit / 'frontend-source').as_posix(): sha(p.read_bytes()) for p in (unit / 'frontend-source').rglob('*') if p.is_file()}
    save(unit / 'frontend-source-hashes.json', source_hashes)
    save(unit / 'source-review.json', metadata)
    manifest = {'release_id': release_id, 'image': 'xianyu-ai-manager:' + release_id,
                'baseline': baseline,
                'inventory': json.loads((inputs / 'production-inventory.json').read_text()),
                'task_files': task_files, 'qa_files': qa_files,
                'rollback_static': {p.relative_to(unit / 'rollback-static').as_posix(): sha(p.read_bytes())
                                    for p in (unit / 'rollback-static').rglob('*') if p.is_file()},
                'release_script_sha256': sha((unit / 'release.py').read_bytes()),
                'support_sha256': sha((unit / 'support.py').read_bytes()),
                'runtime_support_sha256': sha((unit / 'runtime_support.py').read_bytes())}
    save(unit / 'release.json', manifest)
    save(ROOT / 'candidate-current.json', {'path': str(unit), 'release_id': release_id, 'remote': '/home/ubuntu/' + release_id})
    with tarfile.open(unit / 'bundle.tgz', 'w:gz') as archive:
        for name in ['candidate', 'qa', 'release.py', 'support.py', 'runtime_support.py', 'release.json',
                     'Dockerfile', 'Dockerfile.rollback', 'rollback-static', 'frontend-source', 'frontend-source-hashes.json', 'frontend-delta.json', 'source-review.json', 'patches']:
            archive.add(unit / name, arcname=name)
    print(json.dumps({'status': 'ASSEMBLED', 'release_id': release_id, 'task_files': len(task_files),
                      'test_files': tests, 'frontend_source_files': len(source_hashes)}, ensure_ascii=False), flush=True)


def cloud(mode):
    current = json.loads((ROOT / 'candidate-current.json').read_text())
    unit, remote = Path(current['path']), current['remote']
    if mode == 'upload':
        code = "import io,pathlib,sys,tarfile;root=pathlib.Path(" + repr(remote) + ");root.mkdir(mode=0o700);archive=tarfile.open(fileobj=io.BytesIO(sys.stdin.buffer.read()),mode='r:gz');members=archive.getmembers();assert all(m.isfile() or m.isdir() for m in members);assert all(not pathlib.PurePosixPath(m.name).is_absolute() and '..' not in pathlib.PurePosixPath(m.name).parts for m in members);archive.extractall(root,filter='data');print('UPLOADED')"
        command = ['python3 -c ' + shlex.quote(code)]
        data = (unit / 'bundle.tgz').read_bytes()
    else:
        command = ['sudo -n python3 ' + shlex.quote(remote + '/release.py') + ' ' + mode + ' --root ' + shlex.quote(remote)]
        data = None
    path = unit / ('cloud-' + mode + '.log')
    assert not path.exists(), '本阶段已调用，请读取原回执'
    with path.open('xb') as output:
        try:
            result = subprocess.run(connection() + command, input=data, stdout=output, stderr=subprocess.STDOUT, timeout=540)
            code = result.returncode
        except subprocess.TimeoutExpired:
            code = 124
    save(unit / ('cloud-' + mode + '.json'), {'exit_code': code, 'remote': remote, 'mode': mode})
    print(path.read_text()[-15000:], flush=True)
    if code:
        raise SystemExit(code)
    if mode != 'upload':
        reader = "import json;from pathlib import Path;r=Path(" + repr(remote) + ");print(json.dumps({p.name:json.loads(p.read_text()) for p in r.glob('*.json') if p.name in {'BUILD.json','PREPARED.json','DEPLOYED.json','CANARY.json','RELOAD.json'}}))"
        result = subprocess.run(connection() + ['sudo -n python3 -c ' + shlex.quote(reader)], capture_output=True, timeout=25)
        assert result.returncode == 0
        for name, value in json.loads(result.stdout).items():
            save(unit / name, value)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['assemble', 'upload', 'build', 'prepare', 'apply', 'verify', 'enable'])
    parser.add_argument('--test', action='append', default=[])
    parser.add_argument('--inputs-root', type=Path)
    options = parser.parse_args()
    if options.mode == 'assemble':
        assemble(options.test, options.inputs_root)
    else:
        cloud(options.mode)

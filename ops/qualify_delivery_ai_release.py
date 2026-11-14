#!/usr/bin/env python3
"""Bind actual independent acceptance receipts to one immutable release.

Provider connectivity uses the existing reviewed provider bridge. It is not a
claim that synthetic transport output constitutes a business-semantic replay of
the candidate. Candidate integration and provider connectivity remain separately
identified in both the raw evidence and the release gate.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
UNIT = ROOT / 'outputs/delivery-ai-reliability-20260916/completion-20260916'


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value: object) -> str:
    return sha(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode())


def require(value: bool, reason: str) -> None:
    if not value:
        raise RuntimeError(reason)


def main() -> None:
    pointer = json.loads((UNIT / 'release-current.json').read_text())
    root = Path(pointer['root'])
    release_data = (root / 'release.json').read_bytes()
    build_data = (root / 'BUILD.json').read_bytes()
    manifest, built = json.loads(release_data), json.loads(build_data)
    require(built.get('status') == 'PASS', 'candidate build has not passed')
    require(built.get('production_unchanged') is True, 'production continuity evidence missing')
    for name, expected in manifest['task_files'].items():
        require(sha((root / 'candidate' / name).read_bytes()) == expected, 'candidate source changed')
    candidate = built.get('candidate') or {}
    cases = candidate.get('cases') or {}
    require(candidate.get('status') == 'PASS' and bool(cases), 'real dependency integration missing')
    require(all(case.get('exit_code') == 0 and int(case.get('count') or 0) > 0 for case in cases.values()),
            'candidate test failed or no tests collected')
    for name in ('new_compat', 'old_compat', 'startup'):
        require(built.get(name, {}).get('status') == 'PASS', 'compatibility/startup gate failed: ' + name)
    require(built['startup']['ready']['migration_version'] == '2026091602', 'startup schema mismatch')
    require(built['startup']['openapi']['settlement_routes'] == 20, 'settlement routes not preserved')

    wof_data = (UNIT / 'WOF.json').read_bytes()
    wof = json.loads(wof_data)
    require(wof.get('status') == 'PASS' and wof.get('production_changed') is False
            and wof.get('production_mounts') is False and wof.get('external_network') is False
            and wof.get('temporary_containers_removed') is True, 'real isolated wo-f evidence invalid')
    provider_data = (UNIT / 'PROVIDER.json').read_bytes()
    provider = json.loads(provider_data)
    require(provider.get('status') == 'PASS' and provider.get('actual_calls') == 1
            and provider.get('production_db_written') is False and provider.get('buyer_messages_sent') == 0,
            'actual provider connectivity evidence invalid')
    require(provider.get('ledger') == {'calls': 30, 'remaining': 0}, 'provider budget receipt changed')
    require(provider.get('scope') == 'existing reviewed read-only provider bridge; one synthetic connectivity call; candidate code integration is checked separately',
            'provider evidence scope was reclassified')

    qa = {'status': 'PASS', 'image_id': built['image_id'], 'release_sha256': sha(release_data),
          'build_sha256': sha(build_data), 'candidate': candidate,
          'new_compat': built['new_compat'], 'old_compat': built['old_compat'], 'startup': built['startup']}
    provider_combined = {
        'status': 'PASS', 'manifest_sha256': sha(release_data),
        'scope': 'Two distinct checks: actual configured-provider connectivity via the existing bridge, '
                 'and candidate generation/recovery integration under isolated real dependencies. '
                 'No claim of a real-provider business-semantic replay of the candidate.',
        'actual_provider_receipt': provider,
        'actual_provider_receipt_sha256': sha(provider_data),
        'candidate_integration_build_sha256': sha(build_data),
        'candidate_generation_test': cases['test_ai_turn_budget_20260916.py'],
        'candidate_full_integration_test': cases['test_ai_recovery_full_integration.py'],
        'checks': {'actual_connectivity': True, 'candidate_integration': True,
                   'source_bound': True, 'no_additional_provider_calls': True},
    }
    values = {'qa.json': qa, 'wof.json': wof, 'provider.json': provider_combined}
    gates = root / 'gates'
    gates.mkdir(exist_ok=False)
    receipt = {'status': 'PASS', 'recorded_utc': datetime.now(timezone.utc).isoformat(),
               'release_sha256': sha(release_data), 'build_sha256': sha(build_data),
               'task_files': manifest['task_files'], 'qa_files': manifest['qa_files']}
    for key, name in [('qa', 'qa.json'), ('wof', 'wof.json'), ('provider_evidence', 'provider.json')]:
        data = (json.dumps(values[name], ensure_ascii=False, indent=2) + '\n').encode()
        (gates / name).write_bytes(data)
        receipt[key] = {'status': 'PASS', 'evidence_path': name, 'evidence_sha256': sha(data)}
    receipt['summary_sha256'] = canonical(receipt)
    receipt_data = (json.dumps(receipt, ensure_ascii=False, indent=2) + '\n').encode()
    (root / 'PRE_RELEASE_PASS.json').write_bytes(receipt_data)

    script = '''import hashlib,json,os
from pathlib import Path
root=Path(REMOTE_ROOT)
assert hashlib.sha256((root/'release.json').read_bytes()).hexdigest()==RELEASE_HASH
assert hashlib.sha256((root/'BUILD.json').read_bytes()).hexdigest()==BUILD_HASH
gates=root/'gates';gates.mkdir(mode=0o700,exist_ok=False)
for name,text in FILES.items():
 assert name in {'qa.json','wof.json','provider.json'}
 p=gates/name;p.write_text(text);p.chmod(0o600)
receipt=root/'PRE_RELEASE_PASS.json'
assert not receipt.exists()
temporary=root/'PRE_RELEASE_PASS.json.tmp';temporary.write_text(RECEIPT);temporary.chmod(0o600)
os.replace(temporary,receipt)
print(json.dumps({'status':'PASS','gate_sha256':hashlib.sha256(receipt.read_bytes()).hexdigest()}))
'''
    payload = ('REMOTE_ROOT=' + repr(pointer['remote_root']) + '\nRELEASE_HASH=' + repr(sha(release_data))
               + '\nBUILD_HASH=' + repr(sha(build_data)) + '\nFILES='
               + repr({name: (gates / name).read_text() for name in values})
               + '\nRECEIPT=' + repr(receipt_data.decode()) + '\n' + script)
    spec = importlib.util.spec_from_file_location('qualified_release_connection', ROOT / 'ops/settlement_workspace_prepare.py')
    connection = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(connection)
    result = subprocess.run(connection.ssh_command() + ['sudo -n python3 -'],
                            input=payload.encode(), capture_output=True, timeout=45)
    (root / 'qualification-upload.log').write_bytes(result.stdout + result.stderr)
    require(result.returncode == 0, 'qualification upload failed; inspect existing gate before any repetition')
    remote = json.loads(result.stdout)
    require(remote['gate_sha256'] == sha(receipt_data), 'uploaded release gate hash mismatch')
    print(json.dumps({'status': 'PASS', 'release_id': manifest['release_id'], 'image_id': built['image_id'],
                      'tests': candidate['tests'], 'provider_calls_total': 30,
                      'summary_sha256': receipt['summary_sha256']}, ensure_ascii=False))


if __name__ == '__main__':
    main()

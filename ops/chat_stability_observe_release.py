#!/usr/bin/env python3
"""Read deployment receipts and aggregate natural traffic without platform writes."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import urllib.request


DB_CODE = r'''
import hashlib,json,os,sqlite3
from pathlib import Path
from services.chat_send_scheduler import chat_stability_policy
payload=PAYLOAD
path=Path(os.environ.get('DB_PATH','data/xianyu_data.db')).resolve()
db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5)
db.execute('BEGIN')
def reference(owner,account): return hashlib.sha256(json.dumps([str(owner),str(account)],sort_keys=True).encode()).hexdigest()
class Adapter:
    def get_system_setting(self,key):
        r=db.execute('SELECT value FROM system_settings WHERE key=?',(key,)).fetchone()
        return r[0] if r else None
rows=db.execute("SELECT c.id,c.user_id,COALESCE(r.state,''),COALESCE(r.error_code,'') FROM cookies c LEFT JOIN account_session_refresh_status r ON r.cookie_id=c.id ORDER BY c.id").fetchall()
target=[r for r in rows if reference(r[1],r[0])==payload['target_ref']]
assert len(target)==1,'selected account changed'
enabled=[r for r in rows if chat_stability_policy(r[0],r[1],Adapter()) is not None]
assert len(enabled)==1 and enabled[0][:2]==target[0][:2],'canary scope drift'
aggregate=db.execute("SELECT role,delivery_state,COUNT(*) FROM ai_conversations WHERE cookie_id=? AND id>? GROUP BY role,delivery_state",(target[0][0],payload['conversation_watermark'])).fetchall()
states={}
errors={}
for row in rows:
    states[row[2]]=states.get(row[2],0)+1
    if row[2] not in ('success',''):
        code=''.join(c for c in row[3] if c.isalnum() or c in '_-.')[:100]
        errors[code]=errors.get(code,0)+1
print(json.dumps({'enabled_accounts':len(enabled),'account_count':len(rows),'canary_state':target[0][2],'canary_error':target[0][3],'states':states,'error_codes':errors,'canary_new_conversation_rows':[{'role':r,'delivery_state':s,'count':n} for r,s,n in aggregate],'watermark':payload['conversation_watermark'],'business_evidence':'persisted record counts, not unique complete conversations'}))
db.close()
'''

REMOTE = r'''
from pathlib import Path
import hashlib,importlib.util,json,re,subprocess
root=Path(STAGE)
spec=importlib.util.spec_from_file_location('activation',root/'activate.py')
a=importlib.util.module_from_spec(spec);spec.loader.exec_module(a)
s=a.support(root)
p=a.prepared(root)
c=s.inspect(a.CONTAINER)
receipts={name:json.loads((root/(name+'.json')).read_text()) for name in ['PREPARED','ATTEMPT','RELOAD','ACTIVATED','CANARY']}
canary=receipts['CANARY']
dbcode=DBCODE.replace('PAYLOAD',repr({'target_ref':canary['target_ref'],'conversation_watermark':canary['conversation_watermark']}))
data=json.loads(s.run(['docker','exec','-i','-w','/app',a.CONTAINER,'python3','-'],data=dbcode.encode()))
report=a.db_report(s)
assert report['policies']==p['policies'],'account policies changed'
assert s.runtime_signature(c)==p['runtime'],'runtime config changed'
assert s.other_services()==p['other_services'],'other services changed'
assert s.live_inventory()==p['candidate_inventory'],'runtime files changed'
assert c['Image']==a.IMAGE_ID,'production candidate not active'
assert c['State']['Health']['Status']=='healthy' and c['RestartCount']==0,'application unhealthy'
logs=subprocess.run(['docker','logs','--since',c['State']['StartedAt'],'--tail','30000',a.CONTAINER],capture_output=True,timeout=30)
assert logs.returncode==0,'log read failed'
lines=(logs.stdout+logs.stderr).decode(errors='replace').splitlines()
events={'initialized_accounts':set(),'connected_accounts':set()}
for line in lines:
    match=re.search(r'【([^】]+)】WebSocket(初始化完成|连接建立成功)',line)
    if match:events['initialized_accounts' if match[2]=='初始化完成' else 'connected_accounts'].add(match[1])
counts={name:len(values) for name,values in events.items()}
counts.update(lines=len(lines),tail_limit_reached=len(lines)>=30000,
              heartbeat_response_lines=sum('心跳响应正常' in line for line in lines),
              tracebacks=sum('Traceback (most recent call last)' in line for line in lines),
              error_lines=sum(' | ERROR ' in line or ' | CRITICAL ' in line for line in lines))
locations={}
for line in lines:
    if ' | ERROR ' in line or ' | CRITICAL ' in line:
        match=re.search(r'\|\s+(?:ERROR|CRITICAL)\s+\|\s+([A-Za-z0-9_.:]+)',line)
        name=match[1] if match else 'unknown'
        locations[name]=locations.get(name,0)+1
counts['error_locations']=locations
counts['customer_send_result_lines']={state:sum(('CUSTOMER_SEND result='+state) in line for line in lines) for state in ['succeeded','failed','ambiguous','not_sent']}
asset_names=['static/assets/index-lbeUypqZ.js','static/assets/index-DSfaY1nY.css','static/assets/AccountList-Byjeqh0f.js']
expected={name:p['candidate_inventory'][name] for name in asset_names}
backup=p['database_backup']
backup_check=s.run(['docker','exec',a.CONTAINER,'python3','-c',"from pathlib import Path;p=Path("+repr(backup)+");assert p.is_file() and p.stat().st_size>0;print(p.stat().st_size)"])
print(json.dumps({'receipts':receipts,'runtime':{'image':c['Config']['Image'],'image_id':c['Image'],'container_id':c['Id'],'started_at':c['State']['StartedAt'],'restarts':c['RestartCount'],'health':c['State']['Health']['Status']},'business':data,'logs':counts,'asset_hashes':expected,'other_services_preserved':True,'policies_preserved':True,'runtime_files_match':True,'backup_bytes':int(backup_check),'rollback_scripts_exist':all((Path(p['rollback_dir'])/n).is_file() for n in ['activate.py','support.py','release.json','PREPARED.json','rollback.sh','disable-canary.sh'])}))
'''


def main():
    root = Path('outputs/chat-stability-activation-20260915')
    stage = json.loads((root / 'stage.json').read_text())['remote_unit']
    assert re.fullmatch(r'/home/ubuntu/chat-stability-activate-\d{8}T\d{6}Z', stage)
    source = REMOTE.replace('STAGE', repr(stage)).replace('DBCODE', repr(DB_CODE))
    ssh = ['ssh', '-F', '/Users/mac/Documents/ChatGPT/自动化/cloud-deploy/desktop-node/ssh-config',
           '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', 'app-suite-candidate', 'sudo -n python3 -']
    result = subprocess.run(ssh, input=source, text=True, capture_output=True, timeout=120)
    if result.returncode:
        print(result.stderr[-2000:])
        raise SystemExit(result.returncode)
    report = json.loads(result.stdout)
    for name, receipt in report.pop('receipts').items():
        (root / (name + '.json')).write_text(json.dumps(receipt, indent=2) + '\n')
    public = {}
    for domain in ['xianyu.cxywjx.top', 'xianyu-cloud.cxywjx.top']:
        request = urllib.request.Request('https://' + domain + '/health/ready', headers={'User-Agent': 'XianyuManager/1.0'})
        with urllib.request.urlopen(request, timeout=12) as response:
            data = json.load(response)
            assert response.status == 200 and data['status'] == 'ready'
            assert data['migration_version'] == '2026091403'
        assets = {}
        for name, expected in report['asset_hashes'].items():
            request = urllib.request.Request('https://' + domain + '/' + name, headers={'User-Agent': 'XianyuManager/1.0'})
            with urllib.request.urlopen(request, timeout=12) as response:
                actual = __import__('hashlib').sha256(response.read()).hexdigest()
                assets[name] = response.status == 200 and actual == expected
        assert all(assets.values()), 'public asset mismatch'
        public[domain] = {'ready': True, 'migration': data['migration_version'], 'assets': assets}
    report.update(recorded_utc=datetime.now(timezone.utc).isoformat(), status='PASS', public=public)
    filename = 'observation-' + datetime.now(timezone.utc).strftime('%H%M%S') + '.json'
    (root / filename).write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()

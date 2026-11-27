"""Account-owned support configuration and task APIs; no live credentials in responses."""
import json
import time
import uuid
from typing import Literal
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from support_handoff import REASONS, SupportService, send_channel

FIELDS = {
    'bark': ('server_url','device_key'), 'feishu': ('webhook_url',),
    'dingtalk': ('webhook_url','secret'), 'telegram': ('bot_token','chat_id'),
    'email': ('smtp_server','smtp_port','email_user','email_password','recipient_email'),
}
SECRET = {'device_key','webhook_url','secret','bot_token','email_password','chat_id','email_user','recipient_email'}


class ChannelIn(BaseModel):
    name: str = Field(min_length=1,max_length=80)
    type: Literal['bark','feishu','dingtalk','telegram','email']
    config: dict = Field(default_factory=dict)
    enabled: bool = True


class BindingIn(BaseModel):
    channel_id: int
    ai_handoff_enabled: bool


class TaskIn(BaseModel):
    action: Literal['claim','close']
    resolution: str = Field(default='',max_length=600)


def public_channel(value):
    value = dict(value)
    config = json.loads(value.get('config') or '{}')
    value['configured_fields'] = [k for k,v in config.items() if v not in ('',None)]
    value['config'] = {k:v for k,v in config.items() if k not in SECRET}
    return value


def validate_config(kind, supplied, old=None):
    if set(supplied)-set(FIELDS[kind]):
        raise ValueError('unsupported_fields')
    values = dict(old or {})
    values.update({k:v for k,v in supplied.items() if v not in ('',None)})
    for k in FIELDS[kind]:
        if k not in ('server_url','secret') and not values.get(k):
            raise ValueError('missing_required_field')
    for k,v in values.items():
        if not isinstance(v,(str,int)) or len(str(v))>4096 or '\n' in str(v) or '\r' in str(v):
            raise ValueError('invalid_configuration')
        if k.endswith('url'):
            u=urlsplit(str(v))
            if u.scheme!='https' or not u.hostname or u.username or u.password:
                raise ValueError('https_required')
    return values


def install(router, auth, get_db):
    def service():
        return SupportService(get_db())

    def error(exc):
        return HTTPException(404 if isinstance(exc,PermissionError) else 400, '配置或权限校验失败')

    @router.get('/support/channels')
    def channels(user=Depends(auth)):
        return [public_channel(c) for c in get_db().get_notification_channels(user['user_id'])]

    @router.post('/support/channels')
    def create(payload: ChannelIn, user=Depends(auth)):
        try:
            config=validate_config(payload.type,payload.config)
            cid=get_db().create_notification_channel(payload.name,payload.type,json.dumps(config),user['user_id'])
            if not cid:
                raise ValueError('create_failed')
            return {'id':cid}
        except (ValueError,PermissionError) as exc:
            raise error(exc)

    @router.put('/support/channels/{channel_id}')
    def update(channel_id: int, payload: ChannelIn, user=Depends(auth)):
        old=get_db().get_notification_channel(channel_id,user['user_id'])
        if not old:
            raise HTTPException(404,'渠道不存在')
        if payload.type!=old['type']:
            raise HTTPException(400,'渠道类型保持原值，请另建渠道')
        try:
            config=validate_config(payload.type,payload.config,json.loads(old['config']))
            ok=get_db().update_notification_channel(channel_id,payload.name,json.dumps(config),payload.enabled,user['user_id'])
            if not ok:
                raise ValueError('update_failed')
            with get_db().lock, get_db().conn:
                get_db().conn.execute('UPDATE support_receipts SET confirmed_at=NULL WHERE channel_id=? AND task_id IS NULL', (channel_id,))
            return {'updated':True}
        except (ValueError,PermissionError) as exc:
            raise error(exc)

    @router.get('/support/accounts/{cookie_id}/notifications')
    def bindings(cookie_id: str, user=Depends(auth)):
        svc=service()
        try:
            svc.owned(cookie_id,user['user_id'])
            return svc.query('''SELECT m.channel_id,m.ai_handoff_enabled,n.name,n.type,
                (SELECT MAX(r.confirmed_at) FROM support_receipts r WHERE r.channel_id=n.id AND r.task_id IS NULL) AS confirmed_at
                FROM message_notifications m JOIN notification_channels n ON n.id=m.channel_id
                JOIN cookies c ON c.id=m.cookie_id AND c.user_id=n.user_id WHERE m.cookie_id=?''',(cookie_id,))
        except PermissionError as exc:
            raise error(exc)

    @router.put('/support/accounts/{cookie_id}/notifications')
    def bind(cookie_id: str, payload: BindingIn, user=Depends(auth)):
        db=get_db(); svc=service()
        try:
            svc.owned(cookie_id,user['user_id'])
            channel=db.get_notification_channel(payload.channel_id,user['user_id'])
            if not channel:
                raise PermissionError()
            with db.lock, db.conn:
                if payload.ai_handoff_enabled and not db.conn.execute("SELECT 1 FROM support_receipts WHERE channel_id=? AND task_id IS NULL AND state='accepted' AND confirmed_at IS NOT NULL",(payload.channel_id,)).fetchone():
                    raise ValueError('phone_confirmation_required')
                # Existing event enable/disable is preserved; a new handoff-only binding is opt-in.
                db.conn.execute('INSERT OR IGNORE INTO message_notifications(cookie_id,channel_id,enabled) VALUES(?,?,0)',(cookie_id,payload.channel_id))
                db.conn.execute('UPDATE message_notifications SET ai_handoff_enabled=? WHERE cookie_id=? AND channel_id=?',(int(payload.ai_handoff_enabled),cookie_id,payload.channel_id))
            return {'updated':True}
        except (ValueError,PermissionError) as exc:
            raise error(exc)

    @router.post('/support/channels/{channel_id}/test')
    async def test(channel_id: int, user=Depends(auth)):
        db=get_db(); channel=db.get_notification_channel(channel_id,user['user_id'])
        if not channel or not channel['enabled']:
            raise HTTPException(404,'渠道未启用')
        now=time.time()
        with db.lock, db.conn:
            last=db.conn.execute('SELECT MAX(created_at) FROM support_receipts WHERE channel_id=? AND task_id IS NULL',(channel_id,)).fetchone()[0]
            if last and now-last<60:
                raise HTTPException(429,'请稍后再测试')
            rid=uuid.uuid4().hex
            db.conn.execute("INSERT INTO support_receipts(id,channel_id,state,created_at,updated_at) VALUES(?,?,'sending',?,?)",(rid,channel_id,now,now))
        from XianyuAutoAsync import XianyuLive
        sender=object.__new__(XianyuLive)  # Only stateless notification adapter; never registers a listener.
        outcome=await send_channel(sender,channel['type'],json.loads(channel['config']),'店铺人工接管通知测试。收到后请返回后台点击“我已收到”。')
        with db.lock, db.conn:
            db.conn.execute('UPDATE support_receipts SET state=?,updated_at=? WHERE id=?',(outcome,time.time(),rid))
        return {'id':rid,'state':outcome,'confirmed_at':None}

    @router.post('/support/receipts/{receipt_id}/confirm')
    def confirm(receipt_id: str, user=Depends(auth)):
        db=get_db()
        with db.lock, db.conn:
            cur=db.conn.execute('''UPDATE support_receipts SET confirmed_at=? WHERE id=? AND task_id IS NULL
                AND state='accepted' AND channel_id IN (SELECT id FROM notification_channels WHERE user_id=?)''',(time.time(),receipt_id,user['user_id']))
            if not cur.rowcount:
                raise HTTPException(404,'测试记录不存在或渠道尚未受理')
        return {'confirmed':True}

    @router.get('/support/tasks')
    def tasks(cookie_id: str, user=Depends(auth)):
        svc=service()
        try:
            svc.owned(cookie_id,user['user_id'])
            return svc.query('SELECT id,reason,question,state,created_at,updated_at FROM support_tasks WHERE cookie_id=? ORDER BY created_at DESC LIMIT 100',(cookie_id,))
        except PermissionError as exc:
            raise error(exc)

    @router.get('/support/quote-tasks')
    def quote_tasks(user=Depends(auth)):
        rows = service().query("""SELECT t.id,t.reason,t.state,t.created_at,t.evidence,
                   COALESCE(NULLIF(TRIM(c.remark),''),NULLIF(TRIM(c.xianyu_nick),''),'未命名账号') AS account_name,
                   COALESCE(NULLIF(i.item_title,''),'未知商品') AS item_title
            FROM support_tasks t JOIN cookies c ON c.id=t.cookie_id
            LEFT JOIN item_info i ON i.cookie_id=t.cookie_id AND i.item_id=t.item_id
            WHERE c.user_id=? AND t.state<>'closed' AND t.reason IN ('quote_ready','intake_guard','buyer_requested')
              AND CASE WHEN json_valid(t.evidence) THEN json_extract(t.evidence,'$.kind') END='cad_quote_intake'
            ORDER BY t.created_at DESC,t.id DESC LIMIT 50""", (user['user_id'],))
        for row in rows:
            evidence = json.loads(row.pop('evidence'))
            row.update(reason_label=REASONS[row['reason']], package=evidence.get('package') or {},
                       images=evidence.get('images') or [], brief=evidence.get('brief') or '')
        return rows

    @router.get('/support/tasks/{task_id}')
    def detail(task_id: str, user=Depends(auth)):
        svc=service()
        try:
            task=svc.task(task_id,user['user_id'])
            task['receipts']=svc.query('SELECT channel_id,state,created_at,updated_at FROM support_receipts WHERE task_id=?',(task_id,))
            task['evidence']=json.loads(task['evidence'])
            return task
        except PermissionError as exc:
            raise error(exc)

    @router.post('/support/tasks/{task_id}')
    def change_task(task_id: str, payload: TaskIn, user=Depends(auth)):
        try:
            return service().update_task(task_id,user['user_id'],'claimed' if payload.action=='claim' else 'closed',payload.resolution)
        except PermissionError as exc:
            raise error(exc)

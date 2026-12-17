"""Scoped support state, deterministic routing and durable notification receipts.

No refunds, resends or redemption writes. Existing app owns authentication/transport.
"""
import asyncio
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone

from loguru import logger


def migrate(cursor, _path):
    cursor.execute('''CREATE TABLE IF NOT EXISTS message_notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT, cookie_id TEXT NOT NULL,
        channel_id INTEGER NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(cookie_id, channel_id))''')
    columns = {r[1] for r in cursor.execute('PRAGMA table_info(message_notifications)')}
    if 'ai_handoff_enabled' not in columns:
        cursor.execute('ALTER TABLE message_notifications ADD COLUMN ai_handoff_enabled INTEGER NOT NULL DEFAULT 0')
    cursor.execute('''CREATE TABLE IF NOT EXISTS support_context (
        cookie_id TEXT NOT NULL REFERENCES cookies(id) ON DELETE CASCADE,
        chat_id TEXT NOT NULL, buyer_id TEXT NOT NULL, item_id TEXT NOT NULL,
        selected_order TEXT NOT NULL DEFAULT '', candidates TEXT NOT NULL DEFAULT '[]',
        question TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0,
        updated_at REAL NOT NULL, active_intent TEXT NOT NULL DEFAULT '',
        process_stage TEXT NOT NULL DEFAULT '', buyer_facts TEXT NOT NULL DEFAULT '{}',
        last_evidence TEXT NOT NULL DEFAULT '{}', expires_at REAL NOT NULL DEFAULT 0,
        PRIMARY KEY(cookie_id,chat_id,buyer_id,item_id))''')
    context_columns = {r[1] for r in cursor.execute('PRAGMA table_info(support_context)')}
    for name, definition in (
        ('active_intent', "TEXT NOT NULL DEFAULT ''"),
        ('process_stage', "TEXT NOT NULL DEFAULT ''"),
        ('buyer_facts', "TEXT NOT NULL DEFAULT '{}'"),
        ('last_evidence', "TEXT NOT NULL DEFAULT '{}'"),
        ('expires_at', 'REAL NOT NULL DEFAULT 0'),
    ):
        if name not in context_columns:
            cursor.execute(f'ALTER TABLE support_context ADD COLUMN {name} {definition}')
    cursor.execute('''CREATE TABLE IF NOT EXISTS support_tasks (
        id TEXT PRIMARY KEY, cookie_id TEXT NOT NULL REFERENCES cookies(id) ON DELETE CASCADE,
        chat_id TEXT NOT NULL, buyer_id TEXT NOT NULL, item_id TEXT NOT NULL,
        order_id TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL, question TEXT NOT NULL,
        evidence TEXT NOT NULL DEFAULT '{}', state TEXT NOT NULL DEFAULT 'pending'
        CHECK(state IN ('pending','claimed','closed')), claimed_by INTEGER,
        resolution TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL)''')
    cursor.execute("CREATE UNIQUE INDEX IF NOT EXISTS support_open_chat ON support_tasks(cookie_id,chat_id) WHERE state <> 'closed'")
    cursor.execute('''CREATE TABLE IF NOT EXISTS support_receipts (
        id TEXT PRIMARY KEY, task_id TEXT REFERENCES support_tasks(id) ON DELETE CASCADE,
        channel_id INTEGER NOT NULL REFERENCES notification_channels(id) ON DELETE CASCADE,
        state TEXT NOT NULL CHECK(state IN ('pending','sending','accepted','failed','ambiguous')),
        confirmed_at REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
        UNIQUE(task_id,channel_id))''')


REASONS = {
    'buyer_requested': '买家要求人工', 'selection_failed': '订单待确认',
    'status_unverified': '订单状态待核实', 'ownership_mismatch': '订单归属待核实',
    'repeated_question': '同类问题多次未解决', 'action_requested': '售后操作需人工',
    'fulfillment_unverified': '发货或兑换进度待核实',
    'quote_ready': '需求已收齐，待报价', 'intake_guard': 'AI谈单需人工接手',
}
STATUS = {'processing': '待付款', 'pending_ship': '已付款，待发货', 'shipped': '已发货',
          'completed': '交易完成', 'refunding': '退款处理中', 'refunded': '已退款',
          'cancelled': '已关闭', 'refund_cancelled': '退款已撤销，履约状态需核实'}
ORDER_QUERY = re.compile(r'订单|发货|什么时候发|什么时候到(?!账)|物流|查好')
QUOTA_DIAGNOSTIC = re.compile(r'额度|点数|积分')
REFERENCE = re.compile(r'尾号|订单号|订单编号|^\d{12,24}$')
ORDER_SELECTION = re.compile(r'(?:第)?([1-5一二三四五两])(?:个|笔|号)?')
RESET = re.compile(r'另一个订单|其他订单|其它订单|别的订单|换个订单|换一个订单')
_UNSET = object()


def generic_product_question(text):
    """Conservative boundary for this legacy *order-status* router.

    It does not try to answer or extract product facts. Questions requiring
    context or product instructions are left to the conversation reply chain.
    """
    return bool(re.search(
        r'怎么|如何|哪里|哪儿|在哪|规则|政策|条件|教程|怎么用|使用方法|能不能|可以|支持|'
        r'价格|多少钱|收费|有效期|叠加|免费版|团队版|额度|点数|积分', text,
    ) or len(re.findall(r'[?？]', text)) > 1)


def compact(text):
    # All durable summaries exclude codes, addresses, links and long identity numbers.
    text = re.sub(r'https?://\S+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|\d{7,}', '[已隐藏]', str(text or ''))
    text = re.sub(r'(?:验证码|密码|卡密|兑换码)\s*[:：]?\s*\S+', '[已隐藏]', text)
    if re.search(r'地址|身份证|收件人|姓名[:：]|电话[:：]', text):
        return '买家提供了联系信息，请在原聊天中查看'
    return text[:600]


def fresh(summary):
    if summary.get('order_status') not in STATUS or not summary.get('status_source'):
        return False
    try:
        dt = datetime.fromisoformat(str(summary['status_synced_at']).replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return 0 <= time.time() - dt.timestamp() <= 600
    except (KeyError, ValueError, TypeError):
        return False


class SupportService:
    def __init__(self, db):
        self.db = db

    def ready(self):
        with self.db.lock:
            return bool(self.db.conn.execute("SELECT 1 FROM sqlite_master WHERE name='support_tasks'").fetchone())

    def owned(self, cookie, user):
        with self.db.lock:
            if not self.db.conn.execute('SELECT 1 FROM cookies WHERE id=? AND user_id=?', (cookie, user)).fetchone():
                raise PermissionError('account_not_owned')

    def query(self, sql, params=()):
        with self.db.lock:
            cur = self.db.conn.execute(sql, params)
            names = [x[0] for x in cur.description]
            return [dict(zip(names, r)) for r in cur.fetchall()]

    def active(self, cookie, chat, buyer=None, item=None):
        rows = self.query("SELECT * FROM support_tasks WHERE cookie_id=? AND chat_id=? AND state<>'closed'", (cookie, chat))
        if buyer is not None:
            rows = [row for row in rows if row['buyer_id'] == buyer]
        if item is not None:
            rows = [row for row in rows if row['item_id'] == item]
        return rows[0] if rows else None

    def task(self, task_id, user):
        rows = self.query('SELECT t.* FROM support_tasks t JOIN cookies c ON c.id=t.cookie_id WHERE t.id=? AND c.user_id=?', (task_id, user))
        if not rows:
            raise PermissionError('task_not_owned')
        return rows[0]

    def create(self, cookie, chat, buyer, item, order, reason, question, evidence):
        now = time.time()
        with self.db.lock, self.db.conn:
            owner = self.db.conn.execute('SELECT user_id FROM cookies WHERE id=?', (cookie,)).fetchone()
            if not owner:
                raise PermissionError('account_not_owned')
            existing = self.active(cookie, chat)
            if existing and (existing['buyer_id'] != buyer or existing['item_id'] != item):
                raise PermissionError('task_scope_mismatch')
            if order and not self.db.conn.execute(
                'SELECT 1 FROM orders WHERE order_id=? AND cookie_id=? AND buyer_id=? AND item_id=?',
                (order, cookie, buyer, item),
            ).fetchone():
                order, evidence = '', {'result': 'ownership_mismatch'}
            task_id = uuid.uuid4().hex
            self.db.conn.execute('''INSERT OR IGNORE INTO support_tasks
                (id,cookie_id,chat_id,buyer_id,item_id,order_id,reason,question,evidence,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                (task_id,cookie,chat,buyer,item,order,reason,compact(question),json.dumps(evidence),now,now))
            row = self.db.conn.execute("SELECT id FROM support_tasks WHERE cookie_id=? AND chat_id=? AND state<>'closed'", (cookie,chat)).fetchone()
            self.db.conn.execute('UPDATE support_tasks SET updated_at=?,question=? WHERE id=?', (now,compact(question),row[0]))
        return row[0]

    def update_task(self, task_id, user, state, resolution=''):
        if state not in ('claimed', 'closed'):
            raise ValueError('invalid_task_transition')
        now = time.time()
        with self.db.lock, self.db.conn:
            task = self.task(task_id, user)
            if task['state'] == 'closed' or task['state'] == state:
                return task
            evidence = json.loads(task['evidence'] or '{}')
            evidence.setdefault('actions', []).append({
                'action': state, 'by': user, 'at': now,
                'from': task['state'], 'resolution': compact(resolution),
            })
            if state == 'closed' and evidence.get('kind') == 'cad_quote_intake':
                # 下次谈单只读本次关闭之后的记录；“已接手”不是可复用的 FAQ。
                evidence['closed_through_conversation_id'] = self.db.conn.execute(
                    """SELECT COALESCE(MAX(id),0) FROM ai_conversations
                       WHERE cookie_id=? AND chat_id=? AND user_id=? AND item_id=?""",
                    (task['cookie_id'],task['chat_id'],task['buyer_id'],task['item_id']),
                ).fetchone()[0]
            elif state == 'closed' and str(resolution).strip():
                # Review-only: a one-off refund result is not a reusable policy answer.
                question = compact(task['question'])[:200]
                stage = evidence.get('trade_stage') or 'unknown'
                self.db.conn.execute('''INSERT OR IGNORE INTO ai_faq_entries
                    (cookie_id,item_id,question,answers_json,status,source,evidence_json)
                    VALUES(?,?,?,?,'draft','human_handoff',?)''',
                    (task['cookie_id'],task['item_id'],question,
                     json.dumps({stage:compact(resolution)},ensure_ascii=False),
                     json.dumps({'task_id':task_id,'review_required':True,
                                 'kind':'case_resolution_not_policy','confirmed_by':user})))
                row = self.db.conn.execute('SELECT id FROM ai_faq_entries WHERE cookie_id=? AND item_id=? AND question=?',
                    (task['cookie_id'],task['item_id'],question)).fetchone()
                evidence['faq_review_entry_id'] = row[0] if row else None
            self.db.conn.execute('''UPDATE support_tasks SET state=?,claimed_by=?,resolution=?,evidence=?,updated_at=?
                WHERE id=? AND state=?''',
                (state,user,compact(resolution),json.dumps(evidence),now,task_id,task['state']))
            if state == 'closed':
                # Closing an issue does not retract what this buyer already told us.
                # Other buyers/items sharing a chat identifier are outside this task.
                self.db.conn.execute('''UPDATE support_context
                    SET question='', attempts=0, active_intent='', process_stage=''
                    WHERE cookie_id=? AND chat_id=? AND buyer_id=? AND item_id=?''',
                    (task['cookie_id'],task['chat_id'],task['buyer_id'],task['item_id']))
        return self.task(task_id, user)

    def context(self, key):
        rows = self.query('SELECT * FROM support_context WHERE cookie_id=? AND chat_id=? AND buyer_id=? AND item_id=?', key)
        if not rows:
            return {}
        row = rows[0]
        expiry = float(row.get('expires_at') or 0)
        if (expiry and time.time() > expiry) or (not expiry and time.time()-row['updated_at'] > 1800):
            # A diagnosis/selection timeout is not an expiry of buyer statements.
            # Clear only the ephemeral workflow view; provenance stays available.
            row.update(selected_order='', candidates='[]', question='', attempts=0,
                       active_intent='', process_stage='')
        for name in ('buyer_facts', 'last_evidence'):
            try:
                row[name] = json.loads(row.get(name) or '{}')
            except (TypeError, ValueError):
                row[name] = {}
        return row

    def save_context(self, key, selected=_UNSET, candidates=_UNSET, question=_UNSET, attempts=_UNSET,
                     active_intent=_UNSET, process_stage=_UNSET, buyer_facts=_UNSET, last_evidence=_UNSET,
                     expires_at=None):
        now = time.time()
        with self.db.lock, self.db.conn:
            previous = self.context(key)
            def value(provided, field, default):
                return previous.get(field, default) if provided is _UNSET else provided

            selected = value(selected, 'selected_order', '')
            candidates = value(candidates, 'candidates', [])
            if isinstance(candidates, str):
                try:
                    candidates = json.loads(candidates)
                except (TypeError, ValueError):
                    candidates = []
            question = value(question, 'question', '')
            attempts = value(attempts, 'attempts', 0)
            active_intent = value(active_intent, 'active_intent', '')
            process_stage = value(process_stage, 'process_stage', '')
            buyer_facts = value(buyer_facts, 'buyer_facts', {})
            last_evidence = value(last_evidence, 'last_evidence', {})
            self.db.conn.execute('''INSERT INTO support_context
                (cookie_id,chat_id,buyer_id,item_id,selected_order,candidates,question,attempts,
                 updated_at,active_intent,process_stage,buyer_facts,last_evidence,expires_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(cookie_id,chat_id,buyer_id,item_id) DO UPDATE SET
                selected_order=excluded.selected_order,candidates=excluded.candidates,
                question=excluded.question,attempts=excluded.attempts,updated_at=excluded.updated_at,
                active_intent=excluded.active_intent,process_stage=excluded.process_stage,
                buyer_facts=excluded.buyer_facts,last_evidence=excluded.last_evidence,
                expires_at=excluded.expires_at''',
                (*key,selected,json.dumps(list(candidates)),compact(question),attempts,now,
                 str(active_intent or ''),str(process_stage or ''),
                 json.dumps(buyer_facts or {}, ensure_ascii=False),
                 json.dumps(last_evidence or {}, ensure_ascii=False),
                 float(expires_at if expires_at is not None else now + 1800)))

    async def refresh(self, live, order, buyer, item):
        from order_sync_service import fetch_xianyu_order_detail, parse_order_detail_payload, session_refresh_blocks_order_requests
        if session_refresh_blocks_order_requests(self.db.get_account_session_refresh(live.cookie_id) or {}):
            return False
        try:
            payload = await asyncio.wait_for(fetch_xianyu_order_detail(
                cookie_id=live.cookie_id,cookie_string=live.cookies_str,order_id=order,
                user_agent=live.browser_user_agent),timeout=8)
            parsed = parse_order_detail_payload(payload, live.cookie_id)
            values = parsed.get('orders') or []
            if not parsed.get('success') or len(values)!=1:
                return False
            value = values[0]
            if any(str(value.get(k) or '')!=v for k,v in [('order_id',order),('item_id',item),('buyer_id',buyer)]):
                return False
            with self.db.lock:
                if not self.db.conn.execute('SELECT 1 FROM orders WHERE cookie_id=? AND order_id=? AND item_id=? AND buyer_id=?', (live.cookie_id,order,item,buyer)).fetchone():
                    return False
                result = self.db.apply_order_sync_update(order,live.cookie_id,value['order_status'],
                    platform_status_code=value['platform_status_code'],platform_status_text=value['platform_status_text'],status_source='order_detail')
            return bool(result.get('updated') and result.get('new_status')==value['order_status'])
        except Exception:
            return False

    async def notify(self, live, task_id):
        task = self.query('SELECT * FROM support_tasks WHERE id=? AND cookie_id=?', (task_id,live.cookie_id))[0]
        channels = self.query('''SELECT n.id,n.type,n.config FROM message_notifications m
            JOIN notification_channels n ON n.id=m.channel_id JOIN cookies c ON c.id=m.cookie_id AND c.user_id=n.user_id
            WHERE m.cookie_id=? AND m.ai_handoff_enabled=1 AND n.enabled=1
            AND EXISTS (SELECT 1 FROM support_receipts r WHERE r.channel_id=n.id AND r.task_id IS NULL
                        AND r.state='accepted' AND r.confirmed_at IS NOT NULL)''', (live.cookie_id,))
        for channel in channels:
            now = time.time()
            with self.db.lock, self.db.conn:
                receipt_id = uuid.uuid4().hex
                cur = self.db.conn.execute('INSERT OR IGNORE INTO support_receipts(id,task_id,channel_id,state,created_at,updated_at) VALUES(?,?,?,\'pending\',?,?)', (receipt_id,task_id,channel['id'],now,now))
                if not cur.rowcount:
                    continue
                self.db.conn.execute("UPDATE support_receipts SET state='sending' WHERE id=?", (receipt_id,))
            # No raw customer text or configuration in pushes. Details require dashboard login.
            remark = self.query('SELECT remark FROM cookies WHERE id=?', (live.cookie_id,))[0]['remark']
            base = os.getenv('SUPPORT_DASHBOARD_URL', 'https://xianyu.cxywjx.top').rstrip('/')
            if task['reason'] in ('quote_ready', 'intake_guard'):
                body = (f"店铺：{compact(remark) or '未命名店铺'}\n需要人工处理：{REASONS[task['reason']]}\n"
                        f"待办：{task_id}\n{base}/static/quote-tasks.html#{task_id}")
            else:
                body = f"店铺：{compact(remark) or '未命名店铺'}\n需要人工处理：{REASONS.get(task['reason'],'待核实')}\n订单尾号：{task['order_id'][-4:] or '待确认'}\n待办：{task_id}\n请在账号管理的通知与待办中处理。\n{base}/#support={task_id}"
            result = await send_channel(live, channel['type'], json.loads(channel['config']), body)
            with self.db.lock, self.db.conn:
                self.db.conn.execute('UPDATE support_receipts SET state=?,updated_at=? WHERE id=?', (result,time.time(),receipt_id))

    async def route(self, live, engine, buyer, item, chat, message, order_id=None):
        text=re.sub(r'\s+','',message or '')
        # Respect account switches before reading or acting on an existing task.
        if not engine.is_ai_enabled(live.cookie_id) or not engine.order_closure_enabled(live.cookie_id):
            return None
        if not self.ready():
            return None
        # A card/order id attached to a message is not evidence that the question
        # depends on that order. In particular quota diagnosis is product-level.
        if generic_product_question(text):
            return None
        active = self.active(live.cookie_id,chat,buyer,item)
        if active:
            # 人工待办只接管同一问题；通用商品/用法问题仍回到正常 AI 链路。
            if not (ORDER_QUERY.search(text) or re.search(r'补发|换号|退货|退款|人工', text)):
                return None
            return {'reply':'这件事已经在人工处理中，卖家会继续跟进。',
                    'route':'handoff_active','order_id':active.get('order_id') or ''}
        key=(live.cookie_id,chat,buyer,item)
        ctx=self.context(key)
        async def handoff(reason, order='', evidence=None):
            task_id=self.create(*key,order,reason,text,evidence or {})
            try:
                await self.notify(live,task_id)
            except Exception:
                logger.warning('SUPPORT_NOTIFY result=unconfirmed')
            return {'reply':'已提交人工处理，卖家会在此会话继续跟进。','route':'handoff','task_id':task_id,'order_id':order}
        if '人工' in text:
            return await handoff('buyer_requested')
        if re.search(r'^(?:请|麻烦)?(?:给我|帮我|我要|申请)(?:补发|换号|退货|退款)',text):
            return await handoff('action_requested')
        # Product diagnostics, short answers and screenshots are interpreted by
        # the scoped conversation service, not this fixed order-status handler.
        if ctx.get('active_intent') == 'quota_missing' and not re.search(r'订单|发货|物流', text):
            return None
        # A small number may be a quota amount. Only a still-pending displayed
        # order selection gives a bare suffix or index an order meaning.
        selection_match = ORDER_SELECTION.fullmatch(text)
        displayed = ctx.get('candidates') or []
        if isinstance(displayed, str):
            try:
                displayed = json.loads(displayed)
            except (TypeError, ValueError):
                displayed = []
        pending_selection = bool(displayed and ctx.get('question') and not ctx.get('selected_order'))
        contextual_reference = pending_selection and bool(
            selection_match or re.fullmatch(r'\d{4,6}', text)
        )
        explicit_reference = bool(REFERENCE.search(text) or contextual_reference)
        needs_order=bool(ORDER_QUERY.search(text) or explicit_reference
                         or (order_id and re.search(r'查|进度|第', text)))
        if not needs_order:
            return None
        scope=engine.resolve_order_scope(chat,live.cookie_id,item, user_id=buyer)
        candidates=scope.get('candidate_order_ids') or []
        if RESET.search(text):
            self.save_context(key, selected='', candidates=[], question='', attempts=0)
            ctx=self.context(key)
        selected=''
        explicit=bool(order_id or explicit_reference)
        if order_id:
            selected=order_id if order_id in candidates else ''
            if not selected:
                return await handoff('ownership_mismatch')
        elif explicit:
            pool=[x for x in displayed if x in candidates]
            if selection_match:
                if pool==displayed and displayed:
                    index = selection_match.group(1)
                    index = {'一':'1','二':'2','两':'2','三':'3','四':'4','五':'5'}.get(index, index)
                    selected=engine._resolve_order_reference(f'第{index}笔',displayed) or ''
            else:
                selected=engine._resolve_order_reference(text,candidates) or ''
        elif ctx.get('selected_order') in candidates:
            selected=ctx['selected_order']
        elif len(candidates)==1 and not RESET.search(text):
            selected=candidates[0]
        if not selected:
            if len(candidates) > 1 and re.search(r'发货|物流|订单状态',text) and not REFERENCE.search(text):
                common_status = None
                common_ok = True
                for candidate in candidates:
                    try:
                        summary = json.loads(engine._get_verified_order_summary(
                            'exact', candidate, live.cookie_id, item, buyer,
                        ) or '{}')
                    except (TypeError, ValueError):
                        summary = {}
                    if not fresh(summary):
                        common_ok = False
                        break
                    status = str(summary.get('order_status') or '')
                    if common_status is None:
                        common_status = status
                    elif status != common_status:
                        common_ok = False
                        break
                if common_ok and common_status in STATUS:
                    return {'reply':f'你这边订单当前都是{STATUS[common_status]}。', 'route':'order_status_common'}
            attempts=ctx.get('attempts',0)+1
            if attempts>=3 or not candidates:
                return await handoff('selection_failed')
            displayed=candidates[:5]
            self.save_context(key,candidates=displayed,question=text if not explicit else ctx.get('question','订单进度'),attempts=attempts,
                              active_intent=ctx.get('active_intent',''), process_stage=ctx.get('process_stage',''),
                              buyer_facts=ctx.get('buyer_facts') or {}, last_evidence=ctx.get('last_evidence') or {})
            summaries=engine._candidate_order_summaries(chat,live.cookie_id,item,buyer,displayed)
            for value in summaries:
                value['order_status']='状态待核实'
            return {'reply':engine._format_ambiguous_reply(summaries),'route':'clarification'}
        question=ctx.get('question') if explicit and ctx.get('question') else text
        attempts=0 if explicit else (ctx.get('attempts',0)+1 if selected==ctx.get('selected_order') and text==ctx.get('question','') else 1)
        self.save_context(key,selected=selected,question=question,attempts=attempts,
                          active_intent=ctx.get('active_intent',''), process_stage=ctx.get('process_stage',''),
                          buyer_facts=ctx.get('buyer_facts') or {}, last_evidence=ctx.get('last_evidence') or {})
        if attempts>=3:
            return await handoff('repeated_question',selected)
        if re.search(r'兑换|接受邀请|没收到|未收到|链接',question):
            fulfillment = engine.get_fulfillment_status(selected, live.cookie_id, item, buyer)
            return await handoff('fulfillment_unverified',selected,fulfillment)
        summary=json.loads(engine._get_verified_order_summary('exact',selected,live.cookie_id,item,buyer) or '{}')
        if not fresh(summary):
            if not await self.refresh(live,selected,buyer,item):
                return await handoff('status_unverified',selected,{'refresh':'failed'})
            summary=json.loads(engine._get_verified_order_summary('exact',selected,live.cookie_id,item,buyer) or '{}')
        if not fresh(summary):
            return await handoff('status_unverified',selected)
        return {'reply':f"这笔订单当前为{STATUS[summary['order_status']]}。"+('具体时间尚未确认。' if re.search('什么时候|多久',question) else ''),
                'route':'order_status','order_id':selected,'source':summary.get('status_source')}


async def send_channel(live, kind, config, body):
    names={'bark':'bark','feishu':'feishu','lark':'feishu','dingtalk':'dingtalk','ding_talk':'dingtalk',
           'email':'email','telegram':'telegram','wechat':'wechat','webhook':'webhook'}
    if kind not in names:
        return 'failed'
    try:
        method=getattr(live,'_send_'+names[kind]+'_notification')
        # Existing adapters return False for both rejection and uncertain transport outcomes.
        # Conservatively preserve uncertainty; never auto-retry these receipts.
        if kind=='email':
            result=await asyncio.wait_for(asyncio.to_thread(lambda: asyncio.run(method(config,body))),12)
        else:
            result=await asyncio.wait_for(method(config,body),12)
        return 'accepted' if result is True else 'ambiguous'
    except Exception:
        return 'ambiguous'

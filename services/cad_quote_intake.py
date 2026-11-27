"""CAD 代画需求收集：只交接需求，不报价或接单。"""
import asyncio
import json
import os
import re
import time
import unicodedata
from weakref import WeakValueDictionary

from loguru import logger

from services.ai_conversation_state import AIConversationStateService
from services.ai_turn_budget import AITurnUnavailable
from services.chat_send_scheduler import NotSent

SYSTEM_PROMPT = """你是闲鱼店铺的 CAD 代画客服，只负责把买家的制图需求问清楚，整理成需求包交给店主报价。你不报价、不接单、不承诺交期。

服务范围：二维 CAD 制图——照图描绘、改已有图、按平面图出吊顶/铺装/立面等配套图、机械零件图。不做：三维建模和效果图、天正专有对象、广联达、PCB、真实施工与结构计算、工程量。

需求包字段：
- materials 底图资料：能拿来画的图纸照片/截图/旧图纸文件，或带尺寸的文字说明，写明清晰度；买家只发了宣传图、效果图、无关图片或还没发图时留空
- scope 绘制范围：要画图中哪些部分
- deliverables 内容与张数：A 照图1:1描 / B 改已有图 / C 按平面图出配套图（写明哪些）/ D 零件图；共几张，每张含哪些视图
- format_version 交付格式与CAD版本：dwg/dxf/pdf、对方CAD年份、是否要天正；买家没提就写“DWG（2018）+PDF，非天正（推定）”
- deadline 截止时间：日期+几点；没说就写“待确认”
- annotation 标注、文字、图框、比例：没说就写“按原图，基础尺寸标注（推定）”
- discipline 专业方向：建筑室内/景观/机械/电气，看图判断
- flags 标记（数组）：成套图5张以上、需要方案设计、明显压价或像中介、急单（24小时内）
- buyer_summary 买家诉求摘要：用你自己的话，不抄买家原话里的敏感词

做法：
- 先要图：还没有图时，请买家发清晰的图纸照片或截图，最好在图上圈出要画的部分。
- 每次最多问2个缺项，尽量给选项，比如“A 照图描 B 改图 C 出吊顶/铺装图”。
- materials、scope、deliverables 都有了以后，stage 为 confirming，由服务端按需求包复述并请买家确认。让需求包字段保持简短，只记录需求，不作承诺。
- 买家问价格：说“看图后给你准确报价”，然后继续收需求。
- 买家问怎么交付：成交后先发带水印的预览图给你确认，确认后再交源文件。
- 命中以下情况礼貌说明做不了，stage 为 declined：正在考试或限时测验；没有尺寸的潦草手绘；必须用天正对象、广联达或PCB；要求录屏冒充手画；真实施工、安全计算或工程量。
- 买家要找人工、投诉或情绪激动：stage 为 human。

说话规矩：
- 口语、简短，一条回复不超过120字，不用 markdown。
- 绝不出现：任何具体金额；“作业、毕设、毕业设计、课设、代写、代做、代考、考试、论文”（买家说了也不复述）；微信、QQ、手机号、网盘等站外联系方式；“纯手画、施工级、包过、保证”；具体完成时长的承诺。

只输出 JSON，不要任何其他文字：
{"reply":"发给买家的话","stage":"collecting|confirming|declined|human","package":{"materials":"","scope":"","deliverables":"","format_version":"","deadline":"","annotation":"","discipline":"","flags":[],"buyer_summary":""}}
package 写全部字段：保留已知内容，只更新本轮新得到的信息。"""

BRIEF_INSTRUCTIONS = """请结合附图：
① 给出国内 CAD 代画的行情参考价区间，供我定价；
② 写一段直接给 Codex 的执行提示词：调用已安装的 cad-skills，必要时用 CAD-MCP；规则二维图优先用 ezdxf 程序化生成；必须输出真正可编辑的 DWG/DXF，看不清的尺寸不准编造；交付前自检中文字体、白线、标注重叠和能否重新打开。"""

QUOTE_READY = '收到～我这边看下图，稍后给你准确报价'
HUMAN = '好的，我这就来看，稍等哈'
GUARD = '收到，我看一下哈'
PARSE_FAILURE = '收到～我看一下，稍等哈'
PACKAGE_FIELDS = ('materials', 'scope', 'deliverables', 'format_version', 'deadline',
                  'annotation', 'discipline', 'buyer_summary')
REQUIRED_FIELDS = ('materials', 'scope', 'deliverables')
CONTEXT_TTL = 7 * 86400
MAX_IMAGES = 12
_LOCKS = WeakValueDictionary()
_RECAP_HEADER = '我复述下需求：'
_CLOSED_THROUGH_ID = """SELECT MAX(CASE WHEN json_valid(evidence)
                                      THEN json_extract(evidence,'$.closed_through_conversation_id') END)
    FROM support_tasks WHERE cookie_id=? AND chat_id=? AND buyer_id=? AND item_id=? AND state='closed'"""

_SENSITIVE = re.compile(r'作业|毕设|毕业设计|课设|课程设计|代写|代做|代考|考试|论文|纯手画|施工级|包过|保证|高分')
_CONTACT = re.compile(
    r'微信|威信|薇信|vx|wx|qq|扣扣|企鹅号|手机号|电话|网盘|百度云|云盘|加我|\d{5,}|https?://'
    r'|小红书|抖音|淘宝|拼多多|支付宝|转账|邮箱|邮件|绿泡泡|v信|私下交易'
)
_CHINESE_NUMBER = r'[零〇一二两兩三四五六七八九十百千万萬亿億半壹贰貳叁參肆伍陆陸柒捌玖拾佰仟]+'
_NUMBER = rf'(?:\d+(?:[.,]\d+)*|{_CHINESE_NUMBER})'
_AMOUNT = re.compile(
    rf'{_NUMBER}\s*(?:元|块|毛|折|¥|rmb)'
    rf'|(?:¥|rmb|价格|报价|收费|便宜|优惠|[收价钱费减打])\s*[:=]?\s*(?:大约|大概|约|为)?\s*{_NUMBER}'
    rf'|(?:费用|价格|价钱|收费|报价|要价|收你|算你|只要|一共|总共)[^。!?;；\n]{{0,4}}{_NUMBER}'
    # “一共两张图”“只要一张立面”是数量，不是价格；先确保数字取完整，再排除量词。
    rf'(?![.,]?\d|{_CHINESE_NUMBER})(?!\s*(?:张|个|份|页|处|间|层|套|幅|种|条|项|版|面|米|毫米|厘米|mm|cm|m\b))'
)
_TIMING = re.compile(
    rf'(?:{_NUMBER}\s*(?:个\s*)?(?:点|小时|分钟|天)|今天|今晚|明天|明早|后天)'
    r'[^。!?;；\n]{0,6}(?:发(?:给)?你|给你|交给你|交付|出图|画好|做好|完成|搞定|交图|做完)'
    rf'|(?:{_NUMBER}\s*(?:个\s*)?(?:小时|分钟|天)(?:之?内|后)?|今天|今晚|明天|明早)'
    r'\s*(?:上午|中午|下午|晚上|就|可以?|能|给你|帮你|一定|之前|以内|之内|把图|\s){0,5}'
    r'(?:出图|交|完成|做完|搞定)'
    rf'|(?:(?:周|星期)[一二三四五六日天]|下周|月底|{_NUMBER}\s*[号日])'
    r'[^。!?;；\n]{0,6}(?:发|给|交|出图|画好|做好|完成|搞定)'
)
_ORDER_COMMITMENT = re.compile(
    r'已(?:经)?接单|帮你接单了|(?<!不)直接拍下|(?<!不)可以下单|这单我接|我接了|接下了|包在我身上'
    r'|我来接|我接(?![着收到])|能接|可以接|这单我来|给你做了|帮你画了'
)
_SYSTEM_EVENT = re.compile(
    r'\[(?:我|买家|卖家|对方|系统|平台)?[^\[\]\r\n]{0,12}'
    r'(?:拍下|付款|退款|评价|收货|发货|关闭|提交|提醒|订单)[^\[\]\r\n]{0,8}\]'
)
_AFFIRMATIVE = re.compile(
    r'(?:对的?|是的|没问题|可以的?|好[的嘞]?|嗯嗯?|ok|没错|确认|就这样|行的?)'
    r'[哈啊呀哦啦哒呢呐嗯~\s]*'
)


def enabled(database, engine, cookie_id, item_id):
    items = {value.strip() for value in os.getenv('AI_REPLY_QUOTE_INTAKE_ITEMS', '').split(',') if value.strip()}
    return item_id in items and engine.is_ai_enabled(cookie_id) and database.get_item_info(cookie_id, item_id) is not None


def is_system_event(engine, message, image_refs):
    text = str(message or '').strip()
    return not image_refs and (
        re.sub(r'\s+', '', text) in engine.SYSTEM_EVENT_REPLIES
        or _SYSTEM_EVENT.fullmatch(unicodedata.normalize('NFKC', text)) is not None
    )


def _normalize(text):
    return ''.join(char for char in unicodedata.normalize('NFKC', text).casefold()
                   if unicodedata.category(char) != 'Cf')


def _is_affirmative(text):
    clauses = [part.strip(' "\'“”‘’「」') for part in re.split(r'[,、;。.!]+', _normalize(text or ''))]
    clauses = [part for part in clauses if part.strip()]
    return bool(clauses) and all(_AFFIRMATIVE.fullmatch(part.strip()) for part in clauses)


def check_reply(text, stage) -> list[str]:
    violations = []
    normalized = _normalize(text)
    compact = re.sub(r'\s+', '', normalized)
    timing_value = normalized
    if stage == 'confirming' and normalized.startswith(_normalize(_RECAP_HEADER)):
        # 服务端复述的“截止”一行是买家提出的时间要求，不是店铺承诺；其余规则照查。
        timing_value = re.sub(r'(?m)^5\.\s*截止[:：].*$', '', normalized)
    for rule, value, label in (
        (_SENSITIVE, compact, '敏感词'), (_CONTACT, compact, '站外联系方式'),
        (_AMOUNT, normalized, '金额'), (_TIMING, timing_value, '交期承诺'),
        (_ORDER_COMMITMENT, compact, '接单承诺'),
    ):
        if rule.search(value):
            violations.append(label)
    if len(text) > (220 if stage == 'confirming' else 120):
        violations.append('长度')
    return violations


def _merge_package(old, new):
    package = {key: old.get(key, '') for key in PACKAGE_FIELDS}
    for key in PACKAGE_FIELDS:
        value = new.get(key)
        if isinstance(value, str) and value.strip():
            package[key] = value.strip()
    flags = [flag.strip() for values in (old.get('flags'), new.get('flags')) if isinstance(values, list)
             for flag in values if isinstance(flag, str) and flag.strip()]
    package['flags'] = list(dict.fromkeys(flags))
    return package


def _render_recap(package):
    def field(key):
        value = ' '.join((package.get(key) or '').split()) or '待确认'
        return value[:28] + '…' if len(value) > 28 else value

    return (
        f'{_RECAP_HEADER}\n1. 底图：{field("materials")}\n2. 范围：{field("scope")}\n'
        f'3. 内容：{field("deliverables")}\n4. 格式：{field("format_version")}\n'
        f'5. 截止：{field("deadline")}\n没问题回个“对”，我交给店主看图报价～'
    )


def render_brief(item_title, package, images) -> str:
    def field(key):
        return package.get(key) or '待确认'

    flags = '、'.join(package.get('flags') or []) or '无'
    lines = [
        f'【CAD 需求包】商品：{item_title or "待确认"}｜标记：{flags}',
        f'1. 资料：{field("materials")}｜范围：{field("scope")}',
        f'2. 内容与张数：{field("deliverables")}',
        f'3. 标注：{field("annotation")}',
        f'4. 格式与版本：{field("format_version")}',
        f'5. 截止：{field("deadline")}',
        f'6. 专业：{field("discipline")}｜买家诉求：{field("buyer_summary")}',
        f'附图（{len(images)} 张）：',
        *images, '---', BRIEF_INSTRUCTIONS,
    ]
    return '\n'.join(lines)


def _parse(raw):
    decoder = json.JSONDecoder()
    for match in re.finditer(r'\{', str(raw or '')):
        try:
            data, _ = decoder.raw_decode(match.string, match.start())
        except json.JSONDecodeError:
            continue
        stage, reply = data.get('stage'), data.get('reply')
        if stage not in ('collecting', 'confirming', 'declined', 'human') or not isinstance(reply, str):
            continue
        if stage != 'human' and not reply.strip():
            continue
        package = data.get('package')
        return reply.strip(), stage, package if isinstance(package, dict) else {}
    return None


def _model_reply(support, engine, key, message, package, refs, event_id, item_info):
    cookie, chat, buyer, item = key
    settings = support.db.get_ai_reply_settings(cookie)
    profile = support.db.get_ai_item_knowledge_profile(cookie, item)
    knowledge = engine._format_item_knowledge(profile.get('published') or {})
    # 用关闭瞬间的记录编号过滤旧需求，不受 SQLite 秒级时间戳的影响。
    history = support.query(
        f"""SELECT role,content FROM ai_conversations
           WHERE cookie_id=? AND chat_id=? AND user_id=? AND item_id=?
             AND (role IN ('buyer','user') OR delivery_state IN ('received','succeeded','ambiguous'))
             AND (?='' OR COALESCE(event_id,'')<>?)
             AND id>COALESCE(({_CLOSED_THROUGH_ID}),0)
           ORDER BY created_at DESC,id DESC LIMIT 20""",
        (*key, event_id, event_id, *key),
    )
    images = []
    if refs:
        try:
            images = engine._prepare_image_parts(settings, refs)
        except (AITurnUnavailable, NotSent):
            raise
        except ValueError:
            # 与现有回复一致，图片未通过校验或账号没有视觉模型时，继续走文本回复。
            logger.warning('CAD_INTAKE 图片处理降级为文本回复')
        except Exception as exc:
            logger.warning('CAD_INTAKE 图片读取失败 error_type={}', type(exc).__name__)
            return None
    system = f'{SYSTEM_PROMPT}\n\n已发布商品知识：\n{knowledge or "暂无"}\n\n当前需求包：\n'
    system += json.dumps(package, ensure_ascii=False)
    prompt = json.dumps({
        '商品标题': item_info.get('item_title') or '',
        '商品详情': item_info.get('item_detail') or item_info.get('item_description') or '',
        '最近对话': list(reversed(history)),
        '买家本条消息': message,
        '本条可看附图张数': len(images),
    }, ensure_ascii=False)

    def ask(rewrite=''):
        text = prompt + rewrite
        content = [{'type': 'text', 'text': text}, *images] if images else text
        try:
            return _parse(engine._call_configured_model(
                cookie, settings, [{'role': 'system', 'content': system}, {'role': 'user', 'content': content}],
                max_tokens=700, temperature=0.3,
            ))
        except (AITurnUnavailable, NotSent):
            raise
        except Exception as exc:
            logger.warning('CAD_INTAKE 模型调用失败 error_type={}', type(exc).__name__)
            return None

    def effective(result, current):
        reply, stage, update = result
        merged = _merge_package(current, update)
        if stage == 'confirming' and not all(merged[field] for field in REQUIRED_FIELDS):
            stage = 'collecting'
        if stage == 'confirming':
            reply = _render_recap(merged)
        return (HUMAN if stage == 'human' else reply), stage, merged

    result = ask()
    if result is None:
        return None
    reply, stage, merged = effective(result, package)
    violations = check_reply(reply, stage)
    if violations:
        rewritten = ask(f'\n上次回复违规：{"、".join(violations)}。重写一遍并只输出完整 JSON。'
                        f'\n上次结果：{json.dumps(result, ensure_ascii=False)}')
        if rewritten is not None:
            reply, stage, merged = effective(rewritten, merged)
            if not check_reply(reply, stage):
                return reply, stage, merged
        return GUARD, 'guard', merged
    return reply, stage, merged


def _inbound_urls(engine, image_refs):
    urls = []
    for ref in image_refs or ():
        value = (ref if isinstance(ref, str) else ref.get('url') if isinstance(ref, dict)
                 else getattr(ref, 'url', None))
        if isinstance(value, str):
            value = value.strip()
            if value not in urls and not re.search(r'\s', value) and engine._is_allowed_inbound_image_url(value):
                urls.append(value)
    return urls


def buffered_images(engine, prior_images, prior_refs):
    return _inbound_urls(engine, [*prior_images, *prior_refs])[:MAX_IMAGES]


_BOUND_INBOUND = """SELECT 1 FROM ai_conversations c
    WHERE c.cookie_id=? AND c.chat_id=? AND c.user_id=? AND c.item_id=? AND c.event_id=?
      AND c.source='buyer' AND c.role IN ('buyer','user')
      AND json_extract(CASE WHEN json_valid(c.metadata_json) THEN c.metadata_json END,
                       '$.cad_item_id_from_binding')=1"""


def was_bound_inbound(support, key, event_id):
    return bool(support.query(_BOUND_INBOUND, (*key, event_id)))


def _quality_start(support, key, now):
    closed, = support.query(
        """SELECT MAX(updated_at) AS closed_at FROM support_tasks
           WHERE cookie_id=? AND chat_id=? AND buyer_id=? AND item_id=? AND state='closed'
             AND CASE WHEN json_valid(evidence) THEN json_extract(evidence,'$.kind')='cad_quote_intake' END""",
        key,
    )
    return max(closed['closed_at'] or 0, now - CONTEXT_TTL)


def _quality_images(support, engine, key, since):
    rows = support.query(
        """SELECT image_refs_json FROM reply_recovery_jobs j
           WHERE cookie_id=? AND chat_id=? AND buyer_id=? AND item_id=? AND created_at>=?
             AND image_refs_json<>'[]' AND EXISTS (
                 SELECT 1 FROM ai_conversations c
                 WHERE c.cookie_id=j.cookie_id AND c.chat_id=j.chat_id AND c.user_id=j.buyer_id
                   AND c.item_id=j.item_id AND c.event_id=j.quality_event_id AND c.source='buyer'
                   AND json_extract(CASE WHEN json_valid(c.metadata_json) THEN c.metadata_json END,
                                    '$.cad_item_id_from_binding')=1
             )
           ORDER BY created_at,id""",
        (*key, since),
    )
    urls = []
    for row in rows:
        try:
            refs = json.loads(row['image_refs_json'])
        except (ValueError, TypeError):
            continue
        if isinstance(refs, list):
            urls = buffered_images(engine, urls, refs)
            if len(urls) >= MAX_IMAGES:
                break
    return urls


def _quality_prior_texts(support, key, event_id):
    rows = support.query(
        f"""SELECT content FROM ai_conversations
           WHERE cookie_id=? AND chat_id=? AND user_id=? AND item_id=?
             AND source='buyer' AND COALESCE(event_id,'')<>?
             AND id>(SELECT MAX(id) FROM ai_conversations
                     WHERE cookie_id=? AND chat_id=? AND user_id=? AND item_id=?
                       AND role='assistant' AND delivery_state='succeeded'
                       AND json_extract(CASE WHEN json_valid(metadata_json) THEN metadata_json END,'$.cad_recap')=1
                       AND id>COALESCE(({_CLOSED_THROUGH_ID}),0))
           ORDER BY id""",
        (*key, event_id, *key, *key),
    )
    return [row['content'] for row in rows if (row['content'] or '').strip()]


def _result(reply='', *, task_id='', is_recap=False):
    result = {'reply': reply, 'route': 'cad_intake' if reply else 'cad_intake_silent', 'order_id': ''}
    if reply and task_id:
        result['task_id'] = task_id
    if reply and is_recap:
        result['is_recap'] = True
    return result


def _muted(support, key, *, own_task_id=''):
    cookie, chat, buyer, item = key
    active = support.active(cookie, chat, buyer, item)
    if own_task_id:
        # 只允许本事件新建/恢复的交接话术；店主认领或关闭后也静默。
        if not active or active['id'] != own_task_id or active['state'] != 'pending':
            return True
    elif active:
        return True
    return bool(support.query(
        """SELECT 1 FROM orders WHERE cookie_id=? AND buyer_id=? AND item_id=?
           AND order_status NOT IN ('processing','cancelled') LIMIT 1""",
        (cookie, buyer, item),
    ))


def can_send(support, engine, key, pause_manager, own_task_id=''):
    with support.db.lock:
        return (not pause_manager.is_chat_paused(key[1], key[0])
                and enabled(support.db, engine, key[0], key[3])
                and not _muted(support, key, own_task_id=own_task_id))


def _recap_delivered(support, key, recap, recap_event_id):
    latest = support.query(
        """SELECT content,delivery_state,reply_to_id FROM ai_conversations
           WHERE cookie_id=? AND chat_id=? AND user_id=? AND item_id=? AND role='assistant'
           ORDER BY id DESC LIMIT 1""",
        key,
    )
    return bool(latest and latest[0] == {
        'content': recap, 'delivery_state': 'succeeded', 'reply_to_id': recap_event_id or None,
    })


def _save_intake(support, key, intake):
    # 保留模型运行期间由其他流程更新的买家事实。
    now = time.time()
    facts = support.context(key).get('buyer_facts') or {}
    support.save_context(key, buyer_facts={**facts, 'cad_intake': {**intake, 'updated_at': now}},
                         expires_at=now + CONTEXT_TTL)


def _event_task(support, key, event_id):
    rows = support.query(
        """SELECT id,evidence FROM support_tasks
           WHERE cookie_id=? AND chat_id=? AND buyer_id=? AND item_id=?
             AND CASE WHEN json_valid(evidence)
                      THEN json_extract(evidence,'$.kind')='cad_quote_intake'
                       AND json_extract(evidence,'$.event_id')=? END
           ORDER BY created_at DESC LIMIT 1""",
        (*key, event_id),
    )
    return rows[0] if rows else None


def _event_already_sent(support, key, event_id):
    return bool(support.query(
        """SELECT 1 FROM ai_conversations
           WHERE cookie_id=? AND chat_id=? AND user_id=? AND item_id=? AND role='assistant'
             AND reply_to_id=? AND delivery_state IN ('succeeded','ambiguous') LIMIT 1""",
        (*key, event_id),
    ))


async def route(support, live, engine, buyer, item, chat, message, image_refs=None, *,
                event_id='', generation=0, prior_images=(), prior_texts=()):
    if is_system_event(engine, message, image_refs):
        return _result()
    key = (live.cookie_id, chat, buyer, item)
    # 普通模式也可能在模型未返回时收到下一条消息；同作用域串行合并需求。
    lock = _LOCKS.setdefault(key, asyncio.Lock())
    task_id = None
    async with lock:
        if event_id:
            if _event_already_sent(support, key, event_id):
                return _result()
            event_task = _event_task(support, key, event_id)
            if event_task:
                own_task_id = event_task['id']
                reply = json.loads(event_task['evidence']).get('handoff_reply', '')
                if _muted(support, key, own_task_id=own_task_id) or check_reply(reply, 'handed_off'):
                    return _result()
                return _result(reply, task_id=own_task_id)
        if _muted(support, key):
            return _result()
        intake = (support.context(key).get('buyer_facts') or {}).get('cad_intake') or {}
        now = time.time()
        if intake.get('state') == 'handed_off' or now - intake.get('updated_at', 0) > CONTEXT_TTL:
            intake = {}
        since = intake.get('since') or (_quality_start(support, key, now) if generation else now)
        old_stage = intake.get('state', 'collecting')
        recap = intake.get('recap', '')
        recap_event_id = intake.get('recap_event_id', '')
        package = _merge_package(intake.get('package') or {}, {})
        urls = _inbound_urls(engine, image_refs)
        batch_images = [*(_quality_images(support, engine, key, since) if generation else prior_images), *urls]
        old_images = intake.get('images', [])
        images = list(dict.fromkeys([*old_images, *batch_images]))[:MAX_IMAGES]
        recap_images_changed = old_stage == 'confirming' and (
            intake.get('recap_images_changed', False) or not set(batch_images).issubset(old_images)
        )
        fail_count = intake.get('fail_count', 0)
        item_info = support.db.get_item_info(live.cookie_id, item) or {}
        if generation and old_stage == 'confirming':
            prior_texts = _quality_prior_texts(support, key, event_id)
        reason = ''
        if (old_stage == 'confirming' and all(package[field] for field in REQUIRED_FIELDS)
                and not prior_texts and not recap_images_changed and _is_affirmative(message)
                and recap == _render_recap(package) and _recap_delivered(support, key, recap, recap_event_id)):
            reply, stage, reason = QUOTE_READY, 'handed_off', 'quote_ready'
        else:
            batch_text = '\n'.join((*prior_texts, message or '')) if prior_texts else message
            try:
                result = await engine._run_reply_turn_async(
                    lambda: _model_reply(support, engine, key, batch_text, package,
                                         [{'url': url} for url in urls], event_id, item_info),
                    propagate_errors=True,
                )
            except (Exception, asyncio.CancelledError):
                # 明确未发送仍保留附件；不把本轮算作解析失败，也不推进阶段。
                if images or recap_images_changed:
                    try:
                        with support.db.lock:
                            if not _muted(support, key):
                                _save_intake(support, key, {
                                    'state': old_stage, 'package': package, 'fail_count': fail_count, **intake,
                                    'images': images, 'since': since, 'recap_images_changed': recap_images_changed,
                                })
                    except Exception as exc:
                        logger.warning('CAD_INTAKE 未发送附件归档失败 error_type={}', type(exc).__name__)
                raise
            if result is None:
                reply, stage = PARSE_FAILURE, old_stage
                fail_count += 1
                if fail_count >= 2:
                    stage, reason = 'handed_off', 'intake_guard'
            else:
                reply, stage, package = result
                fail_count = 0
                recap = reply if stage == 'confirming' else ''
                recap_event_id = event_id
                recap_images_changed = False
                if stage == 'human':
                    stage, reason = 'handed_off', 'buyer_requested'
                elif stage == 'guard':
                    stage, reason = 'handed_off', 'intake_guard'

        with support.db.lock:
            # 模型运行期间可能已经付款、新建待办或收到更新的入站事件。
            if _muted(support, key) or (generation and not AIConversationStateService(support.db).is_current(
                cookie_id=live.cookie_id, chat_id=chat, buyer_id=buyer, item_id=item,
                event_id=event_id, generation=generation,
            )):
                return _result()
            if reason:
                title = item_info.get('item_title')
                question = ' '.join((package['buyer_summary'] or package['scope'] or 'CAD 需求待人工核实').split())
                evidence = {'kind': 'cad_quote_intake', 'package': package, 'images': images,
                            'brief': render_brief(title, package, images)}
                if event_id:
                    evidence.update(event_id=event_id, handoff_reply=reply)
                try:
                    task_id = support.create(*key, '', reason, question, evidence)
                except PermissionError:
                    logger.warning('CAD_INTAKE 待办归属冲突，未发送回复')
                    return _result()
            _save_intake(support, key, {
                'state': stage, 'package': package, 'images': images,
                'fail_count': fail_count, 'since': since,
                'recap': recap if stage == 'confirming' else '',
                'recap_event_id': recap_event_id if stage == 'confirming' else '',
                'recap_images_changed': recap_images_changed if stage == 'confirming' else False,
            })
    if task_id:
        try:
            await support.notify(live, task_id)
        except Exception as exc:
            logger.warning('CAD_INTAKE 待办推送失败 error_type={}', type(exc).__name__)
    # 模型话术已经按最终阶段检查，固定话术也走同一个门禁。
    return _result('' if check_reply(reply, stage) else reply, task_id=task_id if event_id else '',
                   is_recap=stage == 'confirming' and reply == recap)

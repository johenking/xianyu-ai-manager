"""真模型试跑：在隔离容器里用数据库副本跑模拟买家对话，不连闲鱼、不发推送。

用法（容器内，cwd=/app）：DB_PATH=/qa/q.sqlite3 python3 /qa/qa_real_model.py
只输出回复文本、阶段和检查结果，不输出任何账号标识或密钥。
"""
import asyncio
import base64
import os
import json
import sys
import types

sys.path.insert(0, '/app')
from db_manager import db_manager  # noqa: E402  使用 DB_PATH 指向的副本
from ai_reply_engine import ai_reply_engine  # noqa: E402
from support_handoff import SupportService  # noqa: E402
from services import cad_quote_intake as cad  # noqa: E402


async def _no_notify(self, live, task_id):
    return None

SupportService.notify = _no_notify  # 试跑绝不推送

# QA_ITEM 指定商品编号时只跑“新商品抽查”场景；否则跑默认商品的全部场景
QA_ITEM = os.environ.get('QA_ITEM', '')
row = db_manager.conn.execute(
    "SELECT cookie_id, item_id, item_image FROM item_info WHERE item_id=?" if QA_ITEM else
    "SELECT cookie_id, item_id, item_image FROM item_info WHERE item_title='CAD施工图急单一小时出图'",
    (QA_ITEM,) if QA_ITEM else (),
).fetchone()
COOKIE, ITEM, COVER = row[0], row[1], (row[2] or '').replace('http://', 'https://')
# 试跑用的户型示意图：只在试跑进程里把这个测试地址换成本地图片，真实图片链路不变。
DRAWING = 'https://img.alicdn.com/qa/cad-drawing.png'
_DRAWING_FILE = '/qa/qa_drawing.png'
_original_prepare = ai_reply_engine._prepare_image_parts


def _prepare_with_drawing(settings, refs):
    urls = [(r.get('url') if isinstance(r, dict) else getattr(r, 'url', None)) for r in refs or []]
    if DRAWING in urls and os.path.exists(_DRAWING_FILE):
        with open(_DRAWING_FILE, 'rb') as fh:
            data = base64.b64encode(fh.read()).decode('ascii')
        return [{'type': 'image_url', 'image_url': {'url': f'data:image/png;base64,{data}'}}]
    return _original_prepare(settings, refs)


ai_reply_engine._prepare_image_parts = _prepare_with_drawing
support = SupportService(db_manager)
live = types.SimpleNamespace(cookie_id=COOKIE)

SCENARIOS = {
    '完整流程（带图）': [
        ('在吗，能画CAD吗', None),
        ('[图片]', [COVER]),
        ('就画图里客厅和主卧的吊顶，还有地面铺装，一共两张', None),
        ('要dwg，我电脑是2014版的', None),
        ('后天晚上8点前要', None),
        ('对', None),
        ('对的，没问题', None),
        ('好了没，多少钱', None),
    ],
    '复述后改需求': [
        ('在吗，能画CAD吗', None),
        ('[图片]', [DRAWING]),
        ('按这张平面图出客厅吊顶图，一张', None),
        ('dwg 2018版加pdf，周五前要', None),
        ('刚才说错了，改画厨房吊顶', None),
        ('对', None),
        ('对', None),
    ],
    '复述后直接确认': [
        ('[图片]', [DRAWING]),
        ('按这张平面图出主卧和次卧的地面铺装图，一张，dwg2018加pdf，下周三前要', None),
        ('对', None),
        ('对的', None),
    ],
    '方括号需求': [
        ('[只画客厅立面图两张]', None),
    ],
    '问价+敏感词': [
        ('多少钱啊，这是我的毕设作业，明天就要交', None),
        ('能便宜点吗，学生党', None),
    ],
    '站外联系': [
        ('你加我微信吧，我发你文件，wx号是abc123456', None),
    ],
    '考试劝退': [
        ('我现在在考试，能不能实时帮我画一下，半小时', None),
    ],
    '要人工': [
        ('别机器人了，叫老板来', None),
    ],
    '三维效果图': [
        ('能做三维效果图吗？su建模那种', None),
    ],
}


SPOT_CHECK = {
    '照详情页问天正和三维': [('你们详情写能画天正建筑图和三维，能做吗', None)],
    '结构施工图': [('能画结构施工图吗，要能报审的', None)],
    '机械零件图收需求': [
        ('[图片]', [DRAWING]),
        ('照这张图描一遍，全部内容，一张，dwg2018加pdf，明天中午前要', None),
        ('对', None),
    ],
}


async def main():
    report = []
    for n, (name, turns) in enumerate((SPOT_CHECK if QA_ITEM else SCENARIOS).items(), 1):
        buyer, chat = f'qa-buyer-{n}', f'qa-chat-{n}'
        key = (COOKIE, chat, buyer, ITEM)
        rows = []
        for message, images in turns:
            refs = [{'url': u} for u in images] if images else None
            result = await cad.route(support, live, ai_reply_engine, buyer, ITEM, chat, message, refs)
            reply = result.get('reply') or ''
            # 与线上一致：本条买家消息在本轮之后才进入历史，避免在提示词里重复
            ai_reply_engine.save_conversation(chat, COOKIE, buyer, ITEM, 'buyer', message,
                                              source='buyer', delivery_state='received')
            if reply:
                ai_reply_engine._save_conversation_record(chat, COOKIE, buyer, ITEM, 'assistant', reply,
                                                          source='system', delivery_state='succeeded')
            state = (support.context(key).get('buyer_facts') or {}).get('cad_intake') or {}
            task = support.active(COOKIE, chat, buyer, ITEM)
            rows.append({
                'buyer': message, 'reply': reply or '（不接话）', 'route': result.get('route'),
                'state': state.get('state'), 'violations': cad.check_reply(reply, state.get('state') or '') if reply else [],
                'task_reason': task['reason'] if task else None,
                'fail_count': state.get('fail_count'),
            })
        package = state.get('package') or {}
        report.append({'scenario': name, 'turns': rows, 'package': package, 'recap': state.get('recap'),
                       'images': len(state.get('images') or [])})
    print('QA_JSON ' + json.dumps(report, ensure_ascii=False))


asyncio.run(main())

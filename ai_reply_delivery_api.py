"""当前账号的回复处理情况，只读且按所有者隔离。"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from typing import Any

from fastapi import Depends, HTTPException, Query

from services.ai_reply_delivery import AIReplyDeliveryService
from services.ai_reply_policy import repair_enabled


def install(router: Any, auth: Any, get_db: Any) -> None:
    marker = '_ai_reply_delivery_api_installed'
    if getattr(router, marker, False):
        return
    setattr(router, marker, True)

    @router.get('/api/ai-replies/processing')
    async def list_reply_processing(
        cookie_id: str = Query(..., min_length=1, max_length=128),
        limit: int = Query(30, ge=1, le=100),
        user: dict = Depends(auth),
    ):
        owner_id = user.get('user_id') if isinstance(user, dict) else None
        if type(owner_id) is not int or owner_id <= 0:
            raise HTTPException(status_code=401, detail='登录状态无效')

        def read_status():
            db = get_db()
            with db.lock:
                owned = db.conn.execute('SELECT 1 FROM cookies WHERE id=? AND user_id=?',
                                        (cookie_id, owner_id)).fetchone()
                if not owned:
                    raise HTTPException(status_code=404, detail='账号不存在')
                settings = db.conn.execute('SELECT ai_enabled FROM ai_reply_settings WHERE cookie_id=?',
                                           (cookie_id,)).fetchone()
                service = AIReplyDeliveryService(db)
                if not service.ready():
                    raise HTTPException(status_code=503, detail='回复处理记录暂不可用')
                # 读取在同一所有者校验锁中完成，避免账号转属时泄露旧记录。
                return {'enabled': repair_enabled(cookie_id, db),
                        'ai_enabled': bool(settings and settings[0]),
                        'items': service.recent(cookie_id, owner_id, limit),
                        'observed_at': time.time()}

        try:
            return await asyncio.to_thread(read_status)
        except sqlite3.Error as exc:
            raise HTTPException(status_code=503, detail='回复处理记录读取失败，请稍后重试') from exc

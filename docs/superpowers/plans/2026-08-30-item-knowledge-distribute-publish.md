# 商品档案「复制到其他商品并发布」实现计划

> **面向 AI 代理的工作者：** 用 `.cursor/skills/executing-plans/SKILL.md` 逐任务实现本计划，每个任务用 `.cursor/skills/test-driven-development/SKILL.md` 的红-绿-提交节奏。
> **本机硬约束（项目记忆 2026-08-25 22:05 过载事故）：** 生产与开发共用这台 Mac 且公网走本机 cloudflared 隧道，**不得在本机跑全量 vitest**。前端门禁 = 定向用例 + `tsc --noEmit` + `vite build`；后端可跑全量 `pytest -q tests --ignore=outputs`。开跑重活前先 `uptime` 看负载。

**目标：** 档案搬运弹窗两个方向都支持「直接发布」——「复制到其他商品」一次操作把当前档案覆盖到 N 个目标并逐个发布新版本；「从其他商品导入」可勾选导入后立即发布。各相关账号 AI 立即启用新档案，用户不再逐账号逐商品点「发布」。

**架构：** 后端在既有 `copy_ai_item_knowledge_draft_to_targets` 上加 `publish: bool = False` 参数：publish 时先对源档案做一次 `_knowledge_has_pending` 门禁（有待确认内容整单失败关闭，不写任何目标），复制成功的每个目标在**同一事务**内完成版本 +1 发布；版本递增逻辑抽成 `_publish_knowledge_profile_locked`，单品发布与批量发布共用一条写路径。路由 `AIItemKnowledgeCopyRequest` 加 `publish` 字段透传，跨账号归属校验零改动。前端分发 tab 加一个复选框 + 对应确认弹窗/按钮/toast 文案，当前档案有待确认内容时复选框禁用。

**技术栈：** FastAPI + SQLite（`db_manager.py` / `reply_server.py`）、React 19 + TypeScript + Vite、vitest + @testing-library/react、pytest。

---

## 背景事实（写计划时已核实，工作者不必重查）

- AI 正式回复只消费 **published** 档案（`ai_reply_engine.py` L872-880：`use_draft` 仅训练/预览路径），所以「发布」= 该商品 AI 立即换用新档案。
- 现状 `copy_ai_item_knowledge_draft_to_targets`（`db_manager.py` L5526）只覆盖目标 `draft_json`，目标 `published_*` 不动。
- 单品发布 `publish_ai_item_knowledge`（`db_manager.py` L5608）：pending 门禁 → 版本 +1 → INSERT `ai_item_knowledge_versions` → UPDATE `published_json/published_version/published_at`。发布**不清空**草稿；旧版本永远留在 versions 表里，可用既有回滚入口回退。
- copy 路由（`reply_server.py` L8105）对每个非源账号的目标 cookie 逐一 `_ensure_ai_cookie_access`——本计划不碰这段。
- 无表结构改动、**无迁移**。

## 选型（2026-08-30 18:50 用户决策卡拍板：q1a / q2b）

| 问题 | 拍板结果 |
|---|---|
| 1 · 勾「并发布」时源商品是否一并发布 | **不动源商品**（q1a，按推荐）：分发只发布目标，源商品在档案页自行发布 |
| 2 · 「导入」方向是否也加「导入并发布」 | **两个方向都加**（q2b，用户否决推荐）：import 端点与导入 tab 同样支持直接发布，代码见下方「拍板增补」一节，随对应任务一起执行 |

**提交策略注记（2026-08-30 18:5x 现场核实）：** 共享工作树当前在登录线分支 `fix/session-refresh-misjudge-and-proxy-coverage`，`reply_server.py` 带并行会话未提交改动（hunk 全在 L3430-4228 登录区，与本计划编辑区 L7076/L8105+ 无交集）。为避免整文件 `git add` 吞掉并行成果，**本轮所有任务的 commit 步骤暂缓执行**，交付物留在工作树，由用户或收尾会话统一决定提交归属；下方各任务保留的 `git commit` 命令仅供届时参考。

## 拍板增补 · 「导入并发布」（q2b，随对应任务执行）

### 增补 A（并入任务 1）· DAL：`import_ai_item_knowledge_draft` 加 publish

测试（追加到 `KnowledgeTransferDalTests`）：

```python
    def test_import_with_publish_publishes_target(self):
        result = self.db.import_ai_item_knowledge_draft(
            "acc-2", "item-c", "acc-1", "item-a", publish=True
        )

        self.assertEqual(result["source_kind"], "draft")
        self.assertEqual(result["published_version"], 1)
        profile = self.db.get_ai_item_knowledge_profile("acc-2", "item-c")
        self.assertEqual(profile["published"]["overview"]["text"], "源档案概览")
        self.assertEqual(profile["published_version"], 1)

    def test_import_with_publish_fails_closed_on_pending_source(self):
        pending = _knowledge()
        pending["pricing"][0]["status"] = "pending"
        self.db.save_ai_item_knowledge_draft("acc-1", "item-a", pending, "hash-a")

        with self.assertRaises(ValueError):
            self.db.import_ai_item_knowledge_draft(
                "acc-2", "item-c", "acc-1", "item-a", publish=True
            )
        profile = self.db.get_ai_item_knowledge_profile("acc-2", "item-c")
        self.assertEqual(profile["draft"], {})
        self.assertEqual(profile["published_version"], 0)
```

实现（整体替换 `import_ai_item_knowledge_draft`）：

```python
    def import_ai_item_knowledge_draft(self, target_cookie_id: str, target_item_id: str,
                                       source_cookie_id: str, source_item_id: str,
                                       publish: bool = False) -> Dict[str, Any]:
        """把源商品（可跨账号）的档案拉进目标商品草稿；publish=True 时随即发布为新版本。"""
        result = self.copy_ai_item_knowledge_draft_to_targets(
            source_cookie_id, source_item_id, [(target_cookie_id, target_item_id)],
            publish=publish,
        )
        if result['copied_count'] != 1:
            raise ValueError('目标商品不存在或不属于该账号')
        imported: Dict[str, Any] = {'source_kind': result['source_kind']}
        if publish:
            imported['published_version'] = result['copied_targets'][0]['published_version']
        return imported
```

### 增补 B（并入任务 2）· 路由：import 端点接 publish

`AIItemKnowledgeImportRequest` 加字段：

```python
class AIItemKnowledgeImportRequest(BaseModel):
    source_cookie_id: str
    source_item_id: str
    # 导入后立即发布为当前商品新版本（AI 随即启用新档案）。
    publish: bool = False
```

import 路由 try 块替换为：

```python
    try:
        result = db_manager.import_ai_item_knowledge_draft(
            cookie_id, item_id, source_cookie_id, source_item_id,
            publish=request.publish,
        )
        return {
            'message': (
                '已导入并发布为当前商品档案' if request.publish
                else '已导入为当前商品草稿，确认无误后再发布'
            ),
            'source_kind': result['source_kind'],
            **_item_knowledge_payload(cookie_id, item_id, item),
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
```

既有断言更新：`test_import_across_owned_accounts_returns_payload` 的
`call.assert_called_once_with("acc-2", "item-c", "acc-1", "item-a")` 改为末尾加 `publish=False`。

新路由测试（追加到 `KnowledgeTransferRouteTests`）：

```python
    def test_import_with_publish_flag_reaches_dal_and_message(self):
        endpoint = self._endpoint("/ai-item-knowledge/{cookie_id}/{item_id}/import")
        owned, manager = self._access_patches()
        with owned, manager, \
                patch.object(reply_server.db_manager, "get_item_info", return_value={"item_title": "商品"}), \
                patch.object(reply_server.db_manager, "import_ai_item_knowledge_draft",
                             return_value={"source_kind": "draft", "published_version": 1}) as call, \
                patch.object(reply_server, "_item_knowledge_payload",
                             return_value={"published_version": 1}):
            result = endpoint(
                "acc-2", "item-c",
                reply_server.AIItemKnowledgeImportRequest(
                    source_cookie_id="acc-1", source_item_id="item-a", publish=True
                ),
                current_user={"user_id": 1},
            )

        call.assert_called_once_with("acc-2", "item-c", "acc-1", "item-a", publish=True)
        self.assertEqual(result["message"], "已导入并发布为当前商品档案")
```

### 增补 C（并入任务 3）· api 层：`importAIItemKnowledge` 加 options

```ts
export const importAIItemKnowledge = async (
  cookieId: string,
  itemId: string,
  source: AIItemKnowledgeTargetRef,
  options?: { publish?: boolean }
): Promise<ApiResponse & AIItemKnowledgeProfile & { source_kind: 'draft' | 'published' }> => post(
  `/ai-item-knowledge/${cookieId}/${itemId}/import`,
  {
    source_cookie_id: source.cookie_id,
    source_item_id: source.item_id,
    publish: Boolean(options?.publish),
  },
);
```

### 增补 D（并入任务 4）· 弹窗导入方向：复选框 + 双模式文案

- 新 state：`const [publishAfterImport, setPublishAfterImport] = useState(false);`
- `runImport` 确认分支改为三态：勾发布时**总是**确认（title `导入并直接发布`、confirmText `导入并发布`、说明「AI 立即按新档案回复买家；原已发布版本保留在历史里可回滚」）；未勾且 `canDistribute` 时维持原「覆盖当前草稿」确认；调用改为 `importAIItemKnowledge(..., { publish: publishAfterImport })`。
- 导入方向的 pending 门禁在**源档案**上（后端把关返回 400 toast），与当前商品的 `pendingCount` 无关——导入复选框不因 `pendingCount` 禁用。
- footer 导入分支：信息区与按钮之间插入复选框 `aria-label="导入后直接发布"`；按钮文案 `导入并发布为当前档案` / working 态 `发布中…`。
- 提示框导入分支双模式文案（勾选时说明立即生效与可回滚）。
- 既有断言更新：「跨账号导入先弹覆盖确认…」用例的 `importAIItemKnowledge` 调用断言末尾加 `{ publish: false }`。
- 新用例：勾选导入发布 → 确认弹窗出现且说明立即生效 → 提交带 `{ publish: true }`。

### 增补 E（并入任务 5）· 父组件：导入成功提示随模式变化

`ItemKnowledgeModal.tsx` 的 `onImported` 回调改用响应自带 message（prop 类型放宽为 `AIItemKnowledgeProfile & { message?: string }`）：

```tsx
          onImported={(imported) => {
            setProfile(imported);
            setKnowledge(normalizeItemKnowledge(imported.draft));
            setDirty(false);
            setError('');
            setMessage(imported.message || '已导入档案为当前草稿，确认内容后再发布');
          }}
```

对应修改 `ItemKnowledgeTransferModal.tsx` 的 props：
`onImported: (profile: AIItemKnowledgeProfile & { message?: string }) => void;`

---

## 文件结构（全部为修改，无新建）

| 文件 | 改什么 |
|---|---|
| `db_manager.py` | 新增 `_publish_knowledge_profile_locked`；`copy_ai_item_knowledge_draft_to_targets` 加 `publish` 参数与 pending 门禁；`publish_ai_item_knowledge` 改为委托 helper（行为一字不变） |
| `tests/test_item_knowledge_transfer.py` | DAL 新增 4 用例；路由新增 1 用例；两个既有 copy 断言补 `publish=False` 关键字 |
| `reply_server.py` | `AIItemKnowledgeCopyRequest` 加 `publish: bool = False`；copy 路由透传 + 消息文案分支 |
| `frontend/services/api/ai.ts` | `copyAIItemKnowledge` 加第 4 参 `options?: { publish?: boolean }`，返回类型加 `published_count` |
| `frontend/components/ItemKnowledgeTransferModal.tsx` | 新 prop `pendingCount`；复选框「覆盖后直接发布」；确认弹窗/提示/按钮/toast 双模式文案 |
| `frontend/components/ItemKnowledgeTransferModal.test.tsx` | 新增 2 用例；既有分发断言补第 4 参 `{ publish: false }` |
| `frontend/components/ItemKnowledgeModal.tsx` | 向搬运弹窗透传 `pendingCount`（已有 memo，一行） |

---

## 任务 1 · DAL：批量分发支持原子发布

**文件：** `db_manager.py`、`tests/test_item_knowledge_transfer.py`

### 步骤 1.1 写失败的测试

在 `tests/test_item_knowledge_transfer.py` 的 `KnowledgeTransferDalTests` 类末尾（`test_source_kind_helper_reports_draft_and_published` 之后）追加 4 个方法：

```python
    def test_copy_with_publish_publishes_each_target(self):
        result = self.db.copy_ai_item_knowledge_draft_to_targets(
            "acc-1", "item-a", [("acc-1", "item-b"), ("acc-2", "item-c")], publish=True
        )

        self.assertEqual(result["copied_count"], 2)
        self.assertEqual(result["published_count"], 2)
        for target in result["copied_targets"]:
            self.assertEqual(target["published_version"], 1)
        for cookie_id, item_id in (("acc-1", "item-b"), ("acc-2", "item-c")):
            profile = self.db.get_ai_item_knowledge_profile(cookie_id, item_id)
            self.assertEqual(profile["published"]["overview"]["text"], "源档案概览")
            self.assertEqual(profile["published_version"], 1)
            versions = self.db.get_ai_item_knowledge_versions(cookie_id, item_id)
            self.assertEqual([entry["version"] for entry in versions], [1])

    def test_copy_with_publish_bumps_existing_target_version(self):
        self.db.save_ai_item_knowledge_draft("acc-2", "item-c", _knowledge("目标自己的老档案"), "hash-c")
        self.db.publish_ai_item_knowledge("acc-2", "item-c")

        result = self.db.copy_ai_item_knowledge_draft_to_targets(
            "acc-1", "item-a", [("acc-2", "item-c")], publish=True
        )

        self.assertEqual(result["copied_targets"][0]["published_version"], 2)
        profile = self.db.get_ai_item_knowledge_profile("acc-2", "item-c")
        self.assertEqual(profile["published_version"], 2)
        self.assertEqual(profile["published"]["overview"]["text"], "源档案概览")
        # 目标原来的 v1 仍留在历史里，可用既有回滚入口回退
        versions = self.db.get_ai_item_knowledge_versions("acc-2", "item-c")
        self.assertEqual([entry["version"] for entry in versions], [2, 1])
        self.assertEqual(versions[1]["profile"]["overview"]["text"], "目标自己的老档案")

    def test_copy_with_publish_fails_closed_on_pending_content(self):
        pending = _knowledge()
        pending["pricing"][0]["status"] = "pending"
        self.db.save_ai_item_knowledge_draft("acc-1", "item-a", pending, "hash-a")

        with self.assertRaises(ValueError):
            self.db.copy_ai_item_knowledge_draft_to_targets(
                "acc-1", "item-a", [("acc-1", "item-b")], publish=True
            )
        # 整单失败关闭：目标草稿与发布状态都不能被写入
        profile = self.db.get_ai_item_knowledge_profile("acc-1", "item-b")
        self.assertEqual(profile["draft"], {})
        self.assertEqual(profile["published_version"], 0)

    def test_copy_without_publish_keeps_targets_unpublished(self):
        result = self.db.copy_ai_item_knowledge_draft_to_targets(
            "acc-1", "item-a", [("acc-1", "item-b")]
        )

        self.assertEqual(result["published_count"], 0)
        self.assertNotIn("published_version", result["copied_targets"][0])
        profile = self.db.get_ai_item_knowledge_profile("acc-1", "item-b")
        self.assertEqual(profile["published_version"], 0)
```

### 步骤 1.2 运行，确认红

```bash
cd /Users/mac/Documents/咸鱼监控台
.venv/bin/python -m pytest -q tests/test_item_knowledge_transfer.py -k "publish or unpublished"
```
预期：`TypeError: copy_ai_item_knowledge_draft_to_targets() got an unexpected keyword argument 'publish'`（3 个）+ `KeyError: 'published_count'`（1 个）。

### 步骤 1.3 实现

**改动点 1** —— 在 `db_manager.py` 的 `_read_ai_item_knowledge_source`（L5499）**上方**插入 helper：

```python
    def _publish_knowledge_profile_locked(self, cursor, cookie_id: str, item_id: str,
                                          profile_json: str, source_detail_hash: str) -> int:
        """在调用方事务内把给定档案内容发布为该商品的下一版，返回新版本号。

        调用方负责 pending 门禁、commit 与回滚；本方法只做版本递增三件套。
        """
        cursor.execute('''
        SELECT published_version FROM ai_item_knowledge_profiles
        WHERE cookie_id = ? AND item_id = ?
        ''', (cookie_id, item_id))
        row = cursor.fetchone()
        version = int((row[0] if row else 0) or 0) + 1
        cursor.execute('''
        INSERT INTO ai_item_knowledge_versions
        (cookie_id, item_id, version, profile_json, source_detail_hash)
        VALUES (?, ?, ?, ?, ?)
        ''', (cookie_id, item_id, version, profile_json, source_detail_hash))
        cursor.execute('''
        UPDATE ai_item_knowledge_profiles
        SET published_json = ?, published_version = ?, published_at = CURRENT_TIMESTAMP
        WHERE cookie_id = ? AND item_id = ?
        ''', (profile_json, version, cookie_id, item_id))
        return version
```

**改动点 2** —— `copy_ai_item_knowledge_draft_to_targets` 签名与文档串改为：

```python
    def copy_ai_item_knowledge_draft_to_targets(self, source_cookie_id: str, source_item_id: str,
                                                targets: Sequence[Tuple[str, str]],
                                                publish: bool = False) -> Dict[str, Any]:
        """把源商品档案覆盖到任意账号下的目标商品草稿；publish=True 时在同一事务内逐目标发布。

        目标以 (cookie_id, item_id) 二元组寻址，因此支持跨账号；账号归属由路由层校验。
        publish=True 而源档案含待确认AI内容时整单失败关闭，不写任何目标。
        """
```

**改动点 3** —— 方法体内，`source_profile, source_kind = self._read_ai_item_knowledge_source(...)` 之后、`profile_json = ...` 之前插入门禁：

```python
            if publish and self._knowledge_has_pending(source_profile):
                raise ValueError('档案里还有待确认的AI内容，请先在档案页确认或删除后再分发并发布')
```

**改动点 4** —— 循环内 `copied` 追加处改为（同时把 `copied` 的类型注解从 `List[Dict[str, str]]` 改成 `List[Dict[str, Any]]`）：

```python
                    entry: Dict[str, Any] = {'cookie_id': target_cookie, 'item_id': target_item}
                    if publish:
                        entry['published_version'] = self._publish_knowledge_profile_locked(
                            cursor, target_cookie, target_item, profile_json, ''
                        )
                    copied.append(entry)
```

（`source_detail_hash` 传 `''`：与复制写入目标草稿时置空 hash 的既有语义一致。）

**改动点 5** —— 返回 dict 增加一个键（放在 `'copied_count'` 旁边）：

```python
                'published_count': len(copied) if publish else 0,
```

**改动点 6** —— `publish_ai_item_knowledge` 整体替换为委托 helper（消息、门禁、返回值一字不变）：

```python
    def publish_ai_item_knowledge(self, cookie_id: str, item_id: str) -> Dict[str, Any]:
        with self.lock:
            cursor = self.conn.cursor()
            cursor.execute('''
            SELECT draft_json, source_detail_hash
            FROM ai_item_knowledge_profiles WHERE cookie_id = ? AND item_id = ?
            ''', (cookie_id, item_id))
            row = cursor.fetchone()
            if not row:
                raise ValueError('请先保存商品知识草稿')
            draft = json.loads(row[0] or '{}')
            if not draft:
                raise ValueError('商品知识草稿为空')
            if self._knowledge_has_pending(draft):
                raise ValueError('仍有待确认的AI内容，请确认或删除后再发布')
            profile_json = json.dumps(draft, ensure_ascii=False)
            version = self._publish_knowledge_profile_locked(
                cursor, cookie_id, item_id, profile_json, row[1] or ''
            )
            self.conn.commit()
        profile = self.get_ai_item_knowledge_profile(cookie_id, item_id)
        profile['version'] = version
        return profile
```

### 步骤 1.4 跑测试确认绿

```bash
.venv/bin/python -m pytest -q tests/test_item_knowledge_transfer.py tests/test_item_knowledge_status.py
```
预期：全部 passed（既有发布/回滚/复制语义测试不变红——`publish_ai_item_knowledge` 是等价重构）。

### 步骤 1.5 提交

```bash
git add db_manager.py tests/test_item_knowledge_transfer.py
git commit -m "feat(knowledge): 档案分发支持原子批量发布，版本递增抽共用 helper"
```

---

## 任务 2 · 路由：copy 端点接 publish 标志

**文件：** `reply_server.py`、`tests/test_item_knowledge_transfer.py`

### 步骤 2.1 改既有断言 + 追加失败的路由测试

`tests/test_item_knowledge_transfer.py` 里两个既有断言改为带关键字（否则任务 2.3 改路由后它们必红）：

- `test_copy_passes_cross_account_pairs` 内：

```python
        call.assert_called_once_with(
            "acc-1", "item-a", [("acc-1", "item-b"), ("acc-2", "item-c")], publish=False
        )
```

- `test_copy_keeps_legacy_same_account_payload` 内：

```python
        call.assert_called_once_with("acc-1", "item-a", [("acc-1", "item-b")], publish=False)
```

`KnowledgeTransferRouteTests` 类末尾追加：

```python
    def test_copy_with_publish_flag_reaches_dal_and_message(self):
        endpoint = self._endpoint("/ai-item-knowledge/{cookie_id}/{item_id}/copy")
        owned, manager = self._access_patches()
        with owned, manager, \
                patch.object(reply_server.db_manager, "get_item_info", return_value={"item_title": "源"}), \
                patch.object(reply_server.db_manager, "copy_ai_item_knowledge_draft_to_targets",
                             return_value={"copied_count": 2, "copied_item_ids": ["item-b", "item-c"],
                                           "published_count": 2}) as call:
            result = endpoint(
                "acc-1", "item-a",
                reply_server.AIItemKnowledgeCopyRequest(
                    targets=[
                        {"cookie_id": "acc-1", "item_id": "item-b"},
                        {"cookie_id": "acc-2", "item_id": "item-c"},
                    ],
                    publish=True,
                ),
                current_user={"user_id": 1},
            )

        call.assert_called_once_with(
            "acc-1", "item-a", [("acc-1", "item-b"), ("acc-2", "item-c")], publish=True
        )
        self.assertEqual(result["message"], "已覆盖并发布 2 个商品档案")
        self.assertEqual(result["published_count"], 2)
```

### 步骤 2.2 运行确认红

```bash
.venv/bin/python -m pytest -q tests/test_item_knowledge_transfer.py -k Route
```
预期：新用例因 `AIItemKnowledgeCopyRequest` 无 `publish` 字段而红（pydantic 忽略未知字段则断言 message 红）；两个改过的既有断言因路由还没传 `publish=False` 也红。

### 步骤 2.3 实现

`reply_server.py` L7076 的请求模型加一个字段：

```python
class AIItemKnowledgeCopyRequest(BaseModel):
    target_item_ids: List[str] = Field(default_factory=list)
    # 跨账号目标；与 target_item_ids 二选一，同时给则以 targets 为准。
    targets: List[AIItemKnowledgeTargetRef] = Field(default_factory=list)
    # Kept for older clients. Copying always replaces target drafts.
    overwrite: bool = True
    # 覆盖目标草稿后立即在每个目标上发布新版本（AI 随即启用新档案）。
    publish: bool = False
```

copy 路由（L8105）的 try 块替换为：

```python
    try:
        result = db_manager.copy_ai_item_knowledge_draft_to_targets(
            cookie_id, item_id, target_pairs, publish=request.publish
        )
        copied_count = len(result['copied_item_ids'])
        return {
            **result,
            'message': (
                f"已覆盖并发布 {copied_count} 个商品档案"
                if request.publish else f"已覆盖 {copied_count} 个商品草稿"
            ),
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
```

（pending 门禁的 ValueError 经此转 400，前端 toast 原样展示文案。）

### 步骤 2.4 绿 + 提交

```bash
.venv/bin/python -m pytest -q tests/test_item_knowledge_transfer.py
.venv/bin/python -m ruff check reply_server.py db_manager.py
git add reply_server.py tests/test_item_knowledge_transfer.py
git commit -m "feat(api): 档案复制端点支持复制后直接发布"
```

---

## 任务 3 · 前端 API 层

**文件：** `frontend/services/api/ai.ts`

把 L346 起的 `copyAIItemKnowledge` 整体替换为：

```ts
export const copyAIItemKnowledge = async (
  cookieId: string,
  sourceItemId: string,
  targets: AIItemKnowledgeTargetRef[],
  options?: { publish?: boolean }
): Promise<{
  message: string;
  copied_item_ids: string[];
  skipped_item_ids: string[];
  missing_item_ids: string[];
  source_kind?: 'draft' | 'published';
  copied_count?: number;
  skipped_count?: number;
  missing_count?: number;
  published_count?: number;
  skipped_reasons?: Record<string, string>;
}> => post(`/ai-item-knowledge/${cookieId}/${sourceItemId}/copy`, {
  targets,
  publish: Boolean(options?.publish),
});
```

验证与提交：

```bash
cd frontend && npx tsc --noEmit
git add frontend/services/api/ai.ts
git commit -m "feat(api-client): copyAIItemKnowledge 支持 publish 选项"
```

---

## 任务 4 · 搬运弹窗：发布开关与双模式文案

**文件：** `frontend/components/ItemKnowledgeTransferModal.tsx`、`frontend/components/ItemKnowledgeTransferModal.test.tsx`

### 步骤 4.1 先改测试（1 处既有断言 + 2 个新用例）

**既有断言**——用例「分发页可以跨账号多选…」（L187-190）的断言补第 4 参：

```tsx
    await waitFor(() => expect(copyAIItemKnowledge).toHaveBeenCalledWith('account-1', 'item-a', [
      { cookie_id: 'account-1', item_id: 'item-b' },
      { cookie_id: 'account-2', item_id: 'item-c' },
    ], { publish: false }));
```

**新用例**——describe 块末尾追加：

```tsx
  it('勾选覆盖后直接发布：确认弹窗说明立即生效，提交带 publish 标志', async () => {
    vi.mocked(copyAIItemKnowledge).mockResolvedValue({
      message: '已覆盖并发布 2 个商品档案',
      copied_item_ids: ['item-b', 'item-c'],
      skipped_item_ids: [], missing_item_ids: [],
      source_kind: 'draft', copied_count: 2, published_count: 2,
      skipped_count: 0, missing_count: 0, skipped_reasons: {},
    } as any);
    renderModal({ initialTab: 'distribute' });
    await screen.findByRole('checkbox', { name: /ChatGPT Plus 合租一个月/ });

    fireEvent.click(screen.getByRole('checkbox', { name: '覆盖后直接发布' }));
    fireEvent.click(screen.getByRole('checkbox', { name: /ChatGPT Plus 合租一个月/ }));
    fireEvent.click(screen.getByRole('checkbox', { name: /Claude Pro 邀请码 5x/ }));
    fireEvent.click(screen.getByRole('button', { name: '覆盖并发布所选 2 个商品档案' }));

    const dialog = await screen.findByRole('alertdialog', { name: '覆盖并直接发布' });
    expect(within(dialog).getByText(/AI 立即按新档案回复买家/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole('button', { name: '覆盖并发布' }));

    await waitFor(() => expect(copyAIItemKnowledge).toHaveBeenCalledWith('account-1', 'item-a', [
      { cookie_id: 'account-1', item_id: 'item-b' },
      { cookie_id: 'account-2', item_id: 'item-c' },
    ], { publish: true }));
    await waitFor(() => expect(
      within(screen.getByRole('status')).getByText(/已覆盖并发布 2/)
    ).toBeTruthy());
  });

  it('当前档案有待确认AI内容时，直接发布复选框禁用', async () => {
    renderModal({ initialTab: 'distribute', pendingCount: 2 });
    await screen.findByRole('checkbox', { name: /ChatGPT Plus 合租一个月/ });

    const publishToggle = screen.getByRole('checkbox', { name: '覆盖后直接发布' }) as HTMLInputElement;
    expect(publishToggle.disabled).toBe(true);
    expect(screen.getByText(/还有 2 条待确认的AI内容/)).toBeTruthy();
  });
```

### 步骤 4.2 运行确认红

```bash
cd frontend && npx vitest run components/ItemKnowledgeTransferModal.test.tsx
```
预期：既有断言（缺第 4 参）与两个新用例（找不到「覆盖后直接发布」复选框）均红。

### 步骤 4.3 实现

对 `ItemKnowledgeTransferModal.tsx` 做 6 处改动：

1. **props 接口**（`dirty?: boolean;` 之后）加：

```tsx
  /** 当前草稿里待确认AI内容条数；>0 时不允许勾选「覆盖后直接发布」 */
  pendingCount?: number;
```

解构处 `dirty = false,` 后补 `pendingCount = 0,`。

2. **state**（`targetKeys` 之后）：

```tsx
  const [publishAfterCopy, setPublishAfterCopy] = useState(false);

  // 档案回到待确认状态（例如分发前保存草稿引入 pending）时强制退出发布模式
  useEffect(() => {
    if (pendingCount > 0) setPublishAfterCopy(false);
  }, [pendingCount]);
```

3. **`runDistribute` 的确认分支**——现有 `if (targetsWithKnowledge > 0) {...}` 整块替换为：

```tsx
    if (publishAfterCopy) {
      const confirmed = await confirmDialog({
        title: '覆盖并直接发布',
        message: `将把当前档案覆盖到 ${selectedTargets.length} 个商品并各自发布新版本，`
          + `发布后这些商品的 AI 立即按新档案回复买家`
          + `${targetsWithKnowledge > 0 ? `；其中 ${targetsWithKnowledge} 个已有档案会被覆盖（旧版本保留在历史里可回滚）` : '。'}`,
        confirmText: '覆盖并发布',
        tone: 'danger',
      });
      if (!confirmed) return;
    } else if (targetsWithKnowledge > 0) {
      const confirmed = await confirmDialog({
        title: '覆盖已有档案',
        message: `所选目标中有 ${targetsWithKnowledge} 个已有档案，其草稿将被当前档案覆盖；各自的已发布版本不受影响。`,
        confirmText: '继续覆盖',
        tone: 'danger',
      });
      if (!confirmed) return;
    }
```

4. **`runDistribute` 的提交与 toast**——`copyAIItemKnowledge(...)` 调用补第 4 参，`details` 第二项分模式：

```tsx
      const result = await copyAIItemKnowledge(item.cookie_id, item.item_id, selectedTargets.map(
        (candidate) => ({ cookie_id: candidate.cookie_id, item_id: candidate.item_id })
      ), { publish: publishAfterCopy });
```

```tsx
      const details = [
        `来源：${sourceLabel}`,
        publishAfterCopy ? `已覆盖并发布 ${result.published_count ?? copiedCount}` : `已覆盖 ${copiedCount}`,
        missingCount > 0 ? `不存在 ${missingCount}` : '',
      ].filter(Boolean).join('，');
```

5. **提示框**（`tab === 'import' ? ... : ...` 的 distribute 分支）改为三态：

```tsx
            {tab === 'import'
              ? '把别人的档案搬进来：选一个来源商品，它的档案会成为当前商品的草稿，当前草稿被整份替换。已发布版本和历史版本不受影响，导入后仍需你确认并手动发布。'
              : publishAfterCopy
                ? '把当前档案发出去并立即生效：目标商品草稿会被本档案覆盖并各自发布新版本，对应账号的 AI 马上按新档案回复买家；目标原有的已发布版本保留在历史里，可随时回滚。'
                : '把当前档案发出去：选中的目标商品草稿会被本档案覆盖，不会自动发布，目标的已发布版本与历史版本保持不变。'}
```

紧随其后（`dirty` 提示行旁边）加 pending 提示：

```tsx
            {tab === 'distribute' && pendingCount > 0 && (
              <span className="mt-1 block font-bold text-orange-700">
                当前档案还有 {pendingCount} 条待确认的AI内容，确认或删除后才能勾选「覆盖后直接发布」。
              </span>
            )}
```

6. **footer 的 distribute 分支**——在已选统计 div 与提交按钮之间插入复选框，并改按钮文案：

```tsx
              <label className={`flex shrink-0 items-center gap-2 text-xs font-bold ${
                pendingCount > 0 ? 'cursor-not-allowed text-gray-300' : 'cursor-pointer text-gray-700'
              }`}>
                <input
                  type="checkbox"
                  aria-label="覆盖后直接发布"
                  checked={publishAfterCopy}
                  disabled={pendingCount > 0}
                  onChange={(event) => setPublishAfterCopy(event.target.checked)}
                  className="h-4 w-4 shrink-0 accent-gray-900"
                />
                覆盖后直接发布
              </label>
              <button
                onClick={() => void runDistribute()}
                disabled={distributeDisabled || selectedTargets.length === 0 || working}
                className="ios-btn-primary shrink-0 rounded-2xl px-5 py-3 text-sm font-bold disabled:opacity-40"
              >
                {working
                  ? (publishAfterCopy ? '发布中…' : '覆盖中…')
                  : `${dirty ? '保存草稿并' : ''}${publishAfterCopy ? '覆盖并发布' : '覆盖'}所选 ${selectedTargets.length} 个商品${publishAfterCopy ? '档案' : '草稿'}`}
              </button>
```

### 步骤 4.4 绿 + tsc + 提交

```bash
cd frontend && npx vitest run components/ItemKnowledgeTransferModal.test.tsx && npx tsc --noEmit
git add frontend/components/ItemKnowledgeTransferModal.tsx frontend/components/ItemKnowledgeTransferModal.test.tsx
git commit -m "feat(ui): 档案搬运分发方向新增覆盖后直接发布"
```

---

## 任务 5 · 父组件透传待确认数

**文件：** `frontend/components/ItemKnowledgeModal.tsx`

`ItemKnowledgeModal.tsx` L364 起的 `<ItemKnowledgeTransferModal ...>` 里，`canDistribute={hasKnowledgeContent(knowledge)}` 一行下面加（父组件 L59 已有 `pendingCount` memo，直接用）：

```tsx
          pendingCount={pendingCount}
```

验证（父组件既有用例不应变红，只是多传一个 prop）+ 提交：

```bash
cd frontend && npx vitest run components/ItemKnowledgeModal.test.tsx && npx tsc --noEmit
git add frontend/components/ItemKnowledgeModal.tsx
git commit -m "feat(ui): 知识档案弹窗向搬运弹窗透传待确认数"
```

---

## 任务 6 · 门禁与构建

```bash
uptime                                   # load 高于 ~8 就先等
cd /Users/mac/Documents/咸鱼监控台
.venv/bin/python -m pytest -q tests --ignore=outputs
.venv/bin/python -m ruff check .
cd frontend
npx tsc --noEmit
npx vitest run components/ItemKnowledgeTransferModal.test.tsx components/ItemKnowledgeModal.test.tsx components/ItemList.test.tsx
npm run build && npm run verify:build
```

预期：后端 passed 数 ≥ 基线 1286 passed + 285 subtests 并新增本轮 5 用例；ruff 全绿；tsc 零错误；三个前端文件全绿；`verify:build` orphaned=0。

提交：`git commit -m "chore: 档案分发并发布门禁通过"`（若无文件变化则跳过）。

---

## 任务 7 · 部署（须用户显式授权后再执行）

遵循项目既有派生镜像流程，不在本任务里自行发起：
- 改动面 = `db_manager.py`、`reply_server.py` 两个后端文件 + 前端 → 派生镜像 COPY 这两个文件 + `static/` **整代同源同时刻**三件套（`assets/` + `index.html` + `.asset-generations.json`，2026-08-28 白屏事故教训）。
- **无迁移**（不动表结构），迁移号应保持 `2026082901`。
- 容器内行为门禁/DB 快照必须 `docker exec -i`（2026-08-30 部署模板 bug 教训：缺 `-i` 时 heredoc 静默 no-op）；容器内健康检查端口以容器 env/healthcheck 为准（8080，非本地 8091 演示口径）。
- 发布后核验：容器 healthy、本地 18091 + 双公网 `/health/ready`、公网入口 JS 200 且哈希与本地构建一致、Traceback=0、账号 listener 心跳恢复；release 目录留回滚脚本。
- SSH 侦察合批少握手（fail2ban 教训，快连 6 次封 30 分钟）。

---

## 自检

**1. 规格覆盖度**
- 「复制到其他商品并发布、批量化、不用逐账号点发布」→ 任务 1（原子批量发布）+ 任务 2（端点透传）+ 任务 3（api 层）+ 任务 4（复选框与文案）+ 任务 5（pending 透传）。
- 「发布后各账号 AI 立即生效」→ 背景事实第 1 条（AI 只消费 published），任务 4 确认弹窗文案如实告知。
- 失败关闭（项目原则）→ 任务 1 改动点 3 的 pending 整单门禁 + `test_copy_with_publish_fails_closed_on_pending_content`。
- 越权边界零放宽 → copy 路由归属校验未触碰，既有 403 用例继续把关。

**2. 占位符扫描：** 全部步骤均给出可直接粘贴的代码与命令，无「待定/TODO/类似任务 N」。

**3. 类型一致性：**
- DAL：`copy_ai_item_knowledge_draft_to_targets(source_cookie_id, source_item_id, targets, publish=False)`、helper `_publish_knowledge_profile_locked(cursor, cookie_id, item_id, profile_json, source_detail_hash) -> int` —— 任务 1 定义，任务 2 的 mock 断言按同名同参核对（`publish=` 关键字）。
- 路由响应：`published_count`（int）与 `message` 文案 —— 任务 2 定义，任务 3 返回类型与任务 4 toast 用同名字段。
- 前端：`copyAIItemKnowledge(cookieId, sourceItemId, targets, options?: { publish?: boolean })` —— 任务 3 定义，任务 4 调用与测试断言第 4 参形状一致 `{ publish: boolean }`。
- 组件 props：`pendingCount`（number，默认 0）—— 任务 4 定义，任务 5 传入处同名。

**4. 已知会变红的既有测试（必须在对应任务内一起改，不能留给最后）：**
- `tests/test_item_knowledge_transfer.py` 的 `test_copy_passes_cross_account_pairs`、`test_copy_keeps_legacy_same_account_payload`（位置参数断言）→ 任务 2 步骤 2.1。
- `frontend/components/ItemKnowledgeTransferModal.test.tsx` 「分发页可以跨账号多选…」的调用断言 → 任务 4 步骤 4.1。

**5. 决策卡联动：** 2026-08-30 18:50 已拍板 q1a（不动源商品）/ q2b（导入方向也加）；q2b 的完整代码在「拍板增补」一节，并入任务 1/2/3/4/5 执行。既有导入断言（DAL `test_import_*` 不带 publish 的用例走默认值不变红；路由 `test_import_across_owned_accounts_returns_payload` 与前端「跨账号导入先弹覆盖确认」断言在增补 B/D 中同步更新）。

---

## 执行结果（2026-08-30 19:10 完成）

任务 1-6 全部落地（任务 7 部署未授权、未执行），红-绿节奏逐任务走完；按「提交策略注记」**全部 commit 暂缓**，交付物留在工作树。

| 门禁 | 结果 |
|---|---|
| 全量 `pytest tests/`（.venv） | 1328 passed + 285 subtests，0 failed |
| `ruff check`（4 个改动 py 文件） | All checks passed |
| `tsc --noEmit` | 零错误 |
| 定向 vitest（TransferModal 11 + KnowledgeModal 3） | 14/14 passed |
| `vite build` | 成功 |

**计划外的既有断言更新（第 4 点之外新发现，均为 publish 参数外溢）：**
- `tests/test_ai_product_scoping.py::test_copy_route_always_uses_replacement_mode`：copy mock 断言补 `publish=False`。
- `frontend/components/ItemKnowledgeModal.test.tsx`「导入成功后主区直接显示导入来的草稿内容」：import 调用断言补第 4 参 `{ publish: false }`；提示文案断言从固定文案改为跟随后端响应 message（增补 E 行为变更的直接后果）。

**改动文件清单（待提交）：** `db_manager.py`、`reply_server.py`、`tests/test_item_knowledge_transfer.py`、`tests/test_ai_product_scoping.py`、`frontend/services/api/ai.ts`、`frontend/components/ItemKnowledgeTransferModal.tsx`（+test）、`frontend/components/ItemKnowledgeModal.tsx`（+test）、本计划文档、会话文件。

## 任务 7 执行结果（19:19 用户授权后部署，一跑 PASS）

镜像 `xianyu-ai-manager:ikdp-20260830-1928`（基底=部署时运行镜像 `no-false-l3-20260830-1736`，比写计划时的 l3-manual-refresh 又新一层——登录线 17:36 已把工作树 reply_server.py 登录区改动带上云，据此**工作树两文件经容器 diff 核对后整文件上车**，无需再打补丁）。COPY db_manager.py + reply_server.py + static 整代三件套（入口 `index-C7AE_Hw6.js`）。核验全过：AST 门禁 `ikdp_publish_gate_ok`、容器 healthy、双公网 ready、迁移 2026082901 不变、公网 JS sha256 与本地一致、Traceback=0、心跳 52 次/3min；DB 快照 `pre-ikdp-20260830-191913.db`（44.7MB）；回滚 `rollback-app-a-ikdp.sh`。详见 `会话-2026-08-30.md` 续24 与 `PROGRESS.md` 顶部条目。

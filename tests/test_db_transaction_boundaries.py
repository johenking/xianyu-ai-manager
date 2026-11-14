"""db_manager 的事务边界守门。

背景（2026-08-31 线上 P0）：`claim_next_client_renewal_task` 先用一条 UPDATE 清扫
过期任务——sqlite3 默认 isolation_level 下这会隐式开启事务——却只在
`if expired.rowcount:` 时提交。没有过期任务时（也就是绝大多数时候）事务悬空，
紧接着调用的 `claim_client_renewal_task` 一执行 BEGIN IMMEDIATE 就抛
"cannot start a transaction within a transaction"，客户端设备续期自 2026-07-31
上线起从未成功过一次。

这里把当时用来界定爆炸半径的 AST 扫描固化下来，规则是这个缺陷的形状：
**先 DML（隐式开事务）→ 提交只出现在条件分支里 → 之后又调用了会执行 BEGIN 的方法。**
修复前该规则恰好命中 1 处，修复后应为 0。`test_rule_catches_the_original_defect`
拿事故原样的代码片段做自检，避免规则退化成一条永远绿的空测试。
"""

import ast
import pathlib
import unittest

DB_MANAGER_PATH = pathlib.Path(__file__).resolve().parents[1] / "db_manager.py"

# 正当写法被误伤时的退路；加名字必须在评审里说明理由。
ALLOWED_DANGLING_TRANSACTIONS: frozenset[str] = frozenset()

_DML_PREFIXES = ("INSERT", "UPDATE", "DELETE", "REPLACE")
_EXECUTE_NAMES = {"execute", "executemany", "executescript", "_execute_sql"}
_COMPOUND_STATEMENTS = (
    ast.If, ast.For, ast.While, ast.AsyncFor, ast.Try, ast.With, ast.AsyncWith,
)


def _sql_literals(node: ast.AST) -> list[str]:
    """取出 execute(...) 调用里的 SQL 字面量（`_execute_sql` 把它放在第二个参数）。"""
    if not isinstance(node, ast.Call):
        return []
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    if name not in _EXECUTE_NAMES:
        return []
    return [
        arg.value.strip().upper()
        for arg in node.args
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
    ]


def _opens_transaction(func: ast.FunctionDef) -> bool:
    return any(
        sql.startswith("BEGIN")
        for node in ast.walk(func)
        for sql in _sql_literals(node)
    )


def _walk_statements(body, conditional=False):
    """产出 (语句, 是否位于条件分支内)。

    `with self.lock:` 只是加锁，语句照常执行，视为透明；if/for/while/except
    则可能整段跳过，里面的 commit 不能算数。
    """
    for stmt in body:
        yield stmt, conditional
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            yield from _walk_statements(stmt.body, conditional)
        elif isinstance(stmt, ast.Try):
            yield from _walk_statements(stmt.body, conditional)
            yield from _walk_statements(stmt.finalbody, conditional)
            yield from _walk_statements(stmt.orelse, True)
            for handler in stmt.handlers:
                yield from _walk_statements(handler.body, True)
        elif isinstance(stmt, (ast.If, ast.For, ast.While, ast.AsyncFor)):
            yield from _walk_statements(stmt.body, True)
            yield from _walk_statements(stmt.orelse, True)


def find_dangling_transaction_functions(source: str) -> list[str]:
    """返回「DML 后只有条件提交、随后又调用 BEGIN 方法」的函数名。"""
    tree = ast.parse(source)
    functions = [
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    openers = {func.name for func in functions if _opens_transaction(func)}

    offenders = []
    for func in functions:
        begin_lines = [
            node.lineno
            for node in ast.walk(func)
            for sql in _sql_literals(node)
            if sql.startswith("BEGIN")
        ]
        first_begin = min(begin_lines, default=float("inf"))
        implicit_dml = [
            node.lineno
            for node in ast.walk(func)
            for sql in _sql_literals(node)
            if sql.startswith(_DML_PREFIXES) and node.lineno < first_begin
        ]
        if not implicit_dml:
            continue
        first_dml = min(implicit_dml)

        # 复合语句本身跳过：它们的子句已由 _walk_statements 带着正确的
        # conditional 标记重新产出，直接 walk 会把条件分支里的 commit 误算成无条件。
        settled = any(
            isinstance(call.func, ast.Attribute)
            and call.func.attr in {"commit", "rollback"}
            and call.lineno > first_dml
            for stmt, conditional in _walk_statements(func.body)
            if not conditional and not isinstance(stmt, _COMPOUND_STATEMENTS)
            for call in ast.walk(stmt)
            if isinstance(call, ast.Call)
        )
        if settled:
            continue

        reopens = any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in openers
            and node.func.attr != func.name
            and node.lineno > first_dml
            for node in ast.walk(func)
        )
        if reopens:
            offenders.append(func.name)
    return sorted(set(offenders) - ALLOWED_DANGLING_TRANSACTIONS)


class TransactionBoundaryTests(unittest.TestCase):
    def test_db_manager_has_no_dangling_transaction_before_begin(self):
        offenders = find_dangling_transaction_functions(
            DB_MANAGER_PATH.read_text(encoding="utf-8")
        )

        self.assertEqual(
            offenders, [],
            "这些方法会把隐式事务悬空带进下一个 BEGIN："
            f"{offenders}；请把 DML 与后续领取合并进同一个显式事务。",
        )

    def test_rule_catches_the_original_defect(self):
        # 2026-08-31 缺陷的原样形状：清扫 UPDATE 隐式开事务，只在 rowcount
        # 非零时提交，然后去调一个会 BEGIN IMMEDIATE 的方法。
        defect = '''
class DBManager:
    def claim_one(self, task_id):
        self.conn.execute("BEGIN IMMEDIATE")
        self.conn.execute("UPDATE tasks SET state = 'claimed' WHERE task_id = ?")
        self.conn.commit()

    def claim_next(self):
        with self.lock:
            expired = self.conn.execute("UPDATE tasks SET state = 'expired'")
            row = self.conn.execute("SELECT task_id FROM tasks").fetchone()
            if expired.rowcount:
                self.conn.commit()
        if not row:
            return None
        return self.claim_one(row[0])
'''

        self.assertEqual(find_dangling_transaction_functions(defect), ["claim_next"])

    def test_rule_accepts_the_merged_single_transaction_shape(self):
        fixed = '''
class DBManager:
    def claim_one(self, task_id):
        self.conn.execute("BEGIN IMMEDIATE")
        self.conn.execute("UPDATE tasks SET state = 'claimed' WHERE task_id = ?")
        self.conn.commit()

    def claim_next(self):
        with self.lock:
            cursor = self.conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            try:
                cursor.execute("UPDATE tasks SET state = 'expired'")
                row = cursor.execute("SELECT task_id FROM tasks").fetchone()
            except BaseException:
                self.conn.rollback()
                raise
            self.conn.commit()
        return row
'''

        self.assertEqual(find_dangling_transaction_functions(fixed), [])


if __name__ == "__main__":
    unittest.main()

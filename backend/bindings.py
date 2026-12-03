"""延迟绑定当前 SaltbrineStore，避免 import 时钉死错误库路径。

saltbrine-08 绑定对照（与结晶分级服务双侧落笔的另一侧）：
- 绿栏累计只认正式分级册纸页，影子草案（黄纸灰夹）永远不构成可绑定的正式来源；
- 绿栏每行必须能回溯到正式册行号，缺行号或来源为影子即判定绑定失真。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from backend.store import SaltbrineStore, get_store


class StoreBindingMixin:
    def __init__(self, store: Optional[SaltbrineStore] = None) -> None:
        self._store_override = store

    @property
    def store(self) -> SaltbrineStore:
        if self._store_override is not None:
            return self._store_override
        return get_store()


class FormalLedgerBinding(StoreBindingMixin):
    """绿栏—正式分级册绑定对照，禁止影子/缓存冒充正式来源。"""

    def __init__(self, store: Optional[SaltbrineStore] = None) -> None:
        super().__init__(store)

    def green_entry_binding(self, green_row_id: int) -> Optional[Dict[str, Any]]:
        """返回某条绿栏行的绑定对照结果；影子来源或缺行号一律判失真。"""
        green = self.store.fetch_one(
            "SELECT * FROM sb_green_column_ledger WHERE id=?",
            (green_row_id,),
        )
        if not green:
            return None
        result: Dict[str, Any] = dict(green)
        source_row = green["source_grade_row"]
        result["binding_ok"] = False
        result["reason"] = None
        if not source_row:
            result["reason"] = "MISSING_FORMAL_ROW"
            return result
        formal = self.store.fetch_one(
            "SELECT id, voided, qualified FROM sb_crystal_grade WHERE id=?",
            (source_row,),
        )
        if not formal:
            result["reason"] = "FORMAL_ROW_NOT_FOUND"
            return result
        if formal["voided"] or not formal["qualified"]:
            result["reason"] = "FORMAL_ROW_NOT_ACTIVE"
            return result
        # 该正式行不得对应任何未升正影子草案（甲路径无升正，影子永不转正）
        shadow = self.store.fetch_one(
            """
            SELECT d.id FROM sb_grade_shadow_draft d
            JOIN sb_crystal_grade g ON g.brine_seal_id=d.brine_seal_id
            WHERE g.id=? AND d.promoted=0
            """,
            (source_row,),
        )
        if shadow:
            result["reason"] = "SHADOW_BOUND_AS_FORMAL"
            return result
        result["binding_ok"] = True
        return result

    def assert_green_matches_formal(self) -> None:
        """全量对照：绿栏累计吨数必须等于其引用的正式在册合格净吨。

        口径：绿栏只认它通过 source_grade_row 回溯到的正式册行；
        历史种子里未入绿栏的正式证不参与本对照。任一失真即判失败：
        - 绿栏缺正式册行号 / 引用行不存在 / 引用行已作废或不合格；
        - 被引用正式证的封存快照同时挂着未升正影子草案（影子误标正式事故）；
        - 绿栏累计与引用净吨不一致（缓存/影子混入）。
        """
        green_rows = self.store.fetch_all("SELECT * FROM sb_green_column_ledger ORDER BY id")
        running = 0.0
        for row in green_rows:
            if not row["source_grade_row"]:
                raise ValueError("绿栏行缺正式册行号，无法回溯")
            formal = self.store.fetch_one(
                "SELECT id, brine_seal_id, net_ton, voided, qualified FROM sb_crystal_grade WHERE id=?",
                (row["source_grade_row"],),
            )
            if not formal:
                raise ValueError(f"绿栏行 {row['id']} 引用的正式册行不存在")
            if formal["voided"] or not formal["qualified"]:
                raise ValueError(f"绿栏行 {row['id']} 引用了已作废/不合格正式证")
            shadow = self.store.fetch_one(
                """
                SELECT d.id FROM sb_grade_shadow_draft d
                WHERE d.brine_seal_id=? AND d.promoted=0
                """,
                (formal["brine_seal_id"],),
            )
            if shadow:
                raise ValueError(
                    f"绿栏行 {row['id']} 引用的正式证其快照挂着影子草案，影子不得冒充正式"
                )
            running = round(running + float(formal["net_ton"]), 4)
        green_total = float(
            self.store.fetch_one(
                "SELECT COALESCE(SUM(delta_ton),0.0) AS t FROM sb_green_column_ledger"
            )["t"]
        )
        if abs(green_total - running) > 1e-6:
            raise ValueError(
                f"绿栏累计 {green_total} 与正式册引用净吨 {running} 不符，存在影子/缓存混入"
            )

    def shadow_count(self) -> int:
        return int(
            self.store.fetch_one(
                "SELECT COUNT(*) AS c FROM sb_grade_shadow_draft WHERE is_shadow=1 AND promoted=0"
            )["c"]
        )

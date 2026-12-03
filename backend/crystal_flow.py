"""结晶出盐分级证。

saltbrine-08 甲路径（唯一写路径，禁止与乙路径草案升正迁移并用）：
- 正式分级证签发：占「分级对账锁」，在同一数据库事务内完成
  正式分级册核验 + 正式册插入 + 绿栏累计刷新（绿栏行带正式册行号）；
  任一步失败整体回滚，绿栏累计零增。
- 影子分级证：只进 sb_grade_shadow_draft 分类草案簿（黄纸灰夹），
  绝不写入 sb_crystal_grade 正式册，绝不刷绿栏，不提供升正迁移入口。
- 对账窗口（熏香未熄）期间写口灰态，拒绝一切正式签发。
"""
from __future__ import annotations

import secrets
from typing import Any, Dict, List, Optional

from backend.identity import OperatorProfile
from backend.mutex import ResourceMutex
from backend.policy import BrinePolicy, PolicyViolation
from backend.bindings import StoreBindingMixin
from backend.recon_flow import RECON_LOCK_KEY, ReconFlow
from backend.store import SaltbrineStore


def _cert_code() -> str:
    return "CERT-" + secrets.token_hex(4).upper()


def _draft_code() -> str:
    return "DRAFT-SH-" + secrets.token_hex(4).upper()


class CrystalGradeFlow(StoreBindingMixin):
    def __init__(
        self,
        store: Optional[SaltbrineStore] = None,
        policy: Optional[BrinePolicy] = None,
        mutex: Optional[ResourceMutex] = None,
        recon: Optional[ReconFlow] = None,
    ) -> None:
        super().__init__(store)
        self._policy_override = policy
        self._mutex_override = mutex
        self._recon_override = recon

    @property
    def policy(self) -> BrinePolicy:
        if self._policy_override is not None:
            return self._policy_override
        return BrinePolicy(self.store)

    @property
    def mutex(self) -> ResourceMutex:
        if self._mutex_override is not None:
            return self._mutex_override
        return ResourceMutex(self.store)

    @property
    def recon(self) -> ReconFlow:
        if self._recon_override is not None:
            return self._recon_override
        return ReconFlow(self.store)

    def list_certs(self, only_qualified: bool = False, limit: int = 60) -> List[Dict[str, Any]]:
        sql = """
            SELECT g.*, s.seal_code, s.sealed_brix
            FROM sb_crystal_grade g
            JOIN sb_brine_seal s ON s.id=g.brine_seal_id
            WHERE g.voided=0
        """
        params: List[Any] = []
        if only_qualified:
            sql += " AND g.qualified=1"
        sql += " ORDER BY g.issued_at DESC LIMIT ?"
        params.append(limit)
        return self.store.fetch_all(sql, tuple(params))

    def list_shadow_drafts(self, limit: int = 60) -> List[Dict[str, Any]]:
        return self.store.fetch_all(
            """
            SELECT d.*, s.seal_code
            FROM sb_grade_shadow_draft d
            JOIN sb_brine_seal s ON s.id=d.brine_seal_id
            WHERE d.is_shadow=1 AND d.promoted=0
            ORDER BY d.drafted_at DESC LIMIT ?
            """,
            (limit,),
        )

    def get_cert(self, cert_id: int) -> Optional[Dict[str, Any]]:
        return self.store.fetch_one(
            """
            SELECT g.*, s.seal_code, s.status AS seal_status
            FROM sb_crystal_grade g
            JOIN sb_brine_seal s ON s.id=g.brine_seal_id
            WHERE g.id=?
            """,
            (cert_id,),
        )

    def get_shadow_draft(self, draft_id: int) -> Optional[Dict[str, Any]]:
        return self.store.fetch_one(
            """
            SELECT d.*, s.seal_code
            FROM sb_grade_shadow_draft d
            JOIN sb_brine_seal s ON s.id=d.brine_seal_id
            WHERE d.id=?
            """,
            (draft_id,),
        )

    # ---- 影子草案：只进草案簿，永不入正式册、永不刷绿栏 -------------------
    def issue_shadow_draft(
        self,
        actor: OperatorProfile,
        brine_seal_id: int,
        grade_class: str,
        net_ton: float,
        moisture_pct: float,
    ) -> Dict[str, Any]:
        # 影子也要绑定真实封存快照，但不做合格性签发、不动正式册
        seal = self.store.fetch_one(
            "SELECT id, status FROM sb_brine_seal WHERE id=?",
            (brine_seal_id,),
        )
        if not seal:
            raise PolicyViolation("SEAL_MISSING", "快照不存在")
        if seal["status"] != "sealed":
            raise PolicyViolation("SEAL_NOT_SEALED", "未封存卤度快照禁止挂分级草案")
        code = _draft_code()
        drafted_at = self.store.now_iso()
        draft_id = self.store.execute(
            """
            INSERT INTO sb_grade_shadow_draft(
                brine_seal_id, grade_class, net_ton, moisture_pct,
                drafted_at, drafter, is_shadow, paper_mark, promoted
            ) VALUES (?,?,?,?,?,? ,1, 'yellow_gray_clip', 0)
            """,
            (
                brine_seal_id,
                grade_class,
                net_ton,
                moisture_pct,
                drafted_at,
                actor.display_name,
            ),
        )
        self.store.audit(
            "issue_shadow_draft",
            "grade_shadow_draft",
            draft_id,
            actor.username,
            {"draft": code, "grade_class": grade_class, "net_ton": net_ton},
        )
        out = self.get_shadow_draft(draft_id) or {}
        out["is_shadow"] = 1
        out["paper_mark"] = "yellow_gray_clip"
        out["passed_green"] = False
        return out

    # ---- 正式签发：甲路径单事务 + 分级对账锁 ------------------------------
    def issue_formal_grade(
        self,
        actor: OperatorProfile,
        brine_seal_id: int,
        grade_class: str,
        net_ton: float,
        moisture_pct: float,
    ) -> Dict[str, Any]:
        # 熏香未熄：对账席只读，写口灰态
        self.recon.assert_writable()

        # 占锁「分级对账锁」：双改绿栏只许一个赢
        holder = actor.username
        if not self.mutex.acquire(RECON_LOCK_KEY, holder, ttl_seconds=30):
            raise PolicyViolation(
                "RECON_LOCK_CONTENTION",
                "分级对账锁被占用，绿栏双改只许一笔落账",
            )
        try:
            # 锁内再确认窗口状态，避免开窗与签发竞态
            self.recon.assert_writable()
            qualified = self.policy.evaluate_grade_quality(moisture_pct, net_ton, grade_class)
            if not qualified:
                raise PolicyViolation(
                    "GRADE_QUALITY",
                    "分级指标未达标，不能签发合格正式分级证",
                )

            code = _cert_code()
            issued = self.store.now_iso()
            with self.store.transaction() as conn:
                # 正式分级册核验（事务内，与绿栏刷新同生共死）
                seal = conn.execute(
                    "SELECT id, status FROM sb_brine_seal WHERE id=?",
                    (brine_seal_id,),
                ).fetchone()
                if not seal:
                    raise PolicyViolation("SEAL_MISSING", "卤度快照不存在")
                if seal["status"] != "sealed":
                    raise PolicyViolation(
                        "SEAL_NOT_SEALED", "未封存卤度快照禁止出正式分级证"
                    )
                prior = conn.execute(
                    """
                    SELECT id FROM sb_crystal_grade
                    WHERE brine_seal_id=? AND voided=0
                    """,
                    (brine_seal_id,),
                ).fetchone()
                if prior:
                    raise PolicyViolation("GRADE_DUP", "该封存快照已关联未作废分级证")
                # 影子混入正式册的兜底核验：该快照若只存在影子草案，
                # 绝不允许借正式签发把影子行转正（甲路径无升正迁移）
                shadow = conn.execute(
                    "SELECT id FROM sb_grade_shadow_draft WHERE brine_seal_id=? AND promoted=0",
                    (brine_seal_id,),
                ).fetchone()
                if shadow:
                    raise PolicyViolation(
                        "SHADOW_NOT_FORMAL",
                        "该快照仅有影子草案，影子黄纸不得入正式白纸册",
                    )

                cur = conn.execute(
                    """
                    INSERT INTO sb_crystal_grade(
                        cert_code, brine_seal_id, grade_class, net_ton, moisture_pct,
                        issued_at, issuer, qualified, voided
                    ) VALUES (?,?,?,?,?,?,?,1,0)
                    """,
                    (
                        code,
                        brine_seal_id,
                        grade_class,
                        net_ton,
                        moisture_pct,
                        issued,
                        actor.display_name,
                    ),
                )
                cid = int(cur.lastrowid)

                # 绿栏累计刷新：同一事务，且必须回溯正式册行号 cid
                prev = conn.execute(
                    "SELECT COALESCE(MAX(cum_ton), 0.0) AS base FROM sb_green_column_ledger"
                ).fetchone()
                cum = round(float(prev["base"]) + float(net_ton), 4)
                conn.execute(
                    """
                    INSERT INTO sb_green_column_ledger(
                        grade_cert_id, source_grade_row, delta_ton, cum_ton, logged_at, note
                    ) VALUES (?,?,?,?,?,?)
                    """,
                    (cid, cid, float(net_ton), cum, issued, f"正式分级证 {code} 绿栏入账"),
                )

            self.store.audit(
                "issue_grade",
                "crystal_grade",
                cid,
                actor.username,
                {
                    "cert_code": code,
                    "grade_class": grade_class,
                    "net_ton": net_ton,
                    "source_grade_row": cid,
                    "green_cum_ton": cum,
                },
            )
            return self.get_cert(cid) or {}
        finally:
            self.mutex.release(RECON_LOCK_KEY, holder)

    def try_draft_without_seal(
        self,
        actor: OperatorProfile,
        brine_seal_id: int,
        grade_class: str,
        net_ton: float,
        moisture_pct: float,
    ) -> Dict[str, Any]:
        """仅用于前端演示被挡路径；绝不写入未封存快照的分级证。"""
        seal = self.store.fetch_one("SELECT status FROM sb_brine_seal WHERE id=?", (brine_seal_id,))
        if not seal:
            raise PolicyViolation("SEAL_MISSING", "快照不存在")
        if seal["status"] != "sealed":
            raise PolicyViolation("SEAL_NOT_SEALED", "未封存卤度快照禁止出正式分级证")
        return self.issue_formal_grade(actor, brine_seal_id, grade_class, net_ton, moisture_pct)

    def void_cert(self, actor: OperatorProfile, cert_id: int, reason: str) -> Dict[str, Any]:
        cert = self.get_cert(cert_id)
        if not cert:
            raise PolicyViolation("CERT_MISSING", "分级证不存在")
        mound = self.store.fetch_one("SELECT id FROM sb_salt_mound WHERE grade_cert_id=?", (cert_id,))
        if mound:
            raise PolicyViolation("CERT_HAS_MOUND", "已入库堆坨，禁止作废分级证")
        self.store.execute("UPDATE sb_crystal_grade SET voided=1, qualified=0 WHERE id=?", (cert_id,))
        self.store.audit("void_cert", "crystal_grade", cert_id, actor.username, {"reason": reason})
        return self.get_cert(cert_id) or {}

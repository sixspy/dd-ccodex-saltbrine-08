"""saltbrine-08 争用失败测：分级对账锁保护绿栏，双改不得皆成。

断言：同一「分级对账锁」下两个并发改绿栏请求，必须一成一败；
若两边都成功写入（皆成），测试判红。
"""
from __future__ import annotations

import threading

import pytest

from backend.crystal_flow import CrystalGradeFlow
from backend.identity import OperatorProfile
from backend.policy import PolicyViolation
from conftest import login_writer

RECON_LOCK_KEY = "分级对账锁"


def _actor(store) -> OperatorProfile:
    row = store.fetch_one("SELECT * FROM sb_operator WHERE username='salter'")
    return OperatorProfile(
        id=row["id"],
        username=row["username"],
        role=row["role"],
        display_name=row["display_name"],
    )


def _open_seal(store, code: str, pool: str) -> int:
    evap_id = store.execute(
        """
        INSERT INTO sb_evap_reading(pool_code, sampled_at, brix_value, surface_temp_c,
            refract_source, operator_name, humidity_source)
        VALUES (?, '2025-12-02T02:00:00Z', 21.0, 28.0, 'manual', '测试', 'manual')
        """,
        (pool,),
    )
    return store.execute(
        """
        INSERT INTO sb_brine_seal(seal_code, evap_reading_id, sealed_at, sealed_brix, witness, status)
        VALUES (?, ?, '2025-12-02T03:00:00Z', 21.0, '质检·周岚', 'sealed')
        """,
        (code, evap_id),
    )


def test_concurrent_green_column_writes_one_must_lose(client):
    c, store = client
    login_writer(c)
    seal_a = _open_seal(store, "SEAL-RACE-A", "ZF-RACE-A")
    seal_b = _open_seal(store, "SEAL-RACE-B", "ZF-RACE-B")

    flow = CrystalGradeFlow(store)
    actor = _actor(store)
    barrier = threading.Barrier(2)
    results: list[dict] = []
    results_lock = threading.Lock()

    def worker(seal_id: int, net_ton: float) -> None:
        # 每线程独立连接（store 连接按线程缓存）
        barrier.wait()
        try:
            row = flow.issue_formal_grade(
                actor, seal_id, "优级", net_ton, 0.18
            )
            with results_lock:
                results.append({"ok": True, "row": row})
        except PolicyViolation as e:
            with results_lock:
                results.append({"ok": False, "code": e.code})
        except Exception as e:  # pragma: no cover - 兜底
            with results_lock:
                results.append({"ok": False, "code": type(e).__name__})

    t1 = threading.Thread(target=worker, args=(seal_a, 5.0))
    t2 = threading.Thread(target=worker, args=(seal_b, 7.0))
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    assert len(results) == 2
    wins = [r for r in results if r["ok"]]
    losses = [r for r in results if not r["ok"]]

    # 核心断言：双改绿栏皆成须红
    assert len(wins) == 1, f"分级对账锁失效：双改皆成 {results}"
    assert len(losses) == 1
    assert losses[0]["code"] == "RECON_LOCK_CONTENTION"

    # 只有赢家的绿栏行落库
    green_rows = store.fetch_all("SELECT * FROM sb_green_column_ledger ORDER BY id")
    assert len(green_rows) == 1
    assert abs(green_rows[0]["delta_ton"] - 5.0) < 1e-9 or abs(
        green_rows[0]["delta_ton"] - 7.0
    ) < 1e-9
    # 绿栏行必须带正式册行号
    assert green_rows[0]["source_grade_row"] == green_rows[0]["grade_cert_id"]


def test_lock_released_after_write(client):
    """锁在写事务结束后释放，后续请求可正常获得。"""
    c, store = client
    login_writer(c)
    seal_id = _open_seal(store, "SEAL-RACE-C", "ZF-RACE-C")
    flow = CrystalGradeFlow(store)
    actor = _actor(store)

    flow.issue_formal_grade(actor, seal_id, "优级", 4.0, 0.2)
    holder = store.fetch_one(
        "SELECT holder FROM sb_resource_lock WHERE resource_key=?",
        (RECON_LOCK_KEY,),
    )
    assert holder is None, "写事务结束须释放分级对账锁"

    seal_id2 = _open_seal(store, "SEAL-RACE-D", "ZF-RACE-D")
    again = flow.issue_formal_grade(actor, seal_id2, "优级", 4.0, 0.2)
    assert again["id"] is not None

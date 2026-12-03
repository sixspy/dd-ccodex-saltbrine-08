"""saltbrine-08 甲路径失败测：结晶分级服务不得把影子分级证写入正式册。

主链路：影子分级证被对账页误标正式。
正确性口径（择一，禁止混用）：甲路径——
绿栏累计刷新与正式分级册核验捆进同一数据库事务；
影子行只进分类草案簿，若影子混入正式册则事务失败且绿栏累计零增。
"""
from __future__ import annotations

import pytest

from backend.crystal_flow import CrystalGradeFlow
from backend.identity import OperatorProfile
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


def _open_seal(store, code: str, pool: str = "ZF-SH08") -> int:
    """造一条已封存卤度快照，供分级使用。"""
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


def test_fixture_reproduces_shadow_counted_as_formal(client, shadow_into_formal_fixture):
    """夹具「影子证计入正式绿栏」必须成功复现事故现场。"""
    _c, store = client
    shadow = shadow_into_formal_fixture
    # 事故现场：影子证被塞进正式册，且绿栏被刷出一笔
    formal = store.fetch_one(
        "SELECT id, qualified, voided FROM sb_crystal_grade WHERE id=?",
        (shadow["grade_id"],),
    )
    assert formal is not None, "夹具应把影子证误插进正式分级册以复现事故"
    poisoned = store.fetch_one(
        "SELECT id FROM sb_green_column_ledger WHERE grade_cert_id=?",
        (shadow["grade_id"],),
    )
    assert poisoned is not None, "夹具应复现绿栏被影子证刷数"


def test_shadow_cert_never_enters_formal_ledger(client):
    """结晶分级服务签发的影子证只进草案簿，绝不写入正式分级册。"""
    _c, store = client
    login_writer(_c)
    seal_id = _open_seal(store, "SEAL-SH-A")
    flow = CrystalGradeFlow(store)

    draft = flow.issue_shadow_draft(
        _actor(store), seal_id, "一级", 8.0, 0.2
    )
    assert draft["is_shadow"] == 1
    assert draft["paper_mark"] == "yellow_gray_clip"

    formal_shadow = store.fetch_one(
        """
        SELECT g.id FROM sb_crystal_grade g
        JOIN sb_grade_shadow_draft d ON d.brine_seal_id=g.brine_seal_id
        WHERE d.id=? AND g.voided=0
        """,
        (draft["id"],),
    )
    assert formal_shadow is None, "影子分级证不得写入正式分级册"

    persisted = store.fetch_one(
        "SELECT * FROM sb_grade_shadow_draft WHERE id=?", (draft["id"],)
    )
    assert persisted is not None and persisted["is_shadow"] == 1

    # 影子路径绿栏累计零增
    green_growth = store.fetch_one(
        "SELECT COUNT(*) AS c FROM sb_green_column_ledger"
    )["c"]
    assert green_growth == 0


def test_formal_issue_bundles_ledger_in_single_transaction(client):
    """甲路径：正式分级证签发与绿栏累计刷新在同一事务，且能回溯正式册行号。"""
    c, store = client
    login_writer(c)
    seal_id = _open_seal(store, "SEAL-F-A")

    resp = c.post(
        "/api/crystal/issue",
        json={
            "brine_seal_id": seal_id,
            "grade_class": "优级",
            "net_ton": 12.5,
            "moisture_pct": 0.18,
        },
    )
    assert resp.status_code == 200
    cert_id = resp.json()["item"]["id"]

    formal = store.fetch_one("SELECT * FROM sb_crystal_grade WHERE id=?", (cert_id,))
    assert formal is not None and formal["voided"] == 0 and formal["qualified"] == 1

    green = store.fetch_one(
        "SELECT * FROM sb_green_column_ledger WHERE grade_cert_id=?",
        (cert_id,),
    )
    assert green is not None, "正式证必须在同一事务写入绿栏累计行"
    # 绿栏数字变更须能回溯到正式册行号
    assert green["source_grade_row"] == cert_id
    assert abs(green["delta_ton"] - 12.5) < 1e-9
    assert green["delta_ton"] > 0


def test_green_change_without_formal_row_rolls_back(client):
    """缺正式册行号的绿栏变更必须回滚（数据库层约束兜底）。"""
    _c, store = client
    login_writer(_c)
    with pytest.raises(Exception):
        store.execute(
            """
            INSERT INTO sb_green_column_ledger(
                grade_cert_id, source_grade_row, delta_ton, cum_ton, logged_at, note
            ) VALUES (NULL, NULL, 5.0, 5.0, '2025-12-02T09:00:00Z', '无行号')
            """
        )
    row = store.fetch_one(
        "SELECT COUNT(*) AS c FROM sb_green_column_ledger WHERE note='无行号'"
    )
    assert row["c"] == 0


def test_reconciliation_window_blocks_formal_write(client):
    """熏香未熄（对账窗口开启）时对账席只许只读，写口灰态。"""
    c, store = client
    login_writer(c)
    seal_id = _open_seal(store, "SEAL-RO-A")

    opened = c.post("/api/recon/window/open", json={"note": "对账开始"})
    assert opened.status_code == 200

    blocked = c.post(
        "/api/crystal/issue",
        json={
            "brine_seal_id": seal_id,
            "grade_class": "优级",
            "net_ton": 10.0,
            "moisture_pct": 0.2,
        },
    )
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "RECON_READONLY"

    growth = store.fetch_one(
        "SELECT COUNT(*) AS c FROM sb_green_column_ledger"
    )["c"]
    assert growth == 0

    closed = c.post("/api/recon/window/close", json={"note": "灰影罩落下"})
    assert closed.status_code == 200
    ok = c.post(
        "/api/crystal/issue",
        json={
            "brine_seal_id": seal_id,
            "grade_class": "优级",
            "net_ton": 10.0,
            "moisture_pct": 0.2,
        },
    )
    assert ok.status_code == 200


def test_quarantine_remediates_shadow_leak_fixture(client, shadow_into_formal_fixture):
    """端到端：事故夹具 → 开窗隔离 → 假绿清除、影子留草案、绑定对照通过。"""
    c, store = client
    login_writer(c)
    shadow = shadow_into_formal_fixture

    # 事故态下绑定对照应发现失真
    bad = c.get("/api/recon/binding-check")
    assert bad.status_code == 409
    assert bad.json()["detail"]["code"] == "GREEN_FORMAL_MISMATCH"

    # 隔离须在熏香未熄窗口内
    c.post("/api/recon/window/open", json={"note": "对账纠偏"})
    q = c.post(
        "/api/recon/quarantine-shadow",
        json={"formal_grade_id": shadow["grade_id"]},
    )
    assert q.status_code == 200
    assert q.json()["removed_green_row"] is not None
    assert abs(q.json()["green_total_ton"]) < 1e-9

    # 误插正式册的影子证已作废，绿栏假账清除
    formal = store.fetch_one(
        "SELECT voided, qualified FROM sb_crystal_grade WHERE id=?",
        (shadow["grade_id"],),
    )
    assert formal["voided"] == 1 and formal["qualified"] == 0
    green_left = store.fetch_one(
        "SELECT COUNT(*) AS c FROM sb_green_column_ledger"
    )["c"]
    assert green_left == 0

    # 影子草案原件仍在草案簿，黄纸灰夹未转正
    draft = store.fetch_one(
        "SELECT is_shadow, paper_mark, promoted FROM sb_grade_shadow_draft WHERE id=?",
        (shadow["draft_id"],),
    )
    assert draft["is_shadow"] == 1 and draft["promoted"] == 0
    assert draft["paper_mark"] == "yellow_gray_clip"

    c.post("/api/recon/window/close", json={"note": "灰影罩落下"})
    binding = c.get("/api/recon/binding-check")
    assert binding.status_code == 200
    assert binding.json()["binding_ok"] is True
    assert binding.json()["shadow_draft_count"] == 1

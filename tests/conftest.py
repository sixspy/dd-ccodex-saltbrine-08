"""pytest 夹具。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.humidity_stub import get_humidity_stub
from backend.identity import IdentityService
from backend.refract_stub import get_refract_stub
from backend.store import SaltbrineStore, set_store
import app as app_module

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "fixtures" / "seed.json"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("SALTBRINE_DB", str(db_file))
    store = SaltbrineStore(str(db_file))
    store.load_seed_file(SEED)
    set_store(store)
    get_refract_stub().reset_for_tests()
    get_humidity_stub().reset_for_tests()
    IdentityService(store).clear_sessions_for_tests()
    with TestClient(app_module.app) as c:
        yield c, store


def login_writer(client: TestClient) -> str:
    r = client.post("/api/auth/login", json={"username": "salter", "password": "brine-demo"})
    assert r.status_code == 200
    token = r.json()["token"]
    client.headers.update({"X-Saltbrine-Token": token})
    return token


@pytest.fixture()
def shadow_into_formal_fixture(client):
    """saltbrine-08 事故夹具「影子证计入正式绿栏」。

    复现主链路事故：对账期间一张影子分级证（黄纸灰夹）被误标正式，
    插进正式分级册并刷出一笔绿栏累计。修复后的甲路径写口必须能
    识别并拒绝这种混入，保证影子只在草案簿、绿栏零增。
    """
    _c, store = client
    evap_id = store.execute(
        """
        INSERT INTO sb_evap_reading(pool_code, sampled_at, brix_value, surface_temp_c,
            refract_source, operator_name, humidity_source)
        VALUES ('ZF-FIX08', '2025-12-02T06:00:00Z', 20.5, 30.0, 'manual', '事故复现', 'manual')
        """
    )
    seal_id = store.execute(
        """
        INSERT INTO sb_brine_seal(seal_code, evap_reading_id, sealed_at, sealed_brix, witness, status)
        VALUES ('SEAL-FIX08', ?, '2025-12-02T07:00:00Z', 20.5, '质检·周岚', 'sealed')
        """,
        (evap_id,),
    )
    # 先造影子草案（黄纸灰夹）
    draft_id = store.execute(
        """
        INSERT INTO sb_grade_shadow_draft(
            brine_seal_id, grade_class, net_ton, moisture_pct,
            drafted_at, drafter, is_shadow, paper_mark
        ) VALUES (?, '工业盐', 9.5, 0.30, '2025-12-02T08:00:00Z', '事故复现', 1, 'yellow_gray_clip')
        """,
        (seal_id,),
    )
    # 事故现场：影子被误插进正式分级册
    grade_id = store.execute(
        """
        INSERT INTO sb_crystal_grade(
            cert_code, brine_seal_id, grade_class, net_ton, moisture_pct,
            issued_at, issuer, qualified, voided
        ) VALUES ('CERT-SHADOW-LEAK', ?, '工业盐', 9.5, 0.30,
                  '2025-12-02T08:05:00Z', '事故复现', 1, 0)
        """,
        (seal_id,),
    )
    # 事故现场：绿栏被影子刷出一笔假绿
    store.execute(
        """
        INSERT INTO sb_green_column_ledger(
            grade_cert_id, source_grade_row, delta_ton, cum_ton, logged_at, note
        ) VALUES (?, ?, 9.5, 9.5, '2025-12-02T08:06:00Z', '事故：影子误标正式')
        """,
        (grade_id, grade_id),
    )
    return {
        "seal_id": seal_id,
        "draft_id": draft_id,
        "grade_id": grade_id,
        "is_shadow": 1,
        "paper_mark": "yellow_gray_clip",
    }
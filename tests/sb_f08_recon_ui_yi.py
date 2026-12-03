"""saltbrine-08 乙路径失败测：盐田首页绿栏不得把影子分级证刷成已过假绿。

口径仍为甲路径（单一写路径），本文件只断言首页只读呈现层：
- 绿栏数字只读正式册纸页（sb_green_column_ledger），禁止读首页缓存代正式；
- 竹帘卷起（对账窗口开启）时绿栏投灰影遮罩，影子证透光不得冒充正式；
- 影子证黄纸边须用灰夹标识，禁与正式白纸混叠；
- 对账席只读时段写口灰态，直到灰影罩确认落下。
"""
from __future__ import annotations

from conftest import login_writer


def _open_seal(store, code: str, pool: str = "ZF-UI08") -> int:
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


def test_dashboard_green_column_ignores_shadow(client):
    """首页绿栏只统计正式册，影子草案不得计入、不得呈现为已过。"""
    c, store = client
    login_writer(c)
    seal_id = _open_seal(store, "SEAL-UI-A")

    # 先出一张正式证，绿栏应有一笔
    formal = c.post(
        "/api/crystal/issue",
        json={"brine_seal_id": seal_id, "grade_class": "一级", "net_ton": 10.0, "moisture_pct": 0.2},
    )
    assert formal.status_code == 200

    # 再出一张影子草案（走独立草案口），不得影响绿栏
    seal_id2 = _open_seal(store, "SEAL-UI-B", pool="ZF-UI08B")
    draft_resp = c.post(
        "/api/crystal/shadow-draft",
        json={"brine_seal_id": seal_id2, "grade_class": "工业盐", "net_ton": 6.0, "moisture_pct": 0.3},
    )
    assert draft_resp.status_code == 200
    draft = draft_resp.json()["item"]
    assert draft["is_shadow"] == 1

    summary = c.get("/api/dashboard/summary").json()
    green = summary["green_column"]
    # 绿栏只认正式册：累计吨数不含影子 6.0，笔数不含影子
    assert abs(green["formal_ton"] - 10.0) < 1e-9
    assert green["entry_count"] == 1
    assert green["source"] == "formal_ledger"

    # 影子清单单独呈现，带灰夹标识且明确未过
    shadows = summary["shadow_drafts"]
    assert len(shadows) == 1
    assert shadows[0]["paper_mark"] == "yellow_gray_clip"
    assert shadows[0]["passed_green"] is False


def test_dashboard_green_column_reads_ledger_not_cache(client):
    """绿栏累计刷新只读正式册纸页，禁止读首页缓存代正式。"""
    c, store = client
    login_writer(c)
    summary1 = c.get("/api/dashboard/summary").json()
    assert summary1["green_column"]["source"] == "formal_ledger"

    # 手动污染任何潜在首页缓存位（若实现用缓存表，这里让其与正式册不一致）
    store.execute(
        "CREATE TABLE IF NOT EXISTS sb_home_cache (k TEXT PRIMARY KEY, v TEXT NOT NULL)"
    )
    store.execute(
        "INSERT OR REPLACE INTO sb_home_cache(k, v) VALUES ('green_ton', '9999')"
    )
    summary2 = c.get("/api/dashboard/summary").json()
    # 仍以正式册为准，绝不被缓存顶替：暴露缓存值仅作审计，但正式值不等于缓存污染值
    assert summary2["green_column"]["cached_ton"] == 9999.0
    assert summary2["green_column"]["formal_ton"] != 9999.0
    assert summary2["green_column"]["source"] == "formal_ledger"


def test_green_column_gray_mask_during_recon_window(client):
    """竹帘卷起（对账窗口开启）时绿栏投灰影遮罩，写口灰态。"""
    c, _store = client
    login_writer(c)
    normal = c.get("/api/dashboard/summary").json()
    assert normal["recon"]["window_open"] is False
    assert normal["recon"]["write_disabled"] is False
    assert normal["green_column"]["masked"] is False

    c.post("/api/recon/window/open", json={"note": "熏香未熄"})
    during = c.get("/api/dashboard/summary").json()
    assert during["recon"]["window_open"] is True
    assert during["recon"]["write_disabled"] is True
    assert during["green_column"]["masked"] is True
    # 遮罩期间数字仍只读正式册，但标注只读
    assert during["green_column"]["source"] == "formal_ledger"

    c.post("/api/recon/window/close", json={"note": "灰影罩落下"})
    after = c.get("/api/dashboard/summary").json()
    assert after["recon"]["window_open"] is False
    assert after["recon"]["write_disabled"] is False
    assert after["green_column"]["masked"] is False


def test_index_page_contains_green_column_and_mask_markup(client):
    """盐田首页静态结构须含绿栏卡、灰影遮罩位与灰夹样式钩子。"""
    c, _store = client
    login_writer(c)
    html = c.get("/index").text
    assert 'id="sb-green-column"' in html
    assert "sb-green-mask" in html
    assert "sb-gray-clip" in html


def test_crystal_page_marks_shadow_rows_separately(client):
    """结晶分级页影子证黄纸边灰夹，禁与正式白纸混叠。"""
    c, store = client
    login_writer(c)
    seal_id = _open_seal(store, "SEAL-UI-C")
    c.post(
        "/api/crystal/shadow-draft",
        json={"brine_seal_id": seal_id, "grade_class": "副产盐", "net_ton": 3.0, "moisture_pct": 0.25},
    )
    html = c.get("/crystal").text
    # 页面需有影子草案分区与灰夹标识钩子，不与正式表混在同一 tbody
    assert 'id="sb-shadow-tbody"' in html
    assert "sb-gray-clip" in html
    assert 'id="sb-cert-tbody"' in html


def test_recon_window_gray_disables_all_write_mouths(client):
    """对账窗口期间五页共享写口灰态：纳潮/封存/堆坨/发运等写端点统一拒绝。"""
    c, _store = client
    login_writer(c)
    c.post("/api/recon/window/open", json={"note": "熏香未熄"})

    blocked = c.post(
        "/api/tide/ledgers",
        json={
            "pond_code": "NC-RO1",
            "tide_date": "2025-12-02",
            "inflow_cubic": 300,
            "salinity_start": 2.0,
            "salinity_end": 2.6,
        },
    )
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "RECON_READONLY"

    # 影子草案写口同样灰态
    blocked_shadow = c.post(
        "/api/crystal/shadow-draft",
        json={"brine_seal_id": 1, "grade_class": "工业盐", "net_ton": 2.0, "moisture_pct": 0.3},
    )
    assert blocked_shadow.status_code == 409
    assert blocked_shadow.json()["detail"]["code"] == "RECON_READONLY"

    # 读端点不受影响
    assert c.get("/api/dashboard/summary").status_code == 200
    assert c.get("/api/recon/green-column").status_code == 200

    c.post("/api/recon/window/close", json={"note": "灰影罩落下"})
    ok = c.post(
        "/api/tide/ledgers",
        json={
            "pond_code": "NC-RO2",
            "tide_date": "2025-12-02",
            "inflow_cubic": 300,
            "salinity_start": 2.0,
            "salinity_end": 2.6,
        },
    )
    assert ok.status_code == 200

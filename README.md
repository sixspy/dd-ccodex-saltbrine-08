# 盐田晒卤结晶台（27-saltbrine）

**所属领域**：其它垂类 · 盐业晒卤结晶与堆坨发运

## 主链路

纳潮池账登记 → 蒸发池卤度采集 → 卤度快照封存 → 结晶出盐分级 → 堆坨入库 → 发运扣坨余盐

## 技术栈

- FastAPI + SQLite（`SALTBRINE_DB`）
- Vue 3 CDN 多页前台（全中文）
- 单服务 Docker，端口 **13140**

## 一键起栈

```bash
cd projects/27-saltbrine
docker compose up -d --build
```

浏览器访问 `http://127.0.0.1:13118/login`

## 本地开发

```bash
pip install -r requirements.txt
set SALTBRINE_DB=data/saltbrine.db
uvicorn app:app --host 127.0.0.1 --port 13140
pytest
```

## 账号

| 账号 | 口令 | 权限 |
|------|------|------|
| salter | brine-demo | 写 |
| viewer | brine-demo | 只读 |

## 空桩

- `backend/refract_stub.py` 外置折光盐度计
- `backend/humidity_stub.py` 滩面湿度仪

未接通时禁止用缓存顶替 live 读数。

## 后端模块

`store` `identity` `mutex` `policy` `tide_flow` `evaporate_flow` `brine_seal_flow` `crystal_flow` `mound_flow` `ship_flow` `refract_stub` `humidity_stub` `chronicle` `recon_flow`

## saltbrine-08 影子分级证对账（甲路径，唯一写口径）

- 影子分级证只进 `sb_grade_shadow_draft` 分类草案簿（黄纸灰夹 `yellow_gray_clip`），永不入正式册、永不刷绿栏，不提供升正迁移入口。
- 正式分级证签发与绿栏累计 `sb_green_column_ledger` 刷新捆进同一数据库事务，占锁「分级对账锁」；绿栏每行带正式册行号 `source_grade_row`，缺行号由库约束回滚。
- 绿栏只读正式册纸页（`source=formal_ledger`），禁止读首页缓存代正式。
- 对账窗口（熏香未熄）开启时全写口灰态只读，直到灰影罩确认落下（关窗）；首页绿栏投灰影遮罩。
- 事故夹具 `shadow_into_formal_fixture` 复现「影子证计入正式绿栏」，`/api/recon/quarantine-shadow` 在对账窗口内隔离纠偏，`/api/recon/binding-check` 做绿栏—正式册绑定对照。
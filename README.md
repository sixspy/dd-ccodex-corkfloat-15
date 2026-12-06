# 31-corkfloat · 软木塞浮选分选台

**所属领域**：其它垂类  
**子方向**：软木·密度浮选封存与成品垛发出

## 主链路

冲坯批次登记 → 密度浮选封存 → 孔径/外观检选 → 蒸煮消毒结批 → 成品垛位 → 出库扣垛粒数

### corkfloat-15 客诉扣留 · 装柜放行

出库之后追加：客诉受理 → 开立扣留 → 扣留结案 → 装柜放行（正式装柜单 + 柜门放行）。

- 不变量：**客诉扣留未结案禁放行装柜**。未结案时放行失败且正式装柜单不增；
  乙方案可把请求收进「扣留拦截匣」，结案后由拦截匣原子转正。
- 真结案三要素：`closed=1` + 状态「已结案」+ 结案时间非空，任一缺失按未结案。
- 垛位级禁装：垛位上任一未结扣留都会拦截该垛位全部装柜放行。
- 锁：`hold-load-lock`（扣留装柜锁）串行化放行；一柜 / 一扣留至多一条有效正式单，
  唯一索引兜底争用双放。
- 柜门台账只认绑定有效正式装柜单的记录，伪造 `opened=1` 不生效。

页面：`客诉扣留`（`/static/js/views/hold_desk.js`）、`装柜放行`（`/static/js/views/load_desk.js`）。
接口：`/api/complaints`、`/api/holds`、`/api/holds/{id}/close`、`/api/loads/board`、
`/api/loads/release`、`/api/loads/intercept`、`/api/loads/intercepts/{id}/apply`、`/api/doors`。

回归：

```bash
pytest tests/cf_f15_hold_load.py tests/cf_f15_mirage_load.py tests/cf_f15_race_hold.py tests/cf_f15_pages.py
python scripts/race_cf_f15_hold.py --rounds 3 --workers 8
```

## 技术栈

- FastAPI + Vue 3（CDN）+ SQLite
- 环境变量 `CORKFLOAT_DB`（默认 `data/corkfloat.db`，容器内 `/data/corkfloat.db`）
- 本机端口 **13540**

## 账号

| 账号 | 口令 | 角色 |
| --- | --- | --- |
| corker | float-demo | 可写 |
| viewer | float-demo | 只读 |

## 一键起栈（交付）

```bash
cd projects/31-corkfloat
docker compose up -d --build
```

浏览器访问：http://127.0.0.1:13525/

## 开发 / 冒烟

```bash
pip install -r requirements.txt
set CORKFLOAT_DB=data/corkfloat.db
pytest
uvicorn app:app --host 127.0.0.1 --port 13540
```

## 骨架一句话（出题用）

浮选密度封存与孔径检选升正、消毒结批与出库扣垛之间的不变量，可迫模型在「整批事务封存」与「分段影子封存」等写路径上择一。

## 空桩

- `backend/density_stub.py` — 外置密度计
- `backend/optic_stub.py` — 孔径光学仪
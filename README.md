# 会员空间平台 · 健康分所需行为指标接口（S3-TRK-010）

埋点与采集模块的只读指标服务：从**日汇总表**算会员企业的行为指标，供健康分计算与匹配因子使用。
两个接口、一套口径，窗口锚在「数据截至日期」而不是服务器今天，因此同一批数据哪天重算都可复现。

* `GET  /api/track/metrics/company/{company_id}?window=30|90` —— 单家企业
* `POST /api/track/metrics/companies` —— 批量，一次最多 200 家
* `GET  /healthz` —— 存活探针（不需要鉴权）

行为层数据只服务内部：`service`（内部服务）与 `employee`（员工）可读，**会员 token 一律 403**。
响应头 `X-Data-As-Of` 标注数据截至日期；分位数（本会所 P50/P90）随响应一起给，供归一化直接用。

## 一、快速开始

```bash
python -m pip install -r requirements.txt

# 1) 建库（Alembic 迁移）。生产把连接串换成 postgresql+psycopg://...
export TRACK_DATABASE_URL="sqlite+pysqlite:///./var/track-metrics.db"
python scripts/init_db.py --with-demo        # 建表 + 100 家 × 90 天虚构数据

# 2) 起服务
export TRACK_SERVICE_TOKENS=demo-internal-service
export TRACK_EMPLOYEE_TOKENS=demo-employee-001
export TRACK_MEMBER_TOKENS=demo-member-001
python -m uvicorn app.main:app --host 127.0.0.1 --port 8080

# 3) 跑测试（本机不需要 Docker / 云账号）
python -m pytest

# 4) 真 PostgreSQL 16 上的批量基准与证据刷新
export TRACK_DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:5437/track2626"
python scripts/bench_batch.py                # 200 家 / 90 天，P95 < 300ms 才算过
python scripts/bench_capacity.py             # 可选：1 万家 / 90 万行的容量视角
python scripts/refresh_evidence.py           # 一次刷新 evidence/ 下全部证据
```

调用示例：

```bash
curl -s -D- "http://127.0.0.1:8080/api/track/metrics/company/<company_id>?window=30" \
  -H "Authorization: Bearer demo-internal-service" \
  -H "X-Org-Id: 10000000-0000-4000-8000-000000000001" \
  -H "X-Site-Id: 10000000-0000-4000-8000-000000000002"

curl -s -X POST "http://127.0.0.1:8080/api/track/metrics/companies" \
  -H "Authorization: Bearer demo-internal-service" \
  -H "X-Org-Id: 10000000-0000-4000-8000-000000000001" \
  -H "X-Site-Id: 10000000-0000-4000-8000-000000000002" \
  -H "Content-Type: application/json" \
  -d '{"company_ids":["<uuid-1>","<uuid-2>"],"window":90}'
```

## 二、目录

| 路径 | 说明 |
| --- | --- |
| `app/metrics.py` | 口径唯一实现：窗口、聚合、分位数、健康分分项、响应装配 |
| `app/main.py` | 两个接口 + 错误信封 + `X-Data-As-Of` 头 |
| `app/auth.py` | 调用方识别（IAM 桩）：service/employee 放行、member 403 |
| `app/models.py` | `track_daily_company`、`track_ingest_watermark` |
| `migrations/versions/0001_track_metrics.py` | 建表、5 条 CHECK、3 个索引（含部分唯一索引） |
| `tests/` | 78 个用例（77 通过 + 1 个 PG 实跑按环境跳过），覆盖四条验收 + 边界 + 迁移 + PG 方言 + 分位数缓存 |
| `scripts/` | 建库、演示数据、批量基准、HTTP 冒烟、证据刷新 |
| `evidence/` | 测试与实跑记录（见文末） |

## 三、字段与口径

单查响应：

```json
{
  "company_id": "…", "org_id": "…", "site_id": "…", "window": 30,
  "period": {"window": 30, "start": "2026-11-05", "end": "2026-12-04", "data_as_of": "2026-12-04"},
  "metrics": {
    "active_days": 2,
    "event_checkins": 3,
    "resource_actions": 12,
    "resource_breakdown": {"browse": 7, "publish": 1, "match": 4},
    "faq_asks": 1,
    "last_active_at": "2026-12-04T09:30:00+00:00"
  },
  "site_percentiles": {"metric": "resource_actions", "sample_size": 4,
                       "method": "linear_interpolation", "p50": 8.5, "p90": 31.6},
  "health_score": {"resource_hall_behavior": {
    "weight": 0.2,
    "raw": {"resource_actions": 12, "browse": 7, "publish": 1, "match": 4},
    "p50": 8.5, "p90": 31.6, "normalized": 0.379747, "weighted_points": 7.5949
  }}
}
```

| 字段（类型） | 口径 |
| --- | --- |
| `window`（int） | 只接受 30 / 90；其他值 422 `TRACK_BAD_WINDOW` |
| `period.start` / `end`（ISO 8601 日期） | `end = data_as_of`，`start = end - (window-1) 天`，闭区间；窗口锚在数据截至日，不用服务器今天 |
| `period.data_as_of`（ISO 8601 日期） | 与响应头 `X-Data-As-Of` 同值：采集水印优先，无水印退回表内该会所最大 `stat_date` |
| `metrics.active_days`（int） | 窗口内「当天 `event_checkins + resource_browse + resource_publish + resource_match + faq_asks > 0`」的天数；有行但全零不算活跃 |
| `metrics.event_checkins`（int） | 窗口内 `event_checkins` 求和 |
| `metrics.resource_actions`（int） | 窗口内 `resource_browse + resource_publish + resource_match` 求和（浏览、发布、对接请求三者之和） |
| `metrics.resource_breakdown`（对象，三项均 int） | 上面三项各自的求和，便于解释「行为」由什么构成 |
| `metrics.faq_asks`（int） | 窗口内 `faq_asks` 求和 |
| `metrics.last_active_at`（ISO 8601 字符串或 null） | 窗口内**活跃日**里最晚的 `last_event_at`（原始事件时间，不是日期零点）；没有活跃日则为 `null` |
| `site_percentiles.p50` / `p90`（float 或 null） | 本会所窗口内**全部有数据企业**的 `resource_actions` 分位数（不是本次请求子集的），线性插值 |
| `site_percentiles.sample_size`（int） | 参与分位数的企业数 |
| `site_percentiles.method` | PostgreSQL 为 `percentile_cont`，SQLite 为 `linear_interpolation`，两者数值一致（PG 用例里有逐值对照） |
| `health_score.resource_hall_behavior.weight`（float，0.2） | 0.2，即健康分里「资源大厅行为」占 20% |
| `health_score.resource_hall_behavior.raw`（对象，四项均 int） | 该分项归一化前的原始值（四项，含 `resource_actions`） |
| `…normalized`（float，0.0–1.0） | `min(1, resource_actions / 本会所 P90)`；本会所 P90 为 0 时记 0（不除零） |
| `…weighted_points`（float，0–20） | `normalized × 0.2 × 100`，即该分项在百分制健康分里的得分 |

批量响应比单查多一层：`requested`（请求条数）、`returned`（有数据的条数）、`items`（与请求同序、已去重）、
`missing`（本会所窗口内无数据的企业 id）。

`missing` 契约：它只表示「该企业在本会所窗口内没有任何未删的日汇总」，**不代表企业不存在**（CRM 主数据未落地，本服务不做存在性校验）。
调用方按「无数据」处理即可（指标记 0 或跳过），不要用它判断会员是否有效，也不要自动重试。`site_percentiles` 与 `period` 在顶层给一次，`items` 里也各带一份，
调用方不必自己对齐。

## 四、数据来源与写入约定

| 数据 | 来源 | 说明 |
| --- | --- | --- |
| 日汇总行为计数 | `track_daily_company`（本仓库迁移 0001 建） | 采集侧按天写入，一行 = 一企业一天；唯一键 `(site_id, company_id, stat_date)`，软删后允许重写 |
| 数据截至日期 | `track_ingest_watermark.data_as_of` | 采集侧每批成功后推进；缺失时退回 `max(stat_date)` |
| 租户与会所 | 请求头 `X-Org-Id` / `X-Site-Id` | 由网关从登录上下文透传，不接受请求体自报；缺失 400、非法 UUID 400 |
| 调用方身份 | `Authorization: Bearer <token>` + 环境变量白名单 | `TRACK_SERVICE_TOKENS` / `TRACK_EMPLOYEE_TOKENS` / `TRACK_MEMBER_TOKENS` |
| 数据库连接 | 环境变量 `TRACK_DATABASE_URL` | 代码里不落任何连接串与密钥 |
| 分位数缓存 | `TRACK_PERCENTILE_CACHE_TTL` / `TRACK_PERCENTILE_CACHE_MAX_ENTRIES` | 默认 60s / 256 条，TTL 置 0 表示关缓存 |
| 会员企业主数据 | S2-CRM（未落地） | 本单只存 `company_id` UUID，不建外键、不校验存在性；落地后补 FK 与名称冗余 |

写入侧约定（采集模块对接点）：同一 `(site_id, company_id, stat_date)` 只保留一行未删记录；
`last_event_at` 填当天最后一个原始事件时间；一批数据写完再推进水印，水印之后的迟到行不参与统计。

## 五、权限与错误码

| 场景 | 状态码 | `error.code` |
| --- | --- | --- |
| 无 `Authorization` | 401 | `TRACK_UNAUTHENTICATED` |
| token 不在任何白名单 | 401 | `TRACK_UNAUTHENTICATED` |
| 会员 token | 403 | `TRACK_BEHAVIOR_INTERNAL_ONLY` |
| 员工缺权限码 | 403 | `TRACK_FORBIDDEN` |
| 缺租户/会所头 | 400 | `TRACK_MISSING_SCOPE` |
| 头不是 UUID | 400 | `TRACK_BAD_SCOPE` |
| 窗口非 30/90 | 422 | `TRACK_BAD_WINDOW` |
| 批量超 200（或超配置上限） | 422 | `TRACK_BATCH_TOO_LARGE` / `TRACK_BAD_REQUEST` |
| 会所无任何日汇总 | 404 | `TRACK_NO_DATA` |
| 企业在该窗口无数据 | 404 | `TRACK_COMPANY_NO_DATA` |

错误信封统一 `{"error": {"code", "message", "details"}}`；403/401 响应体不含任何指标数值，也不带 `X-Data-As-Of`。

## 六、索引、性能与生产可行性

索引与查询形态对齐：

* `uq_track_daily_company_site_company_date (site_id, company_id, stat_date) WHERE deleted_at IS NULL`
  —— 覆盖单查与批量 `IN (...)` + 日期区间的等值定位，同时保证一天一行；
* `ix_track_daily_company_site_date (site_id, stat_date)`
  —— 分位数要扫全会所窗口，按会所+日期走索引范围扫描；
* 聚合在数据库内 `GROUP BY company_id` 完成，应用层只拿「每企业一行」的结果（240 家 = 240 行），
  不把 2 万行日明细搬回进程；分位数在 PG 侧走 `percentile_cont(...) WITHIN GROUP`。

判据：**P95 只统计稳态采样**（5 次预热后 40 次），冷启动首枪单列、不计入 P95；这样「缓存冷/热」不会把验收数字搅成两个口径。
实测（`evidence/batch-bench.txt`，PostgreSQL 16.9 + uvicorn + 真 HTTP，240 家 × 90 天，取其中 200 家、窗口 90 天、40 次采样）：

```
cold_first_request=47.1ms（分位数缓存为空那一次）  warm p50=15.5ms  p95=18.2ms  p99=18.7ms
dataset_checksum_sha256=c8e01542cf00c4294545e25fddb237a960c5f80c8fd9754d4f6eb07ec4004604
```

进程内 SQLite 同口径为 `p95=34.2ms`（`evidence/batch-bench-sqlite.txt`），单请求真 HTTP 约 19ms（`evidence/http-demo.txt`）。

基准数据集可核对，不靠口头描述：

* 企业 id 由固定规则生成：第 i 家 = `uuid(int=0x2000_0000_0000_4000_8000_0000_00000000 + i)`，i = 0..239；
* 参与基准的 200 家 = 按 i 升序取前 200 家（`demo_company_ids(240)[:200]`）；
* 200 个 id 逐行落在 `evidence/batch-bench-dataset.txt`，并带 sha256 指纹；数据集一改指纹必变，
  `test_acceptance2_benchmark_dataset_is_reproducible` 会先红；
* 复跑：`python scripts/bench_batch.py`（同一个生成器、同一批 200 家、同一窗口）。

生产考量：

* 读写分离/只读副本：接口只读，可整体指向只读库；单次批量是一条聚合 + 一条分位数查询，无 N+1。
* 分位数缓存：P50/P90 要扫全会所窗口内的日汇总，是按会话所规模变慢的唯一一段。按
  `(org, site, window, data_as_of)` 做进程内缓存（TTL 默认 60s，`TRACK_PERCENTILE_CACHE_TTL` 可调，
  `TRACK_PERCENTILE_CACHE_MAX_ENTRIES` 限条数）；键里带数据截至日，水印一推进就换键，不会拿旧基准归一化新数据。
  企业自身指标从不进缓存，同一天补数立刻可见。
* 容量实测（`evidence/capacity-10k.txt`，PG 16.9，1 万家企业 × 90 天 = 90 万行、333 MB 表 + 198 MB 索引）：
  批量 200 家稳态 P95 = 18.1 ms，单企业 P95 = 4.5 ms；冷启动第一枪 180 ms（分位数缓存为空、要扫完 90 万行那次），
  上线预热或按天把分位数物化到汇总表即可覆盖。客户实际约 100 家会员，240 家规模下 P95 = 18.2 ms。
* 统计信息：批量装载/回补历史后要 `ANALYZE track_daily_company`（生产由 autovacuum 负责）。
  统计信息缺失时规划器会把日期范围扫成全表，实测同一条批量从 11 ms 退化到 317 ms——
  这是本单踩到并已写进基准脚本的坑，不是接口设计问题。
* 降级策略：缓存过期或清空后退化为现算，只慢不坏；库不可用时快速失败回 5xx，不返回零值。
* 超时与失败：数据库异常快速失败并回 5xx，不静默返回空指标；客户端按 `missing` 处理无数据企业，不重试。
* 幂等：GET/POST 都是只读，天然幂等；重复调用不产生副作用。
* 无境外 SDK、无外部网络依赖；密钥只从环境变量读。
* 迁移可正反跑（`tests/test_09_migration.py`），PG 上 `alembic upgrade head` 见 `evidence/pg-migrate.txt`。

## 七、对接点与已知限制

对接点：

1. **S2-IAM**：`app/auth.py::resolve_principal` 是唯一身份入口，IAM 就绪后只换这一个函数（改成校验 IAM 签发的
   token / 网关头），权限码沿用 `track.metrics.read`。
2. **S2-CRM**：`company_id` 目前只存 UUID；CRM 主数据落地后补外键与「企业名称/所属行业」冗余列（本单不返回名称，
   避免越权暴露）。
3. **采集模块**：按上文写入约定写 `track_daily_company` 并在批次成功后推进 `track_ingest_watermark`。
4. **健康分计算**：直接消费 `health_score.resource_hall_behavior`（`normalized` + `weighted_points`），
   其余分项由其他工单汇总；本单不落健康分结果表。

已知限制：

* 只提供会所维度分位数，不含行业/规模分组的分位数（口径未定，另行工单）。
* 会员 token 一律 403，没有「会员看自己企业」的通道——本单明确要求行为层只给内部。
* `company_id` 不做存在性校验（CRM 未落地），不存在的 id 在单查回 404、批量进 `missing`。
* 窗口只支持 30/90；其他窗口需产品确认口径后扩展（`WINDOW_CHOICES`）。

## 八、证据文件

| 文件 | 内容 |
| --- | --- |
| `evidence/tests.txt` | `python -m pytest` 全量输出：77 passed, 1 skipped（跳过的是未设置 `TRACK_PG_URL` 的 PG 实跑） |
| `evidence/batch-bench.txt` | PostgreSQL 16.9 + uvicorn，200 家 / 90 天批量基准 |
| `evidence/batch-bench-dataset.txt` | 基准数据集清单：200 个企业 id + 选取规则 + sha256 指纹 |
| `evidence/capacity-10k.txt` | 容量视角：1 万家企业 / 90 万行下的冷启动与稳态延迟 |
| `evidence/batch-bench-sqlite.txt` | 进程内 SQLite 同口径基准采样 |
| `evidence/pg-migrate.txt` | PG 上 `alembic upgrade head` |
| `evidence/pg-live.txt` | PG 实跑：`percentile_cont` 与 Python 线性插值逐值对照、部分唯一索引生效、接口口径 |
| `evidence/http-demo.txt` | 真 HTTP：单查/批量/会员 403/无凭证 401/窗口 422/201 家 422 |

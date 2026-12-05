# 会员空间平台 · 播客内容风险标红复核队列（S6-POD-009）

给「创始人播客栏目」做的一条复核队列：AI（个人 IP 内容助手）或员工在转写稿上标的红点先入队，
由员工逐条处理（剪辑已删 / 已补授权 / 误报），全部处理完授权闸门才放行。
AI 输出只进复核队列：不直接对外发送、不自动删改节目、不计算任何金额。

## 交付物

| 类别 | 内容 |
| --- | --- |
| 模型与迁移 | `app/models.py`、`migrations/versions/0001_content_risk_flags_review_queue.py` |
| 接口 | `app/api/podcast_risk_flags.py`（批量导入 / 列表 / 逐条处理 / 授权闸门） |
| 业务规则 | `app/services/risk_flags.py`（幂等导入、状态机、授权书校验、闸门） |
| 虚构样例 | `samples/episode_transcript_fictional.md`、`samples/risk_flags_fictional.json`、`samples/authorizations/AUTH-FICT-0001.md` |
| 接口测试 | `tests/` 共 6 个文件、112 条用例，真连 PostgreSQL 16.9 |
| 证据 | `evidence/tests.txt`（pytest 全量输出）、`evidence/smoke.txt`（真实调用走一遍）、`evidence/schema.txt`（库里的表结构） |
| 说明 | 本 README |

## 技术栈

Python 3.11+ / FastAPI / SQLAlchemy 2.0 声明式映射 / Alembic / PostgreSQL 16 / psycopg 3。
没有 Redis 依赖，也没有任何会向境外发送数据的第三方 SDK；本机验证实例为 PostgreSQL 16.9。

## 快速开始

```bash
python -m pip install -r requirements.txt

# 1) 连接串只从环境变量读，代码与 alembic.ini 里都没有明文
export DATABASE_URL="postgresql+psycopg://<user>@127.0.0.1:5432/<db>"    # Windows: set / $env:

# 2) 建表
python -m alembic upgrade head

# 3) 起服务
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# 4) 跑测试（需要一个独立的测试库，测试会自己 DROP/CREATE schema 再迁移）
export TEST_DATABASE_URL="postgresql+psycopg://<user>@127.0.0.1:5432/<test_db>"
python -m pytest
```

环境变量一览：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `DATABASE_URL` | 无（必填） | SQLAlchemy 连接串，缺失时启动即报错 |
| `TEST_DATABASE_URL` | 本机验证实例 | 测试库连接串 |
| `PODCAST_DEFAULT_ORG_ID` | `1111…1111` | 请求头没带 `X-Org-Id` 时的组织（演示用） |
| `PODCAST_RISK_MAX_BATCH` | 200 | 单次批量导入上限，超过 422 |
| `PODCAST_RISK_EXCERPT_MAX_LEN` | 2000 | 标红片段最大长度 |
| `PODCAST_RISK_NOTE_MAX_LEN` | 2000 | 处理说明最大长度 |
| `PODCAST_DB_STATEMENT_TIMEOUT_MS` | 15000 | 单条语句超时，防止慢查询拖垮工作台 |

## 接口

鉴权由网关负责：本单信任网关注入的 `X-Org-Id`（组织）和 `X-User-Id`（操作人），
所有查询都按 `org_id` 过滤，跨组织一律 404，不泄露别的组织是否存在该 id。

### 1. 批量导入

`POST /api/admin/podcast/episodes/{episode_id}/risk-flags`

```json
{
  "flags": [
    {
      "source": "ai",
      "risk_type": "third_party_info",
      "start_sec": 120,
      "end_sec": 138,
      "transcript_excerpt": "这位是虚构来宾甲，他以前在一家叫「星海物流（虚构）」的公司做过三年仓储主管。",
      "ai_confidence": 0.88
    },
    {
      "source": "staff",
      "risk_type": "unauthorized_brand",
      "start_sec": 451,
      "end_sec": 470,
      "transcript_excerpt": "片头这段背景音乐用的是「声浪唱片（虚构）」的一首广告曲。",
      "ai_confidence": null
    }
  ]
}
```

返回 `{"episode_id", "received", "inserted", "duplicates", "items"}`。
幂等键是 `source + start_sec + risk_type`（同一集内），由部分唯一索引兜底：
`UNIQUE (episode_id, source, start_sec, risk_type) WHERE deleted_at IS NULL`。
同一批导两次，`inserted=0`、`duplicates=n`、库里行数不变；已经处理过的标红不会被改回 `open`。

### 2. 列表

`GET /api/admin/podcast/episodes/{episode_id}/risk-flags?status=open&source=ai&risk_type=other&limit=50&offset=0`

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `episode_id` | 路径 UUID | 是 | — | 节目 id，跨组织或不存在一律 404 |
| `status` | 枚举 | 否 | 全部 | `open` / `removed` / `authorized` / `false_positive`，越界 422 |
| `source` | 枚举 | 否 | 全部 | `ai` / `staff` |
| `risk_type` | 枚举 | 否 | 全部 | `third_party_info` / `undisclosed_business_data` / `unauthorized_brand` / `other` |
| `limit` | 整数 | 否 | 50 | 1..200，越界 422 |
| `offset` | 整数 | 否 | 0 | ≥0，用于翻页 |

返回 `{"episode_id", "total", "limit", "offset", "items"}`，固定按 `start_sec` 升序（同起点再按 risk_type、source 排），
`total` 是过滤后的全量条数，不受 limit 影响。软删除的行不出现在列表与 total 里。

### 3. 逐条处理

`PATCH /api/admin/podcast/risk-flags/{flag_id}`

```json
{"status": "authorized", "authorization_id": "<授权书 UUID>", "resolution_note": "已补签来宾授权书"}
```

状态机：`open` ⇄ `removed` / `authorized` / `false_positive`（允许改判，回到 `open` 会清空处理痕迹）。

| 规则 | 不满足时 |
| --- | --- |
| `status=authorized` 必须带 `authorization_id`，且授权书存在、同组织、同节目、状态 `active`、未过期 | 422 `authorization_required` / `authorization_not_found` / `authorization_not_active` / `authorization_expired` / `authorization_episode_mismatch` |
| `status=false_positive` 必须写 `resolution_note`（纯空白不算） | 422 `note_required` |
| 除 `open` 外必须带 `X-User-Id`，写入 `resolved_by` / `resolved_at` | 422 `actor_required` |
| 只有 `authorized` 能挂授权书 | 422 `authorization_not_applicable` |

同一状态重复提交是幂等的：`resolved_at` 不会被刷新。

### 4. 授权闸门（供别的模块直接读）

`GET /api/admin/podcast/episodes/{episode_id}/authorization-gate`

```json
{"episode_id": "...", "open_count": 2, "total_count": 6, "passed": false,
 "blocking_flag_ids": ["..."], "checked_at": "2026-12-05T07:12:00Z"}
```

`passed = (open_count == 0)`。别的模块也可以不经过 HTTP，直接调用
`app.services.risk_flags.evaluate_authorization_gate(session, org_id=..., episode_id=...)`，
返回同口径的数据类 `AuthorizationGate`；另有 `open_flag_count(...)` 只取数量。

## 数据模型

`content_risk_flags` 全字段：

| 字段 | 类型 | 可空 | 默认 | 约束/索引 |
| --- | --- | --- | --- | --- |
| `id` | uuid | 否 | 应用侧 uuid4 | 主键 |
| `org_id` | uuid | 否 | — | 索引 `ix_content_risk_flags_org_id`，所有查询必带 |
| `site_id` | uuid | 是 | — | 跟着节目带下来 |
| `episode_id` | uuid | 否 | — | 外键 → `podcast_episodes.id`（RESTRICT） |
| `source` | varchar(16) | 否 | — | CHECK：`ai` / `staff` |
| `risk_type` | varchar(32) | 否 | — | CHECK：`third_party_info` / `undisclosed_business_data` / `unauthorized_brand` / `other` |
| `start_sec` | integer | 否 | — | CHECK `>= 0` |
| `end_sec` | integer | 否 | — | CHECK `> start_sec` |
| `transcript_excerpt` | text | 否 | — | CHECK 长度 1..2000 |
| `ai_confidence` | numeric(4,3) | 是 | — | CHECK 0..1，且 `source='staff'` 时必须为空 |
| `status` | varchar(16) | 否 | `'open'` | CHECK 四值；与 `resolved_at` 双向绑定 |
| `resolution_note` | text | 是 | — | `false_positive` 时必须有非空白值 |
| `authorization_id` | uuid | 是 | — | 外键 → `podcast_authorizations.id`（RESTRICT）；`authorized` 时必须非空 |
| `resolved_by` | uuid | 是 | — | 网关注入的 `X-User-Id` |
| `resolved_at` | timestamptz | 是 | — | `open` 时必须为空，其它状态必须非空 |
| `created_at` | timestamptz | 否 | `now()` | — |
| `created_by` | uuid | 是 | — | 导入人 |
| `updated_at` | timestamptz | 否 | `now()` | 更新时刷新 |
| `deleted_at` | timestamptz | 是 | — | 软删除；软删后不占幂等键 |

索引：`uq_content_risk_flags_idempotency`（UNIQUE `episode_id, source, start_sec, risk_type` WHERE `deleted_at IS NULL`）、
`ix_content_risk_flags_episode_status`（`episode_id, status`，给列表与闸门用）、`ix_content_risk_flags_org_id`。

业务表统一带 `id(UUID) / org_id / site_id / created_at / created_by / updated_at / deleted_at`，删除一律软删除。
`ai_confidence` 是 `NUMERIC(4,3)` 且只允许 0..1；员工手动标红不允许带置信度（避免把人的判断伪装成模型概率）。
时间戳全部 `timestamptz`。

数据库层还做了兜底，绕过接口直接写库也写不进坏数据：

- `status='authorized'` 时 `authorization_id` 不能为空；
- `status='false_positive'` 时 `resolution_note` 不能为空或纯空白；
- `status='open'` 时 `resolved_at` 必须为空，其它状态必须非空；
- `end_sec > start_sec`、`start_sec >= 0`、`ai_confidence` 在 0..1、`source='ai' OR ai_confidence IS NULL`；
- 幂等键的部分唯一索引（软删除后允许重新导入）。

## 虚构数据声明

`samples/` 下的转写稿、标红 JSON、授权书全部为**虚构内容**：人物用「虚构来宾甲/乙」，企业用
「星海物流（虚构）」「云岭咖啡（虚构）」「声浪唱片（虚构）」「甲烘焙（虚构）」这类占位名，
数字与事件均为编写，不对应任何真实个人、企业或品牌，也不含手机号、邮箱、身份证号等个人信息。
这套样例只用于验证导入/处理/闸门流程，不能当作真实节目素材。

## 对接点（依赖别的工单时用的桩）

| 对接点 | 本单怎么处理 | 真实实现接进来时 |
| --- | --- | --- |
| 节目主表 `podcast_episodes` | 建了最小桩表：`org_id / site_id / episode_no / title / publish_state / transcript_uri` | 「创始人播客栏目」主表工单接管；本单只读，从不改 `publish_state`、从不软删节目 |
| 授权书 `podcast_authorizations` | 桩表：`doc_no / status / signed_at / valid_until / scope / file_ref` | 「授权与合规」工单接管，本单用 `authorization_id` 外键引用并校验有效期 |
| 授权闸门 | `GET …/authorization-gate` + `evaluate_authorization_gate()` | 授权模块在放行前读 `passed`，或直接 import 服务函数 |
| AI 标红来源 | 「个人 IP 内容助手」按本单的 `POST …/risk-flags` 批量投递；只入队，不触发发布 | 助手换成真实模型时只改调用方，接口契约不变 |
| 员工身份 | 网关注入 `X-User-Id`，写入 `resolved_by` | 接真实登录态时只改网关，不改编排逻辑 |

## 测试与证据

6 个测试文件、112 条用例，全部跑在真实 PostgreSQL 16.9 上（不是 SQLite mock）：

| 文件 | 覆盖 |
| --- | --- |
| `tests/test_import_idempotency.py` | 验收 1：同一批导两次行数不变；并发导入；软删后可重导；导入入参校验 |
| `tests/test_processing_rules.py` | 验收 2：authorized 无授权书 422；授权书过期/吊销/跨节目/跨组织；false_positive 说明；改判与幂等 |
| `tests/test_authorization_gate.py` | 验收 3：有 open 标红时闸门不通过；处理完通过；HTTP 与服务函数同口径 |
| `tests/test_samples_and_readme.py` | 验收 4：样例全部虚构、片段能在转写稿里定位、README 声明、样例端到端导入 |
| `tests/test_schema_guards.py` | 数据库约束兜底、无金额字段、迁移只有一个 head |
| `tests/test_api_contract.py` | 路径、字段、过滤、分页、错误形状、组织隔离 |

```bash
python -m pytest          # 末行给出 passed 汇总；evidence/tests.txt 是这次运行的完整输出
python scripts/smoke.py   # 端到端真实调用，输出写 evidence/smoke.txt
```

`evidence/` 三份文件怎么生成（本机验证环境：Windows 11 + Python 3.14.0 + pytest 9.2.0 + psycopg 3.3.9 +
SQLAlchemy 2.1.9 + Alembic 1.20.1 + PostgreSQL 16.9，测试库与演示库是两个独立 database）：

| 证据 | 生成命令 | 说明 |
| --- | --- | --- |
| `evidence/tests.txt` | `python scripts/run_tests.py` | 内部跑 `python -m pytest`，用 UTF-8 抓完整输出落盘（避免 PowerShell 写成 UTF-16） |
| `evidence/smoke.txt` | `python scripts/smoke.py` | 连演示库走一遍：导入 → 重复导入 → 闸门拦截 → 逐条处理 → 放行 → 422 复核 |
| `evidence/schema.txt` | `psql -c '\d+ content_risk_flags'` 等五条命令 | 表结构、索引定义、约束定义各一段，由脚本收集成文 |

这些脚本只读环境变量、不写死连接串；换机器只需改 `DATABASE_URL` / `TEST_DATABASE_URL`。

## 范围与取舍

- 不含真实登录/权限体系：`X-Org-Id`、`X-User-Id` 由网关注入，本单只做组织隔离与操作人留痕。
- 不含播客节目主表、授权书业务的完整实现：这两张是桩表，字段按对方承诺的接口定义，接入时以对方为准。
- 不含前端工作台页面：本单只交后端接口，UI 由「创始人播客栏目」工作台工单负责。
- 不含真实 AI 模型接入：AI 侧只按批量导入接口投递，接口契约与模型无关。
- 金额：本单不涉及任何金额字段与金额计算，接口与表结构里都没有金额列。

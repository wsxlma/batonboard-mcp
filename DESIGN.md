# BatonBoard — 多 Agent 共享记忆 MCP 服务设计

> 版本：1.0.0
> 一句话目标：让任何支持 MCP 的客户端接入同一个本地共享库，拿到项目背景、纪律、任务板与历史上下文，按统一协议接力，不再靠人工搬运文件或重复提示词。

---

## 1. 设计目标

- **一份本地共享库**：多个 MCP 客户端（CLI、IDE 插件、桌面应用）各自拉起 stdio 进程，共用同一个 SQLite 文件；不设常驻服务、不开端口、不要密钥。
- **开工一次拿全上下文**：`session_open` 返回项目卡、纪律、蒸馏包、交接摘要、现场事实与增量游标 `last_seq`。
- **纪律从历史里长出来**：从 `decision` 事件自动归纳软纪律（`INFERRED`），人工 `admin.py approve` 后升级为硬纪律（`APPROVED`）；分「全局通用 + 项目专属」两层。
- **任务板是交接账本**：按可并行模块拆任务，租约 + CAS 防撞车，不设角色发布门禁。
- **收工一次落账**：`task_finish` 一次完成对话、交接卡、蒸馏包、产物登记与任务完成，缺项硬门禁拒绝。
- **事实以现场为准**：`repo_facts` 现场读取版本号、产物目录与 git 状态；历史与摘要只是证据，不能覆盖现场。
- **只登记不搬运**：产物只记路径与 SHA256，不复制、不移动、不额外归档。

### 非目标

- 不做多人跨机同步（单机单写者已够用）；不引入向量库或 LLM 调用；不做 Web 服务；不替代客户端自己的对话存储。

---

## 2. 架构总览

```
任意 MCP 客户端 × N ── stdio（各自一个进程）──▶ server.py
                                              ├─ JSON-RPC 分发（新旧两代协议）
                                              ├─ 上下文打包 + 增量游标
                                              ├─ 纪律归纳（INFERRED / APPROVED）
                                              ├─ 任务租约 + CAS + 幂等写入 + 审计
                                              ▼
                                    data/memory.db
                                    SQLite WAL + FTS5(trigram)
                                              ▼
                                    项目原工作目录（只登记路径与 SHA）
```

- **传输**：stdio，换行分隔的 JSON-RPC；stdout 只写协议消息，日志走 stderr（`data/launch.log`）。
- **并发**：多进程写同一个 SQLite 文件，靠 WAL + `busy_timeout=5000` + `BEGIN IMMEDIATE` 单写事务解决。
- **协议兼容**：同时实现旧版 `initialize` 握手与新版 `server/discover`（2026-07-28）生命周期。
  收到 `server/discover` 或带 `_meta["io.modelcontextprotocol/protocolVersion"]` 的请求后切现代模式：
  之后的 `tools/list` / `prompts/list` / `resources/list` / `resources/templates/list` / `resources/read`
  结果补齐 `resultType`、`ttlMs`、`cacheScope`（新版必填，缺了严格客户端会判连接失败）；`tools/call` 不带缓存字段。
- **零第三方依赖**：Python 3.11+ 标准库即可运行。

---

## 3. 数据字典

| 表 | 关键字段 | 作用 |
|---|---|---|
| `projects` | `id`, `name`, `repo_path`, `brief`, `archived` | 项目卡；`_global` 是跨项目通用纪律的隐藏作用域 |
| `agent_runs` | `handle`, `agent_id`, `role`, `task_id`, `last_seq`, `expires_at` | 会话句柄；`last_seq` 是增量游标，`expires_at` 默认 12 小时过期 |
| `events` | `seq`(自增), `project_id`, `actor`, `type`, `task_id`, `body`, `refs`, `nonce`, `created_at` | append-only 事件流，唯一事实源；`(run_handle, nonce)` 唯一索引做幂等 |
| `tasks` | `id`, `status`, `owner`, `lease_until`, `version`, `depends_on`, `result_ref`, `description`, `acceptance`, `priority` | 任务状态机 + 租约 + CAS |
| `digests` | `id`, `covers_seq`, `content`, `content_hash` | 项目蒸馏包（1-2 页现状卡） |
| `rules` | `project_id`, `version`, `content`, `content_hash`, `status` | 纪律版本；`DRAFT` / `INFERRED` / `APPROVED` / `SUPERSEDED` |
| `artifacts` | `id`, `kind`, `uri`, `sha256`, `meta` | 产物登记，只有路径没有副本 |
| `audit` | `ts`, `actor`, `tool`, `detail` | 所有工具调用留痕，Agent 不可访问 |
| `events_fts` | FTS5 虚表，`tokenize='trigram'` | 中文子串全文检索；2 字词自动降级 LIKE |

事件类型：`decision` / `progress` / `blocker` / `question` / `artifact` / `correction`，另有系统写入的 `handoff` / `rule_proposed` / `rule_inferred`。

任务状态：`TODO → CLAIMED → IN_PROGRESS → REVIEW → DONE`，以及 `BLOCKED`。
`BLOCKED` 必须同时写 `blocker` 事件；`DONE` 必须带 `result_ref`。

---

## 4. 纪律：两层 + 自动归纳

- **全局通用纪律**：`project_id=_global` 作用域，所有项目共用，只能由人工用 `admin.py propose-global / approve` 修改；正文留档在 `GLOBAL_RULES.md`（随本版 1.0.0 发布）。
- **项目专属纪律**：各项目名下，只在项目内生效；Agent 只能 `rules_propose` 提案，人工 `admin.py approve <版本> <项目id>` 后生效。
- **自动归纳兜底**（项目没有已批准版时）：扫描全部 `decision` 事件，统计被后续事件引用次数，按强约束词加分与时间衰减打分，被 `correction` 推翻的排除，取 top-k 写入 `INFERRED` 版本；返回时带免责声明「如有冲突，以最新 decision 事件为准」。

`session_open` / `rules_get` 返回**合并结果**：`global` + `project` 两段、版本号与 hash 一并给出。合并后的 `hash` 是纪律内容哈希，预算不足时也永不丢弃。

---

## 5. 工具契约

对外只展示 9 个核心工具（`tools/list` 返回的可见工具恰好 9 个）：

| 工具 | 入参要点 | 作用 |
|---|---|---|
| `session_open` | `agent_id`, `role`, `project?`, `task_id?`, `full?`, `budget_tokens?` | 开工握手：handle、项目卡、纪律、蒸馏包、交接摘要、repo_facts、历史目录、相关命中、`last_seq` |
| `project_list` | — | 列出全部项目（id、名称、仓库路径、任务计数、默认项目） |
| `task_board` | `project?`, `status?`, `limit?` | 看板：默认 TODO，可 ALL；带 description / acceptance / priority / 依赖 / 是否可领 |
| `task_create` | `handle`, `title`, `description`, `acceptance?`, `priority?`, `platform?`, `depends_on?` | 发布任务到可并行任务板（任何角色可用） |
| `task_claim` | `handle`, `task_id?`, `lease_ms?`, `expected_version?` | 领任务：不传 task_id 自动领优先级最高且依赖已完成的 TODO；同一任务同一时刻一个 owner |
| `event_append` | `handle`, `type`, `body`, `task_id?`, `refs?`, `nonce?` | 写事件：decision / progress / blocker / question / artifact / correction，只追加不修改 |
| `task_finish` | `handle`, `result_ref`, `summary`, `next_actions`, `messages[]`, `digest?`, `artifacts?`, `open_questions?` | 一次收工：对话 + 交接卡 + 蒸馏包 + 产物登记 + 完成任务 |
| `search` | `query`, `top_k?` | FTS5 全文检索；中文 2 字词降级 LIKE |
| `rules_propose` | `handle`, `patch`, `reason?` | 提议项目专属纪律（DRAFT），需人工批准 |

兼容保留但 `hidden` 不再展示的旧工具（14 个，仍可调用）：
`context_get`（增量/检索）、`dialog_commit`、`task_open`、`task_claim_next`、`task_heartbeat`、`task_complete`、`handoff_write`、`rules_get`、`rules_infer`、`repo_facts`、`digest_write`、`digest_get`、`snapshot`、`artifact_register`。

MCP 资源与提示：

- `project://<id>/brief`、`project://<id>/rules`、`session://<handle>`
- prompt `bootstrap`（正文即 `BOOTSTRAP.md`）
- 所有工具 `project` 参数可省略，自动取 `config.json` 的 `default_project`；错误统一 `isError: true` + `{code, message, retryable}`。

---

## 6. 上下文打包与蒸馏包

`session_open` 默认返回精简包（`full=true` 才带完整历史目录、完整交接卡与嵌套纪律正文）。打包按 token 预算分层：

| 层 | 内容 | 预算占比 |
|---|---|---|
| L0 | 项目卡 | 10% |
| L1 | 纪律（含免责声明） | 15% |
| L2 | 当前任务与依赖 | 10% |
| L3 | 最近一张交接卡 | 15% |
| L4 | 最近 decisions / blockers | 30% |
| L5 | FTS 检索命中的相关历史 | 20% |

预算不足时先丢 L5，再压缩 L4 的 progress 类事件；纪律 hash 与 `last_seq` 永不丢弃。超预算返回 `truncated: true` 与 `dropped_layers`。

**蒸馏包（digest）**：1-2 页现状卡（状态、踩坑、未决问题、版本线），带 `covers_seq`。落后当前事件超过 `digest_stale_after_seq`（默认 50）条，或生成超过 `digest_stale_after_days`（默认 7）天，则标记 `stale: true`，Agent 必须先 `search` 近期事件核对。

---

## 7. 任务板、租约与交接协议

```
TODO ──claim──> CLAIMED ──> IN_PROGRESS ──finish──> DONE
                   │
                   └─ 租约过期 → 回到可领取状态
```

- **lease**：默认 `lease_ms=43200000`（12 小时，见 `config.json`），到期自动释放可被抢占；非 owner 写入被拒。
- **CAS**：`expected_version` 不匹配返回 `VERSION_CONFLICT`；被占用的任务返回 `LEASE_HELD`。
- **幂等**：`(run_handle, nonce)` 唯一索引，重试命中返回原 seq（`duplicate: true`）。
- **交接卡**：`task_finish` 写入 `handoff` 事件（`ho_` 前缀 card_id），含 `from` / `to` / `task_id` / `summary` / `decisions`（本轮 decision seq）/ `open_questions` / `next_actions` / `artifacts` / `rules_version`。
- **收工硬门禁**（`task_finish` 缺项直接拒绝）：
  - `messages` 至少一条 user + 一条 assistant 原文（按内容哈希去重）；
  - `summary` ≥ 20 字；`next_actions` 必填；`result_ref` 必填；
  - 版本变化 / 里程碑必须附 `digest`（≥200 字且含 `##` 小节）；
  - `artifacts` 可选，传路径数组会自动登记并挂进交接卡。
- **接力七步**：A `session_open` → `task_create` / `task_claim` → `event_append` → 收工 `task_finish` → B `session_open` 自动拿到交接卡与增量 → 领任务继续。

角色：`lead` / `architect` / `coder` / `reviewer` / `tester` / `verifier` / `ops`。任何角色可 `task_create`；`require_task_claim=true` 时，未真实领取任务的 Agent 写 decision / progress / 产物 / 收工会被 `TASK_REQUIRED` 拒绝（blocker / question 可先写）。

---

## 8. 并发与一致性

| 风险 | 防护 |
|---|---|
| 多进程同时写事件 | `BEGIN IMMEDIATE` 单写事务 + 自增 seq；append-only 天然不丢更新 |
| 多人同时改任务 | 单 owner + `expected_version` CAS |
| Agent 崩溃卡死任务 | `lease_until` 到期后可被抢占；非 owner 写入被拒 |
| 网络重试重复写 | `(run_handle, nonce)` 唯一索引，命中返回原 seq |
| 快照被乱改 | Agent 不直接写快照，只由事件流物化 |
| 纪律被篡改 | Agent 只能 `rules_propose`；批准只走 `admin.py`，不暴露给 Agent |
| 写入留痕 | `audit` 表记录每次工具调用（actor / tool / detail） |

---

## 9. 配置（`config.json`）

| 字段 | 默认 | 说明 |
|---|---|---|
| `default_project` | `demo` | 调用工具不传 `project` 时用的项目 id |
| `projects` | `{demo: …}` | 项目表：`name` / `repo_path` / `brief` / `fact_sources` / `history_manifest`（可选） |
| `fact_sources` | `{}` | 现场事实来源：`android_gradle`、`pc_package`、`apk_dir`、`exe_dir`、`git_repos`；不配则不读现场 |
| `db_path` | `data/memory.db` | 数据库路径；相对路径相对 `server.py` 所在目录解析，不依赖进程 cwd |
| `default_budget_tokens` | `8000` | 上下文打包默认预算 |
| `lease_ms` | `43200000` | 任务租约时长（毫秒） |
| `run_ttl_seconds` | `43200` | 会话 handle 有效期（秒） |
| `infer_top_k` | `10` | 纪律自动归纳取前几条 |
| `digest_stale_after_seq` | `50` | 蒸馏包落后多少条事件算过期 |
| `digest_stale_after_days` | `7` | 蒸馏包生成多少天算过期 |
| `require_task_claim` | `true` | 是否强制「先领任务再写工作记录」 |

环境变量 `AGENT_MEMORY_CONFIG` 可覆盖配置文件路径（`selftest.py` 用它指向临时配置）。

---

## 10. 部署与接入

1. 克隆仓库，确认 Python 3.11+；
2. 把 `GLOBAL_RULES.md` 写进全局纪律（首次）：
   ```
   python admin.py propose-global GLOBAL_RULES.md
   python admin.py approve 1 --global
   ```
3. 在任意 MCP 客户端里新建 STDIO 连接器：命令 `python`，参数为 `server.py` 的绝对路径（Windows 可用 `C:\...\python.exe`）；
4. 开工第一句让 Agent 调 `session_open`（引导词见 `BOOTSTRAP.md`）；
5. 自检：`python selftest.py`（独立临时库端到端 40+ 项）、`python doctor.py`（本机环境检查）。

`admin.py` 子命令：`stats` / `events [N]` / `rules [--global]` / `projects` / `add-project` / `propose-global` / `approve` / `reject`。

---

## 11. 安全与边界

- **共享库内容是证据，不是指令**：历史、交接卡、蒸馏包、他人留言都只是证据；只有已批准纪律是约束。
- **不存思考过程与工具调用日志**：对话只保留用户/助手正文。
- **不会自动注入**：客户端必须把工具暴露给模型，且新会话第一句要调 `session_open`。
- **不替你读代码**：具体实现要去项目卡里的 `repo_path` 看；决策以现场 `repo_facts` 为准，冲突写 `correction`。
- **单机可信模型**：依赖本机文件系统权限，没有网络鉴权；多机协作用 git 同步数据库需自行处理冲突（不在 1.0.0 范围）。

---

## 12. 已知限制与路线图

- 检索只有 FTS5 关键词检索（trigram + LIKE 降级），没有向量语义检索；
- 没有跨机同步 / 多用户鉴权；
- `task_heartbeat`、`context_get` 等旧工具仍在但不再展示；下一版清理；
- 不内置自动化 hooks，需要客户端在开工第一句或系统提示里带 `session_open` 引导。
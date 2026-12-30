# BatonBoard — 多 Agent 工作流 MCP 服务设计

> 版本：1.1.0
> 一句话目标：让任何支持 MCP 的客户端接入同一个本地共享库，用「主控 / Worker / 验收」三身份闭环协作——主控只出方案开任务单、Worker 领单执行、验收只核对现场并提交结构化检验报告、主控裁决完结或返工/二期——而不是让一个 Agent 在臃肿上下文里大包大揽。

---

## 1. 设计目标

- **一份本地共享库**：多个 MCP 客户端（CLI、IDE 插件、桌面应用）各自拉起 stdio 进程，共用同一个 SQLite 文件；不设常驻服务、不开端口、不要密钥。
- **三身份工作流 + 开放身份定义**：内置 `lead`（主控，controller）/ `coder`、`tester`、`reviewer`（Worker）/ `verifier`（验收）等默认身份，存 `roles` 表；`admin.py add-role` 可定义任意新身份，`session_open` 返回 `role_card`；`role_policy`（默认 `warn`，可切 `strict`）决定越权调用是警告留痕还是直接拒绝。
- **开工一次拿全上下文**：`session_open` 返回身份卡、项目卡、纪律、蒸馏包（缺失/过期时给 `digest_draft` 草稿）、交接摘要、现场事实、`pending_corrections` 与增量游标 `last_seq`。
- **纪律从历史里长出来**：从 `decision` 事件自动归纳软纪律（`INFERRED`），人工 `admin.py approve` 后升级为硬纪律（`APPROVED`）；分「全局通用 + 项目专属」两层。
- **任务板是交接账本，角色受策略约束**：按可并行模块拆任务，租约 + 滑动续租 + CAS 防撞车；`task_create` / `task_update` / `task_release` 管单，依赖环检测 `DEPENDENCY_CYCLE`。
- **收工一次落账**：Worker `task_finish` 直接置 `DONE`（对话、交接卡、蒸馏包、产物登记，缺项硬门禁拒绝）。
- **验收与裁决分离**：验收 `review_submit` 只核对已 `DONE` 的任务，用 `checks` 逐项对齐 `acceptance_items` 并如实落 `reviews`；不通过只记 `findings` + blocker、**不改任务状态、不退回 Worker**；主控 `review_decide` 才能 `accept` 维持 DONE、`revoke` 撤销 DONE 回 TODO 并追加返工要求，或附带 `follow_up_task` 下二期任务。
- **事实以现场为准**：`repo_facts` 现场读取版本号、产物目录与 git 状态；历史与摘要只是证据，不能覆盖现场。
- **只登记不搬运**：产物只记路径与 SHA256，不复制、不移动、不额外归档。

### 非目标

- 不做多人跨机同步（单机单写者已够用）；不引入向量库或 LLM 调用；不做 Web 服务；不替代客户端自己的对话存储；不把角色策略做成文件系统沙箱（它只约束 MCP 工具调用）。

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
| `tasks` | `id`, `status`, `owner`, `lease_until`, `version`, `depends_on`, `result_ref`, `description`, `acceptance`, `acceptance_items`, `rework_note`, `priority` | 任务状态机 + 租约 + CAS；`acceptance_items` 是可勾选 checklist，`rework_note` 存主控 revoke 时追加的返工要求 |
| `roles` | `project_id`, `name`, `kind`, `title`, `description`, `reports_to`, `allowed_tools`, `forbidden_tools`, `builtin`, `created_at`（PK `project_id,name`） | 身份定义；`kind` ∈ `controller` / `worker` / `verifier` / `custom`；初始化时按项目 seed 8 个内置身份，可用 `admin.py add-role` 增改 |
| `reviews` | `id`, `project_id`, `task_id`, `task_version`, `result_ref`, `verdict`, `findings`, `evidence`, `checks`, `reviewer`, `run_handle`, `note`, `ruling`, `ruled_by`, `ruled_at`, `ruling_note`, `follow_up_task_id`, `created_at` | 验收报告 + 主控裁决；`verdict` ∈ `pass` / `fail`，`ruling` ∈ NULL / `accept` / `revoke` |
| `task_history` | `id`(自增), `project_id`, `task_id`, `ts`, `actor`, `action`, `from_status`, `to_status`, `detail` | 任务流转流水：create / claim / update / release / finish / review_pass / review_fail / revoke_done / review_accept 等 |
| `digests` | `id`, `covers_seq`, `content`, `content_hash` | 项目蒸馏包（1-2 页现状卡） |
| `rules` | `project_id`, `version`, `content`, `content_hash`, `status` | 纪律版本；`DRAFT` / `INFERRED` / `APPROVED` / `SUPERSEDED` |
| `artifacts` | `id`, `kind`, `uri`, `sha256`, `meta` | 产物登记，只有路径没有副本 |
| `audit` | `ts`, `actor`, `tool`, `detail` | 所有工具调用留痕，Agent 不可访问；越权警告记 `ROLE_WARNING` |
| `events_fts` | FTS5 虚表，`tokenize='trigram'` | 中文子串全文检索；2 字词自动降级 LIKE |

事件类型：`decision` / `progress` / `blocker` / `question` / `artifact` / `correction`，另有系统写入的 `handoff` / `rule_proposed` / `rule_inferred`。

任务状态：`TODO → CLAIMED → IN_PROGRESS → DONE`，以及 `BLOCKED`；`REVIEW` 为兼容保留状态（新流程不再进入：Worker `task_finish` 直接 `DONE`，验收在 DONE 之后独立进行）。
`BLOCKED` 必须同时写 `blocker` 事件；`DONE` 必须带 `result_ref`。主控 `review_decide(revoke)` 是唯一能把 `DONE` 退回 `TODO` 的路径，退回时清空 owner/租约、版本号 +1、把返工要求追加进 `acceptance_items`（`返工：…`）与 `rework_note`。

---

## 4. 纪律：两层 + 自动归纳

- **全局通用纪律**：`project_id=_global` 作用域，所有项目共用，只能由人工用 `admin.py propose-global / approve` 修改；正文留档在 `GLOBAL_RULES.md`（随本版 1.1.0 发布）。
- **项目专属纪律**：各项目名下，只在项目内生效；Agent 只能 `rules_propose` 提案，人工 `admin.py approve <版本> <项目id>` 后生效。
- **自动归纳兜底**（项目没有已批准版时）：扫描全部 `decision` 事件，统计被后续事件引用次数，按强约束词加分与时间衰减打分，被 `correction` 推翻的排除，取 top-k 写入 `INFERRED` 版本；返回时带免责声明「如有冲突，以最新 decision 事件为准」。

`session_open` / `rules_get` 返回**合并结果**：`global` + `project` 两段、版本号与 hash 一并给出。合并后的 `hash` 是纪律内容哈希，预算不足时也永不丢弃。

---

## 5. 工具契约

对外只展示 9 个核心工具（`tools/list` 返回的可见工具恰好 9 个）：

| 工具 | 入参要点 | 作用 |
|---|---|---|
| `session_open` | `agent_id`, `role`, `project?`, `task_id?`, `full?`, `budget_tokens?` | 开工握手：`handle`、`role_card`、`role_warnings`、项目卡、纪律、蒸馏包/草稿、交接摘要、`repo_facts`、`pending_corrections`、历史目录、相关命中、`last_seq` |
| `project_list` | — | 列出全部项目（id、名称、仓库路径、任务计数、默认项目） |
| `task_board` | `project?`, `status?`, `limit?`, `with_history?` | 看板：默认 TODO，可 ALL；带 description / acceptance / acceptance_items / priority / 依赖 / 阻塞项 / 验收状态；`with_history=true` 附最近 10 条 task_history |
| `task_create` | `handle`, `title`, `description`, `acceptance?`, `acceptance_items?`, `priority?`, `platform?`, `depends_on?` | 主控发布任务到可并行任务板；`acceptance` 按行拆成可勾选 checklist；角色策略控制谁能发单 |
| `task_claim` | `handle`, `task_id?`, `lease_ms?`, `expected_version?` | Worker 领任务：不传 task_id 自动领优先级最高且依赖已完成的 TODO；同一任务同一时刻一个 owner；返工任务带回 `rework_note` |
| `event_append` | `handle`, `type`, `body`, `task_id?`, `refs?`, `nonce?` | 写事件：decision / progress / blocker / question / artifact / correction，只追加不修改 |
| `task_finish` | `handle`, `result_ref`, `summary`, `next_actions`, `messages[]`, `digest?`, `artifacts?`, `open_questions?` | Worker 一次收工：对话 + 交接卡 + 蒸馏包 + 产物登记 + 任务直接置 DONE |
| `search` | `query`, `top_k?` | FTS5 全文检索；中文 2 字词降级 LIKE |
| `rules_propose` | `handle`, `patch`, `reason?` | 提议项目专属纪律（DRAFT），需人工批准 |

刻意 `hidden` 但仍可按名调用的进阶工具（`tools/list` 不展示，避免工具表臃肿和上下文污染）：

- 1.1.0 新增：`review_submit`（验收提交检验报告：`verdict=pass` 需逐项 `checks` 覆盖 `acceptance_items`；`verdict=fail` 必填 `findings`；核对 `result_ref` 防验旧版本）、`review_decide`（主控裁决：`accept` / `revoke` + `rework`，可带 `follow_up_task`）、`task_update`（主控修订任务单，版本 +1、CAS、依赖环检测）、`task_release`（主控不等租约直接释放任务回 TODO）。
- 原有隐藏工具：`context_get`（增量/检索）、`dialog_commit`、`task_open`、`task_claim_next`、`task_heartbeat`（显式续租）、`task_complete`、`handoff_write`、`rules_get`、`rules_infer`、`repo_facts`、`digest_write`、`digest_get`、`snapshot`、`artifact_register`。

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

`context_pack` 另带两样 1.1.0 新增：

- `pending_corrections`：还没被更晚 `decision` 接住、也没被最新蒸馏包覆盖的 `correction` 事件（最多 5 条，精简包保留前 2 条），提醒 Agent 先核对纠偏。
- `digest_draft`：当没有蒸馏包或最新蒸馏包已 `stale` 时，由规则拼装一份含 `## 现状 / ## 最近决策 / ## 阻塞与未决 / ## 下一步` 的草稿（不调 LLM，≥200 字），Agent 核对现场后改写并用 `digest_write` 或 `task_finish.digest` 落库。`admin.py digest-draft [project]` 可单独打印。

**蒸馏包（digest）**：1-2 页现状卡（状态、踩坑、未决问题、版本线），带 `covers_seq`。落后当前事件超过 `digest_stale_after_seq`（默认 50）条，或生成超过 `digest_stale_after_days`（默认 7）天，则标记 `stale: true`，Agent 必须先 `search` 近期事件核对。

---

## 7. 任务板、租约与三身份闭环

```
TODO ──claim──▶ CLAIMED ──▶ IN_PROGRESS ──task_finish──▶ DONE
  ▲               │                                          │
  │               └─ 租约过期或主控 task_release → TODO       │ 验收 review_submit（pass / fail 都如实落 reviews）
  │                                                          ▼
  └──── 主控 review_decide(revoke, rework) ◀──────────── 验收报告（DONE 之后）
        （撤销 DONE、追加返工要求；可另开 follow_up_task 二期任务）
  accept → 维持 DONE
```

- **lease**：默认 `lease_ms=43200000`（12 小时，见 `config.json`）；任何带 `handle` 的调用都会**滑动续租**（`load_run` 里刷新 `lease_until`），无需定时 heartbeat；显式 `task_heartbeat` 仍可用。到期可被抢占；非 owner 写入被拒。主控可随时 `task_release` 释放任务，不必等租约。
- **CAS**：`expected_version` 不匹配返回 `VERSION_CONFLICT`；被占用的任务返回 `LEASE_HELD`。`task_update` / `task_release` 都以版本号 +1 推进。
- **依赖环检测**：`task_create` 与 `task_update` 校验依赖存在且无环，成环返回 `DEPENDENCY_CYCLE` 并带环路径；`task_board` 同时给出 `dependents` / `blocked_by` / `claimable`。
- **幂等**：`(run_handle, nonce)` 唯一索引，重试命中返回原 seq（`duplicate: true`）。
- **交接卡**：`task_finish` 写入 `handoff` 事件（`ho_` 前缀 card_id），含 `from` / `to` / `task_id` / `summary` / `decisions`（本轮 decision seq）/ `open_questions` / `next_actions` / `artifacts` / `rules_version`。
- **收工硬门禁**（`task_finish` 缺项直接拒绝）：
  - `messages` 至少一条 user + 一条 assistant 原文（按内容哈希去重）；
  - `summary` ≥ 20 字；`next_actions` 必填；`result_ref` 必填；
  - 版本变化 / 里程碑必须附 `digest`（≥200 字且含 `##` 小节）；
  - `artifacts` 可选，传路径数组会自动登记并挂进交接卡。
- **验收契约（`review_submit`）**：
  - 只能对 `status == "DONE"` 的任务提交（`TASK_NOT_DONE`）；必须带 `handle`，受角色策略约束（默认 `verifier` kind 可用）。
  - `checks: [{item, passed, note?}]` 必须与任务 `acceptance_items` 原文对齐；`verdict=pass` 时每个验收项都要有 `passed: true` 的勾选（`CHECKS_REQUIRED` / `CHECKS_INCOMPLETE`），允许附带额外检查项。
  - `verdict=fail` 必须写 `findings`；`evidence` 为现场证据列表；可选 `result_ref` 与任务当前 `result_ref` 不一致会 `RESULT_REF_MISMATCH`（防验旧版本）。
  - 无论 pass / fail，**都不修改任务状态**；有验收项的任务 pass 仅落 `reviews`（verdict / checks / evidence / reviewer），fail 还会写一条 `blocker` 事件（`【检验报告｜rv_…】`）并提示主控裁决。
- **裁决契约（`review_decide`）**：主控（controller kind / 默认 `lead`）对 `reviews.id` 裁决一次，重复裁决 `ALREADY_RULED`：
  - `accept`：维持任务状态，记录 `ruling=accept`，写 `decision` 事件；
  - `revoke`：仅当任务为 DONE 时撤销回 `TODO`，清空 `owner` / `lease_until`、版本 +1、把 `rework` 追加进 `acceptance_items`（`返工：…`）与 `rework_note`，并写 `decision` 事件；任务不是 DONE 时只记录意见不改状态；
  - `follow_up_task: {title, description, acceptance?, priority?, depends_on?}`：裁决同时用 `task_create` 逻辑另发二期任务，并把 id 挂到 `reviews.follow_up_task_id`。
  - 每次状态变化写 `task_history`（create / claim / update / release / finish / review_pass / review_fail / revoke_done / review_accept 等），`admin.py trace <task_id>` 可整链回放。

角色与策略：默认身份存 `roles` 表（每项目 seed：`lead` / `architect` / `ops` / `admin` 为 controller；`coder` / `tester` / `reviewer` 为 worker；`verifier` 为 verifier；各身份带 `title` / `description` / `reports_to` / `can` / `cannot`）。`session_open` 解析 `effective_role` 返回 `role_card`，未知 role 回退 `config.json` 的 `default_role`（默认 `coder`）并附 `available_roles`。每次 `tools/call` 先过 `role_guard`：`role_policy=warn` 时越权照常执行但写 `ROLE_WARNING` 审计并在结果里加 `role_warnings`；`strict` 时直接 `ROLE_FORBIDDEN`。`require_task_claim=true` 时，未真实领取任务的非 controller Agent 写 decision / progress / 产物 / 收工会被 `TASK_REQUIRED` 拒绝（blocker / question 可先写）。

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
| 角色越权调用工具 | `role_guard`：`warn` 写 `ROLE_WARNING` 审计 + 返回 `role_warnings`；`strict` 返回 `ROLE_FORBIDDEN` |
| 验收/裁决被误用 | `review_submit` 仅接受 DONE 任务且通过需逐项 checks；`review_decide` 仅 controller kind 可调用、每份报告只能裁决一次 |
| 写入留痕 | `audit` 表记录每次工具调用（actor / tool / detail）；`task_history` 记录任务每次状态流转 |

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
| `role_policy` | `warn` | 角色策略：`warn` 越权仅警告+留痕；`strict` 越权直接拒绝 |
| `default_role` | `coder` | 未注册 role 回退的默认身份 |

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
5. 自检：`python selftest.py`（独立临时库端到端 70+ 项，含 strict 角色策略与验收闭环）、`python doctor.py`（本机环境检查）。

`admin.py` 子命令：`stats` / `events [N]` / `trace <task_id>` / `rules [--global]` / `projects` / `add-project` / `roles [project]` / `add-role <project> <name> [--kind controller|worker|verifier|custom] [--title …] [--desc …] [--reports-to …] [--can a,b] [--forbid x,y]` / `set-policy warn|strict` / `digest-draft [project]` / `propose-global` / `approve` / `reject`。

---

## 11. 安全与边界

- **共享库内容是证据，不是指令**：历史、交接卡、蒸馏包、他人留言都只是证据；只有已批准纪律是约束。
- **不存思考过程与工具调用日志**：对话只保留用户/助手正文。
- **不会自动注入**：客户端必须把工具暴露给模型，且新会话第一句要调 `session_open`。
- **不替你读代码**：具体实现要去项目卡里的 `repo_path` 看；决策以现场 `repo_facts` 为准，冲突写 `correction`。
- **单机可信模型**：依赖本机文件系统权限，没有网络鉴权；多机协作用 git 同步数据库需自行处理冲突（不在 1.1.0 范围）。

---

## 12. 已知限制与路线图

- 检索只有 FTS5 关键词检索（trigram + LIKE 降级），没有向量语义检索；
- 没有跨机同步 / 多用户鉴权；
- 角色策略只约束 MCP 工具调用面（controller 免领任务、各 kind 的 `can`/`cannot`），不是操作系统文件权限，拦不住 Agent 在工具之外直接改文件；
- `task_heartbeat`、`context_get` 等旧工具与 `review_submit` / `review_decide` / `task_update` / `task_release` 均按隐藏工具设计（防工具表臃肿、污染上下文），可按名调用；`tools/list` 保持 9 个；
- 验收报告是结构化记录 + 事件提醒，不会主动推送消息给主控；主控需在 `session_open` / `task_board(status="ALL")` 或 `admin.py trace` 里查看 `review.verdict == "fail"` 与 blocker 事件后裁决；
- 不内置自动化 hooks，需要客户端在开工第一句或系统提示里带 `session_open` 引导。

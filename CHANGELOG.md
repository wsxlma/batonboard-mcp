# Changelog

本项目遵循「版本号自主升级、patch 不进 10」的口径：功能版本按 `1.0.0 → 1.1.0` 递增。

## 1.1.0 — 2026-12-30

三身份工作流从「约定」落成服务端契约：角色策略、结构化验收、主控裁决、开放身份定义与任务板运维工具上线；`tools/list` 仍只暴露 9 个核心工具。

### 角色与身份

- 新增 `roles` 表与每项目默认 seed（`lead` / `architect` / `ops` / `admin` 为 controller，`coder` / `tester` / `reviewer` 为 worker，`verifier` 为 verifier），每个身份带 `title` / `description` / `reports_to` / `can` / `cannot`。
- `session_open` 返回 `role_card`（`name` / `kind` / `title` / `description` / `reports_to` / `can` / `cannot` / `requested` / `fallback`）；未注册 role 回退 `config.json` 的 `default_role`（默认 `coder`），并附 `available_roles` 与 `role_warnings`。
- 新增 `role_policy` 配置（默认 `warn`）：每次 `tools/call` 先过 `role_guard`——`warn` 时越权照常执行但写 `ROLE_WARNING` 审计并在结果里加 `role_warnings`；`strict` 时直接返回 `ROLE_FORBIDDEN`。
- 开放身份定义：`admin.py roles [project]`、`admin.py add-role <project> <name> [--kind controller|worker|verifier|custom] [--title …] [--desc …] [--reports-to …] [--can a,b] [--forbid x,y]`、`admin.py set-policy warn|strict`。

### 验收与裁决（第 5 项按用户口径）

- Worker `task_finish` **直接置 `DONE`**，不再进入 REVIEW 等待验收；验收在 DONE 之后独立进行。
- 新增隐藏工具 `review_submit`（验收提交检验报告）与 `reviews` 表：
  - 只接受 `status == "DONE"` 的任务；`verdict=pass` 时必须用 `checks: [{item, passed, note?}]` 逐项覆盖任务的 `acceptance_items`（`CHECKS_REQUIRED` / `CHECKS_INCOMPLETE`）；`verdict=fail` 必须写 `findings`；
  - 可选 `result_ref` 与任务当前值不一致会被拒（`RESULT_REF_MISMATCH`），防止验收旧版本；
  - **不通过只如实落库并写 `【检验报告｜rv_…】` blocker 事件，不修改任务状态、不自动退回 Worker。**
- 新增隐藏工具 `review_decide`（主控裁决）：`accept` 维持 DONE 并记录 `ruling=accept`；`revoke` 撤销 DONE 退回 `TODO`、清空 owner/租约、版本 +1、把返工要求追加进 `acceptance_items`（`返工：…`）与 `rework_note`；可附带 `follow_up_task` 用 `task_create` 逻辑另发二期任务并挂到 `reviews.follow_up_task_id`；同一报告重复裁决返回 `ALREADY_RULED`。
- `task_create` 接受 `acceptance`（按行去序号/符号拆成 checklist，最多 20 条）或显式 `acceptance_items`；`acceptance_items` 随 `task_claim` / `task_board` 返回。

### 任务板、租约与流水（第 4 / 7 / 8 项）

- 任务租约改为**滑动续租**：任何带 `handle` 的调用都会刷新 `lease_until`（默认 12 小时）；`task_heartbeat` 改为「通常不用显式调用」。
- 所有工具 schema 里的 `lease_ms` 默认值改为读取配置（不再是硬编码 900000）。
- 新增隐藏工具 `task_update`（主控改 title / description / acceptance / acceptance_items / priority / platform / depends_on，版本 +1，支持 `expected_version` CAS）与 `task_release`（主控不等租约到期直接释放任务回 TODO）。
- 依赖环检测：`task_create` / `task_update` 校验依赖存在且无环，成环返回 `DEPENDENCY_CYCLE` 及环路径；`task_board` 增加 `dependents` / `blocked_by` / `claimable` / `lease_until` / `acceptance_items` / `rework_note` / `review`。
- 新增 `task_history` 表与 `task_board(with_history=true)`；create / claim / update / release / finish / review_pass / review_fail / revoke_done / review_accept 等状态流转全部留痕。
- `task_claim` 拒绝 `REVIEW` 状态任务；`task_claim` / `task_finish` / `task_update` / `task_release` 返回值补齐 `acceptance_items` / `rework_note` / 版本号。

### 上下文与工具发现性（第 6 / 9 项）

- 隐藏工具是刻意设计（防工具表臃肿、防上下文污染），**不改成可见**；`tools/list` 仍恰好 9 个核心工具。隐藏但可按名调用的工具清单写进 `session_open.hint`、`BOOTSTRAP.md`、`README.md` 与 `START_HERE.md`。
- `context_pack` 新增 `pending_corrections`（未被更晚 decision 接住且未被最新蒸馏包覆盖的 correction，最多 5 条）与 `digest_draft`（无蒸馏包或 stale 时由规则拼装 `## 现状 / ## 最近决策 / ## 阻塞与未决 / ## 下一步` ≥200 字草稿，不调 LLM）。
- `session_open` hint 改为三身份流程速查，并列出全部隐藏工具名。

### 运维与测试（第 10 / 11 项）

- `admin.py` 新增：`trace <task_id>`（任务 + task_history + events + reviews + 裁决 + follow_up_task）、`roles [project]`、`add-role`、`set-policy warn|strict`、`digest-draft [project]`；`stats` 增加 roles / reviews / task_history 计数。
- `doctor.py` 增加角色策略合法性、`roles` / `reviews` / `task_history` 表、默认三身份、`role_card` 与隐藏新工具注册检查。
- `selftest.py` 由 37 项扩到 72 项：覆盖角色卡、未知角色回退、warn 提醒、验收 checklist、自动续租、pending_corrections、digest_draft、`task_finish → DONE`、`review_submit` fail/pass、`review_decide` revoke/accept/follow_up_task、依赖环、`task_update`、`task_release`、admin CLI 与 `strict` 策略（`ROLE_FORBIDDEN`）。
- 新增 `server.json`（官方 MCP Registry 元数据，版本 1.1.0）；`config.json` 增加 `role_policy` / `default_role`；README、DESIGN、BOOTSTRAP、START_HERE、GLOBAL_RULES 与官网同步到 1.1.0。

## 1.0.0 — 2026-12-29

- BatonBoard 首次公开发布：多 Agent 工作流 MCP 服务（三身份：主控 / Worker / 验收），共享本地 SQLite 记忆库、任务板、两层纪律、收工硬门禁、现场事实与静态官网。

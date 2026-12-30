# 新会话怎么保证接得上

## 先说结论

**挂上 MCP 就会自动带上开工指引。** BatonBoard 在 MCP 握手的 `instructions` 里下发 `BOOTSTRAP.md`，Agent 一开工就会照它调用 `session_open`，不用手写系统提示词。只要下面三个条件成立，新会话就能按之前定下的规矩继续干：

1. 客户端确实把工具暴露给了模型（工具列表里能看到 9 个核心工具，含 `session_open`）。
2. 客户端把服务端的 `instructions` 传给了模型（主流桌面客户端都会；极简客户端若没有，补一句“先调用 batonboard 的 `session_open`”即可）。
3. 上一棒收工真的调了 `task_finish`（提交对话、交接卡、蒸馏包并把任务直接置 DONE）。

三个条件缺一个，就会出现“看起来接了 MCP，但 Agent 还是从零开始”的假象。

---

## 它开工后会自动拿到什么

Agent 调一次 `session_open`，就会拿到：

- **身份卡 `role_card`**：当前 `role` 的 `kind`（`controller` / `worker` / `verifier` / `custom`）、`title`、`description`、`reports_to`、`can` / `cannot`。未注册的 role 回退 `default_role` 时 `fallback=true` 并附 `available_roles` 与 `role_warnings`。
- **项目卡**：当前项目的名称、仓库路径、简介（多项目时用 `project_list` 先看有哪些项目，再传 `project=<id>`）。
- **纪律（两层）**：全局通用纪律（所有项目共用）+ 项目专属追加，合并返回，带版本号与 hash。
- **最近一张交接卡**：上一棒做了什么、留了什么坑、下一步建议。
- **最近的 decision / blocker / correction**：近期定过什么、卡在哪；`pending_corrections` 单独列出还没被更晚 decision 接住的纠正。
- **现场事实 `repo_facts`**：按 `config.json` 里的 `fact_sources` 实时读版本号、产物目录、git 状态。
- **项目蒸馏包**：最新一份 1-2 页现状卡（状态、踩坑、未决问题、版本线），带 `covers_seq` 和 `stale` 标记。没有蒸馏包或已过期时，`context_pack.digest_draft` 会给一份规则拼装的草稿（未调 LLM，核对现场后改写再用）。
- **历史目录**（可选）：配置了 `history_manifest` 时会给出历史文档清单。
- **相关历史命中**：按当前任务/交接卡摘要检索出的片段。
- **`last_seq`**：它知道自己读到哪了，下次只要增量。

它还可以随时用 `search` 检索历史，用隐藏但可调用的 `context_get` 拉增量事件。

---

## 它不会自动知道什么

- **不会把全部历史一次性灌进脑子**。上下文有预算，`session_open` 只给蒸馏包/草稿、目录、最近事件和少量相关命中；细节要它自己 `search`。
- **蒸馏包会过期**。如果它落后当前事件超过 50 条或生成超过 7 天，`session_open` 会标 `stale: true` 并附 `digest_draft`；这时 Agent 必须先搜近期事件核对，不能直接信。
- **不会替它读代码**。MCP 存的是对话、决策、纪律、交接卡；具体实现还得去项目卡里的 `repo_path` 看。
- **不会包含工具调用日志和思考过程**，对话只保留用户/助手正文。
- **不会强制模型遵守纪律**。服务端能拒绝不合规的 `task_finish`、能按 `role_policy` 警告或拒绝越权工具调用、能禁止 Agent 直接批准纪律，但没法阻止它写坏代码；纪律靠上下文约束 + 身份边界 + 验收/主控把关。

---

## 三身份 + 任务板怎么开工

- **主控（`lead`，controller）**：`session_open(project="<id>", role="lead")` → 读 `role_card`/纪律/交接 → 用 `task_create` 拆任务发布（title / description / acceptance / priority / depends_on），`task_update` 修订、`task_release` 不等租约直接释放占用；读验收报告后 `review_decide` 裁决（accept / revoke + 返工要求 / follow_up_task 二期任务）。主控不改文件、不领任务。
- **Worker（`coder` / `tester` / `reviewer`，worker）**：`session_open(project="<id>", role="coder")` → `task_claim` 自动领任务（不传 task_id 自动挑；也可 `task_board` 看板后传 task_id 指定）→ 执行 → `task_finish` 一次收工，任务直接 DONE。
- **验收（`verifier`，verifier）**：`session_open(role="verifier")` → `task_board(status="ALL")` → 到现场核对 → `review_submit` 提交检验报告（`checks` 逐项对齐 `acceptance_items`，不通过必须写 `findings`）。不通过不改任务状态、不退回 Worker；主控 `review_decide(revoke)` 才会把 DONE 退回 TODO 并追加返工要求。验收不领任务、不改代码、不发布任务。
- **角色策略**：`config.json` 的 `role_policy` 默认 `warn`（越权可用但返回 `role_warnings` 并记 `ROLE_WARNING` 审计），可 `python admin.py set-policy strict` 切成越权直接 `ROLE_FORBIDDEN`。`default_role` 默认 `coder`，未注册 role 回退到它。
- **开放身份定义**：`python admin.py roles [project]` 看全部身份；`python admin.py add-role <project> <name> --kind controller|worker|verifier|custom --title "…" --desc "…" --reports-to "…" --can a,b --forbid x,y` 新增/修改；Agent 用 `session_open(role="<name>")` 即可使用。
- **加项目**：`python admin.py add-project <id> <名称> <仓库路径> "简介"`；`project_list` 可看全部项目。

---

## 9 个核心工具与隐藏工具

`tools/list` 只暴露 9 个：`session_open`、`project_list`、`task_board`、`task_create`、`task_claim`、`task_finish`、`event_append`、`search`、`rules_propose`。

刻意隐藏但仍可按名直接调用的进阶工具：`review_submit`、`review_decide`、`task_update`、`task_release`、`task_heartbeat`、`context_get`、`repo_facts`、`digest_write`、`digest_get`、`rules_get`、`rules_infer`、`dialog_commit`、`handoff_write`、`task_complete`、`task_open`、`task_claim_next`、`artifact_register`、`snapshot`。

---

## 只有极简客户端需要补这一句

如果你的客户端不展示服务端 `instructions`，直接发这一句：

> 开工先调用 batonboard 的 `session_open`，`agent_id` 填你的标识，`role` 填你的角色，`project` 不用填。没调到 `session_open` 就不要开始写代码。先看 `role_card` 确认自己能做什么。

正常客户端不需要这一步：连接器装好，发第一条消息试试就行。

---

## 怎么验证它真的接上了

新会话里问它两个问题：

1. **“这个项目现在是什么状态？代码在哪？”** 答得出项目卡里的名称和仓库路径，说明项目卡读到了。
2. **“通用纪律里有什么？”** 答得出 `GLOBAL_RULES.md` 里的硬纪律（如「收工一次 task_finish」「版本号 patch 不进 10」「三身份各守边界」），说明纪律读到了。

再让它 `search` 一个历史关键词，能给出出处，说明历史索引也通了。

---

## 出问题先跑这个

```
python doctor.py
```

`doctor.py` 会检查：项目配置、工具注册（可见恰好 9 个 + 隐藏的新工具已注册）、角色策略配置合法、全局通用纪律与项目专属纪律是否分层生效、`roles` / `reviews` / `task_history` 表与默认三身份、`session_open` 返回（含 `role_card`）、检索、蒸馏包、`repo_facts`。全 PASS 再开工。

---

## 已知会翻车的场景

| 现象 | 原因 | 处理 |
|---|---|---|
| Agent 说“我不知道项目背景” | 没调 `session_open`，或客户端没开工具 | 先让它调；确认工具列表里有 `session_open` |
| Agent 拿到角色回退警告 | `role` 拼错或没注册 | 用 `admin.py roles` 看可用角色，或 `add-role` 注册；`role_warnings` 里有可用列表 |
| 越权被拒 `ROLE_FORBIDDEN` | `role_policy=strict` 且当前身份不允许该工具 | 按 `role_card.cannot` 换对应身份调工具，或 `admin.py set-policy warn` 放宽 |
| 主控/验收想动文件或领任务 | 越界；角色边界约定 | 主控只发单裁决；验收只核对出报告；改文件是 Worker 的活 |
| 验收通过被拒 `CHECKS_REQUIRED` / `CHECKS_INCOMPLETE` | 没逐项勾选 `acceptance_items` | 用 `checks: [{item, passed, note?}]` 对齐验收清单；返工追加项也要勾 |
| 验收不通过后任务没退回 | 设计如此：验收只如实记录，不退回 Worker | 主控用 `review_decide(decision="revoke", rework="…")` 撤销 DONE 并追加返工要求 |
| 工具列表是灰的 | 模型不支持 tool call，或当前对话 MCP 开关没开 | 换支持工具调用的模型，重开 MCP 开关 |
| 它读了纪律但还是乱来 | LLM 不保证 100% 遵守 | 靠 `task_finish` 门禁 + `role_policy=strict` + 验收/主控把关 |
| 它只知道最近，不知道早期 | 没主动 `search` | 明确让它搜历史关键词 |
| 上一棒的细节缺失 | 上一棒没收好工 / 没提交完整对话 | 让上一棒补 `task_finish`；发现断层就补提交 |
| 新会话看不到 `task_finish` | 客户端缓存了旧工具列表 | 重启连接器 / 新开对话 |
| 想提前收工被拒 | `task_finish` 硬门禁 | 按报错补齐对话 / summary / next_actions / decision / digest，不用人兜底 |
| 主控想改已完成任务 | DONE 不可改 | 走验收报告 + `review_decide`，或 `task_create` 另开二期任务 |
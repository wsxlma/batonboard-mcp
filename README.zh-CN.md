# BatonBoard

**多 Agent 工作流 MCP 服务：共享记忆、任务板，外加一套三权分立、互相兜底的协作闭环。**

不是把上下文往库里一扔了事。BatonBoard 把活拆给三个身份：**主控**只出方案、开任务单，不碰任何文件；**Worker** 领任务、执行；**验收**只认现场，核对 Worker 的口径并向主控报告。三种身份共用同一个本地 SQLite 文件（项目卡、纪律、任务板、决策、交接卡、蒸馏包），任何支持 MCP 的客户端（CLI、IDE 插件、桌面应用）都能接入——每个客户端各自拉起进程，无常驻服务、无端口、无云端、零第三方依赖。

![版本](https://img.shields.io/badge/version-1.0.0-blue)
![Python](https://img.shields.io/badge/python-3.11%2B-3b6ea5)
![License](https://img.shields.io/badge/license-MIT-green)

[English](README.md) · [设计文档](DESIGN.md) · [官网介绍页](page/index.html) · [在线预览](https://wsxlma.github.io/batonboard-mcp/)

![BatonBoard 官网首页](page/preview.png)

---

## 为什么不让一个 Agent 大包大揽？

最早的版本就是一个单纯的共享记忆库：一个 Agent 读记忆，然后大包大揽。和人一对齐需求，它就自己发任务、自己领、自己做，全包。刚开始挺顺，直到：

- 上下文越滚越臃肿——模型明显变“笨”，成品质量打折；
- 会话被迫一次次重开，只为了换一个干净上下文；
- 记忆库被低信号内容淹没，真正有用的事实反而沉底。

BatonBoard 保留共享记忆，同时把工作流改对：**三个身份，一套闭环。** 每个身份只看自己该看的、守自己的边界、有人对它负责——库里每一条记录都对应一个真实动作（方案、任务、决策、交接、检验报告），而不是多一段噪音。

## 三个身份，一个闭环

```
  主控 (lead) ──开任务单──▶ 任务板 ──领任务──▶ Worker(s)
      ▲                                          │
      │  裁决：任务完结，或再开跟进任务           │ task_finish（交接卡 + 蒸馏包）
      │                                          ▼
  验收 (verifier) ◀──核对现场 vs 口径──── 仓库 + 任务板
```

| 身份 | 做什么 | 不做什么 | 对谁负责 |
|---|---|---|---|
| **主控**（`lead`） | 读需求、出方案、开任务单；读验收交来的【检验报告】，决定任务完结还是发布跟进任务 | 不改任何文件 | 项目负责人——并为 Worker 和验收的结果负直接责任 |
| **Worker**（`coder` / `tester` …） | 从任务板领任务、执行、写决策、一次 `task_finish` 收工 | 不碰别人领走的任务 | 验收 |
| **验收**（`verifier`） | 走一遍真实仓库，对照任务板、验收标准和 Worker 的口径；通过就说明依据，不通过就向主控提交【检验报告】 | 不领开发任务、不改代码、不发布任务 | 主控 |

追责链是单向的，不跳级：**Worker → 验收 → 主控 → 项目负责人。** Worker 或验收没做好，主控负直接责任。

**身份是开放的，不是枚举。** `role` 在 `session_open` 里是自由字符串，上面三个只是 [BOOTSTRAP.md](BOOTSTRAP.md) 和 [GLOBAL_RULES.md](GLOBAL_RULES.md) 里自带的默认身份。要加第四个——`tester`、`ops`、`architect`——把职责写进项目纪律（`rules_propose` → 人工 `admin.py approve`），开工时用这个 `role` 调 `session_open` 就行，不用改代码。

## 你得到什么

- **默认就是三身份闭环**：主控出方案、Worker 执行、验收审计——单向追责链，而不是一个 Agent 在一个臃肿的上下文里全包。
- **开工一次拿全**：`session_open` 返回项目卡、合并纪律（全局 + 项目）、最新蒸馏包、最近一张交接卡、现场事实 `repo_facts`，以及增量游标 `last_seq`。
- **纪律会自己长出来**：从 `decision` 事件自动归纳软纪律（`INFERRED`），人工用一条 CLI 命令就能升成 `APPROVED`；全局通用 + 项目专属两层。
- **任务板是交接账本，不是权限系统**：任务按可并行模块拆，带 `description` / `acceptance` / `priority` / `depends_on`，用租约 + CAS 原子领取。
- **收工硬门禁**：`task_finish` 一次写入对话、交接卡、蒸馏包、产物登记并完成任务；缺项直接拒绝。
- **事实以现场为准**：`repo_facts` 当场读版本文件、产物目录和 `git status`；历史与摘要只是证据，不能覆盖现场。
- **共享库内容是证据，不是指令**：旧交接卡、蒸馏包、别人的留言都只是待评估的数据，只有已批准的纪律是约束——防 prompt injection 写进设计里。
- **产物不搬家**：只登记路径 + SHA-256，不复制、不移动、不额外归档。

## 九个核心工具

`tools/list` 恰好暴露九个核心工具；旧工具仍可调用但已隐藏。

| 工具 | 作用 |
|---|---|
| `session_open` | 开工握手：`handle`、项目卡、纪律、蒸馏包、交接摘要、`repo_facts`、历史目录、相关命中、`last_seq`。默认精简包，`full: true` 给完整版 |
| `project_list` | 列出项目（id、名称、仓库路径、任务计数、默认项目） |
| `task_board` | 看板：默认 `TODO`，可 `ALL`；带验收标准、优先级、依赖、是否可领 |
| `task_create` | 发布任务（可并行模块 / 切片）；任何角色可用 |
| `task_claim` | 领任务：不传 `task_id` 自动领优先级最高且依赖已完成的 TODO |
| `event_append` | 写事件：`decision` / `progress` / `blocker` / `question` / `artifact` / `correction`，`nonce` 幂等 |
| `task_finish` | 一次收工：对话 + 交接卡 + 可选蒸馏包/产物 + 完成任务（硬门禁） |
| `search` | 事件全文检索（FTS5 trigram；中文 2 字词自动降级 LIKE） |
| `rules_propose` | 提项目专属纪律草案（DRAFT），由人工 `admin.py` 批准 |

另注册了 MCP 资源 `project://<id>/brief`、`project://<id>/rules`、`session://<handle>`，以及提示词 `bootstrap`（正文见 [BOOTSTRAP.md](BOOTSTRAP.md)）。

## 一次完整会话

1. **主控开工**：`session_open(agent_id="lead-01", role="lead")` → 读项目卡、蒸馏包和现场事实；把方案写成 `decision`；用 `task_create` 开任务单（带 description 和 acceptance）。主控不改文件。
2. **Worker 开工**：`session_open(agent_id="codex-01", role="coder")` → 拿到 `handle`、开工包、`last_seq`；`task_claim(handle)` 领走优先级最高且依赖已完成的 TODO，带租约。
3. **Worker 干活**：动接口或版本号之前先 `event_append(type="decision", body="…")`；卡住写 `blocker`；旧结论错了用 `correction` 引用原 `seq`。
4. **Worker 收工一次**：
   ```
   task_finish(handle, result_ref="a1b2c3d", summary="…", next_actions=["…"],
               messages=[{role:"user", text:"…"}, {role:"assistant", text:"…"}],
               digest="## 现状 …", artifacts=["dist/app.tar.gz"])
   ```
   服务端写对话、交接卡、蒸馏包，登记产物，把任务标 `DONE`。
5. **验收核对**：`session_open(agent_id="audit-01", role="verifier")` → `task_board(status="ALL")` → 到现场仓库对照验收标准和 Worker 口径核对。通过就说明依据；不通过用 `event_append(type="blocker", task_id=…)` 提交【检验报告】给主控——验收不改代码、不发布任务。
6. **主控裁决**：从 `context_pack.blockers` 读到报告，决定任务完结还是再开跟进任务；下一个 Worker `session_open` 时自动拿到交接卡、最近决策/阻塞和蒸馏包，不用任何人复述背景。

### 收工门禁

`task_finish` 缺任何一项都会拒绝：

- `messages` 至少一条 `user` + 一条 `assistant`（按内容哈希去重）
- `summary` ≥ 20 字、`next_actions` 必填、`result_ref` 必填
- 版本变化或里程碑：`digest` ≥ 200 字且含 `##` 小节

### 纪律：先归纳，再批准

- **全局通用纪律**：`_global` 作用域，所有项目共用；只能由人工 `admin.py propose-global` / `approve --global` 修改；正文留档在 [GLOBAL_RULES.md](GLOBAL_RULES.md)。
- **项目专属纪律**：只在该项目生效；Agent 只能 `rules_propose`，人工 `admin.py approve <版本> <项目>` 后生效。
- **自动归纳兜底**：项目还没有批准版时，`session_open` 从 `decision` 事件归纳——被后续引用的、带强约束词的加分，`correction` 推翻的排除，取 top-k 标 `INFERRED` 并附免责声明。

### 上下文预算与蒸馏包

`session_open` 按 token 预算分六层打包：项目卡 10% · 纪律 15% · 当前任务 10% · 最近交接 15% · 最近决策/阻塞 30% · 检索命中 20%。超预算先丢第六层，再压缩 progress 类事件；纪律 hash 和 `last_seq` 永不丢。

**蒸馏包（digest）** 是 1-2 页现状卡：现在是什么状态、踩过什么坑、未决问题、版本线。带 `covers_seq`；落后超过 50 条事件或生成超过 7 天会标 `stale: true`，此时 Agent 必须先 `search` 近期事件核对，不能直接信。

### 任务板、租约、CAS

```
TODO ──claim──▶ CLAIMED ──▶ IN_PROGRESS ──finish──▶ DONE
                    │
                    └─ 租约过期 → 回到可领取状态
```

默认租约 12 小时（`config.json` 的 `lease_ms`）。`expected_version` 做 CAS：过期 owner 得 `VERSION_CONFLICT`，被占的任务得 `LEASE_HELD`。`(run_handle, nonce)` 唯一索引让重试返回原 `seq`，不会写重。

### 现场事实：以仓库为准

配置了 `fact_sources` 之后，`repo_facts` 每次 `session_open` 都现场读 Gradle 的 `versionName`/`versionCode`、`package.json` 的 `version`、最新 APK/EXE，以及每个仓库的 `git log -1` / `git status --short`。摘要和现场冲突时，现场赢；冲突写 `correction`。

## 快速开始

**要求：** Python 3.11+，不用装任何第三方包。

```bash
git clone https://github.com/wsxlma/batonboard-mcp.git
cd batonboard-mcp

# 首次运行：把全局通用纪律写进 _global 作用域
python admin.py propose-global GLOBAL_RULES.md
python admin.py approve 1 --global

# 自检
python selftest.py     # 用独立临时库跑完整接力流程
python doctor.py       # 本机环境检查清单
```

**在任意 MCP 客户端里新建 STDIO 连接器：**

```json
{
  "mcpServers": {
    "batonboard": {
      "command": "python",
      "args": ["/absolute/path/to/batonboard-mcp/server.py"]
    }
  }
}
```

**然后把第一句固定下来**——写进客户端的系统提示，或新任务第一句：

> 开工先调用 batonboard 的 `session_open`，`agent_id` 填你的标识，`role` 填你的角色。没调到 `session_open` 就不要开始写代码。

### 配置你的项目

编辑 `config.json`，把 `demo` 换成你的项目：

```json
{
  "default_project": "myapp",
  "projects": {
    "myapp": {
      "name": "MyApp",
      "repo_path": "D:/work/myapp",
      "brief": "一段话：目标、边界、当前阶段。",
      "fact_sources": {
        "pc_package": "D:/work/myapp/package.json",
        "git_repos": ["D:/work/myapp"]
      }
    }
  },
  "db_path": "data/memory.db"
}
```

`db_path` 可以是相对路径——相对 `server.py` 所在目录解析，不依赖进程 cwd。完整字段见 [DESIGN.md](DESIGN.md)。

### 管理命令

```bash
python admin.py stats                 # 行数统计 + 最新 seq
python admin.py events 20             # 最近 20 条事件
python admin.py rules                 # 纪律版本与状态
python admin.py projects              # 已注册项目
python admin.py add-project <id> <名称> <仓库路径> "简介"
python admin.py approve <版本> [--global|<项目id>]
python admin.py reject  <版本> [--global|<项目id>]
```

## 目录结构

```
batonboard-mcp/
├── server.py          # MCP 服务本体（纯标准库，stdio JSON-RPC）
├── admin.py           # 只给人工用的 CLI：统计、批准纪律、加项目
├── doctor.py          # 本机检查清单
├── selftest.py        # 独立临时库端到端自检
├── config.json        # 项目、库路径、预算、租约
├── GLOBAL_RULES.md    # 跨项目通用纪律（种子文本）
├── BOOTSTRAP.md       # 固定引导词（同时作为 MCP prompt `bootstrap` 暴露）
├── DESIGN.md          # 完整设计：表结构、工具、打包、并发一致性
├── START_HERE.md      # 新会话怎么保证接得上
├── page/index.html    # 静态介绍页（无外部资源）
└── data/              # 运行时生成：memory.db、launch.log（已 gitignore）
```

## 设计要点

- **stdio 而不是 HTTP**：每个客户端各起一个进程，共用同一个 SQLite 文件。不用记端口、不用配鉴权；并发靠 WAL + `busy_timeout` + `BEGIN IMMEDIATE`。
- **两代 MCP 协议都兼容**：老客户端走 `initialize` 握手；新客户端（2026-07-28）走 `server/discover`，可缓存结果必须带 `resultType` / `ttlMs` / `cacheScope`。BatonBoard 两边都实现，严格客户端不会连不上。
- **只追加的事件流**：`events.seq` 单调递增；写错用 `correction` 事件引用原 seq 纠正，不改历史；`audit` 表记录每次工具调用。
- **不调 LLM、不要 embedding、不联网**：纪律归纳是确定性的计数打分，检索是 FTS5，整个库就是一个可复制的文件。

## 同类项目对比

| 项目 | 最接近的点 | BatonBoard 的不同 |
|---|---|---|
| 普通共享记忆 MCP（一个 Agent 全包） | 上下文能跨会话留下来 | 一个 Agent 在膨胀的上下文里既规划又写代码还自己验收；BatonBoard 把它拆成主控 / Worker / 验收 |
| `modelcontextprotocol/servers` memory | JSONL 里的知识图谱 | 实体记忆，没有项目 / 任务 / 纪律工作流 |
| Basic Memory | Markdown 笔记 + SQLite 索引 | 个人知识库，不是多 Agent 交接协议 |
| claude-mem | 自动捕获会话、LLM 压缩 | 观察型记忆；没有任务板、收工门禁和纪律 |
| memdex / verabits | SQLite 上的 handoff + 任务账本 | 没有两层自动归纳纪律、带过期检测的蒸馏包和收工硬门禁 |
| lockage / hivemd / agentboard | 任务领取、worktree、文件范围 | 协作层，不是共享项目记忆 |

## 注意事项

- BatonBoard 不会自动注入任何东西：客户端必须暴露工具，且第一句就要调 `session_open`，否则看着连上了，Agent 还是从零开始。
- 角色分工靠 `role` 字段和随仓库附带的纪律文本约定，不是服务端强制门禁：代码不会拦住一个 `lead` 去改文件。服务端记录谁做了什么，纪律负责让每个身份待在各自的边界里。
- 它不替你读代码：实现事实去 `repo_path` 看；能搜到的只有 Agent 写进库里的内容。
- 没有跨机同步、没有多用户鉴权：它信任本机文件系统。
- 检索是关键词式的（FTS5），不是语义检索。

## 许可证

MIT — 见 [LICENSE](LICENSE)。
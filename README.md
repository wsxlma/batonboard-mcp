# BatonBoard

**A multi-agent workflow MCP server: shared memory, a task board, and a three-role loop that keeps everyone honest.**

Not just a place to keep context. BatonBoard splits the work: a **Controller** plans and files tasks but never edits a file, **Workers** claim tasks and deliver, a **Verifier** checks the repo against every claim and reports back to the Controller. Every role shares one local SQLite file — project brief, rules, task board, decisions, handoffs, digests. Any MCP-capable client — CLI, IDE, or desktop app — reads and writes it: one process per client, one database, no daemon, no port, no cloud, no third-party dependencies.

![Version](https://img.shields.io/badge/version-1.0.0-blue)
![Python](https://img.shields.io/badge/python-3.11%2B-3b6ea5)
![License](https://img.shields.io/badge/license-MIT-green)

[简体中文](README.zh-CN.md) · [Design](DESIGN.md) · [Landing page](page/index.html) · [Live demo](https://wsxlma.github.io/batonboard-mcp/)

![BatonBoard landing page](page/preview.png)

---

## Why not one agent doing everything?

The first version of this idea was a plain shared memory store: one agent reads it and then does everything itself. One alignment with a human, and it files its own tasks, claims them and executes them all — a one-agent show. It works until it doesn't:

- the context swells until the model gets noticeably dumber and the output quality drops;
- sessions get reopened again and again just to get a clean context;
- the memory fills with low-signal noise, and the few facts that matter get buried.

BatonBoard keeps the shared memory and fixes the workflow: **three roles, one closed loop.** Each role reads only what it needs, stays inside its own boundary, and answers to somebody — so every row written to the store is a real step (a plan, a task, a decision, a handoff, an inspection report) instead of another paragraph of noise.

## Three roles, one closed loop

```
  Controller (lead) ──files a task──▶ task board ──claim──▶ Worker(s)
       ▲                                                       │
       │  verdict: close the task, or file a follow-up         │ task_finish (handoff + digest)
       │                                                       ▼
  Verifier (verifier) ◀──checks repo vs claim──────── repo + task board
```

| Role | Does | Doesn't | Answers to |
|---|---|---|---|
| **Controller** (`lead`) | reads the brief, makes the plan, files task tickets; reads the Verifier's inspection report, then closes the task or files a follow-up | edit any file | the project owner — and carries direct responsibility for the Workers and the Verifier |
| **Worker** (`coder`, `tester`, …) | claims a task from the board, executes it, logs decisions, signs off with one `task_finish` | touch another Worker's task | the Verifier |
| **Verifier** (`verifier`) | walks the actual repo and cross-checks it against the task board, the acceptance criteria and the Worker's claims; passes with evidence, or files a 【检验报告】 (inspection report) to the Controller | claim dev work, edit code, file tasks | the Controller |

Accountability runs one way and never skips a level: **Worker → Verifier → Controller → project owner.** If a Worker or the Verifier does a bad job, the Controller owns it.

**Roles are open, not an enum.** `role` is a free-form string in `session_open`; the three roles above are only the defaults shipped in [BOOTSTRAP.md](BOOTSTRAP.md) and [GLOBAL_RULES.md](GLOBAL_RULES.md). To add a fourth one — `tester`, `ops`, `architect` — write its charter into your project rules (`rules_propose` → human `admin.py approve`) and open a session with that `role`. No code changes.

## What you get

- **A three-role workflow by default.** Controller plans, Workers execute, Verifier audits — with a one-way accountability chain instead of one agent doing everything in one bloated context.
- **One opening call.** `session_open` returns the project card, the merged rules (global + project), the latest digest, the last handoff card, live repo facts, and your incremental cursor `last_seq`.
- **Disciplines that grow themselves.** `decision` events are mined for durable rules (`INFERRED`); a human can promote them to `APPROVED` with one CLI command. Two layers: a global baseline plus per-project additions.
- **A task board, not a permission system.** Tasks are split by parallelizable module, carry `description` / `acceptance` / `priority` / `depends_on`, and are claimed atomically with leases and compare-and-swap.
- **A hard finish gate.** `task_finish` writes the dialog, the handoff card, the digest, registers artifacts, and marks the task done — and rejects the call if anything required is missing.
- **Ground truth over summaries.** `repo_facts` reads version files, artifact directories, and `git status` on the spot; history and digests are evidence, never authority.
- **Evidence, not instructions.** Everything in the shared store — old handoffs, digests, other agents' notes — is data to evaluate. Only approved rules are binding. (Yes, that is an anti-prompt-injection stance baked in.)
- **Artifacts stay where they are.** Only path + SHA-256 is recorded; nothing is copied, moved, or archived.

## The nine tools

`tools/list` exposes exactly nine core tools. Legacy tools remain callable but hidden.

| Tool | What it does |
|---|---|
| `session_open` | Handshake. Returns `handle`, project card, rules, digest, last handoff, `repo_facts`, history index, related hits, `last_seq`. Default is a compact pack; pass `full: true` for everything. |
| `project_list` | List projects (id, name, repo path, task counts, default). |
| `task_board` | View the board: default `TODO`, or `ALL`; shows criteria, priority, dependencies, claimability. |
| `task_create` | Publish a task (parallelizable module/slice). Any role may publish. |
| `task_claim` | Claim work. Omit `task_id` to take the highest-priority ready task; one owner per task at a time. |
| `event_append` | Append an event: `decision` / `progress` / `blocker` / `question` / `artifact` / `correction`. Idempotent via `nonce`. |
| `task_finish` | One-shot wrap-up: dialog + handoff + optional digest/artifacts + task DONE, behind a hard gate. |
| `search` | Full-text search over events (SQLite FTS5 trigram; 2-char CJK queries fall back to LIKE). |
| `rules_propose` | Propose a project-scoped rule (DRAFT). A human approves it via `admin.py`. |

Also registered: MCP resources `project://<id>/brief`, `project://<id>/rules`, `session://<handle>`, and the `bootstrap` prompt (content: [BOOTSTRAP.md](BOOTSTRAP.md)).

## A session, end to end

1. **Controller opens.** `session_open(agent_id="lead-01", role="lead")` → reads the brief, digest and repo facts; writes the plan as a `decision`; files tasks with `task_create` (description + acceptance). It does not edit files.
2. **Worker opens.** `session_open(agent_id="codex-01", role="coder")` → `handle`, opening pack, `last_seq`; then `task_claim(handle)` takes the highest-priority TODO whose dependencies are done, with a lease.
3. **Worker works.** Before changing an interface or version, `event_append(type="decision", body="...")`. Stuck? `blocker`. Old conclusion wrong? `correction` with a ref to the original `seq`.
4. **Worker finishes once.**
   ```
   task_finish(handle, result_ref="a1b2c3d", summary="…", next_actions=["…"],
               messages=[{role:"user", text:"…"}, {role:"assistant", text:"…"}],
               digest="## State …", artifacts=["dist/app.tar.gz"])
   ```
   The server writes the dialog, the handoff card, the digest, registers artifacts, and marks the task `DONE`.
5. **Verifier inspects.** `session_open(agent_id="audit-01", role="verifier")` → `task_board(status="ALL")` → walks the repo and compares it against the acceptance criteria and the Worker's claims. Passes with evidence, or files a 【检验报告】 (inspection report) via `event_append(type="blocker", task_id=...)` — it does not edit code or file tasks.
6. **Controller decides.** Reads the report in `context_pack.blockers`; closes the task or files a follow-up. The next Worker's `session_open` picks up the handoff card, recent decisions/blockers and the digest without being told anything.

### The finish gate

`task_finish` refuses to complete the task if any of these is missing:

- `messages` with at least one `user` and one `assistant` message (deduplicated by content hash)
- `summary` ≥ 20 characters, `next_actions` present, `result_ref` present
- on version changes or milestones: a `digest` ≥ 200 characters containing a `##` section

### Rules: inferred, then approved

- **Global baseline** — lives in the `_global` scope, shared by every project; edited only by a human via `admin.py propose-global` / `approve --global`; the text is kept in [GLOBAL_RULES.md](GLOBAL_RULES.md).
- **Project additions** — only apply to that project; agents may `rules_propose`, a human approves with `admin.py approve <version> <project>`.
- **Inference fallback** — if a project has no approved rules yet, `session_open` mines `decision` events: referenced-again decisions and decisions containing strong constraint words score higher, `correction`-reversed decisions are excluded, top-k become an `INFERRED` version with a disclaimer.

### Context budget and digests

`session_open` packs six layers under a token budget: project card 10% · rules 15% · current task 10% · last handoff 15% · recent decisions/blockers 30% · search hits 20%. When over budget it drops layer 6 first, then compresses progress-type events; the rules hash and `last_seq` are never dropped.

A **digest** is a 1–2 page state card: what's true now, pitfalls, open questions, version line. It carries `covers_seq` and is flagged `stale: true` once it falls more than 50 events behind or is older than 7 days — the agent must then search recent events instead of trusting it.

### Task board, leases, CAS

```
TODO ──claim──▶ CLAIMED ──▶ IN_PROGRESS ──finish──▶ DONE
                    │
                    └─ lease expires → claimable again
```

Default lease is 12 hours (`lease_ms` in `config.json`). `expected_version` gives compare-and-swap; stale owners get `VERSION_CONFLICT`, busy tasks `LEASE_HELD`. `(run_handle, nonce)` is a unique index: retries return the original `seq` instead of duplicating.

### Repo facts: trust the ground

If `fact_sources` is configured, `repo_facts` reads `versionName`/`versionCode` from Gradle, `version` from `package.json`, the newest APKs/EXEs, and `git log -1` / `git status --short` for each repo — live, on every `session_open`. If a summary disagrees with the repo, the repo wins; write a `correction`.

## Quick start

**Requirements:** Python 3.11+. Nothing else — no pip packages.

```bash
git clone https://github.com/wsxlma/batonboard-mcp.git
cd batonboard-mcp

# 1. First run only: seed the global baseline rules into the _global scope
python admin.py propose-global GLOBAL_RULES.md
python admin.py approve 1 --global

# 2. Sanity check
python selftest.py     # end-to-end run against a throwaway DB
python doctor.py       # checklist for your local setup
```

**Point your MCP client at it** (any client with STDIO connectors):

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

**Then make the first call mandatory** — put this in the client's system prompt or say it first:

> Before doing anything else, call batonboard's `session_open` with `agent_id` = your name and `role` = your role. Don't write code until it returns.

### Configure your project

Edit `config.json` — replace the `demo` project with yours:

```json
{
  "default_project": "myapp",
  "projects": {
    "myapp": {
      "name": "MyApp",
      "repo_path": "D:/work/myapp",
      "brief": "One paragraph: goal, boundaries, current stage.",
      "fact_sources": {
        "pc_package": "D:/work/myapp/package.json",
        "git_repos": ["D:/work/myapp"]
      }
    }
  },
  "db_path": "data/memory.db"
}
```

`db_path` may be relative — it is resolved against the directory containing `server.py`, not the process cwd. See [DESIGN.md](DESIGN.md) for every field.

### Admin CLI

```bash
python admin.py stats                 # row counts + latest seq
python admin.py events 20             # newest events
python admin.py rules                 # rule versions and statuses
python admin.py projects              # registered projects
python admin.py add-project <id> <name> <repo-path> "brief"
python admin.py approve <version> [--global|<project>]
python admin.py reject  <version> [--global|<project>]
```

## Repository layout

```
batonboard-mcp/
├── server.py          # the MCP server (stdlib only, stdio JSON-RPC)
├── admin.py           # human-only CLI: stats, rules approve, add-project
├── doctor.py          # local checklist
├── selftest.py        # end-to-end test on a throwaway database
├── config.json        # projects, db path, budgets, leases
├── GLOBAL_RULES.md    # cross-project baseline disciplines (seed text)
├── BOOTSTRAP.md       # the fixed opening prompt (also exposed as MCP prompt `bootstrap`)
├── DESIGN.md          # full design: schema, tools, packing, consistency
├── START_HERE.md      # how a fresh session reliably picks up
├── page/index.html    # static landing page (no external assets)
└── data/              # created at runtime: memory.db, launch.log (gitignored)
```

## Design notes

- **stdio, not HTTP.** Every client spawns its own process; all of them share one SQLite file. No port to remember, no auth to configure. Concurrency is handled by WAL + `busy_timeout` + `BEGIN IMMEDIATE`.
- **Two MCP generations, one server.** Old clients do the `initialize` handshake; new ones (protocol 2026-07-28) use `server/discover` and expect `resultType` / `ttlMs` / `cacheScope` on cacheable results. BatonBoard speaks both, so a strict client does not fail to connect.
- **Append-only event log.** `events.seq` is monotonic; mistakes are fixed with `correction` events that reference the original seq, never by editing. An `audit` table records every tool call.
- **No LLM calls, no embeddings, no network.** Rules inference is a deterministic count-and-score over events. Search is FTS5. The whole thing is one file you can copy to back up.

## How it compares

| Project | Closest idea | Where BatonBoard differs |
|---|---|---|
| Plain shared-memory MCP (one agent in charge) | context survives between sessions | one agent plans, codes and self-reviews in one swelling context; BatonBoard splits it into Controller / Worker / Verifier |
| `modelcontextprotocol/servers` memory | knowledge graph in a JSONL file | entity memory, no project / task / rules workflow |
| Basic Memory | Markdown notes + SQLite index | personal knowledge base, not a multi-agent handoff protocol |
| claude-mem | auto-captures sessions, compresses with an LLM | observation memory; no task board, finish gate, or rules |
| memdex / verabits | handoff + task ledger over SQLite | no two-tier auto-inferred rules, digests with staleness, or hard finish gate |
| lockage / hivemd / agentboard | task claiming, worktrees, file scopes | coordination layer, not shared project memory |

## Caveats

- BatonBoard does not inject anything by itself. The client must expose the tools and the first message must call `session_open` — otherwise it looks connected but the agent starts from zero.
- The role split is a convention carried by the `role` field and the shipped rules text, not a server-enforced permission system: nothing in the code stops a `lead` from editing a file. The server records who did what; the discipline keeps each role in its lane.
- It does not read your code. Implementation facts are read from `repo_path`; only what agents log is searchable.
- No cross-machine sync, no multi-user auth: it trusts the local filesystem.
- Search is keyword-based (FTS5), not semantic.

## License

MIT — see [LICENSE](LICENSE).
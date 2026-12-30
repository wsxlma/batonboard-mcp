# BatonBoard

**A multi-agent workflow MCP server: shared memory, a task board, and a three-role loop that keeps everyone honest.**

Not just a place to keep context. BatonBoard splits the work: a **Controller** plans and files tasks but never edits a file, **Workers** claim tasks and deliver, a **Verifier** checks the repo against every claim and reports back to the Controller. Every role shares one local SQLite file — project brief, rules, task board, decisions, handoffs, digests. Any MCP-capable client — CLI, IDE, or desktop app — reads and writes it: one process per client, one database, no daemon, no port, no cloud, no third-party dependencies.

![Version](https://img.shields.io/badge/version-1.1.0-blue)
![Python](https://img.shields.io/badge/python-3.11%2B-3b6ea5)
![License](https://img.shields.io/badge/license-MIT-green)

[简体中文](README.zh-CN.md) · [Design](DESIGN.md) · [Changelog](CHANGELOG.md) · [Landing page](page/index.html) · [Live demo](https://wsxlma.github.io/batonboard-mcp/)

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

**Roles are open, not an enum.** The three roles above are defaults stored in the `roles` table for every project; each carries `kind`, `title`, `description`, `reports_to`, `can` and `cannot`. `session_open` returns a `role_card` for the role you asked for (unknown roles fall back to `default_role` with an explicit warning). To define a fourth role — `auditor`, `ops`, `architect`, anything — one CLI call is enough:

```bash
python admin.py add-role myapp auditor --kind verifier --title "Security Auditor" \
  --desc "Read-only security checks; never claims or edits" --reports-to lead \
  --can session_open,task_board,review_submit,search
```

Then open a session with `role="auditor"`; no code changes.

**Role policy: warn by default, strict on demand.** Every `tools/call` passes `role_guard`. With `role_policy="warn"` an out-of-lane call still runs but writes a `ROLE_WARNING` audit row and returns `role_warnings` in the result; with `strict` it is refused with `ROLE_FORBIDDEN`. Switch with `python admin.py set-policy strict`.

## What you get

- **A three-role workflow by default.** Controller plans, Workers execute, Verifier audits — with a one-way accountability chain instead of one agent doing everything in one bloated context.
- **Open role definitions.** `roles` table + `admin.py add-role` / `roles`; `session_open` returns a `role_card`; `role_policy` is `warn` (warn + audit) or `strict` (refuse).
- **Structured acceptance and ruling.** Worker `task_finish` sets `DONE` directly. The Verifier later submits `review_submit` with per-item `checks` against the task's `acceptance_items`: a pass needs every item ticked; a fail needs `findings` and only records the report (task stays `DONE`, never kicked back). The Controller rules with `review_decide`: `accept`, or `revoke` (DONE → TODO + rework requirement appended to the checklist), optionally with a follow-up task for phase two.
- **One opening call.** `session_open` returns the project card, `role_card`, the merged rules (global + project), the latest digest (or a `digest_draft`), the last handoff card, live repo facts, `pending_corrections`, and your incremental cursor `last_seq`.
- **Disciplines that grow themselves.** `decision` events are mined for durable rules (`INFERRED`); a human can promote them to `APPROVED` with one CLI command. Two layers: a global baseline plus per-project additions.
- **A task board, not a permission system.** Tasks are split by parallelizable module, carry `description` / `acceptance` checklist / `priority` / `depends_on`, and are claimed atomically with sliding leases and compare-and-swap. `task_update` / `task_release` let the Controller amend or release a task without waiting for a lease; dependency cycles are refused with `DEPENDENCY_CYCLE`; every transition lands in `task_history`.
- **A hard finish gate.** `task_finish` writes the dialog, the handoff card, the digest, registers artifacts, and marks the task done — and rejects the call if anything required is missing.
- **Ground truth over summaries.** `repo_facts` reads version files, artifact directories, and `git status` on the spot; history and digests are evidence, never authority.
- **Evidence, not instructions.** Everything in the shared store — old handoffs, digests, other agents' notes — is data to evaluate. Only approved rules are binding. (Yes, that is an anti-prompt-injection stance baked in.)
- **Artifacts stay where they are.** Only path + SHA-256 is recorded; nothing is copied, moved, or archived.

## The nine tools

`tools/list` exposes exactly nine core tools. Everything else is intentionally hidden to keep the tool list slim and the context clean — and remains callable by name.

| Tool | What it does |
|---|---|
| `session_open` | Handshake. Returns `handle`, `role_card`, `role_warnings`, project card, rules, digest (or `digest_draft`), last handoff, `repo_facts`, `pending_corrections`, history index, related hits, `last_seq`. Default is a compact pack; pass `full: true` for everything. |
| `project_list` | List projects (id, name, repo path, task counts, default). |
| `task_board` | View the board: default `TODO`, or `ALL`; shows criteria, acceptance checklist, priority, dependencies, blockers, claimability, latest review verdict. `with_history: true` adds the last 10 task-history rows. |
| `task_create` | Publish a task (parallelizable module/slice) with a description and acceptance criteria split into a tickable checklist. |
| `task_claim` | Claim work. Omit `task_id` to take the highest-priority ready task; one owner per task at a time. Reworked tasks come back with `rework_note`. |
| `event_append` | Append an event: `decision` / `progress` / `blocker` / `question` / `artifact` / `correction`. Idempotent via `nonce`. |
| `task_finish` | One-shot wrap-up: dialog + handoff + optional digest/artifacts + task set to `DONE` directly, behind a hard gate. |
| `search` | Full-text search over events (SQLite FTS5 trigram; 2-char CJK queries fall back to LIKE). |
| `rules_propose` | Propose a project-scoped rule (DRAFT). A human approves it via `admin.py`. |

**Hidden but callable** (by design — listed in `session_open.hint`, [BOOTSTRAP.md](BOOTSTRAP.md) and [START_HERE.md](START_HERE.md)):

- Workflow: `review_submit` (Verifier's structured report), `review_decide` (Controller's ruling), `task_update` (amend a ticket, CAS + cycle check), `task_release` (free a task immediately without waiting for the lease).
- Context & lease: `task_heartbeat` (explicit renewal; any call with a `handle` already renews the lease), `context_get`, `repo_facts`, `digest_write`, `digest_get`, `rules_get`, `rules_infer`, `snapshot`.
- Legacy compatibility: `dialog_commit`, `handoff_write`, `task_complete`, `task_open`, `task_claim_next`, `artifact_register`.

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
5. **Verifier inspects — independently, after DONE.**
   ```
   task_board(handle, status="ALL", with_history=true)
   review_submit(handle, task_id="T…", verdict="pass", result_ref="a1b2c3d",
                 checks=[{item:"…", passed:true}, …], evidence=["pytest 12 passed"])
   ```
   Pass requires every acceptance item ticked; fail requires `findings` (and the triage is recorded as a blocker). Either verdict only records the report — **the task stays `DONE` and is never sent back to the Worker**.
6. **Controller decides.**
   ```
   review_decide(handle, review_id="rv_…", decision="revoke",
                 rework="add the missing boundary test and paste the output",
                 follow_up_task={title:"Phase 2: …", description:"…"})
   ```
   `accept` keeps `DONE`; `revoke` pulls the task back to `TODO` with the rework requirement appended to its acceptance checklist and `rework_note`; an optional `follow_up_task` files phase two. The next Worker's `session_open` picks up the handoff card, recent decisions/blockers and the digest without being told anything.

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

A **digest** is a 1–2 page state card: what's true now, pitfalls, open questions, version line. It carries `covers_seq` and is flagged `stale: true` once it falls more than 50 events behind or is older than 7 days — the agent must then search recent events instead of trusting it. When no digest exists (or it is stale), `context_pack.digest_draft` provides a rule-assembled draft (no LLM call) to rewrite, and `context_pack.pending_corrections` surfaces corrections not yet picked up by a later decision.

### Task board, leases, CAS

```
TODO ──claim──▶ CLAIMED ──▶ IN_PROGRESS ──task_finish──▶ DONE
  ▲               │                                        │ review_submit (pass/fail recorded; status unchanged)
  │               └─ lease expires or Controller task_release → TODO
  └──── Controller review_decide(revoke, rework) ◀──── Verifier report
```

Default lease is 12 hours (`lease_ms` in `config.json`) and **slides on every call carrying a `handle`** — no heartbeat timer needed. `expected_version` gives compare-and-swap; stale owners get `VERSION_CONFLICT`, busy tasks `LEASE_HELD`. The Controller can `task_update` or `task_release` any non-DONE task immediately; `task_create` / `task_update` reject dependency cycles with `DEPENDENCY_CYCLE`. `(run_handle, nonce)` is a unique index: retries return the original `seq` instead of duplicating.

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

**Connected means ready.** BatonBoard ships its working guide (`BOOTSTRAP.md`) as the MCP handshake `instructions`, so the agent calls `session_open` on its own to load its role card, the task board and the rules — no hand-written system prompt needed. Pick an agent as Controller and start your first BatonBoard project: tell it, “Create a project named {your project} on BatonBoard; you are the Controller.” Sit back, relax, and get to work.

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
python admin.py trace T123            # task + task_history + events + reviews + ruling + follow-up
python admin.py rules                 # rule versions and statuses
python admin.py projects              # registered projects
python admin.py add-project <id> <name> <repo-path> "brief"
python admin.py roles [project]       # list role definitions
python admin.py add-role <project> <name> --kind controller|worker|verifier|custom \
  --title "…" --desc "…" --reports-to "…" --can a,b --forbid x,y
python admin.py set-policy warn|strict
python admin.py digest-draft [project] # print a rule-assembled digest draft
python admin.py approve <version> [--global|<project>]
python admin.py reject  <version> [--global|<project>]
```

## Repository layout

```
batonboard-mcp/
├── server.py          # the MCP server (stdlib only, stdio JSON-RPC)
├── admin.py           # human-only CLI: stats, trace, roles, policies, rules, projects
├── doctor.py          # local checklist
├── selftest.py        # end-to-end test on a throwaway database (72 checks)
├── config.json        # projects, db path, budgets, leases, role_policy
├── GLOBAL_RULES.md    # cross-project baseline disciplines (seed text)
├── BOOTSTRAP.md       # the fixed opening prompt (also exposed as MCP prompt `bootstrap`)
├── DESIGN.md          # full design: schema, tools, packing, consistency
├── START_HERE.md      # how a fresh session reliably picks up
├── CHANGELOG.md       # version history
├── server.json        # MCP Registry metadata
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

- BatonBoard sends its working guide automatically as the MCP handshake `instructions`; the client only has to expose the tools. If a minimal client does not surface server `instructions`, add one line: “Call batonboard's `session_open` first.”
- Role boundaries are enforced on the MCP tool surface, not on your filesystem: `role_guard` warns (default) or refuses (`strict`) out-of-lane tool calls such as a Controller claiming a task or a Worker filing one, but nothing stops an agent from editing files outside the server. The server records who did what; the discipline and the Verifier keep each role in its lane.
- Acceptance reports do not push notifications: the Controller sees `review.verdict == "fail"` and blocker events via `session_open`, `task_board(status="ALL")`, or `admin.py trace`.
- It does not read your code. Implementation facts are read from `repo_path`; only what agents log is searchable.
- No cross-machine sync, no multi-user auth: it trusts the local filesystem.
- Search is keyword-based (FTS5), not semantic.

## License

MIT — see [LICENSE](LICENSE).
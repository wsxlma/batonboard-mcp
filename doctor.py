#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""开工自检：确认服务本体、项目配置、工具、纪律、任务板与检索都就位。

用法：python doctor.py
全部 PASS 再开工；FAIL 项按提示修。首次使用新库时，纪律相关项可能先是 WARN，
按提示跑一次 admin.py 把 GLOBAL_RULES.md 写进 _global 即可。
"""

from __future__ import annotations

import sys
from pathlib import Path

import server

ROOT = Path(__file__).resolve().parent
ok = 0
warn = 0
fail = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global ok, warn, fail
    if condition:
        ok += 1
        print(f"PASS  {name}")
    else:
        fail += 1
        print(f"FAIL  {name}  {detail}")


def note(name: str, detail: str) -> None:
    global warn
    warn += 1
    print(f"WARN  {name}  {detail}")


def main() -> None:
    print(f"=== {server.SERVER_NAME} {server.SERVER_VERSION} 开工自检 ===\n")

    pid = server.default_project_id()
    pdef = server.project_def(pid)
    check("默认项目已配置", bool(pdef.get("name")), f"default_project={pid} 不在 config.json 的 projects 里")
    check("BOOTSTRAP 存在", (ROOT / "BOOTSTRAP.md").exists())

    visible = [n for n, spec in server.TOOLS.items() if not spec.get("hidden")]
    check(
        "核心工具已注册（对外 9 个）",
        all(k in visible for k in ("session_open", "task_claim", "task_finish")) and len(visible) == 9,
        f"visible={sorted(visible)}",
    )
    check("任务板工具已注册", all(k in server.TOOLS for k in ("task_create", "task_board", "task_claim")))
    check(
        "身份/验收工具已注册（隐藏可调用）",
        all(
            server.TOOLS.get(k, {}).get("hidden") and callable(server.TOOLS.get(k, {}).get("handler"))
            for k in ("task_update", "task_release", "review_submit", "review_decide")
        ),
    )
    check("多项目工具已注册", "project_list" in server.TOOLS)
    check(
        "角色策略配置合法",
        server.CFG.get("role_policy", "warn") in ("warn", "strict"),
        f"role_policy={server.CFG.get('role_policy')}",
    )

    conn = server.connect()
    projects = [r["id"] for r in conn.execute("SELECT id FROM projects ORDER BY id")]
    check("默认项目已注册", pid in projects, f"default={pid} projects={projects}")
    check("通用纪律作用域已初始化", server.GLOBAL_SCOPE in projects, str(projects))

    tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    check("roles / reviews / task_history 表已就位", {"roles", "reviews", "task_history"} <= tables, str(sorted(tables)))
    roles = server.list_roles(conn, pid)
    check(
        "默认三身份已初始化（主控 / Worker / 验收）",
        {"lead", "coder", "verifier"} <= {r["name"] for r in roles},
        str([r["name"] for r in roles]),
    )
    print(f"       role_policy={server.role_policy(pid)}  default_role={server.CFG.get('default_role', 'coder')}  roles={len(roles)}")

    rules = server.effective_rules(conn, pid)
    global_seg = rules.get("global") or {}
    project_seg = rules.get("project") or {}
    if global_seg:
        check("已写入全局通用纪律", True)
    else:
        note("全局通用纪律尚未写入", "python admin.py propose-global GLOBAL_RULES.md 然后 python admin.py approve 1 --global")
    if rules.get("source") == "approved":
        check("纪律为人工批准版", True)
    else:
        note("当前只有自动归纳的软纪律", "建议先批准 GLOBAL_RULES.md 作为跨项目基线")
    if global_seg and project_seg:
        check("纪律为全局通用 + 项目专属两层", rules.get("scope") == "global+project", str(rules.get("scope")))
    else:
        note("项目专属纪律", "尚无；可由 Agent 用 rules_propose 提案，人工 admin.py approve 后生效")

    events = conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
    tasks = conn.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"]
    artifacts = conn.execute("SELECT COUNT(*) AS n FROM artifacts").fetchone()["n"]
    latest = conn.execute("SELECT MAX(seq) AS s FROM events").fetchone()["s"]
    print(f"       events={events}  tasks={tasks}  artifacts={artifacts}  latest_seq={latest}")

    digest = server.tool_digest_get(conn, {}).get("digest")
    if digest:
        check("项目蒸馏包存在", True)
        print(f"       covers_seq={digest['covers_seq']} stale={digest['stale']} gap={digest['gap']}")
    else:
        note("项目蒸馏包", "尚无；第一轮收工后用 digest_write（或 task_finish 的 digest 参数）写一份 1-2 页现状卡")

    index = server.history_index()
    if index:
        check("历史目录可读", True, "")
        for item in index[:8]:
            print(f"       - {item['filename']}｜{item['platform']}｜{item['stage']}")
    else:
        note("历史目录", "未配置 history_manifest（可选）")

    facts = server.collect_repo_facts()
    if facts.get("configured"):
        check("仓库现场事实可读", not facts.get("errors"), str(facts.get("errors"))[:160])
    else:
        note("fact_sources", "未配置（可选）：在 config.json 里填事实来源，repo_facts 才能读版本与 git 状态")

    opened = server.tool_session_open(conn, {"agent_id": "doctor", "role": "ops", "budget_tokens": 3000})
    pack = opened.get("context_pack", {})
    check("session_open 返回项目卡", opened.get("project", {}).get("id") == pid)
    check("session_open 返回身份卡 role_card", opened.get("role_card", {}).get("kind") == "controller", str(opened.get("role_card"))[:160])
    check("session_open 返回纪律", isinstance(opened.get("rules", {}).get("content"), str))
    check("session_open 返回 last_seq 游标", isinstance(opened.get("last_seq"), int))

    hits = server.tool_search(conn, {"query": "decision", "top_k": 3}).get("hits", [])
    if events:
        check("全文检索可用", isinstance(hits, list))
    else:
        note("全文检索", "库还是空的；写入事件后即可检索")

    print(f"\n结果: {ok} 通过, {warn} 提醒, {fail} 失败")
    if fail:
        print("有失败项，先别开工，按上面 FAIL 修。")
        sys.exit(1)
    print("可以做开工前检查：让 Agent 第一句就调 session_open。")


if __name__ == "__main__":
    main()

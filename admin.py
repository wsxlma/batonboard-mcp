#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地管理脚本：查看状态、批准 Agent 提交的纪律提案。不暴露给 Agent 工具。"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

from server import (
    CONFIG_PATH,
    GLOBAL_SCOPE,
    ToolError,
    build_digest_draft,
    collect_repo_facts,
    connect,
    list_roles,
    parse_refs,
    upsert_role,
)

CONFIG_FILE = Path(os.environ.get("AGENT_MEMORY_CONFIG", str(CONFIG_PATH)))


def _flag(name: str, default: str | None = None) -> str | None:
    args = sys.argv
    if name in args:
        idx = args.index(name)
        if idx + 1 < len(args) and not args[idx + 1].startswith("--"):
            return args[idx + 1]
        return ""
    return default


def _pos_args() -> list[str]:
    out: list[str] = []
    skip = False
    for a in sys.argv[2:]:
        if skip:
            skip = False
            continue
        if a.startswith("--"):
            skip = True
            continue
        out.append(a)
    return out


def _project_arg(conn, explicit: str | None = None) -> str:
    if explicit:
        return explicit
    import server
    pid = str(server.default_project_id())
    if conn.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone():
        return pid
    row = conn.execute("SELECT id FROM projects WHERE archived=0 ORDER BY id LIMIT 1").fetchone()
    if not row:
        raise SystemExit("没有可用项目；先 python admin.py add-project ...")
    return row["id"]


def main() -> None:
    conn = connect()
    command = sys.argv[1] if len(sys.argv) > 1 else "stats"

    if command == "stats":
        for table in ("events", "tasks", "rules", "artifacts", "agent_runs", "roles", "reviews", "task_history"):
            count = conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
            print(f"{table:12s} {count}")
        seq = conn.execute("SELECT MAX(seq) AS s FROM events").fetchone()["s"]
        print(f"latest_seq   {seq or 0}")

    elif command == "events":
        limit = int(sys.argv[2]) if len(sys.argv) > 2 else 20
        rows = conn.execute(
            "SELECT seq,type,actor,task_id,substr(body,1,100) AS preview FROM events ORDER BY seq DESC LIMIT ?",
            (limit,),
        ).fetchall()
        for row in rows:
            print(f"[{row['seq']}] {row['type']:14s} {row['actor']:16s} {row['preview']}")

    elif command == "rules":
        if "--global" in sys.argv:
            rows = conn.execute(
                "SELECT project_id,version,status,substr(content,1,140) AS preview FROM rules "
                "WHERE project_id=? ORDER BY version DESC LIMIT 10",
                (GLOBAL_SCOPE,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT project_id,version,status,substr(content,1,140) AS preview FROM rules "
                "ORDER BY project_id, version DESC LIMIT 20"
            ).fetchall()
        for row in rows:
            scope = "GLOBAL" if row["project_id"] == GLOBAL_SCOPE else str(row["project_id"])
            print(f"[{scope:8s}] v{row['version']} {row['status']:10s} {row['preview'].splitlines()[0] if row['preview'] else ''}")

    elif command == "approve":
        pos = [a for a in sys.argv[2:] if not a.startswith("--")]
        if not pos:
            print("用法: python admin.py approve <版本号> [--global | 项目id]")
            return
        version = int(pos[0])
        scope = GLOBAL_SCOPE if "--global" in sys.argv else (pos[1] if len(pos) > 1 else None)
        if scope:
            row = conn.execute(
                "SELECT * FROM rules WHERE version=? AND project_id=? AND status='DRAFT'", (version, scope)
            ).fetchone()
            if not row:
                print(f"没有找到待批准的 DRAFT v{version}（作用域 {scope}）")
                return
        else:
            rows = conn.execute(
                "SELECT * FROM rules WHERE version=? AND status='DRAFT' ORDER BY project_id", (version,)
            ).fetchall()
            if len(rows) > 1:
                scopes = ", ".join(("--global" if r["project_id"] == GLOBAL_SCOPE else r["project_id"]) for r in rows)
                print(f"有多个作用域都是 v{version} 的 DRAFT：{scopes}。请加 --global 或项目 id。")
                return
            if not rows:
                print(f"没有找到待批准的 DRAFT 版本 v{version}")
                return
            row = rows[0]
        conn.execute(
            "UPDATE rules SET status='SUPERSEDED' WHERE project_id=? AND status='APPROVED'",
            (row["project_id"],),
        )
        conn.execute(
            "UPDATE rules SET status='APPROVED',approved_by=?,approved_at=? WHERE project_id=? AND version=?",
            ("human", time.time(), row["project_id"], version),
        )
        scope_name = "全局通用纪律" if row["project_id"] == GLOBAL_SCOPE else f"项目 {row['project_id']} 专属纪律"
        print(f"已批准{scope_name} v{version}，Agent 下次 session_open 会读到它。")

    elif command == "reject":
        pos = [a for a in sys.argv[2:] if not a.startswith("--")]
        if not pos:
            print("用法: python admin.py reject <版本号> [--global | 项目id]")
            return
        version = int(pos[0])
        scope = GLOBAL_SCOPE if "--global" in sys.argv else (pos[1] if len(pos) > 1 else None)
        if scope:
            conn.execute(
                "UPDATE rules SET status='SUPERSEDED' WHERE version=? AND project_id=? AND status='DRAFT'",
                (version, scope),
            )
        else:
            conn.execute(
                "UPDATE rules SET status='SUPERSEDED' WHERE version=? AND status='DRAFT'", (version,)
            )
        print(f"已拒绝 v{version}")

    elif command == "propose-global":
        if len(sys.argv) < 3:
            print('用法: python admin.py propose-global <纪律文件.md> ["理由"]')
            return
        src = Path(sys.argv[2])
        if not src.exists():
            print(f"文件不存在: {src}")
            return
        content = src.read_text(encoding="utf-8").strip()
        if len(content) < 200:
            print("内容过短（至少 200 字），不像一份完整纪律。")
            return
        reason = sys.argv[3] if len(sys.argv) > 3 else ""
        v = conn.execute(
            "SELECT COALESCE(MAX(version),0)+1 AS v FROM rules WHERE project_id=?", (GLOBAL_SCOPE,)
        ).fetchone()["v"]
        h = "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()
        conn.execute(
            "INSERT INTO rules(project_id,version,content,content_hash,status,proposed_by,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (GLOBAL_SCOPE, int(v), content, h, "DRAFT", "human", time.time()),
        )
        print(f"已写入全局通用纪律提案 v{v}（DRAFT）" + (f"，理由：{reason}" if reason else ""))
        print(f"批准：python admin.py approve {v} --global")

    elif command == "projects":
        for row in conn.execute("SELECT id,name,repo_path FROM projects WHERE archived=0 ORDER BY id"):
            mark = "*" if row["id"] == __import__("server").default_project_id() else " "
            print(f"{mark} {row['id']:16s} {row['name']:20s} {row['repo_path']}")

    elif command == "add-project":
        if len(sys.argv) < 5:
            print('用法: python admin.py add-project <id> <名称> <仓库路径> ["简介"]')
            return
        pid, name, repo_path = sys.argv[2], sys.argv[3], sys.argv[4]
        brief = sys.argv[5] if len(sys.argv) > 5 else ""
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        cfg.setdefault("projects", {})[pid] = {
            "name": name,
            "repo_path": repo_path,
            "brief": brief,
            "fact_sources": {},
        }
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        conn.execute(
            "INSERT INTO projects(id,name,repo_path,brief,created_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, repo_path=excluded.repo_path, brief=excluded.brief",
            (pid, name, repo_path, brief, __import__("time").time()),
        )
        print(f"已添加项目 {pid}（{name}）-> {repo_path}")
        print("新项目默认无 fact_sources；需要读版本/git 请在 config.json 里补。")
        print("所有 MCP 连接器重启后生效；之后让 lead 用 project=" + pid + " 开工。")

    elif command == "trace":
        pos = _pos_args()
        if not pos:
            print("用法: python admin.py trace <task_id> [project]")
            return
        task_id = pos[0]
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            print(f"任务不存在: {task_id}")
            return
        project = row["project_id"]
        print(f"任务 {row['id']}  [{row['status']}]  v{row['version']}  priority={row['priority']}  owner={row['owner']}")
        print(f"标题: {row['title']}")
        print(f"创建: {row['created_by']}  平台: {row['platform'] or '-'}  result_ref: {row['result_ref'] or '-'}")
        print("描述:")
        print("  " + (row["description"] or "").replace("\n", "\n  "))
        items = parse_refs(row["acceptance_items"]) if "acceptance_items" in row.keys() else []
        if items:
            print("验收清单:")
            for i, item in enumerate(items, 1):
                print(f"  {i}. {item}")
        elif row["acceptance"]:
            print("验收标准: " + row["acceptance"])
        if "rework_note" in row.keys() and row["rework_note"]:
            print("返工要求: " + str(row["rework_note"]).replace("\n", " / "))
        print("任务流水 (task_history):")
        hist = conn.execute(
            "SELECT ts,actor,action,from_status,to_status,detail FROM task_history "
            "WHERE project_id=? AND task_id=? ORDER BY id", (project, task_id),
        ).fetchall()
        if hist:
            for h in hist:
                print(f"  {h['ts']:.0f}  {h['actor']:14s} {h['action']:14s} {(h['from_status'] or '-'):10s} -> {(h['to_status'] or '-'):10s} {h['detail'] or ''}")
        else:
            print("  （无）")
        print("相关事件 (events):")
        evs = conn.execute(
            "SELECT seq,type,actor,substr(body,1,160) AS preview FROM events "
            "WHERE project_id=? AND task_id=? ORDER BY seq", (project, task_id),
        ).fetchall()
        if evs:
            for e in evs:
                print(f"  [{e['seq']}] {e['type']:10s} {e['actor']:14s} {e['preview'].replace(chr(10), ' | ')}")
        else:
            print("  （无）")
        print("验收报告 (reviews):")
        rvs = conn.execute(
            "SELECT * FROM reviews WHERE project_id=? AND task_id=? ORDER BY created_at, rowid", (project, task_id),
        ).fetchall()
        if rvs:
            for r in rvs:
                print(f"  {r['id']}  verdict={r['verdict']}  reviewer={r['reviewer']}  ruling={r['ruling'] or '待裁决'}"
                      + (f"  by={r['ruled_by']}" if r["ruled_by"] else "")
                      + (f"  follow_up={r['follow_up_task_id']}" if r["follow_up_task_id"] else ""))
                findings = parse_refs(r["findings"])
                for f in findings:
                    print(f"    - 问题: {f}")
                checks = parse_refs(r["checks"])
                for c in checks:
                    mark = "x" if c.get("passed") else " "
                    print(f"    [{mark}] {c.get('item')}" + (f"  ({c.get('note')})" if c.get("note") else ""))
                if r["ruling_note"]:
                    print("    裁决备注: " + str(r["ruling_note"]).replace("\n", " / "))
        else:
            print("  （无）")

    elif command == "roles":
        pos = _pos_args()
        project = _project_arg(conn, pos[0] if pos else None)
        print(f"项目 {project} 的身份定义（role_policy={__import__('server').role_policy(project)}，default_role={__import__('server').CFG.get('default_role', 'coder')}）:")
        for r in list_roles(conn, project):
            builtin = "内置" if r.get("builtin") else "自定义"
            print(f"  {r['name']:12s} {r['kind']:10s} {builtin}  {r['title']}  → {r['reports_to'] or '-'}")
            if r.get("description"):
                print(f"       {r['description']}")
            print(f"       can={','.join(r.get('can') or []) or '*'}")
            if r.get("cannot"):
                print(f"       cannot={','.join(r['cannot'])}")

    elif command == "add-role":
        pos = _pos_args()
        if len(pos) < 2:
            print("用法: python admin.py add-role <project> <name> [--kind controller|worker|verifier|custom] [--title 标题] [--desc 描述] [--reports-to 汇报对象] [--can a,b,c] [--forbid x,y]")
            return
        project, name = pos[0], pos[1]
        kind = _flag("--kind", "custom") or "custom"
        title = _flag("--title", "") or ""
        desc = _flag("--desc", "") or ""
        reports_to = _flag("--reports-to", "") or ""
        can_raw = _flag("--can")
        forbid_raw = _flag("--forbid")
        can = [x.strip() for x in can_raw.split(",") if x.strip()] if can_raw else None
        forbid = [x.strip() for x in forbid_raw.split(",") if x.strip()] if forbid_raw else []
        try:
            role = upsert_role(conn, project, name, kind=kind, title=title, description=desc,
                               reports_to=reports_to, can=can, forbid=forbid)
        except ToolError as exc:
            print(f"失败 {exc.code}: {exc.message}")
            return
        print(f"已保存身份 {role['name']}（kind={role['kind']}）到项目 {project}：{role['title']}")
        print(f"  can={','.join(role.get('can') or []) or '*'}")
        print(f"  cannot={','.join(role.get('cannot') or []) or '-'}")
        print("Agent 下次 session_open(role=\"" + role["name"] + "\") 即可使用。")

    elif command == "set-policy":
        pos = _pos_args()
        if not pos or pos[0] not in ("warn", "strict"):
            print("用法: python admin.py set-policy warn|strict")
            return
        value = pos[0]
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        cfg["role_policy"] = value
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"已将 role_policy 设为 {value}（写入 {CONFIG_FILE}）；重启 MCP 连接器后生效。")
        print("warn：越权调用仅警告+留痕 ROLE_WARNING；strict：越权调用直接拒绝 ROLE_FORBIDDEN。")

    elif command == "digest-draft":
        pos = _pos_args()
        project = _project_arg(conn, pos[0] if pos else None)
        facts = collect_repo_facts(project)
        print(build_digest_draft(conn, project, facts=facts))

    else:
        print("可用命令: stats | events [N] | trace <task_id> | rules [--global] | projects | add-project <id> <名称> <仓库路径> [简介] | roles [project] | add-role <project> <name> [--kind ...] [--title ...] [--desc ...] [--reports-to ...] [--can a,b] [--forbid x,y] | set-policy warn|strict | digest-draft [project] | propose-global <文件> | approve <版本> [--global|项目id] | reject <版本> [--global|项目id]")


if __name__ == "__main__":
    main()

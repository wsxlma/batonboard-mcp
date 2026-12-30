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

from server import CONFIG_PATH, GLOBAL_SCOPE, connect

CONFIG_FILE = Path(os.environ.get("AGENT_MEMORY_CONFIG", str(CONFIG_PATH)))


def main() -> None:
    conn = connect()
    command = sys.argv[1] if len(sys.argv) > 1 else "stats"

    if command == "stats":
        for table in ("events", "tasks", "rules", "artifacts", "agent_runs"):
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

    else:
        print("可用命令: stats | events [N] | rules [--global] | projects | add-project <id> <名称> <仓库路径> [简介] | propose-global <文件> | approve <版本> [--global|项目id] | reject <版本> [--global|项目id]")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端自检：拉起一个独立测试库，走完整个接力流程。不会碰你的正式数据。"""

from __future__ import annotations

import itertools
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ids = itertools.count(1)
passed = 0
failed = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"PASS  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}  {detail}")


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="agentmem-selftest-"))
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    cfg["db_path"] = str(tmp / "memory.db")
    cfg["digest_stale_after_seq"] = 1
    cfg_path = tmp / "config.json"
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

    env = os.environ.copy()
    env["AGENT_MEMORY_CONFIG"] = str(cfg_path)
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "server.py")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
        encoding="utf-8",
    )

    def rpc(method: str, params: dict | None = None) -> dict:
        req_id = next(ids)
        msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("服务没有返回响应，stderr: " + proc.stderr.read())
        return json.loads(line)

    def notify(method: str, params: dict | None = None) -> None:
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def call(name: str, arguments: dict) -> dict:
        result = rpc("tools/call", {"name": name, "arguments": arguments})["result"]
        return result.get("structuredContent") or {}

    try:
        init = rpc("initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "selftest", "version": "1"}})
        check("initialize 握手", init["result"]["serverInfo"]["name"] == "batonboard")

        notify("notifications/initialized", {})

        discover = rpc("server/discover", {})
        d = discover["result"]
        check(
            "新版发现接口字段齐全",
            d.get("resultType") == "complete"
            and "2026-07-28" in d.get("supportedVersions", [])
            and d.get("ttlMs", 0) >= 0
            and d.get("cacheScope") in ("public", "private")
            and "_meta" in d
            and "instructions" in d,
            str(d),
        )

        tools_result = rpc("tools/list", {})["result"]
        check(
            "工具目录带缓存字段",
            tools_result.get("resultType") == "complete"
            and "ttlMs" in tools_result
            and "cacheScope" in tools_result,
            str({k: v for k, v in tools_result.items() if k != "tools"}),
        )
        tools = tools_result["tools"]
        names = {t["name"] for t in tools}
        visible_expected = {
            "session_open", "project_list", "task_board", "task_create", "task_claim",
            "task_finish", "event_append", "search", "rules_propose",
        }
        check("工具目录精简为 9 个核心工具", names == visible_expected, str(sorted(names)))

        prompts_result = rpc("prompts/list", {})["result"]
        check("提示目录带缓存字段", "ttlMs" in prompts_result and "cacheScope" in prompts_result)
        resources_result = rpc("resources/list", {})["result"]
        check("资源目录带缓存字段", "ttlMs" in resources_result and "cacheScope" in resources_result)

        tool_result = rpc("tools/call", {"name": "repo_facts", "arguments": {}})["result"]
        check(
            "工具调用带 resultType",
            tool_result.get("resultType") == "complete",
            str({k: tool_result.get(k) for k in ("resultType", "isError")}),
        )
        facts = tool_result.get("structuredContent") or {}
        check("git 读取无编码错误", not facts.get("errors"), str(facts.get("errors")))

        rules_result = rpc("tools/call", {"name": "rules_get", "arguments": {}})["result"]
        rules_text = (rules_result.get("structuredContent") or {}).get("content", "")
        check("工具结果中文往返正常", "纪律" in rules_text, repr(rules_text[:40]))

        bootstrap = rpc("prompts/get", {"name": "bootstrap"})["result"]
        check("固定引导词可读", "session_open" in bootstrap["messages"][0]["content"]["text"])

        opened = call("session_open", {"agent_id": "selftest-a", "role": "coder"})
        handle_a = opened.get("handle", "")
        check("开工握手返回 handle", bool(handle_a))
        check("默认项目参数可省略", opened.get("project", {}).get("id") == cfg["default_project"])
        check("返回自动归纳纪律", opened.get("rules", {}).get("source") == "inferred")

        unclaimed = call("event_append", {
            "handle": handle_a,
            "type": "decision",
            "body": "没领任务就想写决策，应该被拒绝。",
        })
        check("未领任务拒绝写决策", unclaimed.get("code") == "TASK_REQUIRED", str(unclaimed))

        self_pub = call("task_create", {
            "handle": handle_a,
            "title": "worker 自主发布",
            "description": "worker 现在可以自主规划并发布任务，验证角色门禁已放开。",
            "priority": 1,
        })
        check("worker 可自主发布任务", self_pub.get("status") == "TODO", str(self_pub))

        lead = call("session_open", {"agent_id": "selftest-lead", "role": "lead"})
        published = call("task_create", {
            "handle": lead["handle"],
            "title": "自检任务",
            "description": "自检：验证 lead 发布任务、worker 从任务板领取的完整流程。",
            "acceptance": "worker 能领到任务并完成收工门禁。",
            "priority": 5,
        })
        check("lead 发布任务到任务板", published.get("status") == "TODO" and bool(published.get("task_id")), str(published))

        opened_task = call("task_claim", {"handle": handle_a})
        task_id = opened_task.get("task_id", "")
        check(
            "worker 从任务板自动领取",
            opened_task.get("status") == "CLAIMED" and bool(task_id),
            str(opened_task),
        )

        decision = call("event_append", {
            "handle": handle_a,
            "type": "decision",
            "body": "必须：所有跨模块接口改动先写 decision 事件，再改代码。",
        })
        check("写入决策事件", decision.get("seq", 0) > 0, str(decision))

        call("event_append", {
            "handle": handle_a,
            "type": "progress",
            "body": "幂等测试事件",
            "nonce": "same-nonce",
        })
        duplicated = call("event_append", {
            "handle": handle_a,
            "type": "progress",
            "body": "幂等测试事件",
            "nonce": "same-nonce",
        })
        check("幂等键防重复", duplicated.get("duplicate") is True, str(duplicated))

        dialog = call("dialog_commit", {
            "handle": handle_a,
            "messages": [
                {"role": "user", "text": "把版本号升到 3.1.0", "ts": "2026-12-06 05:40"},
                {"role": "assistant", "text": "已按规则升级，patch 不进 10。", "ts": "2026-12-06 05:41"},
            ],
        })
        check("完整对话可提交", dialog.get("committed") == 2, str(dialog))
        dialog_again = call("dialog_commit", {
            "handle": handle_a,
            "messages": [
                {"role": "user", "text": "把版本号升到 3.1.0", "ts": "2026-12-06 05:40"},
                {"role": "assistant", "text": "去重测试回复。", "ts": "2026-12-06 05:42"},
            ],
        })
        check("对话提交自动去重", dialog_again.get("skipped") == 1, str(dialog_again))

        digest = call("digest_write", {
            "handle": handle_a,
            "content": (
                "## 现状\n"
                "自检项目，正在验证蒸馏包与收工门禁。这是一段足够长的说明，用来确保蒸馏包不是一句话敷衍，"
                "并且包含完整的现状、踩坑、未决问题和下一步。现场版本、产物和 git 状态必须以 repo_facts 为准，"
                "本蒸馏包只记录不会分钟级变化的结构性结论。\n\n"
                "## 踩坑\n"
                "摘要会过期，必须带 covers_seq；历史里的旧版本结论不能当现状。\n\n"
                "## 未决\n"
                "暂无。\n\n"
                "## 下一步\n"
                "继续自检并验证 task_complete 的门禁行为。"
            ),
        })
        check("蒸馏包可写入", digest.get("digest_id", "").startswith("dg_"), str(digest))
        got = call("digest_get", {})
        check("蒸馏包可读取", got.get("digest", {}).get("content", "").startswith("## 现状"), str(got)[:200])

        call("event_append", {"handle": handle_a, "type": "progress", "body": "自检事件 1"})
        call("event_append", {"handle": handle_a, "type": "progress", "body": "自检事件 2"})
        stale = call("digest_get", {})
        check("蒸馏包过期告警", stale.get("digest", {}).get("stale") is True, str(stale)[:200])

        inferred = call("rules_infer", {"handle": handle_a})
        check("从历史归纳纪律", inferred.get("source") == "inferred" and len(inferred.get("items", [])) >= 1, str(inferred))

        reg = call("artifact_register", {
            "handle": handle_a,
            "uri": "artifacts/selftest.apk",
            "kind": "file",
        })
        check("产物只登记不复制", reg.get("copied") is False, str(reg))
        artifact_id = reg.get("artifact_id", "")

        premature = call("task_complete", {
            "handle": handle_a,
            "task_id": task_id,
            "result_ref": "premature-commit",
            "summary": "提前收工测试：尚未写交接卡，应该被门禁拒绝。",
        })
        check("缺交接卡拒绝收工", premature.get("code") == "HANDOFF_REQUIRED", str(premature))

        handoff = call("handoff_write", {
            "handle": handle_a,
            "to": "reviewer",
            "summary": "自检交接：已完成接口约定与接口签名核对，交付 selftest-commit，待复核。",
            "decisions": [decision.get("seq")],
            "open_questions": ["是否需要补一组回归测试？"],
            "next_actions": ["复核接口签名"],
            "refs": [{"kind": "artifact", "id": artifact_id}],
        })
        check("写交接卡", handoff.get("card_id", "").startswith("ho_"), str(handoff))

        done = call("task_complete", {
            "handle": handle_a,
            "task_id": task_id,
            "result_ref": "selftest-commit",
            "summary": "自检完成：接口约定、对话提交、交接卡与蒸馏包均已写入。",
        })
        check("完成任务带 result_ref", done.get("status") == "DONE", str(done))

        opened_b = call("session_open", {"agent_id": "selftest-b", "role": "reviewer"})
        pack_b = opened_b.get("context_pack", {})
        summary_b = (pack_b.get("handoff") or {}).get("summary", "")
        check("接棒者自动拿到交接卡", "自检交接" in summary_b, summary_b)
        check("接棒者拿到纪律", opened_b.get("rules", {}).get("version", 0) >= 1)

        found = call("search", {"query": "跨模块接口"})
        check("全文检索命中", len(found.get("hits", [])) >= 1, str(found))

        snap = call("snapshot", {})
        check("快照返回最新 seq", snap.get("latest_seq", 0) >= 3, str(snap))

        lead_c = call("session_open", {"agent_id": "selftest-lead2", "role": "lead"})["handle"]
        worker_c = call("session_open", {"agent_id": "selftest-c", "role": "coder"})["handle"]
        published = call("task_create", {
            "handle": lead_c,
            "title": "发布任务测试",
            "description": "自检：验证按 task_id 显式领取任务。",
            "acceptance": "worker 能领取即可。",
        })
        claimed_c = call("task_claim", {"handle": worker_c, "task_id": published["task_id"]})
        check("发布+按 task_id 领取", claimed_c.get("status") == "CLAIMED", str(claimed_c))

        # 本轮开工后库里已有新登记的产物 → 门禁要求收工前先写一条 decision 事件
        decided_c = call("event_append", {
            "handle": worker_c,
            "type": "decision",
            "body": "自检决定：本轮已登记新产物，先补一条决策记录，再走 task_finish 一次收工。",
        })
        check("收工前补写决策事件", decided_c.get("seq", 0) > 0, str(decided_c))

        finished = call("task_finish", {
            "handle": worker_c,
            "task_id": published["task_id"],
            "result_ref": "selftest-finish-commit",
            "summary": "task_finish 自检：一次提交对话、交接卡并完成任务。",
            "next_actions": ["无后续"],
            "messages": [
                {"role": "user", "text": "自检：用 task_finish 收工"},
                {"role": "assistant", "text": "已通过一次 task_finish 完成收工。"},
            ],
        })
        check(
            "task_finish 一次收工",
            finished.get("status") == "DONE" and "handoff" in finished.get("recorded", []),
            str(finished),
        )

        lead_d = call("session_open", {"agent_id": "selftest-lead3", "role": "lead"})["handle"]
        worker_d = call("session_open", {"agent_id": "selftest-d", "role": "coder"})["handle"]
        worker_e = call("session_open", {"agent_id": "selftest-e", "role": "coder"})["handle"]
        for title in ("并行任务 A", "并行任务 B"):
            call("task_create", {
                "handle": lead_d,
                "title": title,
                "description": "自检：两个互不依赖的模块任务，应能被两个 worker 同时领取。",
                "acceptance": "两个 worker 各自拿到不同任务。",
                "priority": 9,
            })
        claim_d = call("task_claim", {"handle": worker_d})
        claim_e = call("task_claim", {"handle": worker_e})
        check(
            "互不依赖任务可并行领取",
            claim_d.get("status") == "CLAIMED"
            and claim_e.get("status") == "CLAIMED"
            and claim_d.get("task_id") != claim_e.get("task_id"),
            f"{claim_d.get('task_id')} vs {claim_e.get('task_id')}",
        )

    finally:
        proc.stdin.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    print(f"\n结果: {passed} 通过, {failed} 失败")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()

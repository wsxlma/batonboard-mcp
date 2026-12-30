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
import time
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
        check(
            "session_open 返回身份卡（Worker）",
            opened.get("role_card", {}).get("name") == "coder" and opened.get("role_card", {}).get("kind") == "worker"
            and opened.get("role_card", {}).get("fallback") is False,
            str(opened.get("role_card"))[:200],
        )
        check(
            "无蒸馏包时自动生成 digest_draft 草稿",
            isinstance((opened.get("context_pack") or {}).get("digest_draft", {}).get("markdown"), str)
            and "## 现状" in (opened.get("context_pack") or {}).get("digest_draft", {}).get("markdown", ""),
            str((opened.get("context_pack") or {}).get("digest_draft"))[:160],
        )
        ghost = call("session_open", {"agent_id": "selftest-ghost", "role": "ghost-role"})
        check(
            "未知角色回退 default_role 并给出可用列表",
            ghost.get("role_card", {}).get("fallback") is True
            and ghost.get("role_card", {}).get("name") == cfg.get("default_role", "coder")
            and bool(ghost.get("role_card", {}).get("available_roles"))
            and bool(ghost.get("role_warnings")),
            str(ghost.get("role_card"))[:260],
        )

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
        check("warn 模式越权调用返回 role_warnings 并留痕", bool(self_pub.get("role_warnings")), str(self_pub)[:200])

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

        # ===== 以下覆盖 1.1.0 新增：角色策略 / 验收闭环 / 返工 / 二期任务 / 依赖环 / 释放 / 自动续租 =====
        lead_r = call("session_open", {"agent_id": "selftest-lead-review", "role": "lead"})["handle"]
        worker_r = call("session_open", {"agent_id": "selftest-worker-review", "role": "coder"})["handle"]
        verifier_r = call("session_open", {"agent_id": "selftest-verifier", "role": "verifier"})["handle"]

        review_task = call("task_create", {
            "handle": lead_r,
            "title": "验收闭环任务",
            "description": "自检：验证 Worker 收工即 DONE、验收独立提交、主控裁决撤销与二期任务。",
            "acceptance": "1. 实现功能 A\n2. 补齐测试 B",
            "priority": 20,
        })
        review_tid = review_task.get("task_id", "")
        check(
            "任务验收标准拆成可勾选 checklist",
            review_task.get("acceptance_items") == ["实现功能 A", "补齐测试 B"],
            str(review_task),
        )

        claimed_r = call("task_claim", {"handle": worker_r, "task_id": review_tid, "lease_ms": 500})
        lease_before = int(claimed_r.get("lease_until") or 0)
        time.sleep(0.35)
        renewed = call("event_append", {"handle": worker_r, "type": "progress", "body": "自动续租验证：带 handle 的调用应滑动续租。"})
        board_now = call("task_board", {"status": "ALL", "limit": 100})
        current = next((t for t in board_now.get("tasks", []) if t.get("task_id") == review_tid), {})
        lease_after = int(current.get("lease_until") or 0)
        check(
            "带 handle 的调用自动滑动续租",
            renewed.get("seq", 0) > 0 and lease_before > 0 and lease_after - lease_before > 1_000_000,
            f"before={lease_before} after={lease_after}",
        )

        call("event_append", {
            "handle": worker_r,
            "type": "correction",
            "body": "纠正：验收证据必须附命令输出，不能只写结论。",
        })
        opened_v = call("session_open", {"agent_id": "selftest-verifier-2", "role": "verifier"})
        pending = (opened_v.get("context_pack") or {}).get("pending_corrections") or []
        check(
            "correction 进入 context_pack.pending_corrections",
            any("验收证据必须附命令输出" in str(p.get("body", "")) for p in pending),
            str(pending)[:200],
        )

        call("event_append", {
            "handle": worker_r,
            "type": "decision",
            "body": "自检决定：验收演示任务完成，提交收工，补一条决策以接住前述纠正。",
        })
        finished_r = call("task_finish", {
            "handle": worker_r,
            "task_id": review_tid,
            "result_ref": "review-demo-v1",
            "summary": "验收演示：Worker 已完成功能 A 并提交，任务按新口径直接置 DONE。",
            "next_actions": ["等验收核对"],
            "messages": [
                {"role": "user", "text": "完成验收演示任务"},
                {"role": "assistant", "text": "已提交并置 DONE，等待验收。"},
            ],
        })
        check("Worker task_finish 直接置 DONE", finished_r.get("status") == "DONE", str(finished_r)[:200])

        wrong_ref = call("review_submit", {
            "handle": verifier_r,
            "task_id": review_tid,
            "verdict": "fail",
            "result_ref": "review-demo-old",
            "findings": ["版本对不上"],
        })
        check("验收核对 result_ref 不一致被拒", wrong_ref.get("code") == "RESULT_REF_MISMATCH", str(wrong_ref))

        no_checks = call("review_submit", {
            "handle": verifier_r,
            "task_id": review_tid,
            "verdict": "pass",
            "result_ref": "review-demo-v1",
        })
        check("验收通过缺逐项 checks 被拒", no_checks.get("code") == "CHECKS_REQUIRED", str(no_checks))

        rv_fail = call("review_submit", {
            "handle": verifier_r,
            "task_id": review_tid,
            "verdict": "fail",
            "result_ref": "review-demo-v1",
            "findings": ["功能 A 的边界用例未处理", "缺少功能 B 的测试输出"],
            "evidence": ["task_board 显示 result_ref=review-demo-v1", "未找到 tests/b_test 输出"],
            "checks": [
                {"item": "实现功能 A", "passed": False, "note": "边界用例漏了"},
                {"item": "补齐测试 B", "passed": False},
            ],
            "note": "现场与交接口径有出入",
        })
        check(
            "验收 fail 如实落库且不退回任务",
            rv_fail.get("review_id", "").startswith("rv_")
            and rv_fail.get("task_status") == "DONE"
            and rv_fail.get("ruling_needed") is True
            and rv_fail.get("event_seq", 0) > 0,
            str(rv_fail)[:220],
        )
        review_id = rv_fail.get("review_id", "")

        board_r = call("task_board", {"status": "ALL", "limit": 100, "with_history": True})
        t_row = next((t for t in board_r.get("tasks", []) if t.get("task_id") == review_tid), {})
        actions = [h.get("action") for h in t_row.get("history", [])]
        check(
            "验收不通过后任务仍 DONE 且任务板/流水可见",
            t_row.get("status") == "DONE"
            and (t_row.get("review") or {}).get("verdict") == "fail"
            and {"create", "claim", "finish", "review_fail"} <= set(actions),
            f"status={t_row.get('status')} review={t_row.get('review')} actions={actions}",
        )

        revoke = call("review_decide", {
            "handle": lead_r,
            "review_id": review_id,
            "decision": "revoke",
            "rework": "补齐功能 B 测试并附命令输出",
            "note": "按验收报告返工",
        })
        check(
            "主控 revoke 撤销 DONE 回 TODO",
            revoke.get("decision") == "revoke" and revoke.get("task_status") == "TODO",
            str(revoke)[:220],
        )
        board_r2 = call("task_board", {"status": "ALL", "limit": 100})
        t_row2 = next((t for t in board_r2.get("tasks", []) if t.get("task_id") == review_tid), {})
        check(
            "返工要求追加进 acceptance_items 与 rework_note 且释放 owner",
            t_row2.get("status") == "TODO"
            and t_row2.get("owner") is None
            and "返工：补齐功能 B 测试并附命令输出" in (t_row2.get("acceptance_items") or [])
            and "补齐功能 B 测试并附命令输出" in str(t_row2.get("rework_note", ""))
            and (t_row2.get("review") or {}).get("ruling") == "revoke",
            str(t_row2)[:300],
        )
        again_rule = call("review_decide", {"handle": lead_r, "review_id": review_id, "decision": "accept"})
        check("同一验收报告不可重复裁决", again_rule.get("code") == "ALREADY_RULED", str(again_rule))

        re_claim = call("task_claim", {"handle": worker_r, "task_id": review_tid})
        check(
            "Worker 重新领取返工任务并拿到返工要求",
            re_claim.get("status") == "CLAIMED" and "补齐功能 B 测试" in str(re_claim.get("rework_note", "")),
            str(re_claim)[:220],
        )
        call("event_append", {
            "handle": worker_r,
            "type": "decision",
            "body": "自检决定：已按返工要求补齐功能 B 测试并附命令输出，重新提交。",
        })
        finished_r2 = call("task_finish", {
            "handle": worker_r,
            "task_id": review_tid,
            "result_ref": "review-demo-v2",
            "summary": "返工完成：补齐功能 B 测试与命令输出，重新提交验收。",
            "next_actions": ["无后续"],
            "messages": [
                {"role": "user", "text": "按返工要求补齐"},
                {"role": "assistant", "text": "已补齐功能 B 测试并重新收工。"},
            ],
        })
        check("返工后再次收工置 DONE", finished_r2.get("status") == "DONE", str(finished_r2)[:180])

        rv_pass = call("review_submit", {
            "handle": verifier_r,
            "task_id": review_tid,
            "verdict": "pass",
            "result_ref": "review-demo-v2",
            "checks": [
                {"item": "实现功能 A", "passed": True},
                {"item": "补齐测试 B", "passed": True},
                {"item": "返工：补齐功能 B 测试并附命令输出", "passed": True},
            ],
            "evidence": ["pytest tests/test_b.py 5 passed"],
            "note": "功能 A 边界用例与 B 测试输出均已现场核对",
        })
        check(
            "验收通过逐项勾选落库",
            rv_pass.get("verdict") == "pass" and rv_pass.get("task_status") == "DONE" and rv_pass.get("ruling_needed") is False,
            str(rv_pass)[:220],
        )

        accepted = call("review_decide", {
            "handle": lead_r,
            "review_id": rv_pass.get("review_id", ""),
            "decision": "accept",
            "note": "现场与验收口径一致，接受交付",
            "follow_up_task": {
                "title": "二期：性能优化",
                "description": "自检：验收通过后另开二期任务，验证 follow_up_task 建单并挂在报告上。",
                "acceptance": "二期任务出现在 TODO 任务板",
                "priority": 3,
            },
        })
        follow_id = accepted.get("follow_up_task_id")
        check(
            "主控 accept 维持 DONE 并可同时下发二期任务",
            accepted.get("decision") == "accept" and accepted.get("task_status") == "DONE" and bool(follow_id),
            str(accepted)[:220],
        )
        todo_board = call("task_board", {"status": "TODO", "limit": 100})
        check(
            "二期任务已进入 TODO 任务板",
            any(t.get("task_id") == follow_id for t in todo_board.get("tasks", [])),
            f"follow_id={follow_id}",
        )

        t_a = call("task_create", {
            "handle": lead_r,
            "title": "环检测 A",
            "description": "自检依赖环检测：A 先创建，随后被改为依赖 B 应被拒绝。",
            "priority": 1,
        })
        t_b = call("task_create", {
            "handle": lead_r,
            "title": "环检测 B",
            "description": "自检依赖环检测：B 依赖 A，再让 A 依赖 B 会成环。",
            "depends_on": [t_a.get("task_id", "")],
            "priority": 1,
        })
        cycle = call("task_update", {
            "handle": lead_r,
            "task_id": t_a.get("task_id", ""),
            "depends_on": [t_b.get("task_id", "")],
        })
        check("任务依赖环被拒绝（DEPENDENCY_CYCLE）", cycle.get("code") == "DEPENDENCY_CYCLE", str(cycle)[:220])
        upd = call("task_update", {
            "handle": lead_r,
            "task_id": t_b.get("task_id", ""),
            "priority": 8,
            "title": "环检测 B（已修订）",
            "expected_version": 0,
        })
        check(
            "主控可修订任务单且版本号 +1",
            upd.get("priority") == 8 and upd.get("version") == 1 and upd.get("title") == "环检测 B（已修订）",
            str(upd)[:220],
        )

        t_rel = call("task_create", {
            "handle": lead_r,
            "title": "待释放任务",
            "description": "自检：Worker 领取后主控不等租约到期直接释放回 TODO。",
            "priority": 2,
        })
        rel_tid = t_rel.get("task_id", "")
        call("task_claim", {"handle": worker_r, "task_id": rel_tid})
        released = call("task_release", {
            "handle": lead_r,
            "task_id": rel_tid,
            "reason": "主控临时撤下重排，不等租约到期",
        })
        rel_board = call("task_board", {"status": "TODO", "limit": 100})
        rel_row = next((t for t in rel_board.get("tasks", []) if t.get("task_id") == rel_tid), {})
        check(
            "主控 task_release 立即释放任务回 TODO",
            released.get("status") == "TODO" and rel_row.get("owner") is None and rel_row.get("claimable") is True,
            f"released={released} row={rel_row}",
        )

        # ===== admin.py CLI：开放身份定义 / 流水追踪 / 草稿 / 策略 =====
        admin_env = dict(env)
        admin_env["PYTHONIOENCODING"] = "utf-8"

        def admin(*argv: str) -> subprocess.CompletedProcess:
            return subprocess.run(
                [sys.executable, str(ROOT / "admin.py"), *argv],
                env=admin_env, capture_output=True, text=True, encoding="utf-8", timeout=60,
            )

        add_role = admin(
            "add-role", "demo", "auditor", "--kind", "verifier", "--title", "安全审计",
            "--desc", "只读核对安全项，不领任务不写代码", "--reports-to", "主控",
            "--can", "session_open,task_board,review_submit,search",
        )
        check("admin.py add-role 开放自定义身份", add_role.returncode == 0 and "已保存身份 auditor" in add_role.stdout,
              (add_role.stdout + add_role.stderr)[:260])
        opened_auditor = call("session_open", {"agent_id": "selftest-auditor", "role": "auditor"})
        check(
            "自定义身份 session_open 生效",
            opened_auditor.get("role_card", {}).get("name") == "auditor"
            and opened_auditor.get("role_card", {}).get("kind") == "verifier"
            and opened_auditor.get("role_card", {}).get("title") == "安全审计"
            and opened_auditor.get("role_card", {}).get("fallback") is False,
            str(opened_auditor.get("role_card"))[:220],
        )
        roles_cmd = admin("roles", "demo")
        check("admin.py roles 列出身份", "auditor" in roles_cmd.stdout and "lead" in roles_cmd.stdout, roles_cmd.stdout[:260])
        trace_cmd = admin("trace", review_tid)
        check(
            "admin.py trace 输出任务流水/验收/裁决",
            all(k in trace_cmd.stdout for k in ("task_history", "reviews", "review_fail", "revoke_done", "review_accept", str(follow_id))),
            trace_cmd.stdout[:420],
        )
        draft_cmd = admin("digest-draft", "demo")
        check("admin.py digest-draft 输出草稿", "## 现状" in draft_cmd.stdout and "## 下一步" in draft_cmd.stdout, draft_cmd.stdout[:200])
        policy_cmd = admin("set-policy", "strict")
        strict_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        check("admin.py set-policy 写入配置", policy_cmd.returncode == 0 and strict_cfg.get("role_policy") == "strict",
              (policy_cmd.stdout + policy_cmd.stderr)[:200])

    finally:
        proc.stdin.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    # ===== strict 角色策略：越权调用直接拒绝（同一测试库，配置已被 admin.py set-policy 改为 strict）=====
    strict_proc = subprocess.Popen(
        [sys.executable, str(ROOT / "server.py")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
        encoding="utf-8",
    )
    ids2 = itertools.count(1)

    def rpc2(method: str, params: dict | None = None) -> dict:
        req_id = next(ids2)
        msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        strict_proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        strict_proc.stdin.flush()
        line = strict_proc.stdout.readline()
        if not line:
            raise RuntimeError("strict 服务没有返回响应，stderr: " + strict_proc.stderr.read())
        return json.loads(line)

    def call2(name: str, arguments: dict) -> dict:
        result = rpc2("tools/call", {"name": name, "arguments": arguments})["result"]
        return result.get("structuredContent") or {}

    try:
        rpc2("initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "selftest-strict", "version": "1"}})
        strict_proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        strict_proc.stdin.flush()
        lead_s = call2("session_open", {"agent_id": "strict-lead", "role": "lead"})
        worker_s = call2("session_open", {"agent_id": "strict-worker", "role": "coder"})
        verifier_s = call2("session_open", {"agent_id": "strict-verifier", "role": "verifier"})
        forbid_lead_claim = call2("task_claim", {"handle": lead_s.get("handle", "")})
        forbid_worker_create = call2("task_create", {
            "handle": worker_s.get("handle", ""),
            "title": "strict 越权发单",
            "description": "strict 模式下 Worker 不应能发布任务，应当被服务端拒绝。",
        })
        forbid_verifier_claim = call2("task_claim", {"handle": verifier_s.get("handle", "")})
        forbid_lead_review = call2("review_submit", {
            "handle": lead_s.get("handle", ""),
            "task_id": review_tid,
            "verdict": "pass",
        })
        check("strict：主控不能 task_claim", forbid_lead_claim.get("code") == "ROLE_FORBIDDEN", str(forbid_lead_claim)[:180])
        check("strict：Worker 不能 task_create", forbid_worker_create.get("code") == "ROLE_FORBIDDEN", str(forbid_worker_create)[:180])
        check("strict：验收不能 task_claim", forbid_verifier_claim.get("code") == "ROLE_FORBIDDEN", str(forbid_verifier_claim)[:180])
        check("strict：主控不能 review_submit", forbid_lead_review.get("code") == "ROLE_FORBIDDEN", str(forbid_lead_review)[:180])
        allowed_board = call2("task_board", {"handle": lead_s.get("handle", ""), "status": "ALL", "limit": 3})
        check("strict：允许的工具照常可用", isinstance(allowed_board.get("tasks"), list), str(allowed_board)[:160])
        check(
            "strict：角色卡仍正确返回",
            lead_s.get("role_card", {}).get("kind") == "controller"
            and verifier_s.get("role_card", {}).get("kind") == "verifier"
            and worker_s.get("role_card", {}).get("kind") == "worker",
            str(lead_s.get("role_card"))[:160],
        )
    finally:
        strict_proc.stdin.close()
        strict_proc.terminate()
        try:
            strict_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            strict_proc.kill()

    print(f"\n结果: {passed} 通过, {failed} 失败")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()

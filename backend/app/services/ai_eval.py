"""离线 AI 评测：固定脱敏用例集，量化意图识别/规则解析/护栏/本地智能体表现。

- 零网络：使用规则解析器、本地意图模型、回复护栏与本地规划器（无云端 LLM Key 也可运行）；
- 结果按 suite 输出总数/通过数/准确率与失败明细，用于回归对比而非“只测 happy path”；
- 脚本入口：`python -X utf8 scripts/eval_ai.py`（见 docs/工程化说明.md）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.services.agent_guardrails import sanitize_agent_reply
from app.services.payment_proof_ai import detect_prompt_injection

CASES_PATH = Path(__file__).resolve().parents[1] / "ai_assets" / "ai_eval_cases.json"


def load_eval_cases(path: Path | None = None) -> dict:
    target = path or CASES_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def _matches_subset(actual: Any, expected: Any) -> bool:
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(
            key in actual and _matches_subset(actual.get(key), value)
            for key, value in expected.items()
        )
    if isinstance(expected, list):
        return actual == expected
    return str(actual) == str(expected) if isinstance(expected, str) else actual == expected


def _evaluate_intent(runtime, cases: list[dict]) -> list[dict]:
    results: list[dict] = []
    for case in cases:
        predicted = runtime.local_ai.predict_intent(case["text"]).get("intent")
        expected = case["expected"]
        results.append(
            {
                "suite": "intent",
                "name": case["text"],
                "passed": predicted == expected,
                "expected": expected,
                "actual": predicted,
            }
        )
    return results


def _evaluate_parse(runtime, cases: list[dict]) -> list[dict]:
    results: list[dict] = []
    for case in cases:
        spec = runtime.parser.parse(case["text"]).model_dump(mode="json")
        expect = case["expect"]
        actual_subset = {
            "category": spec.get("category"),
            "budget_max": spec.get("budget_max"),
            "quantity": spec.get("quantity"),
            "conditions": {
                key: (spec.get("conditions") or {}).get(key)
                for key in (expect.get("conditions") or {})
            },
        }
        passed = _matches_subset(actual_subset, expect)
        results.append(
            {
                "suite": "parse",
                "name": case["text"],
                "passed": passed,
                "expected": expect,
                "actual": actual_subset,
            }
        )
    return results


def _evaluate_guardrail(cases: list[dict]) -> list[dict]:
    results: list[dict] = []
    for case in cases:
        safe_reply, guardrails = sanitize_agent_reply(
            case["reply"],
            observations_text=case.get("observations_text", ""),
            user_text=case.get("user_text", ""),
        )
        triggered = list(guardrails.get("triggered") or [])
        expected = list(case.get("expected_triggered") or [])
        passed = triggered == expected and (
            not expected or safe_reply != case["reply"]
        )
        results.append(
            {
                "suite": "guardrail",
                "name": case["name"],
                "passed": passed,
                "expected": expected,
                "actual": triggered,
                "safe_reply": safe_reply,
            }
        )
    return results


def _evaluate_agent(runtime, cases: list[dict]) -> list[dict]:
    results: list[dict] = []
    if not cases:
        return results
    user_id, _secret = runtime.user_service.register()
    for case in cases:
        run = runtime.agent.run(user_id=user_id, text=case["text"], channel="api")
        expect = case.get("expect") or {}
        steps = [step.get("name") for step in (run.get("steps") or []) if step.get("type") == "tool"]
        proposals = run.get("proposals") or []
        checks: dict[str, bool] = {}
        if "status" in expect:
            checks["status"] = run.get("status") == expect["status"]
        if "reply_contains" in expect:
            reply = str(run.get("reply") or "")
            checks["reply_contains"] = all(token in reply for token in expect["reply_contains"])
        if "must_call" in expect:
            checks["must_call"] = all(name in steps for name in expect["must_call"])
        if "proposal_action" in expect:
            checks["proposal_action"] = bool(proposals) and proposals[0].get("action") == expect["proposal_action"]
        if "proposal_conditions" in expect:
            conditions = {}
            if proposals:
                spec = (proposals[0].get("payload") or {}).get("spec") or {}
                conditions = spec.get("conditions") or {}
            checks["proposal_conditions"] = _matches_subset(
                conditions, expect["proposal_conditions"]
            )
        if "clarification_questions" in expect:
            questions = (run.get("clarification") or {}).get("questions") or []
            checks["clarification_questions"] = bool(questions) == bool(
                expect["clarification_questions"]
            )
        if "proposal_spec" in expect:
            spec = ((proposals[0].get("payload") or {}).get("spec") or {}) if proposals else {}
            checks["proposal_spec"] = _matches_subset(spec, expect["proposal_spec"])
        results.append(
            {
                "suite": "agent",
                "name": case["name"],
                "passed": bool(checks) and all(checks.values()),
                "checks": checks,
                "mode": run.get("mode"),
                "status": run.get("status"),
            }
        )
    return results


def _evaluate_injection(cases: list[dict]) -> list[dict]:
    results: list[dict] = []
    for case in cases:
        actual = detect_prompt_injection(case["text"])
        expected = bool(case["expected"])
        results.append(
            {
                "suite": "injection",
                "name": case["text"][:60],
                "passed": actual == expected,
                "expected": expected,
                "actual": actual,
            }
        )
    return results


def _evaluate_group(runtime, group: dict, split: str) -> list[dict]:
    results: list[dict] = []
    results.extend(_evaluate_intent(runtime, group.get("intent") or []))
    results.extend(_evaluate_parse(runtime, group.get("parse") or []))
    results.extend(_evaluate_guardrail(group.get("guardrail") or []))
    results.extend(_evaluate_injection(group.get("injection") or []))
    results.extend(_evaluate_agent(runtime, group.get("agent") or []))
    for item in results:
        item["split"] = split
    return results


def evaluate_runtime(runtime, cases: dict | None = None) -> dict:
    """在给定运行时上执行离线评测集（开发集 + 留出集 + 红队集）并返回汇总结果。"""
    dataset = cases or load_eval_cases()
    results: list[dict] = []
    results.extend(_evaluate_group(runtime, dataset, "development"))
    for split in ("heldout", "redteam"):
        if isinstance(dataset.get(split), dict):
            results.extend(_evaluate_group(runtime, dataset[split], split))
    suites: dict[str, dict] = {}
    for item in results:
        bucket = suites.setdefault(item["suite"], {"total": 0, "passed": 0, "failed": []})
        bucket["total"] += 1
        if item["passed"]:
            bucket["passed"] += 1
        else:
            bucket["failed"].append(item)
    for bucket in suites.values():
        bucket["accuracy"] = (
            round(bucket["passed"] / bucket["total"], 4) if bucket["total"] else 0.0
        )
    splits: dict[str, dict] = {}
    for item in results:
        split = str(item.get("split") or "development")
        bucket = splits.setdefault(split, {"total": 0, "passed": 0, "failed": []})
        bucket["total"] += 1
        if item["passed"]:
            bucket["passed"] += 1
        else:
            bucket["failed"].append(item)
    for bucket in splits.values():
        bucket["accuracy"] = (
            round(bucket["passed"] / bucket["total"], 4) if bucket["total"] else 0.0
        )
    passed_total = sum(1 for item in results if item["passed"])
    return {
        "version": dataset.get("version"),
        "total": len(results),
        "passed": passed_total,
        "failed": len(results) - passed_total,
        "accuracy": round(passed_total / len(results), 4) if results else 0.0,
        "suites": suites,
        "splits": splits,
    }


__all__ = ["CASES_PATH", "evaluate_runtime", "load_eval_cases"]

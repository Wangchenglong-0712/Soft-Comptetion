"""AI 提案反馈回流：脱敏、确认/拒绝统计、可重放用例生成与 CLI 输出测试。"""

from __future__ import annotations

import json

from app.services.ai_eval import evaluate_runtime
from app.services.ai_feedback import (
    collect_ai_feedback,
    mask_sensitive_text,
    write_feedback_outputs,
)
from scripts.eval_ai import _build_eval_runtime
from scripts.export_ai_feedback import main as export_main


def _headers(reg):
    return {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}


def test_mask_sensitive_text_covers_pii_and_ids():
    raw = (
        "联系我 13800138000 邮箱 user.name+tag@example.com 订单 123456789012 "
        "证件 11010519491231002X 用户 u_abc12345"
    )
    masked = mask_sensitive_text(raw)
    assert "13800138000" not in masked and "[手机号]" in masked
    assert "user.name" not in masked and "[邮箱]" in masked
    assert "123456789012" not in masked and "[单号]" in masked
    assert "11010519491231002X" not in masked and "[证件号]" in masked
    assert "u_abc12345" not in masked and "[用户]" in masked


def test_feedback_collection_masks_and_builds_replayable_agent_cases(runtime, user_client):
    reg = user_client.post("/api/users/register").json()
    headers = _headers(reg)
    confirmed_run = user_client.post(
        "/api/agent/run",
        json={"text": "帮我蹲明天福州飞成都 预算800 一张 联系我13800138000"},
        headers=headers,
    ).json()
    confirmed_sid = confirmed_run["session_id"]
    confirmed_pid = confirmed_run["proposals"][0]["proposal_id"]
    assert (
        user_client.post(
            f"/api/agent/sessions/{confirmed_sid}/proposals/{confirmed_pid}/confirm",
            headers=headers,
        ).status_code
        == 200
    )
    rejected_run = user_client.post(
        "/api/agent/run",
        json={"text": "帮我蹲明天上海飞北京 预算900 一张"},
        headers=headers,
    ).json()
    rejected_sid = rejected_run["session_id"]
    rejected_pid = rejected_run["proposals"][0]["proposal_id"]
    assert (
        user_client.post(
            f"/api/agent/sessions/{rejected_sid}/proposals/{rejected_pid}/reject",
            headers=headers,
        ).status_code
        == 200
    )

    report = collect_ai_feedback(runtime.session_factory)
    summary = report["summary"]
    assert summary["confirmed"] == 1 and summary["rejected"] == 1 and summary["failed"] == 0
    assert summary["decided_total"] == 2 and summary["confirmation_rate"] == 0.5
    assert summary["by_action"]["create_order"] == {"confirmed": 1, "rejected": 1, "failed": 0}
    assert len(report["agent_cases"]) == 1
    case = report["agent_cases"][0]
    assert case["source"] == "user_confirmed_feedback"
    assert case["expect"]["status"] == "proposed"
    assert case["expect"]["proposal_action"] == "create_order"
    assert case["expect"]["proposal_conditions"]["route"] == "福州-成都"
    assert "福州" in case["text"] and "成都" in case["text"]
    assert "[手机号]" in case["text"]
    assert len(report["review_queue"]) == 1
    assert report["review_queue"][0]["status"] == "rejected"

    serialized = json.dumps(report, ensure_ascii=False)
    assert "13800138000" not in serialized
    assert reg["user_id"] not in serialized
    assert confirmed_sid not in serialized and rejected_sid not in serialized
    assert confirmed_pid not in serialized and rejected_pid not in serialized

    # 脱敏后的确认用例可回流到全新离线运行时重放通过
    fresh = _build_eval_runtime()
    result = evaluate_runtime(
        fresh, {"version": "feedback-replay", "agent": report["agent_cases"]}
    )
    assert result["total"] == 1 and result["passed"] == 1 and result["accuracy"] == 1.0


def test_feedback_writer_and_cli_on_empty_database(tmp_path):
    report = {
        "version": "ww-ai-feedback-v1",
        "summary": {"confirmed": 0},
        "agent_cases": [],
        "review_queue": [],
    }
    written = write_feedback_outputs(
        report,
        output_path=tmp_path / "report.json",
        eval_output_path=tmp_path / "eval.json",
    )
    assert json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))["version"] == (
        "ww-ai-feedback-v1"
    )
    assert json.loads((tmp_path / "eval.json").read_text(encoding="utf-8"))["agent"] == []
    assert written["report"].endswith("report.json") and written["eval"].endswith("eval.json")

    db_path = (tmp_path / "feedback.db").as_posix()
    out = tmp_path / "cli_report.json"
    eval_out = tmp_path / "cli_eval.json"
    code = export_main(
        [
            "--database-url",
            f"sqlite:///{db_path}",
            "--output",
            str(out),
            "--eval-out",
            str(eval_out),
            "--replay",
        ]
    )
    assert code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["version"] == "ww-ai-feedback-v1"
    assert payload["summary"]["decided_total"] == 0

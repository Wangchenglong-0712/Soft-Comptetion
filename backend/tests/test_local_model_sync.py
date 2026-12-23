"""端云协同：前端端侧模型导出文件与后端权重一致性测试（防止重训后前后端漂移）。"""

from __future__ import annotations

import json
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
BACKEND_MODEL = BACKEND_ROOT / "app" / "ai_assets" / "local_intent_model.json"
FRONTEND_MODEL_JS = REPO_ROOT / "frontend" / "src" / "ai" / "localIntentModel.js"
FRONTEND_INFER_JS = REPO_ROOT / "frontend" / "src" / "utils" / "localIntent.js"


def _load_frontend_model() -> dict:
    raw = FRONTEND_MODEL_JS.read_text(encoding="utf-8")
    marker = "export const LOCAL_INTENT_MODEL = "
    assert marker in raw
    payload = raw.split(marker, 1)[1].strip().rstrip(";")
    return json.loads(payload)


def test_frontend_local_intent_model_matches_backend_weights():
    backend = json.loads(BACKEND_MODEL.read_text(encoding="utf-8"))
    frontend = _load_frontend_model()
    assert frontend["version"] == backend["version"] == "ww-local-intent-v1"
    assert frontend["feature_space"] == backend["feature_space"] == 512
    assert frontend["labels"] == backend["labels"] == ["create", "query", "cancel", "update", "other"]
    assert frontend["bias"] == backend["bias"]
    assert frontend["weights"] == backend["weights"]
    assert frontend["eval"]["accuracy"] == backend["eval"]["accuracy"]
    # 前端推理模块存在且复刻了相同特征与 softmax（SSR/单测由前端 node --test 覆盖）
    infer_source = FRONTEND_INFER_JS.read_text(encoding="utf-8")
    assert "extractFeatureIndices" in infer_source
    assert "predictIntent" in infer_source
    assert "u:" in infer_source and "b:" in infer_source and "k:" in infer_source
    assert "localIntentModel.js" in infer_source


def test_sync_script_exports_identical_model(tmp_path):
    from scripts.sync_local_model import export_frontend_model

    backend = json.loads(BACKEND_MODEL.read_text(encoding="utf-8"))
    out = export_frontend_model(backend, tmp_path / "model.js")
    raw = out.read_text(encoding="utf-8")
    payload = raw.split("export const LOCAL_INTENT_MODEL = ", 1)[1].strip().rstrip(";")
    assert json.loads(payload) == backend

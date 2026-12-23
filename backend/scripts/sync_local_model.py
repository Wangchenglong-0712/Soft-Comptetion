"""把后端端侧意图模型权重导出为前端 ES 模块（保持前后端端侧推理完全同构）。

用法（backend/ 目录）：
    C:\\miniconda3\\envs\\dasai\\python.exe -X utf8 scripts/sync_local_model.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT.parent / "frontend" / "src" / "ai" / "localIntentModel.js"


def export_frontend_model(model: dict, target: Path | None = None) -> Path:
    out = target or TARGET
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(model, ensure_ascii=False, separators=(",", ":"))
    out.write_text(
        "// 由 backend/scripts/sync_local_model.py 自动导出（与后端端侧模型权重保持一致，请勿手改）\n"
        f"export const LOCAL_INTENT_MODEL = {payload}\n",
        encoding="utf-8",
    )
    return out


def main() -> None:
    source = ROOT / "app" / "ai_assets" / "local_intent_model.json"
    model = json.loads(source.read_text(encoding="utf-8"))
    out = export_frontend_model(model)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    print(f"frontend local intent model exported: {out} ({out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()

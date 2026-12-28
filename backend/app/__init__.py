"""wingwatch（望航）— 把无聊的守候外包出去的实时盯票与出行提醒项目。"""

from pathlib import Path

_VERSION_FILE = Path(__file__).resolve().parents[2] / "VERSION"
try:
    __version__ = _VERSION_FILE.read_text(encoding="utf-8").strip() or "4.11.0"
except OSError:  # pragma: no cover - 打包缺失时回退到发布版本
    __version__ = "4.11.0"

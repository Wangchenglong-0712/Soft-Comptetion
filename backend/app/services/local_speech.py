"""服务端离线语音转文字服务：把浏览器录制的短 WAV 交给后端服务器操作系统自带识别引擎。

设计约束：
- 零云端、零新增依赖：Windows 使用系统自带的 System.Speech 桌面识别器（由
  ``scripts/sapi_transcribe.ps1`` 调用），音频只落在临时目录并在请求结束前删除；
- 非 Windows / 未安装识别包 / 关闭开关时返回明确的 unavailable 状态，前端回退
  浏览器能力或文字输入，绝不假装成功；
- 对上传音频做格式、时长、大小校验，并映射超时与识别失败为可读的中文提示。
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

SCRIPT_PATH = (
    Path(__file__).resolve().parents[2] / "scripts" / "sapi_transcribe.ps1"
)
_LANG_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$")
_ALLOWED_WAV_WIDTHS = {1, 2}
_ALLOWED_WAV_RATES = range(8000, 48001)


class LocalSpeechError(Exception):
    """带 HTTP 状态码与机器可读 code 的本地语音错误。"""

    def __init__(self, message: str, *, code: str = "asr_failed", status_code: int = 503):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def normalize_text(raw: Any) -> str:
    return " ".join(str(raw or "").split())


class LocalSpeechService:
    """Windows SAPI 本地语音识别封装（可注入平台/探测/执行器便于零网络测试）。"""

    def __init__(
        self,
        settings: Any,
        *,
        script_path: str | os.PathLike[str] | None = None,
        platform: str | None = None,
        which: Callable[[str], str | None] | None = None,
        runner: Callable[[list[str], float], Any] | None = None,
    ) -> None:
        self.settings = settings
        self.script_path = Path(script_path) if script_path else SCRIPT_PATH
        self.platform = platform or sys.platform
        self.which = which or shutil.which
        self.runner = runner

    def _powershell_path(self) -> str | None:
        for name in ("powershell.exe", "powershell", "pwsh.exe", "pwsh"):
            found = self.which(name)
            if found:
                return found
        return None

    def status(self) -> dict:
        """能力探测（不泄露路径细节之外的信息；前端据此决定是否启用服务端离线识别）。"""
        enabled = bool(self.settings.voice_local_asr_enabled)
        reason: str | None = None
        message = "服务端离线语音识别可用（音频仅在后端服务器临时处理并即时删除）"
        powershell = None
        if not enabled:
            reason, message = "disabled", "服务端离线语音识别已关闭"
        elif not str(self.platform).lower().startswith("win"):
            reason, message = "unsupported_platform", "服务端离线语音识别仅支持 Windows（System.Speech）；当前服务器将回退浏览器 Web Speech API"
        elif not self.script_path.is_file():
            reason, message = "missing_script", "服务端离线语音识别脚本缺失"
        else:
            powershell = self._powershell_path()
            if not powershell:
                reason, message = "powershell_unavailable", "未找到 PowerShell，无法调用系统语音识别"
        available = reason is None
        return {
            "enabled": enabled,
            "available": available,
            "engine": "windows-sapi" if available else None,
            "reason": reason,
            "message": message,
            "max_seconds": float(self.settings.voice_local_asr_max_seconds),
        }

    def _validate_wav(self, wav_bytes: bytes) -> float:
        max_bytes = int(self.settings.voice_local_asr_max_bytes)
        if not wav_bytes:
            raise LocalSpeechError("录音为空，请重新录音", code="empty_audio", status_code=422)
        if len(wav_bytes) > max_bytes:
            raise LocalSpeechError("录音过长，请缩短语音后重试", code="audio_too_large", status_code=413)
        try:
            with wave.open(io.BytesIO(wav_bytes), "rb") as reader:
                if reader.getcomptype() != "NONE":
                    raise LocalSpeechError(
                        "仅支持未压缩 PCM WAV 录音", code="invalid_audio", status_code=422
                    )
                channels = reader.getnchannels()
                width = reader.getsampwidth()
                rate = reader.getframerate()
                frames = reader.getnframes()
        except LocalSpeechError:
            raise
        except (wave.Error, EOFError, ValueError) as exc:
            raise LocalSpeechError(
                "录音格式不正确，请重新录音", code="invalid_audio", status_code=422
            ) from exc
        if channels not in (1, 2) or width not in _ALLOWED_WAV_WIDTHS or rate not in _ALLOWED_WAV_RATES:
            raise LocalSpeechError(
                "录音编码不受支持（需 8k–48kHz 单/双声道 PCM）",
                code="invalid_audio",
                status_code=422,
            )
        duration = frames / float(rate) if rate else 0.0
        if duration < 0.25:
            raise LocalSpeechError("录音太短，请说完后再停止", code="too_short", status_code=422)
        if duration > float(self.settings.voice_local_asr_max_seconds) + 0.5:
            raise LocalSpeechError("录音过长，请缩短语音后重试", code="audio_too_long", status_code=413)
        return duration

    def _run_powershell(self, cmd: list[str], timeout: float) -> Any:
        if self.runner is not None:
            return self.runner(cmd, timeout)
        kwargs: dict[str, Any] = {
            "capture_output": True,
            "timeout": timeout,
            "check": False,
        }
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if create_no_window:
            kwargs["creationflags"] = create_no_window
        return subprocess.run(cmd, **kwargs)

    def transcribe(self, wav_bytes: bytes, lang: str = "zh-CN") -> dict:
        """识别一段 WAV；失败抛出 LocalSpeechError（含可读中文与状态码）。"""
        status = self.status()
        if not status["available"]:
            raise LocalSpeechError(
                f"{status['message']}，请改用文字输入", code="unavailable", status_code=503
            )
        culture = (lang or "zh-CN").strip()
        if not _LANG_RE.match(culture):
            raise LocalSpeechError("不支持的语言参数", code="invalid_lang", status_code=422)
        duration = self._validate_wav(wav_bytes)
        powershell = self._powershell_path()
        if not powershell:  # 防御：探测与执行之间环境变化
            raise LocalSpeechError("未找到 PowerShell，无法调用系统语音识别", code="unavailable")

        timeout = float(self.settings.voice_local_asr_timeout_seconds)
        with tempfile.TemporaryDirectory(prefix="ww-voice-") as tmp_dir:
            input_path = Path(tmp_dir) / "input.wav"
            output_path = Path(tmp_dir) / "result.json"
            input_path.write_bytes(wav_bytes)
            cmd = [
                powershell,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(self.script_path),
                "-InputPath",
                str(input_path),
                "-OutputPath",
                str(output_path),
                "-Culture",
                culture,
            ]
            try:
                self._run_powershell(cmd, timeout)
            except subprocess.TimeoutExpired as exc:
                raise LocalSpeechError(
                    "服务端语音识别超时，请缩短语音或稍后重试",
                    code="timeout",
                    status_code=504,
                ) from exc
            except OSError as exc:
                logger.warning("local speech runner failed: %s", exc)
                raise LocalSpeechError(
                    "无法启动服务端语音识别，请改用文字输入",
                    code="runner_failed",
                    status_code=503,
                ) from exc
            if not output_path.is_file():
                logger.warning("local speech produced no output file")
                raise LocalSpeechError(
                    "服务端语音识别失败，请稍后重试或改用文字输入",
                    code="no_output",
                    status_code=503,
                )
            try:
                payload = json.loads(output_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                logger.warning("local speech output unreadable: %s", exc)
                raise LocalSpeechError(
                    "服务端语音识别结果异常，请改用文字输入",
                    code="bad_output",
                    status_code=503,
                ) from exc

        if not isinstance(payload, dict) or not payload.get("ok"):
            error = str((payload or {}).get("error") if isinstance(payload, dict) else "")
            if error == "NO_RECOGNIZER":
                raise LocalSpeechError(
                    "当前系统未安装可用的语音识别包（如 Windows 中文语音识别），请改用文字输入",
                    code="no_recognizer",
                    status_code=503,
                )
            logger.warning("local speech engine error: %s", error[:200] or "unknown")
            raise LocalSpeechError(
                "服务端语音识别失败，请稍后重试或改用文字输入",
                code="asr_failed",
                status_code=503,
            )
        text = normalize_text(payload.get("text"))
        try:
            confidence = float(payload.get("confidence") or 0.0)
        except (TypeError, ValueError):
            confidence = 0.0
        confidence = max(0.0, min(1.0, confidence))
        result = {
            "text": text,
            "recognized": bool(text),
            "confidence": round(confidence, 4),
            "engine": str(payload.get("engine") or "windows-sapi"),
            "culture": str(payload.get("culture") or culture),
            "duration_seconds": round(duration, 2),
        }
        if not text:
            result["reason"] = str(payload.get("reason") or "no-speech")
        return result

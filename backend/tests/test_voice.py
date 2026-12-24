"""服务端离线语音转文字：WAV 校验、脚本执行映射、API 鉴权/限流/隐私与降级（零网络）。"""

from __future__ import annotations

import io
import json
import subprocess
import wave
from pathlib import Path

import pytest

from app.config import Settings
from app.services.local_speech import LocalSpeechError, LocalSpeechService


def make_wav(seconds: float = 0.5, *, rate: int = 16000, seconds_override_frames: int | None = None) -> bytes:
    frames = int(seconds * rate) if seconds_override_frames is None else seconds_override_frames
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(b"\x00\x00" * max(0, frames))
    return buffer.getvalue()


def fake_powershell_which(name: str) -> str | None:
    if name in {"powershell.exe", "powershell"}:
        return "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    return None


def make_service(
    payload=None,
    *,
    runner=None,
    settings: Settings | None = None,
    platform: str = "win32",
    write_output: bool = True,
) -> LocalSpeechService:
    return LocalSpeechService(
        settings or Settings(database_url="sqlite://"),
        platform=platform,
        which=fake_powershell_which,
        runner=runner or make_runner(payload, write_output=write_output),
    )


def make_runner(payload=None, *, captured: dict | None = None, write_output: bool = True):
    def runner(cmd: list[str], timeout: float):
        input_path = Path(cmd[cmd.index("-InputPath") + 1])
        output_path = Path(cmd[cmd.index("-OutputPath") + 1])
        if captured is not None:
            captured.update(
                {
                    "cmd": cmd,
                    "timeout": timeout,
                    "input_exists": input_path.is_file(),
                    "input_bytes": input_path.read_bytes(),
                    "input_dir": input_path.parent,
                    "input_parent_exists_during_run": input_path.parent.is_dir(),
                }
            )
        if payload == "__timeout__":
            raise subprocess.TimeoutExpired(cmd, timeout)
        if payload == "__oserror__":
            raise OSError("powershell missing")
        if write_output:
            if payload == "__invalid_json__":
                output_path.write_text("{not-json", encoding="utf-8")
            elif payload is not None:
                output_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    return runner


def register_user(client) -> dict[str, str]:
    reg = client.post("/api/users/register").json()
    return {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}


def test_local_speech_status_reports_platform_and_switch_reasons():
    disabled = LocalSpeechService(
        Settings(database_url="sqlite://", voice_local_asr_enabled=False),
        platform="win32",
        which=fake_powershell_which,
    )
    info = disabled.status()
    assert info["enabled"] is False
    assert info["available"] is False
    assert info["reason"] == "disabled"
    assert info["engine"] is None

    linux = LocalSpeechService(
        Settings(database_url="sqlite://"),
        platform="linux",
        which=fake_powershell_which,
    )
    linux_info = linux.status()
    assert linux_info["available"] is False
    assert linux_info["reason"] == "unsupported_platform"

    missing_script = LocalSpeechService(
        Settings(database_url="sqlite://"),
        script_path="Z:/definitely-missing/sapi.ps1",
        platform="win32",
        which=fake_powershell_which,
    )
    assert missing_script.status()["reason"] == "missing_script"

    no_powershell = LocalSpeechService(
        Settings(database_url="sqlite://"),
        platform="win32",
        which=lambda name: None,
    )
    no_ps_info = no_powershell.status()
    assert no_ps_info["available"] is False
    assert no_ps_info["reason"] == "powershell_unavailable"

    ready = make_service()
    ready_info = ready.status()
    assert ready_info["available"] is True
    assert ready_info["engine"] == "windows-sapi"
    assert ready_info["max_seconds"] == 15.0


def test_local_speech_wav_validation_rejects_bad_input():
    service = make_service()

    with pytest.raises(LocalSpeechError) as empty_exc:
        service.transcribe(b"")
    assert empty_exc.value.code == "empty_audio"
    assert empty_exc.value.status_code == 422

    with pytest.raises(LocalSpeechError) as bad_exc:
        service.transcribe(b"not a wav file")
    assert bad_exc.value.code == "invalid_audio"
    assert bad_exc.value.status_code == 422

    too_short = make_wav(seconds_override_frames=100)
    with pytest.raises(LocalSpeechError) as short_exc:
        service.transcribe(too_short)
    assert short_exc.value.code == "too_short"
    assert short_exc.value.status_code == 422

    settings = Settings(database_url="sqlite://", voice_local_asr_max_bytes=10_000)
    with pytest.raises(LocalSpeechError) as large_exc:
        make_service(settings=settings).transcribe(make_wav(1.0))
    assert large_exc.value.code == "audio_too_large"
    assert large_exc.value.status_code == 413

    long_settings = Settings(database_url="sqlite://", voice_local_asr_max_seconds=1.0)
    with pytest.raises(LocalSpeechError) as long_exc:
        make_service(settings=long_settings).transcribe(make_wav(2.0))
    assert long_exc.value.code == "audio_too_long"
    assert long_exc.value.status_code == 413

    with pytest.raises(LocalSpeechError) as lang_exc:
        service.transcribe(make_wav(0.5), lang="bad lang!")
    assert lang_exc.value.code == "invalid_lang"
    assert lang_exc.value.status_code == 422


def test_local_speech_unavailable_platform_returns_guided_error():
    service = LocalSpeechService(
        Settings(database_url="sqlite://"),
        platform="linux",
        which=fake_powershell_which,
        runner=make_runner({"ok": True, "text": "不会执行"}),
    )
    with pytest.raises(LocalSpeechError) as exc:
        service.transcribe(make_wav(0.5))
    assert exc.value.code == "unavailable"
    assert exc.value.status_code == 503
    assert "仅支持 Windows" in str(exc.value)


def test_local_speech_transcribe_passes_wav_and_cleans_temp_files():
    captured: dict = {}
    payload = {
        "ok": True,
        "text": "  明天   福州飞成都 预算800 ",
        "confidence": 0.87654,
        "culture": "zh-CN",
        "engine": "windows-sapi",
    }
    settings = Settings(database_url="sqlite://", voice_local_asr_timeout_seconds=17.5)
    service = make_service(
        payload,
        settings=settings,
        runner=make_runner(payload, captured=captured),
    )
    wav = make_wav(0.75)
    result = service.transcribe(wav, lang="zh-CN")
    assert result["text"] == "明天 福州飞成都 预算800"
    assert result["recognized"] is True
    assert result["confidence"] == 0.8765
    assert result["engine"] == "windows-sapi"
    assert result["culture"] == "zh-CN"
    assert result["duration_seconds"] == 0.75
    assert "reason" not in result
    assert captured["input_exists"] is True
    assert captured["input_bytes"] == wav
    assert captured["timeout"] == 17.5
    assert captured["input_parent_exists_during_run"] is True
    cmd = captured["cmd"]
    assert "-NoProfile" in cmd and "-NonInteractive" in cmd
    assert str(service.script_path) in cmd
    assert cmd[cmd.index("-Culture") + 1] == "zh-CN"
    # 请求结束即清理临时输入/输出目录（音频不落盘）
    assert not captured["input_dir"].exists()


def test_local_speech_maps_engine_outcomes_and_failures():
    wav = make_wav(0.5)

    no_speech = make_service(
        {"ok": True, "text": "   ", "confidence": 0, "reason": "no-speech", "culture": "zh-CN"}
    ).transcribe(wav)
    assert no_speech["text"] == ""
    assert no_speech["recognized"] is False
    assert no_speech["reason"] == "no-speech"
    assert no_speech["confidence"] == 0.0

    with pytest.raises(LocalSpeechError) as no_rec:
        make_service({"ok": False, "error": "NO_RECOGNIZER"}).transcribe(wav)
    assert no_rec.value.code == "no_recognizer"
    assert no_rec.value.status_code == 503
    assert "语音识别包" in str(no_rec.value)

    with pytest.raises(LocalSpeechError) as engine_err:
        make_service({"ok": False, "error": "some engine failure"}).transcribe(wav)
    assert engine_err.value.code == "asr_failed"
    assert engine_err.value.status_code == 503

    with pytest.raises(LocalSpeechError) as bad_json:
        make_service("__invalid_json__").transcribe(wav)
    assert bad_json.value.code == "bad_output"

    with pytest.raises(LocalSpeechError) as no_output:
        make_service({"ok": True, "text": "never written"}, write_output=False).transcribe(wav)
    assert no_output.value.code == "no_output"

    with pytest.raises(LocalSpeechError) as timed_out:
        make_service("__timeout__").transcribe(wav)
    assert timed_out.value.code == "timeout"
    assert timed_out.value.status_code == 504

    with pytest.raises(LocalSpeechError) as runner_failed:
        make_service("__oserror__").transcribe(wav)
    assert runner_failed.value.code == "runner_failed"
    assert runner_failed.value.status_code == 503


def test_voice_api_status_auth_content_type_and_size_guards(runtime, user_client):
    status = user_client.get("/api/voice/status")
    assert status.status_code == 200
    body = status.json()
    assert "local_asr" in body and "privacy" in body
    assert isinstance(body["local_asr"]["available"], bool)
    assert body["local_asr"]["max_seconds"] == 15.0

    wav = make_wav(0.5)
    # 未认证：401（上传不匿名开放）
    unauth = user_client.post(
        "/api/voice/transcribe",
        content=wav,
        headers={"Content-Type": "audio/wav"},
    )
    assert unauth.status_code == 401

    headers = register_user(user_client)
    bad_type = user_client.post(
        "/api/voice/transcribe",
        content=wav,
        headers={**headers, "Content-Type": "text/plain"},
    )
    assert bad_type.status_code == 415

    empty = user_client.post(
        "/api/voice/transcribe",
        content=b"",
        headers={**headers, "Content-Type": "audio/wav"},
    )
    assert empty.status_code == 422

    invalid_lang = user_client.post(
        "/api/voice/transcribe?lang=bad%20lang",
        content=wav,
        headers={**headers, "Content-Type": "audio/wav"},
    )
    assert invalid_lang.status_code == 422

    runtime.settings.voice_local_asr_max_bytes = 64
    runtime.local_speech = make_service()
    too_large = user_client.post(
        "/api/voice/transcribe",
        content=wav,
        headers={**headers, "Content-Type": "audio/wav"},
    )
    assert too_large.status_code == 413


def test_voice_api_transcribes_with_local_service_and_maps_errors(runtime, user_client):
    headers = register_user(user_client)
    wav = make_wav(0.5)
    runtime.local_speech = make_service(
        {
            "ok": True,
            "text": "明天福州飞成都预算800两张",
            "confidence": 0.91,
            "culture": "zh-CN",
            "engine": "windows-sapi",
        }
    )
    ok = user_client.post(
        "/api/voice/transcribe?lang=zh-CN",
        content=wav,
        headers={**headers, "Content-Type": "audio/wav"},
    )
    assert ok.status_code == 200, ok.text
    data = ok.json()
    assert data["text"] == "明天福州飞成都预算800两张"
    assert data["lang"] == "zh-CN"
    assert data["engine"] == "windows-sapi"
    assert "即时删除" in data["privacy"]

    runtime.local_speech = make_service({"ok": False, "error": "NO_RECOGNIZER"})
    no_recognizer = user_client.post(
        "/api/voice/transcribe",
        content=wav,
        headers={**headers, "Content-Type": "audio/wav"},
    )
    assert no_recognizer.status_code == 503
    assert "语音识别包" in no_recognizer.json()["detail"]

    runtime.local_speech = make_service("__timeout__")
    timeout = user_client.post(
        "/api/voice/transcribe",
        content=wav,
        headers={**headers, "Content-Type": "audio/wav"},
    )
    assert timeout.status_code == 504

    runtime.local_speech = LocalSpeechService(
        runtime.settings,
        platform="linux",
        which=fake_powershell_which,
    )
    unavailable = user_client.post(
        "/api/voice/transcribe",
        content=wav,
        headers={**headers, "Content-Type": "audio/wav"},
    )
    assert unavailable.status_code == 503
    assert "不支持" in unavailable.json()["detail"] or "仅支持" in unavailable.json()["detail"]


def test_voice_api_rate_limits_per_user_ip(runtime, user_client):
    headers = register_user(user_client)
    runtime.settings.voice_rate_limit_per_minute = 1
    runtime.local_speech = make_service(
        {"ok": True, "text": "测试", "confidence": 0.5, "culture": "zh-CN"}
    )
    wav = make_wav(0.5)
    first = user_client.post(
        "/api/voice/transcribe",
        content=wav,
        headers={**headers, "Content-Type": "audio/wav"},
    )
    assert first.status_code == 200
    second = user_client.post(
        "/api/voice/transcribe",
        content=wav,
        headers={**headers, "Content-Type": "audio/wav"},
    )
    assert second.status_code == 429
    assert "频繁" in second.json()["detail"]

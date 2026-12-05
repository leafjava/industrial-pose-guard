"""系统语音播报。

除了把话喊出去，还要回答老板最关心的第二个问题：**喇叭到底喊出来没有**。

所以这里会记录播报状态（就绪 / 正在播报 / 已播报 / 播报关闭 / 播报失败），
队列满或系统语音不可用时都会显式暴露成失败，而不是悄悄丢掉。
"""

from __future__ import annotations

import platform
import queue
import shutil
import subprocess
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple


class Speaker:
    def __init__(self, enabled: bool = True, rate: int = 190):
        self.enabled = enabled
        self.rate = int(rate)
        self._queue: "queue.Queue[Optional[Tuple[str, Optional[str]]]]" = queue.Queue(maxsize=20)
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._state = "disabled" if not enabled else "idle"
        self._current_message = ""
        self._last_message = ""
        self._last_event_id: Optional[str] = None
        self._last_spoken_at: Optional[str] = None
        self._last_finished_at: Optional[str] = None
        self._error: Optional[str] = None
        if enabled:
            self._thread = threading.Thread(target=self._worker, name="voice-alerts", daemon=True)
            self._thread.start()

    # ───────────── 对外接口 ─────────────

    def speak(self, message: str, event_id: Optional[str] = None) -> bool:
        """排队播报。返回是否真的喊出去了（队列满、语音关闭都算没喊出去）。"""
        if not self.enabled:
            with self._lock:
                self._state = "disabled"
                self._error = "当前配置未开启语音播报"
            return False
        try:
            self._queue.put_nowait((message, event_id))
        except queue.Full:
            with self._lock:
                self._state = "error"
                self._error = "播报队列已满，这条告警没有喊出去"
            return False
        return True

    def status(self) -> Dict[str, Any]:
        """给前端看的播报状态。"""
        with self._lock:
            return {
                "enabled": self.enabled,
                "state": self._state,
                "current_message": self._current_message,
                "last_message": self._last_message,
                "last_event_id": self._last_event_id,
                "last_spoken_at": self._last_spoken_at,
                "last_finished_at": self._last_finished_at,
                "error": self._error,
                "queue_depth": self._queue.qsize(),
            }

    def close(self) -> None:
        if self._thread is None:
            return
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        self._thread.join(timeout=3)

    # ───────────── 内部 ─────────────

    def _worker(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            message, event_id = item
            with self._lock:
                self._state = "speaking"
                self._current_message = message
                self._last_message = message
                self._last_event_id = event_id
                self._last_spoken_at = datetime.now(timezone.utc).isoformat()
                self._last_finished_at = None
                self._error = None
            spoken = self._speak_out(message)
            with self._lock:
                self._last_finished_at = datetime.now(timezone.utc).isoformat()
                self._current_message = ""
                if not spoken:
                    self._state = "error"
                    self._error = "系统语音不可用，这条告警没有喊出去"
                elif self._queue.empty():
                    self._state = "idle"

    def _speak_out(self, message: str) -> bool:
        command = self._command(message)
        if not command:
            return False
        try:
            result = subprocess.run(command, check=False, timeout=30)
            return result.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _command(self, message: str) -> Optional[list[str]]:
        system = platform.system()
        if system == "Darwin" and shutil.which("say"):
            return ["say", "-r", str(self.rate), message]
        if shutil.which("espeak-ng"):
            return ["espeak-ng", "-s", str(self.rate), message]
        if shutil.which("espeak"):
            return ["espeak", "-s", str(self.rate), message]
        if system == "Windows":
            escaped = message.replace("'", "''")
            script = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                f"$s.Speak('{escaped}')"
            )
            return ["powershell", "-NoProfile", "-Command", script]
        return None

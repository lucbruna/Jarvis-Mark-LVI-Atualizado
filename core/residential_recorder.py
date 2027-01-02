"""Gravador RTSP contínuo por câmera (segmentado, áudio+vídeo real via ffmpeg).

Usa ffmpeg em subprocesso com -c copy (sem transcodificação) para preservar FPS
real e áudio quando disponível. Segmenta em arquivos MP4 rotativos.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from collections import deque
import time
from pathlib import Path
from typing import Optional

from core.residential_vision import (
    SNAPSHOT_DIR, RECORDINGS_DIR, _SEGMENT_SECONDS, camera_url,
    load_cameras, resolve_camera, validate_target, cleanup_recordings,
    _restrict_permissions, redact,
)

_FFMPEG = None
_FFMPEG_LOCK = threading.Lock()


def _ffmpeg_bin() -> str:
    global _FFMPEG
    with _FFMPEG_LOCK:
        if _FFMPEG:
            return _FFMPEG
        exe = shutil.which("ffmpeg")
        if not exe:
            # common WinGet location
            base = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
            if base.exists():
                candidates = sorted(base.glob("**/ffmpeg.exe"), reverse=True)
                for c in candidates:
                    if "bin" in str(c).lower():
                        exe = str(c)
                        break
        _FFMPEG = exe or "ffmpeg"
        return _FFMPEG


class RTSPRecorder:
    """Um gravador por câmera. Mantém ffmpeg rodando e rotaciona segmentos."""

    def __init__(self, camera_id: str, segment_seconds: int = int(_SEGMENT_SECONDS)):
        self.camera_id = str(camera_id)
        self.segment_seconds = max(30, int(segment_seconds))
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._last_error = ""
        self._started_at = 0.0
        self._restarts = 0

    @property
    def running(self) -> bool:
        with self._lock:
            return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    @property
    def last_error(self) -> str:
        return self._last_error

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, daemon=True,
                                            name=f"jarvis-rec-{self.camera_id[:8]}")
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        proc = None
        with self._lock:
            proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=timeout)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=max(1.0, timeout))
                except Exception:
                    pass
        th = self._thread
        if th and th.is_alive():
            th.join(timeout=timeout)

    def _build_cmd(self, cam: dict) -> list[str]:
        url = camera_url(cam)
        allowed = cam.get("allowed_subnets")
        validate_target(url, allowed)
        RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^a-zA-Z0-9_-]", "_", str(cam.get("id") or "cam"))[:24]
        # ffmpeg segment pattern
        pattern = str(RECORDINGS_DIR / f"{safe}_%Y%m%d_%H%M%S.mp4")
        ff = _ffmpeg_bin()
        latest = str(RECORDINGS_DIR / f"{safe}_latest.jpg")
        cmd = [
            ff, "-hide_banner", "-loglevel", "warning",
            "-threads", "1",
            "-rtsp_transport", "tcp",
            "-stimeout", "5000000",
            "-analyzeduration", "2000000",
            "-probesize", "1000000",
            "-i", url,
            "-map", "0:v?", "-map", "0:a?",
            "-c", "copy",
            "-movflags", "+faststart",
            "-f", "segment",
            "-segment_time", str(self.segment_seconds),
            "-segment_format", "mp4",
            "-strftime", "1",
            "-reset_timestamps", "1",
            pattern,
            "-map", "0:v:0", "-an",
            "-vf", "fps=1/10,scale=480:-2",
            "-q:v", "5",
            "-threads", "1",
            "-update", "1",
            latest,
        ]
        return cmd

    def _run(self) -> None:
        backoff = 3.0
        while not self._stop.is_set():
            proc = None
            stderr_thread = None
            try:
                cam = resolve_camera(self.camera_id)
                if not cam or not cam.get("enabled", True):
                    if self._stop.wait(5.0):
                        break
                    continue
                cmd = self._build_cmd(cam)
                creationflags = 0
                startupinfo = None
                if os.name == "nt":
                    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    creationflags |= getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)
                    startupinfo = subprocess.STARTUPINFO()
                    startupinfo.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    creationflags=creationflags,
                    startupinfo=startupinfo,
                )
                # Drenar stderr continuamente: um PIPE sem consumidor pode
                # encher e bloquear o FFmpeg enquanto o processo ainda está ativo.
                stderr_tail = deque(maxlen=16)
                if proc.stderr is not None:
                    def _drain_stderr():
                        try:
                            while True:
                                # read1 retorna o que já está disponível no pipe;
                                # BufferedReader.read(1024) pode esperar 1024 bytes.
                                reader = getattr(proc.stderr, "read1", proc.stderr.read)
                                chunk = reader(1024)
                                if not chunk:
                                    break
                                stderr_tail.append(chunk)
                        except Exception:
                            pass
                    stderr_thread = threading.Thread(
                        target=_drain_stderr, daemon=True,
                        name=f"jarvis-ffmpeg-log-{self.camera_id[:8]}",
                    )
                    stderr_thread.start()
                with self._lock:
                    self._proc = proc
                    self._started_at = time.time()
                # wait while running
                while not self._stop.is_set():
                    rc = proc.poll()
                    if rc is not None:
                        if stderr_thread is not None:
                            stderr_thread.join(timeout=1.0)
                        err = b"".join(stderr_tail).decode("utf-8", errors="ignore").strip()
                        safe_err = redact(err) if err else ""
                        self._last_error = (safe_err[-400:] if safe_err else
                                            f"FFmpeg encerrou com código {rc}.")
                        break
                    time.sleep(1.0)
                if self._stop.is_set():
                    break
                self._restarts += 1
                # cleanup empty segments best-effort
                try:
                    cleanup_recordings()
                except Exception:
                    pass
                if self._stop.wait(backoff):
                    break
                backoff = min(30.0, backoff * 1.7)
            except Exception as e:
                self._last_error = redact(str(e))[:300]
                if self._stop.wait(backoff):
                    break
                backoff = min(30.0, backoff * 1.7)
            finally:
                if proc is not None and proc.poll() is None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=3)
                    except Exception:
                        try:
                            proc.kill()
                            proc.wait(timeout=3)
                        except Exception:
                            pass
                if proc is not None and getattr(proc, "stderr", None) is not None:
                    try:
                        proc.stderr.close()
                    except Exception:
                        pass
                if "stderr_thread" in locals() and stderr_thread is not None:
                    stderr_thread.join(timeout=0.5)
                with self._lock:
                    if self._proc is proc:
                        self._proc = None


class RecorderManager:
    """Gerencia gravadores RTSP por câmera."""

    def __init__(self):
        self._recorders: dict[str, RTSPRecorder] = {}
        self._lock = threading.RLock()

    def start_all(self) -> None:
        cams = load_cameras()
        with self._lock:
            wanted = {str(c.get("id")) for c in cams if c.get("enabled", True)}
            for cid in wanted:
                rec = self._recorders.get(cid)
                if rec is None:
                    rec = RTSPRecorder(cid)
                    self._recorders[cid] = rec
                rec.start()
            # stop removed/disabled
            for cid in list(self._recorders.keys()):
                if cid not in wanted:
                    try:
                        self._recorders[cid].stop()
                    except Exception:
                        pass
                    self._recorders.pop(cid, None)

    def stop_all(self) -> None:
        with self._lock:
            recs = list(self._recorders.values())
            self._recorders.clear()
        for r in recs:
            try:
                r.stop()
            except Exception:
                pass

    def stop_camera(self, camera_id: str) -> None:
        with self._lock:
            rec = self._recorders.pop(str(camera_id), None)
        if rec:
            rec.stop()

    def start_camera(self, camera_id: str) -> None:
        with self._lock:
            rec = self._recorders.get(str(camera_id))
            if rec is None:
                rec = RTSPRecorder(str(camera_id))
                self._recorders[str(camera_id)] = rec
            rec.start()

    def status(self) -> dict[str, dict]:
        with self._lock:
            items = list(self._recorders.items())
        out = {}
        for cid, rec in items:
            out[cid] = {"running": rec.running, "error": rec.last_error}
        return out


_MANAGER: Optional[RecorderManager] = None
_MANAGER_LOCK = threading.Lock()


def get_recorder_manager() -> RecorderManager:
    global _MANAGER
    with _MANAGER_LOCK:
        if _MANAGER is None:
            _MANAGER = RecorderManager()
        return _MANAGER

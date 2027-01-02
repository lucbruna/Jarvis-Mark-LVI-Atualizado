"""Live RTSP audio+video reader for LAN cameras (PyAV + sounddevice).

OpenCV's VideoCapture decodes video only. This module demuxes both streams with
PyAV, emits JPEG frames for the Qt HUD and plays audio through PortAudio while
the live view is open. Credentials live only in memory and are redacted from
status/error strings.
"""
from __future__ import annotations

import threading
import time

from core import residential_vision as rv

_AUDIO_RATE = 16000


class LiveStream:
    """Bounded RTSP reader delivering video JPEG bytes and PCM audio."""

    def __init__(self, url: str, on_video, open_timeout_ms: int = 5000,
                 read_timeout_ms: int = 5000, allowed_subnets=(), audio: bool = True,
                 on_audio_change=None, camera_id: str = "",
                 fps: float = 10.0, max_width: int = 960):
        self._url = url
        self._on_video = on_video
        self._on_audio_change = on_audio_change
        self._camera_id = str(camera_id or "")
        self._open_timeout = max(1.0, min(60.0, float(open_timeout_ms) / 1000.0))
        self._read_timeout = max(1.0, min(60.0, float(read_timeout_ms) / 1000.0))
        self._allowed_subnets = allowed_subnets
        self._fps = max(1.0, min(30.0, float(fps)))
        self._max_width = max(160, int(max_width))
        self._audio_requested = bool(audio)
        self._audio_retry_at = 0.0
        self._audio_unavailable = False
        self._stop = threading.Event()
        self._thread = None
        self._container = None
        self._audio_out = None
        self._sd = None
        self.audio_enabled = False
        """True once the audio output stream is playing."""
        self.audio_error = ""
        """Redacted reason why audio was not played, if any."""
        self.last_error = ""
        """Redacted fatal error, empty on success."""
        self.status = ""
        """Human-readable status: 'AO VIVO', 'ERRO: ...' or ''."""

    @property
    def running(self) -> bool:
        """True while the RTSP worker thread is actively running."""
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="JarvisResidentialAVStream"
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._cleanup()
        if self._thread and self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)

    def _cleanup(self) -> None:
        container = self._container
        self._container = None
        if container is not None:
            try:
                container.close()
            except Exception:
                pass
        out = self._audio_out
        self._audio_out = None
        if out is not None:
            try:
                out.close()
            except Exception:
                pass

    def _notify_audio(self) -> None:
        cb = self._on_audio_change
        if cb is not None:
            try:
                cb(self.audio_enabled, self.audio_error)
            except Exception:
                pass

    def _open_audio_output(self):
        out = self._sd.RawOutputStream(
            channels=1, samplerate=_AUDIO_RATE, dtype="int16", latency=0.25
        )
        out.start()
        self._audio_out = out
        self.audio_enabled = True
        self._notify_audio()
        return out

    def _play_audio(self, av, frame, resampler) -> bool:
        """Resample and write one decoded audio frame; recover output on errors."""
        if self._audio_unavailable:
            return False
        try:
            if self._audio_out is None or getattr(self._audio_out, "stopped", False):
                self._open_audio_output()
            resampled = resampler.resample(frame)
            if not isinstance(resampled, (list, tuple)):
                resampled = [resampled]
            import numpy as np
            for af in resampled:
                if af is None:
                    continue
                pcm = np.ascontiguousarray(af.to_ndarray().reshape(-1), dtype=np.int16)
                if pcm.size:
                    self._audio_out.write(pcm)
            return True
        except Exception as exc:
            self.audio_enabled = False
            self.audio_error = rv.redact(str(exc))
            self._audio_retry_at = time.monotonic() + 0.8
            self._notify_audio()
            out = self._audio_out
            self._audio_out = None
            if out is not None:
                try:
                    out.close()
                except Exception:
                    pass
            return False

    def _run(self) -> None:
        try:
            import av
            import cv2
        except Exception as exc:
            self.last_error = rv.redact(str(exc))
            self.status = "ERRO: " + self.last_error
            return
        try:
            pinned = rv.validate_target(self._url, self._allowed_subnets)
            url = rv._replace_host(self._url, pinned)
            container = av.open(
                url,
                options={
                    "rtsp_transport": "tcp",
                    "fflags": "nobuffer",
                    "flags": "low_delay",
                    "max_delay": "500000",
                },
                timeout=self._read_timeout,
            )
            self._container = container
            self.status = "AO VIVO"
            resampler = None
            if self._audio_requested and container.streams.audio:
                try:
                    import sounddevice as sd
                    self._sd = sd
                    resampler = av.AudioResampler(
                        format="s16", layout="mono", rate=_AUDIO_RATE
                    )
                except Exception as exc:
                    self.audio_error = rv.redact(str(exc))
                    self._audio_unavailable = True
            else:
                self.audio_error = ""
                self._audio_unavailable = True  # camera has no audio stream
            last_frame = 0.0
            min_interval = 1.0 / self._fps
            for packet in container.demux(video=0, audio=0):
                if self._stop.is_set():
                    break
                try:
                    frames = packet.decode()
                except Exception:
                    continue
                for frame in frames:
                    if self._stop.is_set():
                        break
                    if isinstance(frame, av.VideoFrame):
                        now = time.monotonic()
                        if now - last_frame < min_interval:
                            continue
                        try:
                            # Reduz antes de converter para numpy: decodificar 4K
                            # inteiro e fazer JPEG a cada frame sobrecarrega a CPU
                            # e causa engasgos na voz do JARVIS.
                            src_w = int(getattr(frame, "width", 0) or 0)
                            if src_w > self._max_width:
                                scale = self._max_width / float(src_w)
                                dst_w = self._max_width
                                dst_h = max(2, int(round(int(frame.height) * scale / 2.0) * 2))
                                reformat = getattr(frame, "reformat", None)
                                if callable(reformat):
                                    frame = reformat(width=dst_w, height=dst_h, format="bgr24")
                                    arr = frame.to_ndarray(format="bgr24")
                                else:
                                    arr = frame.to_ndarray(format="bgr24")
                                    arr = cv2.resize(arr, (dst_w, dst_h),
                                                     interpolation=cv2.INTER_AREA)
                            else:
                                arr = frame.to_ndarray(format="bgr24")
                            ok, encoded = cv2.imencode(
                                ".jpg", arr, [int(cv2.IMWRITE_JPEG_QUALITY), 72]
                            )
                        except Exception:
                            continue
                        if ok:
                            last_frame = now
                            jpeg = encoded.tobytes()
                            try:
                                if self._camera_id:
                                    rv.publish_frame(self._camera_id, jpeg=jpeg, bgr=arr)
                            except Exception:
                                pass
                            self._on_video(jpeg)
                    elif isinstance(frame, av.AudioFrame) and resampler is not None:
                        if time.monotonic() >= self._audio_retry_at:
                            try:
                                self._play_audio(av, frame, resampler)
                            except Exception:
                                pass
        except Exception as exc:
            self.last_error = rv.redact(str(exc))
            self.status = "ERRO: " + self.last_error
        finally:
            self._cleanup()

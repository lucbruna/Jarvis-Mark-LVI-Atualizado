"""Safe local MP4 recording helpers for residential camera streams."""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path


def recording_path(base_dir, camera_id: str, now=None) -> Path:
    """Build a timestamped MP4 path without using camera URLs or credentials."""
    stamp = now or datetime.now()
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(camera_id or "camera"))[:40]
    folder = Path(base_dir) / "Recordings"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{stamp:%Y%m%d_%H%M%S}_{safe_id}.mp4"


def open_mp4_writer(cv2_module, path, frame, fps: float = 20.0):
    """Create an MP4 writer using the incoming frame dimensions."""
    if frame is None or len(frame.shape) < 2:
        raise ValueError("Frame de vídeo inválido para gravação.")
    height, width = frame.shape[:2]
    if width < 2 or height < 2:
        raise ValueError("Resolução inválida para gravação.")
    try:
        frame_rate = float(fps)
    except (TypeError, ValueError):
        frame_rate = 20.0
    if not 1.0 <= frame_rate <= 60.0:
        frame_rate = 20.0
    writer = cv2_module.VideoWriter(
        str(path), cv2_module.VideoWriter_fourcc(*"mp4v"),
        frame_rate, (int(width), int(height)),
    )
    if not writer.isOpened():
        writer.release()
        raise RuntimeError("O codec MP4 não pôde iniciar a gravação.")
    return writer


def list_recordings(base_dir, limit: int = 100) -> list[Path]:
    """Return newest local MP4 recordings, bounded to a reasonable history size."""
    folder = Path(base_dir) / "Recordings"
    if not folder.is_dir():
        return []
    try:
        maximum = max(1, min(500, int(limit)))
    except (TypeError, ValueError):
        maximum = 100
    files = (path for path in folder.iterdir()
             if path.is_file() and path.suffix.lower() == ".mp4")
    return sorted(files, key=lambda path: path.stat().st_mtime, reverse=True)[:maximum]

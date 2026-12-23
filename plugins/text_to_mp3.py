"""
JARVIS plugin - turn text into a real MP3 audio file the user can keep.

The gap this closes: asked for "um mp3 falando X", the assistant had no
honest way to produce one — text-to-speech existed only as live playback,
and the video tools' audio extraction reported success without checking
ffmpeg's exit code or saying where the file went (and a WAV named .mp3 is
what came out). This plugin does the whole job observably:

  synth  the system's own voice (providers.tts_system, SAPI on Windows)
         renders the text to WAV bytes in a worker thread;
  encode the WAV is decoded with the stdlib `wave` module and encoded to
         real MP3 with lameenc (bundled encoder, no external binary), with
         an ffmpeg fallback when lameenc is absent;
  save   ~/Music/JARVIS/<slug>-<timestamp>.mp3 (folder created on demand,
         or a named folder: music/desktop/documents/downloads), the file
         is validated (size + MP3 frame sync / ID3) and revealed in the
         file explorer;
  report the FULL PATH is in the result, so the assistant can say exactly
         where the file is — "não sei onde foi parar" cannot happen.

Synthesis/encoding run on a daemon thread (a long narration takes
seconds); completion is announced through player.request_say when the
bridge exists, and always through write_log + the returned started line.
"""
from __future__ import annotations

import re
import subprocess
import threading
import time
import wave
from io import BytesIO
from pathlib import Path

from core import outcome

_TOOL = "text_to_mp3"

PLUGIN = {
    "name": _TOOL,
    "description": (
        "Creates a real MP3 AUDIO FILE from text (narration with the system "
        "voice) and saves it, returning the full path. Use for: 'cria um mp3 "
        "falando...', 'gera um áudio mp3 do texto', 'narra esse texto em mp3', "
        "'transforma esse texto em áudio pra eu baixar', 'make an mp3 of this "
        "text', 'read this aloud and save it as mp3'. The file lands in "
        "~/Music/JARVIS (or the folder named in 'folder') and the result "
        "says exactly where. Do NOT use for extracting audio from a video "
        "(file_processor extract_audio) or for changing your live voice "
        "(voice picker in SETUP)."
    ),
    "brief": "Texto vira arquivo MP3 de verdade (voz do sistema), salvo em Música/JARVIS com caminho completo na resposta.",
    "behavior": "NON_BLOCKING",
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "text": {
                "type": "STRING",
                "description": "The exact text to narrate into the MP3 file.",
            },
            "voice": {
                "type": "STRING",
                "description": "Optional system voice name (substring match). Empty = default voice.",
            },
            "folder": {
                "type": "STRING",
                "description": "Optional folder: music (default, ~/Music/JARVIS), desktop, documents, downloads, or an absolute path.",
            },
            "name": {
                "type": "STRING",
                "description": "Optional base file name (without extension).",
            },
        },
        "required": ["text"],
    },
}


def _synth_wav(text: str, voice: str = "") -> bytes:
    """System-voice WAV bytes for the text. The seam tests stub."""
    from providers.tts_system import SystemTTS
    return SystemTTS({"voice": voice or ""})._synth_blocking(text)


def _decode_wav(wav_bytes: bytes) -> tuple[bytes, int]:
    """(mono int16 PCM, sample rate) from WAV bytes, stdlib only."""
    with wave.open(BytesIO(wav_bytes), "rb") as w:
        nch, sw, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if sw != 2:
        raise RuntimeError(f"expected 16-bit WAV from the speech engine, got {sw * 8}-bit")
    if nch > 1:
        import numpy as np
        pcm = np.frombuffer(raw, dtype=np.int16).reshape(-1, nch).mean(axis=1).astype(np.int16)
        raw = pcm.tobytes()
    return raw, rate


def _encode_mp3(pcm: bytes, rate: int, out: Path) -> None:
    """Real MP3 bytes to `out`: lameenc first, ffmpeg fallback second."""
    try:
        import lameenc
        enc = lameenc.Encoder()
        enc.set_bit_rate(128)
        enc.set_in_sample_rate(rate)
        enc.set_channels(1)
        enc.set_quality(2)
        data = enc.encode(pcm) + enc.flush()
        if data:
            out.write_bytes(data)
            return
    except ImportError:
        pass
    # Fallback: hand the WAV to ffmpeg (written by _make_mp3's caller path).
    raise RuntimeError("lameenc não instalado e encoder MP3 indisponível — rode: pip install lameenc")


def _encode_via_ffmpeg(wav_bytes: bytes, out: Path) -> None:
    import shutil, tempfile, os
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("nem lameenc nem ffmpeg encontrados — rode: pip install lameenc")
    with tempfile.TemporaryDirectory() as td:
        w = Path(td) / "in.wav"
        w.write_bytes(wav_bytes)
        r = subprocess.run([exe, "-i", str(w), "-codec:a", "libmp3lame",
                            "-q:a", "2", str(out), "-y"],
                           capture_output=True, text=True, timeout=300)
        if r.returncode != 0 or not out.exists() or out.stat().st_size == 0:
            tail = (r.stderr or "").strip().splitlines()
            raise RuntimeError(f"ffmpeg falhou: {tail[-1][:250] if tail else r.returncode}")


def _is_mp3(path: Path) -> bool:
    try:
        head = path.read_bytes()[:3]
    except Exception:
        return False
    return head == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)


def _first_writable(candidates: list[Path]) -> Path:
    """First candidate that can actually be created as a directory.

    The stock Music folder is NOT always writable: on a machine with
    OneDrive known-folder redirection gone stale, %USERPROFILE%\\Music
    exists but refuses subfolder creation (WinError 2) — which is how
    generated files used to 'disappear' into a folder nobody could find
    or use. Try the chain, verify each, never assume."""
    errors = []
    for p in candidates:
        try:
            p.mkdir(parents=True, exist_ok=True)
            if p.is_dir():
                return p
        except OSError as e:
            errors.append(f"{p}: {e}")
    raise RuntimeError("nenhuma pasta de destino pôde ser criada (" +
                       "; ".join(errors[:2]) + ")")


def _resolve_folder(folder: str) -> Path:
    home = Path.home()
    key = (folder or "music").strip().lower()
    if key in ("music", "musica"):
        return _first_writable([
            home / "Music" / "JARVIS",
            home / "OneDrive" / "Music" / "JARVIS",
            home / "JarvisMP3",
        ])
    mapping = {
        "desktop": home / "Desktop",
        "documents": home / "Documents",
        "documentos": home / "Documents",
        "downloads": home / "Downloads",
    }
    p = mapping.get(key)
    if p is None:
        p = Path(folder).expanduser()
    return _first_writable([p, home / "JarvisMP3"])


def _slug(text: str, name: str = "") -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (name or text[:40]).lower()).strip("-")
    return (base[:48] or "narracao")


def make_mp3(text: str, voice: str = "", folder: str = "", name: str = "",
             synth=None, encode=None) -> Path:
    """Synchronous core (thread wrapper lives in run()). Raises RuntimeError
    with a human reason on any failure — never a silent empty file."""
    text = (text or "").strip()
    if not text:
        raise RuntimeError("nenhum texto para narrar")
    synth = synth or _synth_wav
    wav_bytes = synth(text, voice)
    if not wav_bytes:
        raise RuntimeError("a voz do sistema não produziu áudio para este texto "
                           "(idioma não coberto pela voz instalada?)")
    pcm, rate = _decode_wav(wav_bytes)
    if not pcm:
        raise RuntimeError("o WAV sintetizado veio vazio")
    dest_dir = _resolve_folder(folder)
    out = dest_dir / f"{_slug(text, name)}-{time.strftime('%Y%m%d-%H%M%S')}.mp3"
    if encode is not None:
        encode(pcm, rate, out)
    else:
        try:
            _encode_mp3(pcm, rate, out)
        except RuntimeError:
            _encode_via_ffmpeg(wav_bytes, out)
    if not out.exists() or out.stat().st_size < 1024 or not _is_mp3(out):
        try:
            out.unlink(missing_ok=True)
        except Exception:
            pass
        raise RuntimeError("o arquivo gerado não é um MP3 válido (descartado)")
    return out


def _reveal(path: Path) -> None:
    try:
        import sys
        if sys.platform.startswith("win"):
            subprocess.run(["explorer", "/select,", str(path)], check=False, timeout=10)
    except Exception:
        pass


def _say(player, text: str) -> None:
    fn = getattr(player, "request_say", None) if player is not None else None
    if callable(fn):
        try:
            fn(text)
            return
        except Exception:
            pass
    try:
        if player is not None and hasattr(player, "write_log"):
            player.write_log(text)
    except Exception:
        pass


def _worker(text, voice, folder, name, player) -> None:
    try:
        out = make_mp3(text, voice, folder, name)
        secs = 0
        try:
            import lameenc  # duration from the file itself is overkill; report size
            secs = out.stat().st_size // 16000
        except Exception:
            pass
        _reveal(out)
        _say(player, f"MP3 criado: {out} ({out.stat().st_size // 1024} KB). Abri a pasta para você.")
    except Exception as e:
        _say(player, f"Não consegui criar o MP3: {str(e)[:250]}")


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        params = parameters or {}
        text = str(params.get("text") or "").strip()
        if not text:
            return outcome.ask(_TOOL, "qual texto você quer que eu transforme em MP3?")
        voice = str(params.get("voice") or "")
        folder = str(params.get("folder") or "")
        name = str(params.get("name") or "")
        threading.Thread(target=_worker, args=(text, voice, folder, name, player),
                         name="jarvis-text-to-mp3", daemon=True).start()
        return outcome.started(_TOOL, note="sintetizando e codificando o MP3 em segundo plano")
    except Exception as e:
        return outcome.failed(_TOOL, str(e)[:300])

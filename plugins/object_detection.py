"""JARVIS plugin — reconhecimento leve de objetos em webcam, tela ou arquivo.

Sem modelos locais pesados nem GPU: um único quadro é capturado, comprimido em
memória (JPEG) e enviado ao modelo de visão já configurado no app. Como
suplemento offline e opcional, um detector HOG de pessoas roda apenas se o
OpenCV estiver disponível. Nenhuma imagem é gravada em disco sem pedido.
"""
from __future__ import annotations

import base64
from pathlib import Path

from core import outcome

PLUGIN = {
    "name": "object_detection",
    "description": ("Reconhece objetos, pessoas e texto em um quadro da webcam, "
                    "da tela ou de um arquivo de imagem, com resposta em português. "
                    "Pode responder a uma pergunta específica sobre a cena."),
    "brief": "Identifica objetos na webcam, na tela ou em uma imagem.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "source": {"type": "STRING",
                       "description": "webcam | screen | file (default webcam)"},
            "query": {"type": "STRING",
                      "description": "Pergunta opcional sobre a imagem."},
            "file_path": {"type": "STRING",
                          "description": "Caminho da imagem (quando source=file)."},
            "camera_index": {"type": "INTEGER",
                             "description": "Índice da câmera (opcional)."},
        },
        "required": [],
    },
    "tier": "extra",
}

_VALID_SOURCES = ("webcam", "screen", "file")
_MAX_QUERY_CHARS = 300
_MAX_PATH_CHARS = 400


def encode_frame(frame, quality: int = 78) -> tuple[bytes, str]:
    """Codifica um frame numpy BGR/RGB para JPEG em memória."""
    import cv2
    import numpy as np
    if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
        raise ValueError("Quadros de imagem inválidos.")
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValueError("Não foi possível codificar a imagem.")
    return buf.tobytes(), "image/jpeg"


def _load_file_frame(raw_path: str):
    import cv2
    text = str(raw_path or "").strip()
    if not text or len(text) > _MAX_PATH_CHARS:
        raise ValueError("Informe um caminho de imagem válido.")
    path = Path(text).expanduser()
    if not path.is_file():
        raise FileNotFoundError("Arquivo de imagem não encontrado.")
    frame = cv2.imread(str(path))
    if frame is None:
        raise ValueError("O arquivo não é uma imagem legível.")
    return frame


def _capture(parameters: dict) -> tuple[bytes, str]:
    source = str(parameters.get("source") or "webcam").strip().lower()
    if source not in _VALID_SOURCES:
        raise ValueError(f"Fonte inválida: {source}. Use webcam, screen ou file.")

    if source == "file":
        frame = _load_file_frame(parameters.get("file_path"))
        return encode_frame(frame)

    from actions import screen_processor
    if source == "screen":
        return screen_processor._capture_screen()

    camera = parameters.get("camera_index")
    if camera is not None:
        try:
            camera = int(camera)
        except (TypeError, ValueError):
            raise ValueError("camera_index deve ser um número inteiro.") from None
        if camera < 0 or camera > 32:
            raise ValueError("camera_index fora da faixa permitida (0-32).")
        import cv2
        cap = cv2.VideoCapture(camera, screen_processor._cv2_backend())
        try:
            if not cap.isOpened():
                raise RuntimeError("Não foi possível abrir a câmera.")
            for _ in range(3):
                cap.read()
            ok, frame = cap.read()
            if not ok or frame is None:
                raise RuntimeError("A câmera não retornou nenhum quadro.")
        finally:
            cap.release()
        return encode_frame(frame)
    return screen_processor._capture_camera()


def _hog_people(jpeg: bytes) -> int:
    """Suplemento offline: conta pessoas via HOG, sem modelos baixados."""
    try:
        import cv2
        import numpy as np
        arr = np.frombuffer(jpeg, dtype=np.uint8)
        frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if frame is None:
            return 0
        hog = cv2.HOGDescriptor()
        hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
        rects, _ = hog.detectMultiScale(frame, winStride=(8, 8), padding=(8, 8))
        return len(rects or [])
    except Exception:
        return 0


def _vision_prompt(query: str, people: int) -> str:
    base = ("Liste os objetos visíveis, pessoas e textos legíveis com posições "
            "aproximadas (esquerda/direita/centro), de forma concisa em português.")
    if people:
        base += f" (Detector local HOG estimou {people} pessoa(s).)"
    if query:
        base += "\nPergunta do usuário: " + query[:_MAX_QUERY_CHARS]
    return base


def _describe(jpeg: bytes, mime: str, query: str, people: int) -> str:
    from core import gemini
    part = {"inline_data": {"mime_type": mime,
                            "data": base64.b64encode(jpeg).decode("ascii")}}
    return gemini.text([_vision_prompt(query, people), part], default="")


def run(parameters: dict, player=None, session_memory=None) -> str:
    params = parameters or {}
    try:
        jpeg, mime = _capture(params)
    except (FileNotFoundError, ValueError) as e:
        # Mensagens destas exceções são geradas por esta validação, sem segredos.
        return outcome.failed("object_detection", str(e))
    except Exception as e:
        return outcome.failed("object_detection",
                              f"Falha ao capturar imagem: {type(e).__name__}")

    people = _hog_people(jpeg)
    try:
        text = _describe(jpeg, mime, str(params.get("query") or ""), people)
    except Exception as e:
        return outcome.failed("object_detection",
                              f"Falha no reconhecimento de visão: {type(e).__name__}")
    if not text or not str(text).strip():
        return outcome.failed("object_detection",
                              "O provedor de visão não retornou uma descrição. "
                              "Verifique a chave de API ou configure outro provedor.")
    return outcome.done("object_detection", note=str(text).strip()[:800],
                        source=str(params.get("source") or "webcam"),
                        hog_people=people)

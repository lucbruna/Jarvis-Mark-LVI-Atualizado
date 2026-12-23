"""text_to_mp3 + file_processor ffmpeg honesty.

The MP3 tests stub synthesis with a real WAV (stdlib sine) and encode for
real with lameenc, then validate the MP3 frame header. The ffmpeg tests
generate tiny lavfi videos and require: success only when a valid file
exists (full path in the answer), and a failure sentence — never a false
"Saved" — for a video with no audio stream.
"""
import math
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
from io import BytesIO
from pathlib import Path

import plugins.text_to_mp3 as ttsmp3


def _sine_wav(seconds: float = 1.0, rate: int = 22050, freq: float = 440.0) -> bytes:
    buf = BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(
            struct.pack("<h", int(12000 * math.sin(2 * math.pi * freq * i / rate)))
            for i in range(int(rate * seconds)))
        w.writeframes(frames)
    return buf.getvalue()


class MakeMp3Test(unittest.TestCase):
    def test_creates_valid_mp3_at_known_path(self):
        with tempfile.TemporaryDirectory() as td:
            out = ttsmp3.make_mp3("Olá mundo, este é um teste", folder=td,
                                  name="teste", synth=lambda t, v="": _sine_wav())
            self.assertTrue(out.exists())
            self.assertEqual(out.parent, Path(td))
            self.assertTrue(out.name.startswith("teste-"))
            self.assertGreater(out.stat().st_size, 1024)
            self.assertTrue(ttsmp3._is_mp3(out))

    def test_empty_text_rejected(self):
        with self.assertRaises(RuntimeError):
            ttsmp3.make_mp3("   ", synth=lambda t, v="": _sine_wav())

    def test_empty_synthesis_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(RuntimeError):
                ttsmp3.make_mp3("texto", folder=td, synth=lambda t, v="": b"")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not on PATH")
class FileProcessorFfmpegTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.TemporaryDirectory()
        cls.dir = Path(cls._td.name)
        cls.with_audio = cls.dir / "com_som.mp4"
        cls.no_audio = cls.dir / "sem_som.mp4"
        r1 = subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=black:s=320x240:d=2",
             "-f", "lavfi", "-i", "sine=frequency=440:d=2",
             "-c:v", "mpeg4", "-c:a", "aac", "-shortest", str(cls.with_audio)],
            capture_output=True, timeout=120)
        r2 = subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=black:s=320x240:d=2",
             "-c:v", "mpeg4", str(cls.no_audio)],
            capture_output=True, timeout=120)
        if r1.returncode != 0 or r2.returncode != 0:
            raise unittest.SkipTest("lavfi fixtures could not be generated")

    @classmethod
    def tearDownClass(cls):
        cls._td.cleanup()

    def test_extract_audio_success_reports_full_path_and_real_mp3(self):
        from actions.file_processor import file_processor
        result = file_processor({"file_path": str(self.with_audio),
                                 "action": "extract_audio"})
        out = self.with_audio.parent / (self.with_audio.stem + "_audio.mp3")
        self.assertIn(str(out), result)
        self.assertTrue(out.exists() and out.stat().st_size > 1024)
        self.assertTrue(ttsmp3._is_mp3(out))

    def test_extract_audio_without_audio_stream_fails_honestly(self):
        from actions.file_processor import file_processor
        result = file_processor({"file_path": str(self.no_audio),
                                 "action": "extract_audio"})
        self.assertIn("failed", result.lower())
        self.assertNotIn("Saved:", result)


if __name__ == "__main__":
    unittest.main()

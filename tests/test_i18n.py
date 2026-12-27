"""Item 1: one source file (locales/en.json), every locale in step with it."""

import json
import subprocess
import sys
from pathlib import Path

from core import i18n

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ROOT / "locales"


def _strings(tag):
    data = json.loads((LOCALES / f"{tag}.json").read_text(encoding="utf-8"))
    return {k: v for k, v in data.items()
            if isinstance(v, str) and not k.startswith("_")}


def test_checker_finds_no_error():
    result = subprocess.run([sys.executable, str(ROOT / "tools" / "i18n_check.py")],
                            capture_output=True, text=True, cwd=ROOT)
    assert result.returncode == 0, result.stdout + result.stderr


def test_every_locale_matches_the_source():
    source = _strings("en")
    for path in LOCALES.glob("*.json"):
        if path.stem == "en":
            continue
        assert set(_strings(path.stem)) == set(source), path.name


def test_lookup_falls_back_to_english_then_the_key():
    assert i18n.lookup("confirm.send_email", tag="pt") == "Enviar um e-mail para {to}"
    assert i18n.lookup("confirm.send_email", tag="xx") == "Send an email to {to}"
    assert i18n.lookup("no.such.key", tag="pt") is None


def test_t_fills_values_and_keeps_unknown_holes():
    assert i18n.t("confirm.send_email", to="Ana") in (
        "Send an email to Ana", "Enviar um e-mail para Ana")
    assert i18n.t("confirm.send_email") == "Send an email to {to}"
    assert i18n.t("no.such.key") == "no.such.key"


def test_current_is_a_language_tag(monkeypatch):
    monkeypatch.setattr(i18n, "current", lambda: "pt")
    assert i18n.t("ui.lock.locked") == "BLOQUEADO"

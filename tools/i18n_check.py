"""tools/i18n_check.py — one source, many languages, no silent gaps.

    python tools/i18n_check.py            # report and exit 1 on errors
    python tools/i18n_check.py --quiet    # only errors

What it does:
    1. Reads locales/en.json, the only file a developer edits.
    2. Scans the code for t("group.key") calls and reports keys the code asks
       for that the source file does not have. A missing key is not fatal at
       run time (core/i18n returns the key itself), which is exactly why it has
       to be fatal here.
    3. Compares every other locales/<tag>.json with the source: missing keys,
       keys the source does not have, and the same {placeholders} in each.

Exit code 0 = clean, 1 = at least one error. Warnings alone exit 0.
"""
from __future__ import annotations

import json
import re
import string
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ROOT / "locales"
SOURCE = "en"

# Product code only: the checker and its tests name keys on purpose, so scanning
# them would report their own examples as missing sentences.
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "build",
             "dist", "repo_compare", "android", "tests", "tools"}

KEY_CALL = re.compile(r"""\bt\(\s*["']([a-zA-Z][\w.]*\.[\w.]+)["']""")


def _skip(path: Path) -> bool:
    return any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts)


def used_keys() -> dict[str, list[str]]:
    """key -> files that ask for it, for every t("...") call in the code."""
    found: dict[str, list[str]] = {}
    for path in ROOT.rglob("*.py"):
        if _skip(path):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for key in KEY_CALL.findall(text):
            found.setdefault(key, []).append(str(path.relative_to(ROOT)))
    return found


def _load(tag: str) -> dict[str, str] | None:
    path = LOCALES / f"{tag}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return None
    except ValueError as exc:
        print(f"ERROR {path.name}: not valid JSON — {exc}")
        return None
    return {k: v for k, v in data.items()
            if isinstance(v, str) and not k.startswith("_")}


def _holes(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def main(argv: list[str]) -> int:
    quiet = "--quiet" in argv or "-q" in argv
    errors = 0
    warnings = 0

    source = _load(SOURCE)
    if source is None:
        print(f"ERROR locales/{SOURCE}.json is missing or unreadable")
        return 1

    used = used_keys()
    for key in sorted(used):
        if key not in source:
            print(f"ERROR key used in code, missing from {SOURCE}.json: {key} "
                  f"({', '.join(sorted(set(used[key])))})")
            errors += 1

    for key in sorted(source):
        if key not in used and not quiet:
            print(f"note  in {SOURCE}.json, no code asks for it: {key}")

    others = sorted(p.stem for p in LOCALES.glob("*.json") if p.stem != SOURCE)
    for tag in others:
        strings = _load(tag)
        if strings is None:
            errors += 1
            continue
        missing = sorted(set(source) - set(strings))
        extra = sorted(set(strings) - set(source))
        for key in missing:
            print(f"WARN  {tag}.json lacks: {key}")
            warnings += 1
        for key in extra:
            print(f"WARN  {tag}.json has a key the source does not: {key}")
            warnings += 1
        for key in sorted(set(source) & set(strings)):
            want, got = _holes(source[key]), _holes(strings[key])
            if want != got:
                print(f"ERROR {tag}.json {key}: placeholders "
                      f"{sorted(got)} != source {sorted(want)}")
                errors += 1

    print(f"\n{len(source)} keys in {SOURCE}.json, {len(used)} used in code, "
          f"{len(others)} other language(s): {errors} error(s), {warnings} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

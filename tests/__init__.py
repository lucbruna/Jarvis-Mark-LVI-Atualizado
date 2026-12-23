"""LVIII test suite (stdlib unittest only - no extra dependencies).

Run from the project root with the project venv:
    .\\.venv\\Scripts\\python.exe -m unittest discover -s tests -v
Everything here is headless and side-effect-free: config tests patch
CONFIG_FILE to a temp file, discovery smoke tests use a temp plugins dir.
"""

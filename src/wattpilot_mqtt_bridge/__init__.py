from pathlib import Path

# src/<pkg>/__init__.py -> parents[2] is the repo root (or /app in the image).
__version__ = (Path(__file__).resolve().parents[2] / "VERSION").read_text(encoding="utf-8").strip()

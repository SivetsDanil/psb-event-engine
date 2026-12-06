"""Показать сохранённый результат или запустить этот кейс с данными input.json."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
from scenario import main

if __name__ == "__main__":
    raise SystemExit(main(HERE))

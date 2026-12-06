"""Запустить обычную админку с выводом фактических этапов обработки учебной ленты."""

import argparse
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import main as application
from news_mvp.batch import _evaluate
from news_mvp.funnel import Registry
from news_mvp.models import check_decisions


def observe(frame, event, result):
    # Наблюдаем возвращённые значения, не меняя аргументы, результаты или БД.
    code = frame.f_code
    if code is _evaluate.__code__ and event == "call":
        article = frame.f_locals["article"]
        print(f"\n[{article['id'][:8]}] В работе: {article['title']}", flush=True)
        return
    if event != "return" or result is None:
        return
    if code is _evaluate.__code__:
        print(f"Завершён разбор: событий {frame.f_locals['event_no']}. "
              "Запись в БД проверяется отдельно.", flush=True)
        return
    if code is not Registry.match.__code__ and code is not check_decisions.__code__:
        return
    caller = frame.f_back
    if not caller or caller.f_code is not _evaluate.__code__:
        return
    if code is Registry.match.__code__:
        extracted = frame.f_locals["event"]
        print(f"  LLM 1 · событие {caller.f_locals['event_no']}: {extracted['fact']}\n"
              f"  Цитата: «{extracted['quote']}»", flush=True)
        if not result:
            print("  Реестр: кандидатов нет. Второй этап для этого события пропущен.", flush=True)
        for target in result:
            inns = target["inns"]
            preview = ", ".join(inns[:5])
            print(f"  Реестр: {target['kind']}, ИНН ({len(inns)}): {preview}", flush=True)
    else:
        for number, decision in result.items():
            marks = ", ".join(f"{item['key']} = {item['impact']}" for item in decision["assessments"])
            print(f"  LLM 2 · событие {number}: {decision['scope']}, "
                  f"global={decision['is_global']}, {marks or 'адресатов нет'}", flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("run", type=Path)
    cli.add_argument("--port", type=int, default=8877)
    args = cli.parse_args()
    root = args.run.resolve()
    if not all((root / name).is_file() for name in ("sources.json", "registry.sqlite3")):
        cli.error("Сначала подготовьте демонстрационный каталог скриптом prepare.py.")
    sys.argv = ["main.py", "--no-browser", "--port", str(args.port),
                "--news-sources", str(root / "sources.json"), "--registry-db", str(root / "registry.sqlite3"),
                "--app-db", str(root / "app.sqlite3"), "--news-db", str(root / "news.sqlite3")]
    threading.setprofile(observe)
    try:
        application.main()
    finally:
        threading.setprofile(None)


if __name__ == "__main__":
    main()

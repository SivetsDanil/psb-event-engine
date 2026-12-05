"""Команды двух независимых обработчиков новостей."""

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

from .collector import poll_sources
from .funnel import load_registry
from .models import ChatCompletionsModels, OllamaModels
from .parser import parse_pending
from .sources import DEFAULT_SOURCES, load_sources


ROOT = Path(__file__).resolve().parents[1]


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("требуется целое число больше нуля")
    return number


def arguments(argv):
    cli = argparse.ArgumentParser(description="Сбор и оценка новостей МСП")
    commands = cli.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect", help="опросить издания и пополнить очередь")
    parse = commands.add_parser("parse", help="обработать очередь через LLM и воронку МСП")
    for cmd in (collect, parse):
        cmd.add_argument("--db", type=Path, default=ROOT / "data/news.sqlite3", help="новостная SQLite")
        cmd.add_argument("--registry", type=Path, default=ROOT / "data/drones.db", help="реестр МСП")
        cmd.add_argument("--watch", action="store_true", help="повторять до Ctrl+C")
        cmd.add_argument("--interval", type=positive, default=300 if cmd is collect else 30,
                         help="пауза между циклами в секундах")
    collect.add_argument("--sources", type=Path, default=DEFAULT_SOURCES, help="каталог XLSX или JSON")
    collect.add_argument("--per-source", type=positive, default=20, help="максимум отдельных страниц статей на источник за цикл")
    collect.add_argument("--keyword", action="append", default=[], help="дополнительное ключевое выражение")
    parse.add_argument("--limit", type=positive, default=20, help="максимум статей за один цикл")
    parse.add_argument("--provider", choices=("ollama", "openai-compatible"),
                       default=os.environ.get("NEWS_LLM_PROVIDER", "ollama"))
    parse.add_argument("--as-of", help="последняя дата публикации, ГГГГ-ММ-ДД (по умолчанию сегодня)")
    return cli.parse_args(argv)


def configured_models(provider):
    url = os.environ.get("NEWS_LLM_BASE_URL")
    if provider == "openai-compatible":
        common = os.environ.get("NEWS_LLM_MODEL", "DeepSeek-V4-Flash-0731")
    elif provider == "ollama":
        common = os.environ.get("NEWS_LLM_MODEL", "qwen2.5:7b")
    else:
        raise ValueError(f"Неизвестный провайдер {provider}")
    options = {role + "_model": os.environ.get(f"NEWS_{role.upper()}_MODEL", common)
               for role in ("extract", "scope", "impact")}
    if "NEWS_LLM_CONTEXT" in os.environ:
        options["num_ctx"] = int(os.environ["NEWS_LLM_CONTEXT"])
    if provider == "openai-compatible":
        if not url:
            raise ValueError("Для API укажите NEWS_LLM_BASE_URL с адресом шлюза модели")
        return ChatCompletionsModels(url, common, api_key=os.environ.get("NEWS_LLM_API_KEY"), **options)
    return OllamaModels(url or "http://localhost:11434", **options)


def _print(report, *, file=sys.stdout):
    print(json.dumps(report, ensure_ascii=False), file=file, flush=True)


def main(argv=None):
    args = arguments(argv)
    try:
        if not args.registry.is_file() or args.registry.resolve() == args.db.resolve():
            raise ValueError("Нужен существующий реестр МСП и отдельный файл для новостей")
        if args.command == "collect":
            registry = load_registry(args.registry)

            def cycle():
                return poll_sources(args.db, load_sources(args.sources), registry=registry,
                                    extra_keywords=args.keyword, per_source=args.per_source)
        else:
            models = configured_models(args.provider)

            def cycle():
                return parse_pending(args.db, args.registry, models, as_of=args.as_of, limit=args.limit)
        while True:
            try:
                report = cycle()
                _print(report)
                has_errors = bool(report.get("errors") or report.get("failed_attempts"))
                if not args.watch:
                    return 1 if has_errors else 0
                # Drain an existing parser backlog without waiting for another feed poll.
                if (args.command == "parse" and not has_errors and report.get("remaining")
                        and report.get("processed_now", 0) >= args.limit):
                    continue
            except (OSError, sqlite3.Error, RuntimeError) as exc:
                if not args.watch:
                    raise
                _print({"error": str(exc)}, file=sys.stderr)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, sqlite3.Error, RuntimeError) as exc:
        _print({"error": str(exc)}, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

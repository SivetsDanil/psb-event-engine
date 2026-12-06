"""Команды двух независимых обработчиков новостей."""

import argparse
import json
import os
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from portfolio import workspace
from portfolio.registry import company_names

from .collector import init_stream, poll_sources
from .demo import DIRECT, INN, prepare
from .funnel import load_registry
from .models import ChatCompletionsModels, HF_DEEPSEEK_ID, HuggingFaceDeepSeekModels, OllamaModels
from .model_profile import models_from_profile, profile_status, saved_profile
from .parser import parse_pending, read_company_news
from .sources import DEFAULT_SOURCES, load_sources


ROOT = Path(__file__).resolve().parents[1]
BANK_MODEL = "DeepSeek-V4-Flash-0731"
PROVIDERS = ("openai-compatible", "huggingface", "ollama", "qwen-demo")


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
    check = commands.add_parser("check-model", help="проверить оба этапа LLM на вымышленной новости")
    for cmd in (collect, parse, check):
        cmd.add_argument("--db", type=Path, default=ROOT / "data/news.sqlite3", help="новостная SQLite")
    for cmd in (collect, parse):
        cmd.add_argument("--registry", type=Path, default=ROOT / "data/drones.db", help="реестр МСП")
        cmd.add_argument("--app-db", type=Path, help="база триггеров (по умолчанию app.sqlite3 рядом с новостной БД)")
        cmd.add_argument("--watch", action="store_true", help="повторять до Ctrl+C")
        cmd.add_argument("--interval", type=positive, default=300 if cmd is collect else 30,
                         help="пауза между циклами в секундах")
    collect.add_argument("--sources", type=Path, default=DEFAULT_SOURCES, help="каталог XLSX или JSON")
    collect.add_argument("--per-source", type=positive, default=20, help="максимум отдельных страниц статей на источник за цикл")
    collect.add_argument("--keyword", action="append", default=[], help="дополнительное ключевое выражение")
    parse.add_argument("--limit", type=positive, default=20, help="максимум статей за один цикл")
    parse.add_argument("--article-id", help="обработать только указанную публикацию из очереди")
    for cmd in (parse, check):
        cmd.add_argument("--provider", choices=PROVIDERS,
                         help="использовать провайдера из окружения вместо настроек админки")
    parse.add_argument("--as-of", help="последняя дата публикации, ГГГГ-ММ-ДД (по умолчанию сегодня)")
    return cli.parse_args(argv)


def configured_models(provider=None):
    provider = provider or os.environ.get("NEWS_LLM_PROVIDER") or "openai-compatible"
    if provider == "qwen-demo":
        return models_from_profile({"provider": provider})
    url = os.environ.get("NEWS_LLM_BASE_URL")
    context = {}
    if "NEWS_LLM_CONTEXT" in os.environ:
        try:
            context["num_ctx"] = int(os.environ["NEWS_LLM_CONTEXT"])
        except ValueError as exc:
            raise ValueError("NEWS_LLM_CONTEXT должен быть целым числом") from exc
    if provider == "huggingface":
        return HuggingFaceDeepSeekModels(api_key=os.environ.get("HF_TOKEN"), **context)
    if provider == "openai-compatible":
        common = os.environ.get("NEWS_LLM_MODEL", BANK_MODEL)
    elif provider == "ollama":
        common = os.environ.get("NEWS_LLM_MODEL", "qwen2.5:7b")
    else:
        raise ValueError(f"Неизвестный провайдер {provider}")
    options = {"extract_model": os.environ.get("NEWS_EXTRACT_MODEL") or common,
               "impact_model": os.environ.get("NEWS_IMPACT_MODEL") or os.environ.get("NEWS_SCOPE_MODEL") or common}
    options.update(context)
    if provider == "openai-compatible":
        if not url:
            raise ValueError("Для API укажите NEWS_LLM_BASE_URL с адресом шлюза модели")
        return ChatCompletionsModels(url, common, api_key=os.environ.get("NEWS_LLM_API_KEY"), **options)
    return OllamaModels(url or "http://localhost:11434", **options)


def news_model_status():
    """Local configuration only. No remote request, endpoint, or token is exposed."""
    provider = os.environ.get("NEWS_LLM_PROVIDER") or "openai-compatible"
    if provider == "qwen-demo":
        return profile_status({"provider": provider})
    model = (HF_DEEPSEEK_ID if provider == "huggingface" else
             os.environ.get("NEWS_LLM_MODEL", "qwen2.5:7b" if provider == "ollama" else BANK_MODEL))
    try:
        models = configured_models(provider)
    except ValueError as exc:
        return {"provider": provider, "model": model, "configured": False, "note": str(exc)}
    return {"provider": provider, "model": ", ".join(dict.fromkeys(models.models.values())),
            "configured": True, "note": "Параметры заданы. Доступность проверяется при вызове модели."}


def check_model(models):
    """Probe the real adapter with fictional data, never touch production files."""
    day = "2026-12-01"
    with tempfile.TemporaryDirectory() as working_dir:
        registry, _ = prepare(working_dir)
        news = Path(working_dir) / "probe.sqlite3"
        init_stream(news)
        with closing(sqlite3.connect(news)) as db, db:
            db.execute("INSERT INTO articles(id,title,text,url,published_at,source,source_rank)"
                       " VALUES(?,?,?,?,?,?,?)", ("probe", "Потеря контракта", DIRECT,
                       "https://example.invalid/probe", day, "Учебный пример", 2))
        report = parse_pending(news, registry, models, as_of=day, limit=1)
        if report["errors"]:
            raise RuntimeError(report["errors"][0]["message"])
        items = read_company_news(news, INN)["items"]
    item = next((n for n in items if n["scope"] == "direct" and n["raw_impact"] < 0), None)
    if item is None:
        raise ValueError("Модель ответила, но не подтвердила отрицательный адресный эффект учебной новости")
    return {"provider": models.provider, "requested_models": models.models, "input": "учебная новость",
            "inn": INN, "quote": item["excerpt"], "raw_impact": item["raw_impact"],
            "source_rank": item["source_rank"], "impact": item["impact"]}


def _print(report, *, file=sys.stdout):
    print(json.dumps(report, ensure_ascii=False), file=file, flush=True)


def main(argv=None):
    args = arguments(argv)
    try:
        def selected_models():
            return (configured_models(args.provider) if args.provider
                    else models_from_profile(saved_profile(args.db)))
        if args.command == "check-model":
            _print(check_model(selected_models()))
            return 0
        if not args.registry.is_file() or args.registry.resolve() == args.db.resolve():
            raise ValueError("Нужен существующий реестр МСП и отдельный файл для новостей")
        app_db = args.app_db or args.db.with_name("app.sqlite3")
        if app_db.resolve() in (args.db.resolve(), args.registry.resolve()):
            raise ValueError("Для триггеров нужен отдельный файл рабочей базы")
        workspace.init(app_db, company_names(db_path=args.registry))
        if args.command == "collect":
            registry = load_registry(args.registry)

            def cycle():
                return poll_sources(args.db, load_sources(args.sources), registry=registry,
                                    extra_keywords=args.keyword, per_source=args.per_source,
                                    triggers=workspace.list_triggers(app_db))
        else:
            def cycle():
                return parse_pending(args.db, args.registry, selected_models(), as_of=args.as_of, limit=args.limit,
                                     article_id=args.article_id, workspace_path=app_db)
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

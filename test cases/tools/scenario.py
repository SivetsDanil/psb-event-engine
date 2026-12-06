"""Просмотр зафиксированного опыта или новый прогон одного учебного случая."""

import argparse
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import zipfile
from contextlib import closing, redirect_stdout
from datetime import date
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


SUITE = Path(__file__).resolve().parents[1]
PROJECT = SUITE.parent
sys.path[:0] = [str(PROJECT), str(PROJECT / "docs" / "event-demo")]

import prepare
import status
from show_run import observe
from news_mvp.__main__ import configured_models
from news_mvp.collector import poll_sources
from news_mvp.funnel import load_registry
from news_mvp.parser import parse_pending
from portfolio import workspace


def save_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def backup_databases(root):
    dest = root / "collected"
    dest.mkdir()
    for name in ("news.sqlite3", "registry.sqlite3", "app.sqlite3"):
        with closing(sqlite3.connect(root / name)) as src, closing(sqlite3.connect(dest / name)) as copy:
            src.backup(copy)


def collect_inputs(root, slug, config):
    day = date.today()
    site = root / "site"
    site.mkdir()
    registry, app, news = (root / name for name in ("registry.sqlite3", "app.sqlite3", "news.sqlite3"))
    prepare.prepare_registry(registry, day)
    workspace.init(app, load_registry(registry).by_inn)
    story = (config["title"], config["text"])
    sections = [("feed.xml", "Учебный бюллетень", config["rank"], {"A" if slug == "A-copy" else slug: story})]
    if slug == "A-copy":
        mirror = (config.get("mirror_title", story[0]), config.get("mirror_text", story[1]))
        sections.append(("mirror.xml", "Учебный дайджест", config["mirror_rank"], {slug: mirror}))
    handler = partial(SimpleHTTPRequestHandler, directory=str(site))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as http:
        prepare.BASE_URL = f"http://127.0.0.1:{http.server_port}"
        sources = []
        for filename, label, rank, stories in sections:
            prepare.prepare_feed(site, filename, label, stories, day)
            sources.append({"url": f"{prepare.BASE_URL}/{filename}", "name": label, "rank": rank})
        save_json(root / "sources.json", sources)
        server_thread = threading.Thread(target=http.serve_forever, daemon=True)
        server_thread.start()
        try:
            collection = poll_sources(news, sources, registry=load_registry(registry),
                                      triggers=workspace.list_triggers(app))
        finally:
            http.shutdown()
            server_thread.join()
    save_json(root / "collect.json", collection)
    backup_databases(root)
    (root / "evidence-mode.txt").write_text("Только HTTP-сбор. Модель не запускалась.\n", encoding="utf-8")
    (root / "stages.log").touch()
    return not collection["failures"]


def parse_live(root, provider):
    model = configured_models(provider)
    settings = model.settings()
    provenance = f"Живой вызов · {settings['provider']} · {settings.get('models', {}).get('impact', provider)}"
    (root / "evidence-mode.txt").write_text(provenance + "\n", encoding="utf-8")
    with (root / "stages.log").open("a", encoding="utf-8") as log, redirect_stdout(log):
        print(provenance, flush=True)
        previous = sys.getprofile()
        sys.setprofile(observe)
        try:
            result = parse_pending(root / "news.sqlite3", root / "registry.sqlite3", model,
                                   workspace_path=root / "app.sqlite3")
        finally:
            sys.setprofile(previous)
    save_json(root / "parse.json", result)
    return not (result["failed_attempts"] or result["remaining"])


def main(folder):
    number = int(folder.name.removeprefix("case"))
    slug = status.CASES[number - 1]
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("saved", "collect", "live", "resume"), default="saved", nargs="?")
    cli.add_argument("--input", type=Path, default=folder / "input.json", help="Текст публикации и ранг источника")
    cli.add_argument("--run-dir", type=Path, help="Пустой каталог опыта; по умолчанию новый временный")
    cli.add_argument("--provider", choices=("qwen-demo", "ollama", "openai-compatible", "huggingface"), default="qwen-demo")
    cli.add_argument("--frames", type=Path, metavar="ПАПКА", help="Сохранить четыре снимка в ПАПКА/caseN")
    cli.add_argument("--variant", choices=("baseline", "clarified"), default="baseline", help="Архив опыта для saved")
    args = cli.parse_args()
    if args.variant != "baseline" and (number != 5 or args.mode != "saved"):
        cli.error("--variant clarified доступен только для сохранённого уточнённого примера case5")
    if args.mode == "resume" and args.run_dir is None:
        cli.error("Для продолжения укажите каталог предыдущего сбора через --run-dir.")
    directory = args.run_dir or Path(tempfile.mkdtemp(prefix=f"psb-{folder.name}-"))
    root = directory.resolve()
    root.mkdir(parents=True, exist_ok=True)
    if args.mode != "resume" and any(root.iterdir()):
        cli.error("Нужен пустой каталог --run-dir.")
    if args.mode == "saved":
        filename = "baseline.zip" if args.variant == "baseline" else "case5-clarified.zip"
        with zipfile.ZipFile(SUITE / "evidence" / filename) as archive:
            archive.extractall(root)
        success = True
    elif args.mode == "resume":
        if not all((root / name).is_file() for name in ("collect.json", "registry.sqlite3", "app.sqlite3", "news.sqlite3")):
            cli.error("В указанном каталоге отсутствуют данные предыдущего сбора.")
        success = parse_live(root, args.provider)
    else:
        config = json.loads(args.input.read_text(encoding="utf-8"))
        success = collect_inputs(root, slug, config)
        if args.mode == "live" and success:
            success = parse_live(root, args.provider)
    print(f"Каталог опыта: {root}")
    status.report(root, slug)
    if args.frames:
        subprocess.run([sys.executable, str(SUITE / "tools" / "frames.py"), str(root),
                        "--out", str(args.frames), "--case", str(number)], check=True)
    return 0 if success else 1

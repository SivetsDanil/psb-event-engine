"""Локальное приложение менеджера. Запуск: python main.py."""

import argparse
import json
import re
import sqlite3
import sys
import threading
import webbrowser
from contextlib import closing
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from news_mvp.model_profile import InvalidProfile, profile_status
from news_mvp.jobs import NewsJobs
from news_mvp.parser import read_company_news, read_latest_news_estimate
from news_mvp.sources import DEFAULT_SOURCES
from portfolio.database import DATABASE, ROOT, SEGMENTS, read_portfolio
from portfolio.registry import REGISTRY, UnknownProduct, read_registry_portfolio, simulated_clients
from seed_demo import create_demo


DEFAULT_NEWS_DB = ROOT / "data" / "news.sqlite3"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/company": ("company.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/company.js": ("company.js", "text/javascript"),
    "/portfolio-ui.js": ("portfolio-ui.js", "text/javascript"),
    "/admin/news": ("admin.html", "text/html"),
    "/admin.js": ("admin.js", "text/javascript"),
    "/admin.css": ("admin.css", "text/css"),
}


class PortfolioHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        request = urlsplit(self.path)
        path = request.path
        try:
            if path == "/api/admin/news":
                if self.local_admin_request():
                    self.admin_status(self.server.news_jobs.status())
                return
            params = parse_qs(request.query)
            if path == "/company" and params.get("source") == ["registry"] and "inn" in params and "segment" not in params:
                self.redirect_company(params["inn"][0])
                return
            if path in ASSETS:
                filename, mime = ASSETS[path]
                self.reply(HTTPStatus.OK, mime, (ROOT / "web" / filename).read_bytes())
                return
            if path == "/api/company":
                inn = params.get("inn", [""])[0].strip()
                segment = params.get("segment", [None])[0]
                if not inn or segment not in SEGMENTS:
                    self.send_error(HTTPStatus.BAD_REQUEST)
                    return
                self.portfolio(segment, params, inn)
                return
            segment = path.rsplit("/", 1)[-1]
            if segment in SEGMENTS and path == "/api/portfolio/" + segment:
                self.portfolio(segment, params)
                return
            self.send_error(HTTPStatus.NOT_FOUND)
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
            self.log_error("Ошибка чтения данных: %s", error)
            self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR)

    def redirect_company(self, inn):
        if not re.fullmatch(r"[0-9]{10}|[0-9]{12}", inn):
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        path = getattr(self.server, "registry_db", REGISTRY)
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            if not db.execute("SELECT 1 FROM companies WHERE inn=?", (inn,)).fetchone():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            current = inn in simulated_clients(db.execute("SELECT inn FROM companies"))
        query = urlencode({"source": "registry", "segment": "current" if current else "potential", "inn": inn})
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", "/company?" + query)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def local_admin_request(self):
        # This application binds to loopback. Restrict its job-control API to its own origin.
        host = self.headers.get("Host", "").lower()
        names = {f"{name}:{self.server.server_port}" for name in ("localhost", "127.0.0.1")}
        if self.server.server_port == 80:
            names.update(("localhost", "127.0.0.1"))
        origin = self.headers.get("Origin")
        if host not in names or (origin is not None and origin.lower() != "http://" + host):
            self.json_reply(HTTPStatus.FORBIDDEN, {"error": "Управление доступно из локальной админки"})
            return False
        return True

    def admin_status(self, state, code=HTTPStatus.OK):
        data = {**state, "model": profile_status(state["model_profile"])}
        try:
            sample = read_latest_news_estimate(self.server.news_db)
            if sample:
                sample["company_url"] = "/company?" + urlencode({"source": "registry", "inn": sample["inn"]})
            data["latest_estimate"] = sample
        except sqlite3.Error as error:
            self.log_error("Ошибка чтения примера оценки: %s", error)
            data.update(latest_estimate=None, estimate_error="Не удалось прочитать новостную базу")
        self.json_reply(code, data)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in ("/api/admin/news/run", "/api/admin/news/schedule", "/api/admin/news/model"):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if not self.local_admin_request():
            return
        if self.headers.get_content_type() != "application/json":
            self.json_reply(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Требуется application/json"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1024:
                raise ValueError()
            body = json.loads(self.rfile.read(size))
            if path.endswith("/run") and body == {}:
                started, state = self.server.news_jobs.run_now()
                self.admin_status(state, HTTPStatus.ACCEPTED if started else HTTPStatus.CONFLICT)
            elif (path.endswith("/schedule") and isinstance(body, dict)
                  and set(body) == {"enabled"} and type(body["enabled"]) is bool):
                self.admin_status(self.server.news_jobs.set_schedule(body["enabled"]))
            elif path.endswith("/model"):
                self.admin_status(self.server.news_jobs.set_model_profile(body))
            else:
                raise ValueError()
        except InvalidProfile as error:
            self.json_reply(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except (ValueError, RecursionError):
            self.json_reply(HTTPStatus.BAD_REQUEST, {"error": "Некорректные параметры запроса"})
        except (OSError, sqlite3.Error, RuntimeError) as error:
            self.log_error("Не удалось запустить или изменить задание: %s", error)
            self.json_reply(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Управление заданиями временно недоступно"})

    def portfolio(self, segment, params, inn=None):
        source = params.get("source", ["demo"])[0]
        if source == "registry":
            product = params.get("product", [None])[0]
            volume = None
            if "operation_volume" in params:
                values = params["operation_volume"]
                if (inn is None or product in (None, "auto") or len(values) != 1
                        or not re.fullmatch(r"[0-9]{1,16}", values[0])
                        or int(values[0]) > 9_007_199_254_740_991):
                    self.send_error(HTTPStatus.BAD_REQUEST, "Invalid operation volume")
                    return
                volume = int(values[0])
            try:
                data = read_registry_portfolio(segment, product, getattr(self.server, "registry_db", REGISTRY),
                                               inn=inn, operation_volume=volume)
            except UnknownProduct:
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
        elif source == "demo":
            data = {"source": source, **read_portfolio(segment, inn=inn)}
        else:
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        if inn is not None:
            if not data["rows"]:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            detail = {"source": source, "segment": segment, "period_end": data["period_end"],
                      "company": data["rows"][0]}
            if source == "registry":
                detail.update(products=data["products"], product_code=data["product_code"])
                try:
                    detail["company"]["news"] = read_company_news(
                        getattr(self.server, "news_db", DEFAULT_NEWS_DB), inn)
                except (OSError, sqlite3.Error, ValueError) as error:
                    self.log_error("Ошибка чтения новостной базы: %s", error)
                    detail["company"]["news"] = {"status": "unavailable", "items": [], "as_of": None}
            data = detail
        self.json_reply(HTTPStatus.OK, data)

    def json_reply(self, status, data):
        self.reply(status, "application/json", json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"))

    def reply(self, status, mime, body):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)


def main():
    parser = argparse.ArgumentParser(description="Портфель МСП ПСБ")
    parser.add_argument("--port", type=int, default=0, help="Порт, по умолчанию выбирается свободный")
    parser.add_argument("--no-browser", action="store_true", help="Запустить сервер без открытия окна")
    parser.add_argument("--news-db", type=Path, default=DEFAULT_NEWS_DB,
                        help="SQLite-база потоковых новостей для карточек МСП (по умолчанию data/news.sqlite3)")
    parser.add_argument("--news-sources", type=Path, default=DEFAULT_SOURCES, help="Каталог новостных источников")
    parser.add_argument("--registry-db", type=Path, default=REGISTRY, help="Рабочий реестр МСП")
    args = parser.parse_args()
    create_demo(DATABASE)
    with ThreadingHTTPServer(("127.0.0.1", args.port), PortfolioHandler) as server:
        server.news_db = args.news_db
        server.registry_db = args.registry_db
        server.news_jobs = NewsJobs(args.news_db, args.registry_db, sources_path=args.news_sources)
        server.news_jobs.start()
        url = f"http://127.0.0.1:{server.server_port}/"
        print(url, flush=True)
        if not args.no_browser:
            threading.Timer(0.15, webbrowser.open, args=(url,)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.news_jobs.close()


if __name__ == "__main__":
    try:
        main()
    except OSError as error:
        sys.exit(f"Не удалось запустить портфель: {error}")

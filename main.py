"""Локальное приложение менеджера. Запуск: python main.py."""

import argparse
import json
import re
import sqlite3
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from news_mvp.parser import read_company_news
from portfolio.database import DATABASE, ROOT, SEGMENTS, read_portfolio
from portfolio.registry import UnknownProduct, read_registry_portfolio
from seed_demo import create_demo


DEFAULT_NEWS_DB = ROOT / "data" / "news.sqlite3"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/company": ("company.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/company.js": ("company.js", "text/javascript"),
    "/portfolio-ui.js": ("portfolio-ui.js", "text/javascript"),
}


class PortfolioHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        request = urlsplit(self.path)
        path = request.path
        try:
            if path in ASSETS:
                filename, mime = ASSETS[path]
                self.reply(HTTPStatus.OK, mime, (ROOT / "web" / filename).read_bytes())
                return
            params = parse_qs(request.query)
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
                data = read_registry_portfolio(segment, product, inn=inn, operation_volume=volume)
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
        payload = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.reply(HTTPStatus.OK, "application/json", payload)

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
    args = parser.parse_args()
    create_demo(DATABASE)
    with ThreadingHTTPServer(("127.0.0.1", args.port), PortfolioHandler) as server:
        server.news_db = args.news_db
        url = f"http://127.0.0.1:{server.server_port}/"
        print(url, flush=True)
        if not args.no_browser:
            threading.Timer(0.15, webbrowser.open, args=(url,)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    try:
        main()
    except OSError as error:
        sys.exit(f"Не удалось запустить портфель: {error}")

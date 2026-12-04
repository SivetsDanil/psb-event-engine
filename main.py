"""Локальное приложение менеджера. Запуск: python main.py."""

import argparse
import json
import sqlite3
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from portfolio.database import DATABASE, ROOT, SEGMENTS, read_portfolio
from portfolio.registry import UnknownProduct, read_registry_portfolio
from seed_demo import create_demo


ASSETS = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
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
            segment = path.rsplit("/", 1)[-1]
            if segment in SEGMENTS and path == "/api/portfolio/" + segment:
                params = parse_qs(request.query)
                source = params.get("source", ["demo"])[0]
                if source == "registry":
                    product = params.get("product", [None])[0]
                    try:
                        data = read_registry_portfolio(segment, product)
                    except UnknownProduct:
                        self.send_error(HTTPStatus.BAD_REQUEST)
                        return
                elif source == "demo":
                    data = {"source": "demo", **read_portfolio(segment)}
                else:
                    self.send_error(HTTPStatus.BAD_REQUEST)
                    return
                payload = json.dumps(data, ensure_ascii=False, allow_nan=False)
                self.reply(HTTPStatus.OK, "application/json", payload.encode("utf-8"))
                return
            self.send_error(HTTPStatus.NOT_FOUND)
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
            self.log_error("Ошибка чтения данных: %s", error)
            self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR)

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
    args = parser.parse_args()
    create_demo(DATABASE)
    with ThreadingHTTPServer(("127.0.0.1", args.port), PortfolioHandler) as server:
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

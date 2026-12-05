"""Локальное приложение: рабочее место менеджера (/) и админка (/admin). Запуск: python main.py."""

import argparse
import json
import sqlite3
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from portfolio import workspace
from portfolio.database import DATABASE, ROOT, SEGMENTS, read_portfolio
from portfolio.registry import REGISTRY, SORTS, UnknownProduct, company_names, read_registry_portfolio
from seed_demo import create_demo


ASSETS = {
    "/": ("index.html", "text/html"),
    "/company": ("company.html", "text/html"),
    "/admin": ("admin-portfolio.html", "text/html"),
    "/admin/company": ("admin-company.html", "text/html"),
    "/admin/triggers": ("admin-triggers.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/ui.css": ("ui.css", "text/css"),
    "/theme.css": ("theme.css", "text/css"),
    "/psb-logo.svg": ("psb-logo.svg", "image/svg+xml"),
    "/ui.js": ("ui.js", "text/javascript"),
    "/app.js": ("app.js", "text/javascript"),
    "/company.js": ("company.js", "text/javascript"),
    "/admin-portfolio.js": ("admin-portfolio.js", "text/javascript"),
    "/admin-triggers.js": ("admin-triggers.js", "text/javascript"),
    "/admin-company.js": ("admin-company.js", "text/javascript"),
    "/portfolio-ui.js": ("portfolio-ui.js", "text/javascript"),
}
MAX_BODY = 64 * 1024


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _first(params, name, default=None):
    return params.get(name, [default])[0]


class PortfolioHandler(BaseHTTPRequestHandler):
    registry_path = REGISTRY
    workspace_path = workspace.WORKSPACE

    # ---------- GET ----------
    def do_GET(self):
        request = urlsplit(self.path)
        path, params = request.path, parse_qs(request.query)
        try:
            if path in ASSETS:
                filename, mime = ASSETS[path]
                self.reply(HTTPStatus.OK, mime, (ROOT / "web" / filename).read_bytes())
            elif path == "/api/company":
                inn = (_first(params, "inn", "") or "").strip()
                segment = _first(params, "segment")
                if not inn or segment not in SEGMENTS:
                    raise RequestError(HTTPStatus.BAD_REQUEST, "Укажите ИНН и группу клиентов.")
                self.portfolio(segment, params, inn)
            elif path.startswith("/api/portfolio/") and path.rsplit("/", 1)[-1] in SEGMENTS:
                self.portfolio(path.rsplit("/", 1)[-1], params)
            elif path == "/api/admin/triggers":
                self.json({"triggers": workspace.list_triggers(self.workspace_path, with_counts=True),
                           "feedback": workspace.stats(self.workspace_path)["feedback"]})
            elif path == "/api/admin/feedback.csv":
                body = workspace.feedback_csv(self.workspace_path)
                self.reply(HTTPStatus.OK, "text/csv", body, {"Content-Disposition": 'attachment; filename="feedback.csv"'})
            else:
                raise RequestError(HTTPStatus.NOT_FOUND, "Страница не найдена.")
        except RequestError as error:
            self.json({"error": str(error)}, error.status)
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
            self.log_error("Ошибка чтения данных: %s", error)
            self.json({"error": "Не удалось прочитать данные. Подробности — в консоли сервера."},
                      HTTPStatus.INTERNAL_SERVER_ERROR)

    def portfolio(self, segment, params, inn=None):
        source = _first(params, "source", "demo")
        if source == "registry":
            product = _first(params, "product")
            sort, order = _first(params, "sort", "amount"), _first(params, "order", "desc")
            if sort not in SORTS or order not in ("asc", "desc"):
                raise RequestError(HTTPStatus.BAD_REQUEST, "Сортировка: sort=amount|risk, order=asc|desc.")
            try:
                data = read_registry_portfolio(segment, product, self.registry_path, inn=inn, query=_first(params, "q"),
                                               sort=sort, descending=order == "desc")
            except UnknownProduct:
                raise RequestError(HTTPStatus.BAD_REQUEST, "Неизвестный продукт.") from None
            data.update(sort=sort, order=order)
            self.attach_workspace(data, segment)
        elif source == "demo":
            data = {"source": source, **read_portfolio(segment, inn=inn)}
        else:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Неизвестный источник данных.")
        if inn is not None:
            if not data["rows"]:
                raise RequestError(HTTPStatus.NOT_FOUND, "Компания не найдена в указанной группе.")
            data = {"source": source, "segment": segment, "period_end": data["period_end"],
                    "product_code": data.get("product_code"), "company": data["rows"][0]}
            if source == "registry":
                data["company"]["signals"] = workspace.company_signals(self.workspace_path, inn)
        self.json(data)

    def attach_workspace(self, data, segment):
        """Добавить к строкам реестра сигналы из новостей и последнюю отметку менеджера."""
        inns = [row["inn"] for row in data["rows"]]
        signals = workspace.signal_summary(self.workspace_path, inns)
        product = data.get("product_code") if segment == "potential" else None
        marks = workspace.latest_feedback(self.workspace_path, segment, product, inns)
        for row in data["rows"]:
            row["signals"] = signals.get(row["inn"], [])
            row["feedback"] = marks.get(row["inn"])

    # ---------- POST ----------
    def do_POST(self):
        path = urlsplit(self.path).path
        try:
            body = self.read_json()
            if path == "/api/feedback":
                self.json(self.feedback(body))
            elif path == "/api/admin/triggers":
                fields = {key: body.get(key) for key in
                          ("code", "title", "kind", "action", "keywords", "default_score", "description")}
                self.json({"trigger": workspace.add_trigger(self.workspace_path, **fields)})
            elif path == "/api/admin/news":
                scores = body.get("scores")
                if scores is not None and not isinstance(scores, dict):
                    raise RequestError(HTTPStatus.BAD_REQUEST, "scores — объект {код триггера: оценка}.")
                result = workspace.process_news(self.workspace_path, inn=body.get("inn"), text=body.get("text"),
                                                source_url=body.get("source_url"),
                                                published_at=body.get("published_at"), scores=scores)
                result["name"] = company_names([result["inn"]], self.registry_path).get(result["inn"])
                self.json(result)
            else:
                raise RequestError(HTTPStatus.NOT_FOUND, "Адрес не найден.")
        except RequestError as error:
            self.json({"error": str(error)}, error.status)
        except workspace.WorkspaceError as error:
            self.json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
        except (OSError, sqlite3.Error) as error:
            self.log_error("Ошибка записи: %s", error)
            self.json({"error": "Не удалось сохранить. Подробности — в консоли сервера."},
                      HTTPStatus.INTERNAL_SERVER_ERROR)

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = -1
        if not 0 < length <= MAX_BODY:
            self.close_connection = True
            raise RequestError(HTTPStatus.BAD_REQUEST, "Пустой или слишком большой запрос.")
        # Тело дочитывается до проверок: иначе Windows обрывает соединение и клиент не видит ответ.
        raw = self.rfile.read(length)
        # Браузер не отправит JSON с чужого сайта без предварительного запроса, который сервер не разрешает.
        if self.headers.get_content_type() != "application/json":
            raise RequestError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Ожидается JSON.")
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            raise RequestError(HTTPStatus.FORBIDDEN, "Запрос с другого сайта отклонён.")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RequestError(HTTPStatus.BAD_REQUEST, "Тело запроса — не JSON.") from None
        if not isinstance(body, dict):
            raise RequestError(HTTPStatus.BAD_REQUEST, "Тело запроса — JSON-объект.")
        return body

    def feedback(self, body):
        if body.get("id") is not None:
            workspace.comment_feedback(self.workspace_path, feedback_id=body["id"], comment=body.get("comment"))
            return {"id": body["id"]}
        inn, segment = str(body.get("inn") or "").strip(), body.get("segment")
        if not inn or segment not in SEGMENTS:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Укажите ИНН и группу клиентов.")
        try:
            data = read_registry_portfolio(segment, body.get("product") if segment == "potential" else None,
                                           self.registry_path, inn=inn)
        except UnknownProduct:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Неизвестный продукт.") from None
        if not data["rows"]:
            raise RequestError(HTTPStatus.NOT_FOUND, "Компания не найдена в указанной группе.")
        # Совет и суммы берутся с сервера: в журнале остаётся то, что менеджер действительно видел.
        row = data["rows"][0]
        product = data.get("product_code") if segment == "potential" else None
        feedback_id = workspace.save_feedback(
            self.workspace_path, inn=inn, segment=segment, product_code=product,
            advice=row["scenario_product"] or row["recommendation"] or "Совет не сформирован",
            useful=body.get("useful"), comment=body.get("comment"),
            risk_score=row["risk_score"], amount_rub=row["amount_rub"])
        return {"id": feedback_id, "useful": body.get("useful")}

    # ---------- ответы ----------
    def json(self, data, status=HTTPStatus.OK):
        self.reply(status, "application/json", json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"))

    def reply(self, status, mime, body, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


def main():
    parser = argparse.ArgumentParser(description="Портфель МСП ПСБ")
    parser.add_argument("--port", type=int, default=0, help="Порт, по умолчанию выбирается свободный")
    parser.add_argument("--no-browser", action="store_true", help="Запустить сервер без открытия окна")
    parser.add_argument("--app-db", type=Path, default=workspace.WORKSPACE,
                        help="Рабочая база с триггерами и отзывами, по умолчанию data/app.sqlite3")
    args = parser.parse_args()
    create_demo(DATABASE)
    PortfolioHandler.workspace_path = args.app_db
    workspace.init(args.app_db, company_names(db_path=PortfolioHandler.registry_path))
    with ThreadingHTTPServer(("127.0.0.1", args.port), PortfolioHandler) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(url, "· админка:", url + "admin", flush=True)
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

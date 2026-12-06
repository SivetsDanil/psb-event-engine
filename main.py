"""Локальное приложение: рабочее место менеджера (/) и админка (/admin). Запуск: python main.py."""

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

from news_mvp.jobs import NewsJobs
from news_mvp.model_profile import InvalidProfile, profile_status
from news_mvp.parser import read_latest_news_estimate, refresh_stored_weights
from news_mvp.sources import DEFAULT_SOURCES
from news_mvp.trigger_signals import read_trigger_progress
from portfolio import workspace
from portfolio.database import DATABASE, ROOT, SEGMENTS, read_portfolio
from portfolio.registry import (REGISTRY, SORTS, UnknownProduct, company_names, merge_registry_lists,
                                read_registry_portfolio, simulated_clients)
from portfolio.synthetic_news import ARTICLE_PREFIX, open_news_examples
from seed_demo import create_demo


DEFAULT_NEWS_DB = ROOT / "data" / "news.sqlite3"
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
    "/company-details.js": ("company-details.js", "text/javascript"),
    "/company.js": ("company.js", "text/javascript"),
    "/admin-portfolio.js": ("admin-portfolio.js", "text/javascript"),
    "/admin-triggers.js": ("admin-triggers.js", "text/javascript"),
    "/admin-company.js": ("admin-company.js", "text/javascript"),
    "/admin/news": ("admin.html", "text/html"),
    "/admin.js": ("admin.js", "text/javascript"),
    "/admin.css": ("admin.css", "text/css"),
    "/portfolio-ui.js": ("portfolio-ui.js", "text/javascript"),
}
MAX_BODY = 64 * 1024


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _first(params, name, default=None):
    return params.get(name, [default])[0]


def _operation_volume(values, product, inn):
    if values is None:
        return None
    if (inn is None or product in (None, "auto") or len(values) != 1
            or not re.fullmatch(r"[0-9]{1,16}", values[0])
            or int(values[0]) > 9_007_199_254_740_991):
        raise RequestError(HTTPStatus.BAD_REQUEST, "Некорректный объём операции.")
    return int(values[0])


class PortfolioHandler(BaseHTTPRequestHandler):
    registry_path = REGISTRY
    workspace_path = None

    @property
    def registry_file(self):
        return getattr(self.server, "registry_db", self.registry_path)

    @property
    def news_examples(self):
        return getattr(self.server, "news_examples", None)

    # ---------- GET ----------
    def do_GET(self):
        request = urlsplit(self.path)
        path, params = request.path, parse_qs(request.query)
        try:
            if path == "/api/admin/news":
                if self.local_admin_request():
                    self.admin_status(self.server.news_jobs.status())
                return
            if path == "/company" and params.get("source") == ["registry"] and "inn" in params and "segment" not in params:
                self.redirect_company(params["inn"][0])
                return
            if path in ASSETS:
                filename, mime = ASSETS[path]
                self.reply(HTTPStatus.OK, mime, (ROOT / "web" / filename).read_bytes())
            elif self.news_examples and path.startswith(ARTICLE_PREFIX):
                filename = path[len(ARTICLE_PREFIX):]
                if not re.fullmatch(r"article-[0-9]+-[0-9]+\.html", filename):
                    raise RequestError(HTTPStatus.NOT_FOUND, "Учебная публикация не найдена.")
                try:
                    article = self.news_examples.archive.read("site/" + filename)
                except KeyError:
                    raise RequestError(HTTPStatus.NOT_FOUND, "Учебная публикация не найдена.") from None
                self.reply(HTTPStatus.OK, "text/html", article)
            elif path == "/api/company":
                inn = (_first(params, "inn", "") or "").strip()
                segment = _first(params, "segment")
                if not inn or segment not in SEGMENTS:
                    raise RequestError(HTTPStatus.BAD_REQUEST, "Укажите ИНН и группу клиентов.")
                self.portfolio(segment, params, inn)
            elif path.startswith("/api/portfolio/") and path.rsplit("/", 1)[-1] in SEGMENTS:
                self.portfolio(path.rsplit("/", 1)[-1], params)
            elif self.workspace_path is not None and path == "/api/admin/triggers":
                self.trigger_status()
            elif self.workspace_path is not None and path == "/api/admin/feedback.csv":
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

    def trigger_status(self):
        triggers = workspace.list_triggers(self.workspace_path, with_counts=True)
        try:
            progress = read_trigger_progress(getattr(self.server, "news_db", None))
        except (sqlite3.Error, OSError) as exc:
            self.log_error("Не удалось прочитать статистику публикаций: %s", exc)
            progress = None
        for trigger in triggers:
            counts = progress.get(trigger["code"], (0, 0)) if progress is not None else (None, None)
            trigger["collected_articles"], trigger["processed_articles"] = counts
        self.json({"triggers": triggers, "feedback": workspace.stats(self.workspace_path)["feedback"]})

    def redirect_company(self, inn):
        if not re.fullmatch(r"[0-9]{10}|[0-9]{12}", inn):
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        path = self.news_examples.registry if self.news_examples and inn in self.news_examples.inns else self.registry_file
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
            self.json({"error": "Управление доступно из локальной админки"}, HTTPStatus.FORBIDDEN)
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
        self.json(data, code)

    def news_job_post(self, path):
        try:
            body = self.read_json(max_size=1024)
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
        except RequestError as error:
            self.json({"error": str(error)}, error.status)
        except InvalidProfile as error:
            self.json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
        except (ValueError, RecursionError):
            self.json({"error": "Некорректные параметры запроса"}, HTTPStatus.BAD_REQUEST)
        except (OSError, sqlite3.Error, RuntimeError) as error:
            self.log_error("Не удалось запустить или изменить задание: %s", error)
            self.json({"error": "Управление заданиями временно недоступно"}, HTTPStatus.SERVICE_UNAVAILABLE)

    def portfolio(self, segment, params, inn=None):
        source = _first(params, "source", "demo")
        has_news = inn is None and _first(params, "has_news") == "1"
        if source == "registry":
            product = _first(params, "product")
            volume = _operation_volume(params.get("operation_volume"), product, inn)
            sort, order = _first(params, "sort", "amount"), _first(params, "order", "desc")
            if sort not in SORTS or order not in ("asc", "desc"):
                raise RequestError(HTTPStatus.BAD_REQUEST, "Сортировка: sort=amount|risk, order=asc|desc.")
            examples = self.news_examples
            synthetic_card = examples is not None and inn in examples.inns
            options = dict(inn=inn, query=_first(params, "q"), operation_volume=volume, sort=sort,
                           descending=order == "desc", has_news=has_news)
            try:
                if synthetic_card:
                    data = examples.read_portfolio(segment, product, **options)
                else:
                    data = read_registry_portfolio(segment, product, self.registry_file, **options,
                                                   news_path=getattr(self.server, "news_db", None),
                                                   workspace_path=self.workspace_path)
                    if self.workspace_path is not None:
                        self.attach_workspace(data, segment)
                    if examples and inn is None and data["available"]:
                        sample = examples.read_portfolio(segment, product, **options)
                        merge_registry_lists(data, sample, sort, order == "desc")
            except UnknownProduct:
                raise RequestError(HTTPStatus.BAD_REQUEST, "Неизвестный продукт.") from None
            data.update(sort=sort, order=order)
            data["workspace_enabled"] = self.workspace_path is not None and not synthetic_card
        elif source == "demo":
            data = {"source": source, **read_portfolio(segment, inn=inn, has_news=has_news)}
        else:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Неизвестный источник данных.")
        if inn is not None:
            if not data["rows"]:
                raise RequestError(HTTPStatus.NOT_FOUND, "Компания не найдена в указанной группе.")
            company = data["rows"][0]
            detail = {"source": source, "segment": segment, "period_end": data["period_end"], "company": company}
            if source == "registry":
                detail.update(products=data["products"], product_code=data["product_code"],
                              workspace_enabled=data["workspace_enabled"])
                if data["workspace_enabled"]:
                    company["signals"] = workspace.company_signals(self.workspace_path, inn)
            data = detail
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
        if not self.local_admin_request():
            return
        if path in ("/api/admin/news/run", "/api/admin/news/schedule", "/api/admin/news/model"):
            self.news_job_post(path)
            return
        if self.workspace_path is None:
            self.json({"error": "Модуль триггеров и отзывов недоступен."}, HTTPStatus.SERVICE_UNAVAILABLE)
            return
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
                result["name"] = company_names([result["inn"]], self.registry_file).get(result["inn"])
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

    def read_json(self, max_size=MAX_BODY):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = -1
        if not 0 < length <= max_size:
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
            product = body.get("product")
            value = body.get("operation_volume")
            volume = _operation_volume([str(value)] if value is not None else None, product, inn)
            data = read_registry_portfolio(segment, product, self.registry_file, inn=inn, operation_volume=volume,
                                           news_path=getattr(self.server, "news_db", None))
        except UnknownProduct:
            raise RequestError(HTTPStatus.BAD_REQUEST, "Неизвестный продукт.") from None
        if not data["rows"]:
            raise RequestError(HTTPStatus.NOT_FOUND, "Компания не найдена в указанной группе.")
        # Совет и суммы берутся с сервера: в журнале остаётся то, что менеджер действительно видел.
        row = data["rows"][0]
        product = data.get("product_code") if segment == "potential" else None
        advice = row["recommendation"] if segment == "current" else row["scenario_product"] or row["recommendation"]
        feedback_id = workspace.save_feedback(
            self.workspace_path, inn=inn, segment=segment, product_code=product,
            advice=advice or "Совет не сформирован",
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
    parser.add_argument("--news-db", type=Path, default=DEFAULT_NEWS_DB,
                        help="SQLite-база потоковых новостей для карточек МСП (по умолчанию data/news.sqlite3)")
    parser.add_argument("--news-sources", type=Path, default=DEFAULT_SOURCES, help="Каталог новостных источников")
    parser.add_argument("--registry-db", type=Path, default=REGISTRY, help="Рабочий реестр МСП")
    args = parser.parse_args()
    if len({p.resolve() for p in (args.app_db, args.registry_db, args.news_db)}) != 3:
        parser.error("Для реестра, новостей и триггеров нужны три разных файла.")
    create_demo(DATABASE)
    PortfolioHandler.workspace_path = args.app_db
    names = company_names(db_path=args.registry_db)
    workspace.init(args.app_db, names)
    try:
        refresh_stored_weights(args.news_db, args.app_db)
    except sqlite3.Error as exc:
        print(f"Не удалось обновить веса источников в новостной базе: {exc}", file=sys.stderr)
    with open_news_examples(args.registry_db, names) as examples, \
            ThreadingHTTPServer(("127.0.0.1", args.port), PortfolioHandler) as server:
        server.news_examples = examples
        server.news_db = args.news_db
        server.registry_db = args.registry_db
        server.news_jobs = NewsJobs(args.news_db, args.registry_db, sources_path=args.news_sources,
                                    workspace_path=args.app_db)
        server.news_jobs.start()
        url = f"http://127.0.0.1:{server.server_port}/"
        print(url, "· админка:", url + "admin", flush=True)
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

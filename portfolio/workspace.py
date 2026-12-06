"""Рабочая база приложения: триггеры новостей, новости по ИНН и отзывы менеджеров.

Файл data/app.sqlite3 хранится отдельно от выгрузки реестра: data/drones.db команда
заменяет целиком при обновлении, а триггеры и отзывы должны переживать такую замену.

Каждый триггер — отдельная колонка REAL в таблице news_signals, одна строка на ИНН реестра.
Значение от −1 до +1: знак показывает, благоприятно ли событие для компании.
NULL означает, что новостей по этому триггеру не было. Новая колонка у всех строк NULL.
"""

import csv
import io
import json
import re
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from math import isfinite
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional

from .database import ROOT, SEGMENTS

WORKSPACE = ROOT / "data" / "app.sqlite3"
KINDS = ("sales", "risk")
CODE = re.compile(r"[a-z][a-z0-9_]{1,39}")
INN = re.compile(r"\d{10}|\d{12}")
RESERVED = {"inn", "updated_at", "rowid", "oid", "_rowid_"}
MAX_TEXT = 5000
_WRITE = threading.Lock()

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS news_triggers (
        code TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('sales', 'risk')),
        action TEXT NOT NULL DEFAULT '',
        keywords TEXT NOT NULL DEFAULT '[]',
        default_score REAL NOT NULL CHECK (default_score BETWEEN -1 AND 1 AND default_score <> 0),
        description TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL)""",
    "CREATE TABLE IF NOT EXISTS news_signals (inn TEXT PRIMARY KEY, updated_at TEXT)",
    """CREATE TABLE IF NOT EXISTS news_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        inn TEXT NOT NULL,
        text TEXT NOT NULL,
        source_url TEXT,
        published_at TEXT,
        received_at TEXT NOT NULL,
        method TEXT NOT NULL CHECK (method IN ('keywords', 'scores')),
        signals TEXT NOT NULL,
        matched TEXT NOT NULL DEFAULT '{}')""",
    "CREATE INDEX IF NOT EXISTS news_items_inn ON news_items(inn, id)",
    """CREATE TABLE IF NOT EXISTS stream_trigger_articles (
        article_id TEXT PRIMARY KEY, text TEXT NOT NULL, source_url TEXT,
        published_at TEXT NOT NULL, received_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS trigger_signal_sources (
        inn TEXT NOT NULL, code TEXT NOT NULL, news_day TEXT NOT NULL,
        article_id TEXT REFERENCES stream_trigger_articles(article_id),
        item_id INTEGER REFERENCES news_items(id),
        PRIMARY KEY (inn, code), CHECK ((article_id IS NULL) <> (item_id IS NULL)))""",
    """CREATE TABLE IF NOT EXISTS feedback (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        inn TEXT NOT NULL,
        segment TEXT NOT NULL CHECK (segment IN ('current', 'potential')),
        product_code TEXT,
        advice TEXT NOT NULL,
        useful INTEGER NOT NULL CHECK (useful IN (0, 1)),
        comment TEXT,
        risk_score REAL,
        amount_rub INTEGER,
        created_at TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS feedback_key ON feedback(inn, segment, product_code, id)",
)

# Примеры из постановки кейса. Создаются только при первом запуске, дальше триггерами управляет админка.
DEFAULT_TRIGGERS = (
    dict(code="tender_win", title="Победа в закупке или контракт", kind="sales",
         action="Кредит на исполнение контракта, банковская гарантия",
         keywords="выиграл, выиграла, победител, заключил контракт, заключила контракт, госконтракт", default_score=1,
         description="Компания стала победителем закупки или подписала крупный контракт."),
    dict(code="expansion", title="Расширение бизнеса", kind="sales",
         action="Кредит на развитие, эквайринг для новых точек",
         keywords="открыл, открыла, новый филиал, новое производство, расширени, новую площадку", default_score=1,
         description="Новый филиал, точка продаж, производство или площадка."),
    dict(code="hiring", title="Рост найма", kind="sales", action="Зарплатный проект, накопительный счёт",
         keywords="ваканси, набор сотрудников, расширяет штат, нанимает", default_score=1,
         description="Компания заметно увеличивает число вакансий."),
    dict(code="foreign_trade", title="Внешнеэкономическая деятельность", kind="sales", action="Услуги ВЭД",
         keywords="экспорт, импорт, внешнеэкономическ, зарубежн", default_score=1,
         description="Экспортный или импортный контракт с участием компании."),
    dict(code="court_recovery", title="Судебное взыскание", kind="risk",
         action="Проверить долговую нагрузку и платёжную дисциплину",
         keywords="взыск, иск удовлетвор, исполнительное производство, банкротств", default_score=-1,
         description="Суд удовлетворил требование к компании или начато исполнительное производство."),
    dict(code="tax_issue", title="Проблемы с ФНС", kind="risk", action="Запросить пояснения по налогам и отчётность",
         keywords="недоимк, налоговая проверка, блокировк, приостановлени операций", default_score=-1,
         description="Недоимка, блокировка счетов или выездная налоговая проверка."),
)


class WorkspaceError(ValueError):
    """Ошибка во входных данных. Текст объясняет, что исправить."""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _norm(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


def connect(path: Path = WORKSPACE) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    return db


@contextmanager
def writing(path: Path = WORKSPACE):
    """Одна транзакция записи. Изменение схемы и данных фиксируются вместе."""
    with _WRITE, closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")


@contextmanager
def reading(path: Path = WORKSPACE):
    with closing(connect(path)) as db:
        db.execute("BEGIN")
        yield db


def init(path: Path = WORKSPACE, inns: Iterable[str] = (), seed: bool = True) -> None:
    """Создать таблицы, при первом запуске добавить триггеры кейса, завести строку на каждый ИНН."""
    with writing(path) as db:
        fresh = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'news_triggers'").fetchone() is None
        for statement in SCHEMA:
            db.execute(statement)
        if fresh and seed:
            for trigger in DEFAULT_TRIGGERS:
                _add_trigger(db, **trigger)
        db.executemany("INSERT OR IGNORE INTO news_signals(inn) VALUES (?)", ((inn,) for inn in inns))


# ---------- триггеры ----------

def _columns(db) -> List[str]:
    return [row["name"] for row in db.execute("PRAGMA table_info(news_signals)")]


def _keywords(value) -> List[str]:
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else re.split(r"[,;\n]", str(value))
    result = []
    for item in items:
        word = _norm(str(item)).strip()
        if not word:
            continue
        if not 2 <= len(word) <= 60:
            raise WorkspaceError("Ключевое слово должно быть длиной от 2 до 60 символов: «%s»." % word)
        if word not in result:
            result.append(word)
    if len(result) > 50:
        raise WorkspaceError("Не больше 50 ключевых слов на триггер.")
    return result


def _score(value, label="Оценка") -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise WorkspaceError(f"{label} должна быть числом от −1 до +1.") from None
    if not isfinite(number) or not -1 <= number <= 1:
        raise WorkspaceError(f"{label} должна быть от −1 до +1.")
    return number


def matching_triggers(triggers, text: str) -> dict:
    """Найти ключевые фразы из каталога, включая указанные администратором части слов."""
    haystack = _norm(text)
    matches = {}
    for trigger in triggers:
        found = [word for word in trigger["keywords"] if _norm(word) in haystack]
        if found:
            matches[trigger["code"]] = found
    return matches


def _text(value, label, limit, required=False) -> str:
    text = "" if value is None else str(value).strip()
    if required and not text:
        raise WorkspaceError(f"Заполните поле «{label}».")
    if len(text) > limit:
        raise WorkspaceError(f"Поле «{label}» длиннее {limit} символов.")
    return text


def _add_trigger(db, code, title, kind, action="", keywords=None, default_score=None, description=""):
    code = _text(code, "Код колонки", 40, required=True).lower()
    if not CODE.fullmatch(code):
        raise WorkspaceError("Код колонки: латинские строчные буквы, цифры и «_», начинается с буквы, 2–40 символов.")
    if code in RESERVED or code in _columns(db):
        raise WorkspaceError(f"Колонка «{code}» уже есть в news_signals. Выберите другой код.")
    if kind not in KINDS:
        raise WorkspaceError("Тип триггера: sales — возможность продаж или risk — риск-сигнал.")
    score = (1.0 if kind == "sales" else -1.0) if default_score in (None, "") else _score(default_score, "Оценка по умолчанию")
    if score == 0:
        raise WorkspaceError("Оценка по умолчанию не может быть нулевой: нулевой сигнал ничего не сообщает.")
    title = _text(title, "Название", 120, required=True)
    keywords = _keywords(keywords)
    if not keywords and len(title) < 2:
        raise WorkspaceError("Укажите ключевое слово или название длиной хотя бы в два символа.")
    trigger = {"code": code, "title": title, "kind": kind,
               "action": _text(action, "Что предложить или сделать", 200),
               "keywords": keywords or [_norm(title)], "default_score": score,
               "description": _text(description, "Описание", 500), "created_at": _now()}
    db.execute("INSERT INTO news_triggers VALUES (:code, :title, :kind, :action, :keywords, :default_score, "
               ":description, :created_at)", {**trigger, "keywords": json.dumps(trigger["keywords"], ensure_ascii=False)})
    # Код проверен регулярным выражением, поэтому его можно подставить в DDL как идентификатор.
    db.execute(f'ALTER TABLE news_signals ADD COLUMN "{code}" REAL CHECK ("{code}" BETWEEN -1 AND 1)')
    return trigger


def add_trigger(path: Path = WORKSPACE, **fields) -> dict:
    """Добавить триггер и колонку news_signals.<code>; у всех существующих ИНН в ней будет NULL."""
    with writing(path) as db:
        trigger = _add_trigger(db, **fields)
        trigger["rows_with_null"] = db.execute("SELECT COUNT(*) FROM news_signals").fetchone()[0]
        trigger["sql"] = f'ALTER TABLE news_signals ADD COLUMN "{trigger["code"]}" REAL'
    return trigger


def _trigger_rows(db) -> List[dict]:
    rows = []
    for row in db.execute("SELECT * FROM news_triggers ORDER BY created_at, code"):
        item = dict(row)
        item["keywords"] = json.loads(item["keywords"])
        rows.append(item)
    return rows


def list_triggers(path: Path = WORKSPACE, with_counts: bool = False) -> List[dict]:
    with reading(path) as db:
        triggers = _trigger_rows(db)
        if with_counts and triggers:
            fields = ", ".join(f'COUNT("{t["code"]}")' for t in triggers)
            total, *counts = db.execute(f"SELECT COUNT(*), {fields} FROM news_signals").fetchone()
            for trigger, filled in zip(triggers, counts):
                trigger.update(rows=total, filled=filled)
    return triggers


# ---------- новости ----------

def _last_manual_news(db, inn, code, before_id=None):
    # У старых баз нет указателей на источник: действующим было последнее ручное поступление по коду.
    return db.execute("""
        SELECT id, text, source_url, published_at, received_at
        FROM news_items WHERE inn=? AND (? IS NULL OR id < ?)
          AND json_type(signals, ?) IS NOT NULL ORDER BY id DESC LIMIT 1
    """, (inn, before_id, before_id, "$." + code)).fetchone()


def _write_latest(db, inn, signals, day, stamp, *, article_id=None, item_id=None):
    """Записать новые значения вместе с указателем именно на объясняющую их публикацию."""
    for code, value in signals.items():
        old = db.execute(f"""
            SELECT s."{code}" AS value, p.news_day, p.article_id, p.item_id
            FROM news_signals s LEFT JOIN trigger_signal_sources p ON p.inn=s.inn AND p.code=?
            WHERE s.inn=?
        """, (code, inn)).fetchone()
        if old is None:
            continue
        old_day, old_article, old_item = old["news_day"], old["article_id"], old["item_id"]
        if old_day is None and old["value"] is not None:
            legacy = _last_manual_news(db, inn, code, before_id=item_id)
            if legacy:
                old_day = date.fromisoformat(legacy["published_at"] or legacy["received_at"][:10]).isoformat()
                old_item = legacy["id"]
                db.execute("INSERT INTO trigger_signal_sources (inn,code,news_day,item_id) VALUES (?,?,?,?)",
                           (inn, code, old_day, old_item))
        # На одну дату ручной сигнал имеет приоритет; порядок статей одного дня не зависит от очереди.
        priority = (day, item_id is not None, item_id or article_id)
        if old_day is not None and priority < (old_day, old_item is not None, old_item or old_article):
            continue
        if (old["news_day"], old_article, old_item, old["value"]) == (day, article_id, item_id, value):
            continue
        db.execute("""INSERT OR REPLACE INTO trigger_signal_sources (inn,code,news_day,article_id,item_id)
                      VALUES (?,?,?,?,?)""", (inn, code, day, article_id, item_id))
        db.execute(f'UPDATE news_signals SET "{code}"=?, updated_at=? WHERE inn=?', (value, stamp, inn))


def apply_stream_signals(path, *, article_id, published_at, text, source_url, signals_by_inn):
    """Опубликовать подтверждённые оценки потока. Текст статьи общий для всех её адресатов."""
    if not signals_by_inn:
        return
    day = date.fromisoformat(published_at).isoformat()
    stamp = _now()
    with writing(path) as db:
        db.execute("""
            INSERT INTO stream_trigger_articles(article_id,text,source_url,published_at,received_at)
            VALUES (?,?,?,?,?) ON CONFLICT(article_id) DO UPDATE SET text=excluded.text, source_url=excluded.source_url
            WHERE text IS NOT excluded.text OR source_url IS NOT excluded.source_url
        """, (article_id, text[:MAX_TEXT], source_url, day, stamp))
        codes = {row[0] for row in db.execute("SELECT code FROM news_triggers")}
        for inn, signals in signals_by_inn.items():
            values = {code: _score(value) for code, value in signals.items() if code in codes and value is not None}
            _write_latest(db, inn, values, day, stamp, article_id=article_id)


def process_news(path: Path = WORKSPACE, *, inn, text, source_url=None, published_at=None,
                 scores: Optional[Mapping[str, float]] = None) -> dict:
    """Сохранить новость и заполнить поля сработавших триггеров у этого ИНН.

    scores — готовые оценки модели {код триггера: от −1 до +1}. Без них триггер срабатывает,
    если в тексте встречается любое его ключевое слово (можно часть слова), и получает оценку по умолчанию.
    """
    inn = _text(inn, "ИНН", 12, required=True)
    if not INN.fullmatch(inn):
        raise WorkspaceError("ИНН состоит из 10 цифр у организации или 12 у ИП.")
    text = _text(text, "Текст новости", MAX_TEXT, required=True)
    source_url = _text(source_url, "Источник", 500) or None
    if source_url and not source_url.startswith(("http://", "https://")):
        raise WorkspaceError("Источник указывается ссылкой, которая начинается с http:// или https://.")
    published_at = _text(published_at, "Дата публикации", 10) or None
    if published_at:
        try:
            published_at = date.fromisoformat(published_at).isoformat()
        except ValueError:
            raise WorkspaceError("Дата публикации в формате ГГГГ-ММ-ДД.") from None
    with writing(path) as db:
        if db.execute("SELECT 1 FROM news_signals WHERE inn = ?", (inn,)).fetchone() is None:
            raise WorkspaceError(f"ИНН {inn} нет в реестре: новость не к кому привязать.")
        triggers = {trigger["code"]: trigger for trigger in _trigger_rows(db)}
        signals, matched = {}, {}
        if scores:
            for code, value in scores.items():
                if code not in triggers:
                    raise WorkspaceError(f"Триггера «{code}» нет. Сначала добавьте его в админке.")
                signals[code] = _score(value, f"Оценка триггера «{code}»")
            method = "scores"
        else:
            matched = matching_triggers(triggers.values(), text)
            signals = {code: triggers[code]["default_score"] for code in matched}
            method = "keywords"
        stamp = _now()
        cursor = db.execute(
            "INSERT INTO news_items(inn, text, source_url, published_at, received_at, method, signals, matched) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (inn, text, source_url, published_at, stamp, method, json.dumps(signals), json.dumps(matched, ensure_ascii=False)))
        _write_latest(db, inn, signals, published_at or stamp[:10], stamp, item_id=cursor.lastrowid)
        return {"id": cursor.lastrowid, "inn": inn, "method": method, "received_at": stamp,
                "signals": [{"code": code, "title": triggers[code]["title"], "kind": triggers[code]["kind"],
                             "action": triggers[code]["action"], "score": value, "keywords": matched.get(code, [])}
                            for code, value in signals.items()]}


def _news_row(row) -> dict:
    item = dict(row)
    item["signals"] = json.loads(item["signals"])
    item["matched"] = json.loads(item["matched"])
    return item


def recent_news(path: Path = WORKSPACE, limit: int = 50, inn: Optional[str] = None) -> List[dict]:
    query, params = "SELECT * FROM news_items", ()
    if inn is not None:
        query, params = query + " WHERE inn = ?", (inn,)
    with reading(path) as db:
        return [_news_row(row) for row in db.execute(query + " ORDER BY id DESC LIMIT ?", (*params, limit))]


def company_signals(path: Path = WORKSPACE, inn: str = "") -> List[dict]:
    """Сработавшие триггеры компании с последней новостью по каждому."""
    with reading(path) as db:
        row = db.execute("SELECT * FROM news_signals WHERE inn = ?", (inn,)).fetchone()
        if row is None:
            return []
        sources = {item["code"]: item for item in db.execute("""
            SELECT p.code, COALESCE(a.text,m.text) AS text, COALESCE(a.source_url,m.source_url) AS source_url,
                   COALESCE(a.published_at,m.published_at) AS published_at, COALESCE(a.received_at,m.received_at) AS received_at
            FROM trigger_signal_sources p LEFT JOIN stream_trigger_articles a ON a.article_id=p.article_id
            LEFT JOIN news_items m ON m.id=p.item_id WHERE p.inn=?
        """, (inn,))}
        result = []
        for trigger in _trigger_rows(db):
            value = row[trigger["code"]] if trigger["code"] in row.keys() else None
            if value is None:
                continue
            source = sources.get(trigger["code"]) or _last_manual_news(db, inn, trigger["code"])
            result.append({"code": trigger["code"], "title": trigger["title"], "kind": trigger["kind"],
                           "action": trigger["action"], "score": value,
                           "news": {key: source[key] for key in ("text", "source_url", "published_at", "received_at")}
                           if source else None})
    result.sort(key=lambda item: (item["news"] or {}).get("received_at") or "", reverse=True)
    return result


def inns_with_trigger_news(path: Path) -> set:
    """ИНН, у которых в карточке есть текст источника действующего триггера."""
    with reading(path) as db:
        rows = db.execute("""
            WITH sources(inn, code) AS (
                SELECT p.inn, p.code FROM trigger_signal_sources p
                LEFT JOIN stream_trigger_articles a ON a.article_id = p.article_id
                LEFT JOIN news_items m ON m.id = p.item_id
                WHERE COALESCE(a.text, m.text, '') <> ''
                UNION
                -- Старые ручные сигналы не имели указателя на источник.
                SELECT m.inn, j.key FROM news_items m, json_each(m.signals) j
                WHERE m.text <> '' AND NOT EXISTS (
                    SELECT 1 FROM trigger_signal_sources p WHERE p.inn = m.inn AND p.code = j.key
                )
            )
            SELECT s.*, t.code AS _trigger_code FROM sources p
            JOIN news_signals s ON s.inn = p.inn JOIN news_triggers t ON t.code = p.code
        """)
        columns = set(_columns(db))
        return {row["inn"] for row in rows
                if row["_trigger_code"] in columns and row[row["_trigger_code"]] is not None}


def signal_summary(path: Path = WORKSPACE, inns: Optional[Iterable[str]] = None) -> Dict[str, List[dict]]:
    """ИНН → краткий список сработавших триггеров. Берутся только строки, где были новости."""
    wanted = None if inns is None else set(inns)
    with reading(path) as db:
        triggers = _trigger_rows(db)
        result = {}
        for row in db.execute("SELECT * FROM news_signals WHERE updated_at IS NOT NULL"):
            if wanted is not None and row["inn"] not in wanted:
                continue
            active = [{"code": t["code"], "title": t["title"], "kind": t["kind"], "score": row[t["code"]]}
                      for t in triggers if t["code"] in row.keys() and row[t["code"]] is not None]
            if active:
                result[row["inn"]] = active
    return result


# ---------- отзывы менеджеров ----------

def save_feedback(path: Path = WORKSPACE, *, inn, segment, product_code, advice, useful, comment=None,
                  risk_score=None, amount_rub=None) -> int:
    if segment not in SEGMENTS:
        raise WorkspaceError("Неизвестная группа клиентов.")
    if not isinstance(useful, bool):
        raise WorkspaceError("Отметка: полезен ли совет — да или нет.")
    advice = _text(advice, "Совет", 300, required=True)
    comment = _text(comment, "Комментарий", 1000) or None
    with writing(path) as db:
        cursor = db.execute(
            "INSERT INTO feedback(inn, segment, product_code, advice, useful, comment, risk_score, amount_rub, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (inn, segment, product_code, advice, int(useful), comment, risk_score, amount_rub, _now()))
        return cursor.lastrowid


def comment_feedback(path: Path = WORKSPACE, *, feedback_id, comment) -> None:
    comment = _text(comment, "Комментарий", 1000) or None
    with writing(path) as db:
        if db.execute("UPDATE feedback SET comment = ? WHERE id = ?", (comment, int(feedback_id))).rowcount != 1:
            raise WorkspaceError("Отметка не найдена — поставьте её заново.")


def latest_feedback(path: Path = WORKSPACE, segment: str = "potential", product_code: Optional[str] = None,
                    inns: Optional[Iterable[str]] = None) -> Dict[str, dict]:
    """ИНН → последняя отметка по этому совету (группа и продукт)."""
    wanted = None if inns is None else set(inns)
    with reading(path) as db:
        rows = db.execute(
            """SELECT f.id, f.inn, f.useful, f.comment, f.created_at FROM feedback AS f
               JOIN (SELECT inn, MAX(id) AS id FROM feedback WHERE segment = ? AND product_code IS ? GROUP BY inn) AS last
               ON last.id = f.id""", (segment, product_code))
        return {row["inn"]: {"id": row["id"], "useful": bool(row["useful"]), "comment": row["comment"],
                             "created_at": row["created_at"]}
                for row in rows if wanted is None or row["inn"] in wanted}


def feedback_report(path: Path = WORKSPACE, limit: int = 200, inn: Optional[str] = None) -> dict:
    """Итоги по последней отметке на каждый совет и журнал всех отметок."""
    with reading(path) as db:
        latest = db.execute(
            """SELECT f.advice, f.segment, f.useful FROM feedback AS f
               JOIN (SELECT MAX(id) AS id FROM feedback GROUP BY inn, segment, product_code) AS last ON last.id = f.id""").fetchall()
        groups = {}
        for row in latest:
            group = groups.setdefault((row["segment"], row["advice"]), {"segment": row["segment"], "advice": row["advice"],
                                                                         "useful": 0, "not_useful": 0})
            group["useful" if row["useful"] else "not_useful"] += 1
        query, params = "SELECT * FROM feedback", ()
        if inn is not None:
            query, params = query + " WHERE inn = ?", (inn,)
        rows = [dict(row, useful=bool(row["useful"]))
                for row in db.execute(query + " ORDER BY id DESC LIMIT ?", (*params, limit))]
    useful = sum(group["useful"] for group in groups.values())
    total = sum(group["useful"] + group["not_useful"] for group in groups.values())
    return {"summary": {"total": total, "useful": useful, "not_useful": total - useful},
            "by_advice": sorted(groups.values(), key=lambda g: -(g["useful"] + g["not_useful"])), "rows": rows}


def feedback_csv(path: Path = WORKSPACE) -> bytes:
    """Все отметки для анализа в Excel: UTF-8 с BOM, разделитель «;»."""
    columns = ("id", "created_at", "inn", "segment", "product_code", "advice", "useful", "comment", "risk_score", "amount_rub")
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow(columns)
    with reading(path) as db:
        for row in db.execute("SELECT * FROM feedback ORDER BY id"):
            writer.writerow([row[column] for column in columns])
    return ("﻿" + buffer.getvalue()).encode("utf-8")


def stats(path: Path = WORKSPACE) -> dict:
    with reading(path) as db:
        one = lambda sql: db.execute(sql).fetchone()[0]
        return {"triggers": one("SELECT COUNT(*) FROM news_triggers"),
                "news": one("SELECT COUNT(*) FROM news_items"),
                "last_news": one("SELECT MAX(received_at) FROM news_items"),
                "companies_with_signals": one("SELECT COUNT(*) FROM news_signals WHERE updated_at IS NOT NULL"),
                "feedback": one("SELECT COUNT(*) FROM feedback"),
                "rows": one("SELECT COUNT(*) FROM news_signals")}

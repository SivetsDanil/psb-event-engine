"""Офлайн-пакет по замороженному корпусу. Результат одной статьи атомарен."""

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import date
from itertools import groupby
from operator import itemgetter
from pathlib import Path

from .funnel import load_registry
from .models import check_decisions, empty_assessment


SCHEMA = """
CREATE TABLE IF NOT EXISTS news_runs (
    id TEXT PRIMARY KEY, settings TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS news_done (
    run_id TEXT REFERENCES news_runs(id), article_id TEXT REFERENCES articles(id),
    extraction TEXT, PRIMARY KEY(run_id, article_id)
);
CREATE TABLE IF NOT EXISTS news_audiences (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('direct','group'))
);
CREATE TABLE IF NOT EXISTS news_members (
    audience_id TEXT REFERENCES news_audiences(id), inn TEXT NOT NULL,
    PRIMARY KEY(audience_id, inn)
);
CREATE INDEX IF NOT EXISTS news_company ON news_members(inn, audience_id);
CREATE TABLE IF NOT EXISTS news_scores (
    run_id TEXT, article_id TEXT, event_no INTEGER NOT NULL,
    audience_id TEXT REFERENCES news_audiences(id), impact REAL
        CHECK(impact IN (-1,-0.5,0,0.5,1) OR impact IS NULL),
    excerpt TEXT NOT NULL, is_global INTEGER NOT NULL CHECK(is_global IN (0,1)),
    PRIMARY KEY(run_id, article_id, event_no, audience_id),
    FOREIGN KEY(run_id, article_id) REFERENCES news_done(run_id, article_id)
);
CREATE INDEX IF NOT EXISTS news_scores_by_audience ON news_scores(run_id, audience_id);
"""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _file_hash(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _connect(path, mode):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=" + mode, uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def _evaluate(article, registry, models, as_of, keep_trace, *, heartbeat=None):
    scores, trace = [], []
    if hasattr(models, "extract_with_context"):
        events = models.extract_with_context(article, heartbeat=heartbeat)
    else:
        events = ((article, event) for event in models.extract(article))
    event_no = 0
    for passage, extracted in groupby(events, key=itemgetter(0)):
        matched = []
        cases = []
        for _, event in extracted:
            event_no += 1
            targets = registry.match(event)
            matched.append((event_no, event, targets))
            if targets:
                # Group membership stays in Python. Only common criteria and opaque
                # keys go into the joint decision, separately for each event.
                candidates = [{k: t[k] for k in ("key", "kind", "role", "profile")} for t in targets]
                cases.append({"event_no": event_no, "event": event, "targets": candidates})
        decisions = {}
        if cases:
            response = models.assess(passage, cases, as_of, heartbeat=heartbeat)
            decisions = check_decisions(response, cases)
        for number, event, targets in matched:
            decision = decisions.get(number) or empty_assessment()
            selected = {item["key"]: item for item in decision["assessments"]}
            if keep_trace:
                scope = {"scope": decision["scope"], "is_global": decision["is_global"],
                         "keys": list(selected), "quote": decision["quote"]}
                trace.append({"event": event, "scope": scope})
            for target in targets:
                if target["key"] in selected:
                    item = selected[target["key"]]
                    excerpt = item["quote"] or event["quote"]
                    if not excerpt or not any(excerpt in article[k] for k in ("title", "text")):
                        raise ValueError("В исходной статье отсутствует цитата для карточки")
                    scores.append((number, target, item["impact"], excerpt,
                                   target["kind"] == "group" and decision["is_global"]))
    return scores, trace


def _audience(db, target):
    members = sorted(set(target["inns"]))
    if not members or (target["kind"] == "direct" and len(members) != 1):
        raise ValueError("Некорректный состав адресатов")
    audience_id = ("inn:" + members[0] if target["kind"] == "direct" else
                   "group:" + hashlib.sha256(_json(members).encode()).hexdigest())
    added = db.execute("INSERT OR IGNORE INTO news_audiences VALUES (?,?)",
                       (audience_id, target["kind"])).rowcount
    if added:
        db.executemany("INSERT INTO news_members VALUES (?,?)",
                       ((audience_id, inn) for inn in members))
    return audience_id


def _persist_article(db, run_id, article_id, scores, trace=None):
    """Within the caller's transaction, save all scores or none of them."""
    inserted = db.execute("INSERT OR IGNORE INTO news_done VALUES (?,?,?)",
                          (run_id, article_id, _json(trace) if trace is not None else None))
    if not inserted.rowcount:
        return False
    for number, target, impact, excerpt, is_global in scores:
        db.execute("INSERT INTO news_scores VALUES (?,?,?,?,?,?,?)",
                   (run_id, article_id, number, _audience(db, target), impact,
                    excerpt, int(is_global)))
    return True


def run_batch(news_db, registry_db, models, *, as_of, keep_trace=False, max_articles=None):
    """Вернуть run_id, прогресс и первую ошибку. Повтор продолжает этот же срез."""
    as_of = date.fromisoformat(as_of).isoformat()
    if max_articles is not None and (type(max_articles) is not int or max_articles < 0):
        raise ValueError("max_articles должен быть целым неотрицательным числом")
    if Path(news_db).resolve() == Path(registry_db).resolve():
        raise ValueError("Корпус и реестр должны быть разными файлами")
    settings = _json({"pipeline": 4, "as_of": as_of, "registry_sha256": _file_hash(registry_db),
                      "models": models.settings(), "keep_trace": keep_trace})
    run_id = hashlib.sha256(settings.encode()).hexdigest()
    registry = load_registry(registry_db)
    with closing(_connect(news_db, "rw")) as db:
        db.execute("SELECT id, title, text, url, published_at, source FROM articles LIMIT 0")
        db.executescript(SCHEMA)
        with db:
            db.execute("INSERT OR IGNORE INTO news_runs (id, settings) VALUES (?,?)", (run_id, settings))
        total = db.execute("SELECT count(*) FROM articles WHERE published_at<=?", (as_of,)).fetchone()[0]
        pending = db.execute("""
            SELECT a.* FROM articles a WHERE a.published_at<=?
            AND NOT EXISTS (SELECT 1 FROM news_done d WHERE d.run_id=? AND d.article_id=a.id)
            ORDER BY a.published_at, a.id LIMIT ?
        """, (as_of, run_id, -1 if max_articles is None else max_articles))
        processed, errors, failed = 0, [], 0
        for row in pending:
            article = dict(row)
            try:
                scores, trace = _evaluate(article, registry, models, as_of, keep_trace)
                with db:
                    processed += _persist_article(db, run_id, article["id"], scores,
                                                  trace if keep_trace else None)
            except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                failed += 1
                if len(errors) < 20:
                    errors.append({"article_id": article["id"], "title": article["title"], "message": str(exc)})
                # Invalid evidence affects this article. A provider outage affects the whole batch.
                if isinstance(exc, (OSError, RuntimeError, sqlite3.Error)):
                    break
        done = db.execute("SELECT count(*) FROM news_done WHERE run_id=?", (run_id,)).fetchone()[0]
        return {"run_id": run_id, "total": total, "done": done, "processed_now": processed,
                "remaining": total - done, "failed_attempts": failed, "errors": errors,
                "error": errors[0] if errors else None}


def company_news(news_db, inn, run_id, limit=10):
    """Готовые аргументы по ИНН. Для одного факта адресная оценка имеет приоритет."""
    if type(limit) is not int or limit < 1:
        raise ValueError("limit должен быть положительным целым")
    with closing(_connect(news_db, "ro")) as db:
        run = db.execute("SELECT settings FROM news_runs WHERE id=?", (run_id,)).fetchone()
        if run is None:
            raise ValueError("В новостной базе нет такого запуска")
        # If a notebook explicitly requests a streaming run, use its ranked
        # projection too. The archive need not be the currently active run.
        if "stream_version" in json.loads(run["settings"]):
            from .parser import _stream_items
            return _stream_items(db, inn, run_id, None, limit)
        rows = db.execute("""
            WITH ranked AS (
                SELECT s.*, g.kind, row_number() OVER (
                    PARTITION BY s.article_id, s.event_no ORDER BY (g.kind='direct') DESC
                ) AS priority
                FROM news_members m JOIN news_audiences g ON g.id=m.audience_id
                JOIN news_scores s ON s.audience_id=m.audience_id
                WHERE m.inn=? AND s.run_id=?
            )
            SELECT a.title, a.url, a.source, a.published_at, r.excerpt, r.impact,
                   CASE WHEN r.is_global THEN 'global' ELSE r.kind END AS scope
            FROM ranked r JOIN articles a ON a.id=r.article_id
            WHERE r.priority=1 AND r.impact<>0
            ORDER BY abs(r.impact) DESC, a.published_at DESC, a.id, r.event_no LIMIT ?
        """, (str(inn), run_id, limit))
        return [dict(row) for row in rows]

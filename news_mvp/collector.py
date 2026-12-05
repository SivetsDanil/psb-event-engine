"""Incremental publisher polling. This stage never invokes an LLM."""

import json
import re
import socket
import sqlite3
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .corpus import _article, _matches, _normalized, _words
from .publisher import article_from_page, discover, is_section_link, owned_url
from .sources import validate_sources


_SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, text TEXT NOT NULL, url TEXT NOT NULL,
    published_at TEXT NOT NULL, source TEXT NOT NULL, source_rank INTEGER CHECK(source_rank >= 1)
);
CREATE TABLE IF NOT EXISTS article_triggers (
    article_id TEXT NOT NULL REFERENCES articles(id), code TEXT NOT NULL, keywords TEXT NOT NULL,
    PRIMARY KEY(article_id, code)
);
CREATE TABLE IF NOT EXISTS publisher_state (
    url TEXT PRIMARY KEY, name TEXT NOT NULL, rank INTEGER NOT NULL CHECK(rank >= 1),
    etag TEXT, modified TEXT, attempts INTEGER NOT NULL DEFAULT 0,
    next_try INTEGER NOT NULL DEFAULT 0, last_error TEXT
);
CREATE TABLE IF NOT EXISTS publisher_links (
    id INTEGER PRIMARY KEY, source_url TEXT NOT NULL REFERENCES publisher_state(url), url TEXT NOT NULL,
    title_hint TEXT, date_hint TEXT, status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending','saved','filtered')),
    attempts INTEGER NOT NULL DEFAULT 0, next_try INTEGER NOT NULL DEFAULT 0,
    last_error TEXT, article_id TEXT REFERENCES articles(id), UNIQUE(source_url,url)
);
CREATE INDEX IF NOT EXISTS publisher_pending ON publisher_links(source_url,status,next_try,id);
CREATE INDEX IF NOT EXISTS publisher_provenance ON publisher_links(article_id);
"""
_LIMIT = 8 * 1024 * 1024
_ERRORS = (OSError, ValueError, LookupError, HTTPException)


def init_stream(news_db):
    """Create queue tables, preserving existing corpora and parser checkpoints."""
    path = Path(news_db)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=30)) as db:
        # A mistyped destination must not turn a company registry into a news DB.
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if names and "articles" not in names:
            raise ValueError("Для потока нужен отдельный файл новостной SQLite")
        if "articles" in names:
            cols = {r[1] for r in db.execute("PRAGMA table_info(articles)")}
            if not {"id","title","text","url","published_at","source"} <= cols:
                raise ValueError("Несовместимая таблица articles")
        # Two new processes can both see DELETE mode and request its exclusive
        # lock. SQLite can return BUSY immediately for this pragma even when a
        # busy_timeout is set; setting the same mode again is idempotent.
        deadline = time.monotonic() + 10
        while True:
            try:
                db.execute("PRAGMA journal_mode=WAL").fetchone()
                break
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        db.executescript(_SCHEMA)
        # Recheck inside the write lock when two workers upgrade an old snapshot.
        with db:
            db.execute("BEGIN IMMEDIATE")
            if "source_rank" not in {r[1] for r in db.execute("PRAGMA table_info(articles)")}:
                db.execute("ALTER TABLE articles ADD COLUMN source_rank INTEGER CHECK(source_rank >= 1)")


class _PublisherRedirect(HTTPRedirectHandler):
    def __init__(self, source_url):
        self.source_url = source_url

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not owned_url(newurl, self.source_url):
            raise ValueError("Источник перенаправил запрос за пределы своего сайта")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch(url, source_url, headers):
    request = Request(url, headers={"User-Agent": "PSB-News-MVP/2.0", **headers})
    opener = build_opener(_PublisherRedirect(source_url))
    try:
        rsp = opener.open(request, timeout=12)
    except HTTPError as exc:
        if exc.code != 304:
            exc.close()
            raise
        exc.close()
        return None
    with rsp:
        if rsp.status != 200:
            raise ValueError(f"Сайт вернул HTTP {rsp.status}, ожидался 200")
        data = rsp.read(_LIMIT + 1)
        if len(data) > _LIMIT:
            raise ValueError(f"Публикация или лента больше {_LIMIT} байт")
        if not data.strip():
            raise ValueError("Сайт вернул пустой ответ (HTTP 200)")
        return data, rsp.headers.get_content_charset(), rsp.geturl(), rsp.headers


def _best_source(db, article_id):
    best = db.execute("""
        SELECT s.name,s.rank,l.url FROM publisher_links l JOIN publisher_state s ON s.url=l.source_url
        WHERE l.article_id=? ORDER BY s.rank,s.url,l.url LIMIT 1
    """, (article_id,)).fetchone()
    if best:
        db.execute("UPDATE articles SET source=?,source_rank=?,url=? WHERE id=?",
                   (*best, article_id))


def _sync_catalogue(db, sources):
    with db:
        for source in sources:
            args = (source["url"], source["name"], source["rank"])
            old = db.execute("SELECT name,rank FROM publisher_state WHERE url=?", args[:1]).fetchone()
            db.execute("""
                INSERT INTO publisher_state(url,name,rank) VALUES(?,?,?)
                ON CONFLICT(url) DO UPDATE SET name=excluded.name,rank=excluded.rank
            """, args)
            if old and tuple(old) != args[1:]:
                for (article_id,) in db.execute("""
                    SELECT DISTINCT article_id FROM publisher_links WHERE source_url=? AND article_id IS NOT NULL
                """, args[:1]).fetchall():
                    _best_source(db, article_id)


def _accept(db, source, link_id, data, registry, extras, keep_all, triggers):
    data = {**data, "source": source["name"]}
    raw = _article(data)
    # Both callers hold the write lock. A reprint can improve provenance but
    # must keep the original set of categories, even when that set is empty.
    existing = db.execute("SELECT 1 FROM articles WHERE id=?", (raw[0],)).fetchone()
    if not existing:
        matches = {}
        if triggers:
            from portfolio.workspace import matching_triggers
            matches = matching_triggers(triggers, raw[1] + "\n" + raw[2])
        if not keep_all and not matches and not _matches(raw[1], raw[2], registry, extras):
            db.execute("UPDATE publisher_links SET status='filtered',last_error=NULL WHERE id=?", (link_id,))
            return "filtered"
        db.execute("""
            INSERT INTO articles(id,title,text,url,published_at,source,source_rank)
            VALUES (?,?,?,?,?,?,?)
        """, (*raw, source["rank"]))
        db.executemany("INSERT INTO article_triggers(article_id,code,keywords) VALUES (?,?,?)",
                       ((raw[0], code, json.dumps(words, ensure_ascii=False))
                        for code, words in matches.items()))
    db.execute("""
        UPDATE publisher_links SET status='saved',article_id=?,last_error=NULL WHERE id=?
    """, (raw[0], link_id))
    _best_source(db, raw[0])
    return "duplicates" if existing else "articles"


def _retry(attempts, now):
    return now + min(86400, 30 * 2 ** min(attempts, 12))


def _log_error(stats, url, exc, phase):
    stats["failures"] += 1
    stats[phase + "_failures"] += 1
    if len(stats["errors"]) < 30:
        stats["errors"].append({"url": url, "phase": phase, "message": str(exc)[:500]})


def _connection_failed(exc):
    reason = exc.reason if isinstance(exc, URLError) else exc
    return isinstance(reason, (TimeoutError, ConnectionError, socket.gaierror, ssl.SSLError))


def _origin(url):
    parts = urlsplit(url)
    return parts.scheme + "://" + parts.netloc + "/"


def _defer_host(db, source_url, origin, retry):
    # Keep pending articles on the unavailable origin. Regional editions on
    # other hosts and other publishers remain independently accessible.
    db.execute("""UPDATE publisher_links SET next_try=max(next_try,?)
                  WHERE source_url=? AND status='pending' AND substr(url,1,length(?))=?""",
               (retry, source_url, origin, origin))


def _refresh_listing(db, source, state, now, options, stats, fetch):
    headers = {}
    if state["etag"]:
        headers["If-None-Match"] = state["etag"]
    if state["modified"]:
        headers["If-Modified-Since"] = state["modified"]
    response = fetch(source["url"], source["url"], headers)
    if response is None:
        with db:
            db.execute("UPDATE publisher_state SET attempts=0,next_try=0,last_error=NULL WHERE url=?",
                       (source["url"],))
        return
    body, charset, final_url, reply_headers = response
    items = discover(body, charset, final_url)
    with db:
        for item in items:
            inserted = db.execute("""
                INSERT OR IGNORE INTO publisher_links(source_url,url,title_hint,date_hint,next_try)
                VALUES (?,?,?,?,?)
            """, (source["url"], item["url"], item.get("title"), item.get("published_at"), now))
            stats["discovered"] += inserted.rowcount
            if item.get("text") and item.get("title") and item.get("published_at"):
                row = db.execute("SELECT id,status FROM publisher_links WHERE source_url=? AND url=?",
                                 (source["url"], item["url"])).fetchone()
                if row["status"] == "pending":
                    try:
                        stats[_accept(db, source, row["id"], item, *options)] += 1
                    except ValueError:
                        # Keep candidate for recovery by loading its publication page.
                        pass
        db.execute("""
            UPDATE publisher_state SET etag=?,modified=?,attempts=0,next_try=0,last_error=NULL WHERE url=?
        """, (reply_headers.get("ETag"), reply_headers.get("Last-Modified"), source["url"]))


def _drain_links(db, source, per_source, now, options, stats, fetch):
    pending = db.execute("""
        SELECT * FROM publisher_links WHERE source_url=? AND status='pending' AND next_try<=?
        ORDER BY next_try,id LIMIT ?
    """, (source["url"], now, per_source)).fetchall()
    unavailable = set()
    for row in pending:
        origin = _origin(row["url"])
        if origin in unavailable:
            continue
        if is_section_link(row["url"]):
            # A directory saved by an earlier version of HTML discovery.
            with db:
                db.execute("UPDATE publisher_links SET status='filtered',last_error=NULL "
                           "WHERE id=? AND status='pending'", (row["id"],))
            continue
        try:
            response = fetch(row["url"], source["url"], {})
            if response is None:
                raise ValueError("Неожиданный ответ 304 для новой статьи")
            body, charset, final_url, _ = response
            data = article_from_page(body, charset, final_url,
                                     {"title": row["title_hint"], "published_at": row["date_hint"]})
            with db:
                db.execute("BEGIN IMMEDIATE")
                current = db.execute("SELECT status FROM publisher_links WHERE id=?", (row["id"],)).fetchone()
                if current["status"] == "pending":
                    stats[_accept(db, source, row["id"], data, *options)] += 1
        except _ERRORS as exc:
            retry = _retry(row["attempts"], now)
            with db:
                db.execute("""
                    UPDATE publisher_links SET attempts=attempts+1,next_try=?,last_error=?
                    WHERE id=? AND status='pending'
                """, (retry, str(exc)[:500], row["id"]))
                if _connection_failed(exc):
                    unavailable.add(origin)
                    _defer_host(db, source["url"], origin, retry)
            _log_error(stats, row["url"], exc, "article")


def _poll_publisher(news_db, source, options, per_source, fetch, now):
    stats = dict(polled=0, discovered=0, articles=0, duplicates=0, filtered=0, failures=0,
                 listing_failures=0, article_failures=0, errors=[])
    with closing(sqlite3.connect(news_db, timeout=30)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        state = db.execute("SELECT * FROM publisher_state WHERE url=?", (source["url"],)).fetchone()
        if state["next_try"] <= now:
            try:
                stats["polled"] = 1
                _refresh_listing(db, source, state, now, options, stats, fetch)
            except _ERRORS as exc:
                retry = _retry(state["attempts"], now)
                with db:
                    db.execute("""
                        UPDATE publisher_state SET attempts=attempts+1,next_try=?,last_error=? WHERE url=?
                    """, (retry, str(exc)[:500], source["url"]))
                    if _connection_failed(exc):
                        _defer_host(db, source["url"], _origin(source["url"]), retry)
                _log_error(stats, source["url"], exc, "listing")
        _drain_links(db, source, per_source, now, options, stats, fetch)
    stats["failed_publishers"] = int(stats["failures"] > 0)
    return stats


def poll_sources(news_db, sources, *, registry=None, extra_keywords=(), triggers=(), keep_all=False,
                 per_source=20, fetch=None, now=None):
    """One polling cycle; return counts/errors. Source rank comes only from the catalogue.

    Discover available listings, resume previously queued articles even on listing
    failure, persist only matching content. Workspace trigger matches admit a
    new article and fix its eligible categories for subsequent company scoring.
    No news model, hosted provider or ongoing scheduler is required by this stage.
    """
    sources = validate_sources(sources)
    if type(per_source) is not int or per_source < 1:
        raise ValueError("per_source должен быть положительным целым")
    now = int(time.time() if now is None else now)
    if isinstance(extra_keywords, str):
        extra_keywords = [extra_keywords]
    values = [re.escape(_normalized(word)) for word in extra_keywords if word.strip()]
    options = registry, _words("|".join(values)) if values else None, keep_all, tuple(triggers)
    stats = dict(sources=len(sources), polled=0, discovered=0, articles=0,
                 duplicates=0, filtered=0, failures=0, failed_publishers=0,
                 listing_failures=0, article_failures=0, errors=[])
    fetch = fetch or _fetch
    init_stream(news_db)
    with closing(sqlite3.connect(news_db, timeout=30)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        _sync_catalogue(db, sources)
        # Publishers have independent backlogs. A timeout on one website should
        # not delay every other publisher; each worker owns its SQLite connection.
        with ThreadPoolExecutor(max_workers=min(5, len(sources))) as pool:
            jobs = [pool.submit(_poll_publisher, news_db, source, options, per_source, fetch, now)
                    for source in sources]
            for job in jobs:
                result = job.result()
                stats["errors"].extend(result.pop("errors")[:30-len(stats["errors"])])
                for key, value in result.items():
                    stats[key] += value
        stats["pending_urls"] = db.execute(
            "SELECT count(*) FROM publisher_links WHERE status='pending'").fetchone()[0]
    return stats

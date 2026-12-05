"""One-off and 12-hour news runs for the local administration page."""

import json
import logging
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from portfolio import workspace

from .collector import poll_sources
from .funnel import load_registry
from .model_profile import models_from_profile, normalize_profile
from .parser import parse_pending
from .sources import DEFAULT_SOURCES, load_sources


_INTERVAL = 12 * 3600
_LOG = logging.getLogger(__name__)


def _stamp(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="seconds")


def _next_due(due, now):
    return due + ((now - due) // _INTERVAL + 1) * _INTERVAL


class NewsJobs:
    """The application process must be running to execute scheduled jobs."""

    def __init__(self, news_db, registry_db, *, workspace_path=None, sources_path=DEFAULT_SOURCES,
                 per_source=20, batch_size=20, clock=time.time):
        self.news_db = Path(news_db).resolve()
        self.registry_db = Path(registry_db).resolve()
        self.workspace_path = workspace_path
        self.sources_path = Path(sources_path)
        self.per_source = per_source
        self.batch_size = batch_size
        self.clock = clock
        if self.news_db == self.registry_db or per_source < 1 or batch_size < 1:
            raise ValueError("Нужны отдельная новостная БД и положительные размеры пакета")
        self.state_path = self.news_db.with_name(self.news_db.name + ".jobs.sqlite3")
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self._closed = threading.Event()
        self._wake = threading.Event()
        self._lifecycle = threading.Lock()
        self._scheduler = None
        with self._state() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS schedule (
                    id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL,
                    due INTEGER, last_job TEXT
                )""")
            db.execute("INSERT OR IGNORE INTO schedule VALUES(1,0,NULL,NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS model_profile "
                       "(id INTEGER PRIMARY KEY CHECK(id=1), settings TEXT NOT NULL)")

    @staticmethod
    def _read_profile(db):
        row = db.execute("SELECT settings FROM model_profile WHERE id=1").fetchone()
        return json.loads(row[0]) if row else {"provider": "environment"}

    def model_profile(self):
        with self._state() as db:
            return self._read_profile(db)

    def configured_models(self):
        return models_from_profile(self.model_profile())

    def set_model_profile(self, data):
        profile = normalize_profile(data)
        with self._state() as db:
            db.execute("INSERT OR REPLACE INTO model_profile(id,settings) VALUES(1,?)",
                       (json.dumps(profile, ensure_ascii=False),))
        return self.status()

    @contextmanager
    def _state(self):
        with closing(sqlite3.connect(self.state_path, timeout=10)) as db, db:
            yield db

    def _execution_lock(self):
        # A separate empty file provides a portable OS-backed SQLite lock. No write
        # transaction stays open on the status database or corpus during network I/O.
        # The OS releases this lock on a crash, without a lease expiry time.
        lock = sqlite3.connect(str(self.state_path) + ".lock", timeout=0, check_same_thread=False)
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            lock.close()
            if "locked" in str(exc).lower():
                return None
            raise
        return lock

    def _recover(self, db, job):
        if job and job["status"] == "running":
            job.update(status="interrupted", stage="done", finished_at=_stamp(self.clock()),
                       error="Приложение было остановлено. Сохранённые статьи и оценки доступны.")
            self._save(db, job)
        return job

    @staticmethod
    def _save(db, job):
        db.execute("UPDATE schedule SET last_job=? WHERE id=1",
                   (json.dumps(job, ensure_ascii=False, allow_nan=False),))

    def status(self):
        with self._state() as db:
            profile = self._read_profile(db)
            enabled, due, value = db.execute("SELECT enabled,due,last_job FROM schedule").fetchone()
            job = json.loads(value) if value else None
            if job and job["status"] == "running":
                lock = self._execution_lock()
                if lock is not None:
                    with closing(lock):
                        # A very short job may have finished between SELECT and acquiring the execution lock.
                        db.execute("BEGIN IMMEDIATE")
                        enabled, due, value = db.execute("SELECT enabled,due,last_job FROM schedule").fetchone()
                        job = self._recover(db, json.loads(value))
        return {"enabled": bool(enabled), "interval_hours": 12, "model_profile": profile,
                "next_run_at": _stamp(due) if due is not None else None,
                "running": bool(job and job["status"] == "running"), "last_job": job}

    def set_schedule(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("enabled должен быть логическим значением")
        with self._state() as db:
            db.execute("UPDATE schedule SET enabled=?, due=? WHERE id=1 AND enabled<>?",
                       (int(enabled), int(self.clock()) + _INTERVAL if enabled else None, int(enabled)))
        self._wake.set()
        return self.status()

    def start(self):
        with self._lifecycle:
            if self._scheduler is None and not self._closed.is_set():
                self.status()
                self._scheduler = threading.Thread(target=self._loop, name="news-schedule", daemon=True)
                self._scheduler.start()

    def close(self):
        with self._lifecycle:
            self._closed.set()
            self._wake.set()
        if self._scheduler:
            self._scheduler.join(timeout=2)

    def _loop(self):
        while not self._closed.is_set():
            self._wake.clear()
            delay = 30
            try:
                with self._state() as db:
                    due = db.execute("SELECT due FROM schedule WHERE enabled=1").fetchone()
                if due:
                    until_due = due[0] - self.clock()
                    if until_due <= 0:
                        self._launch("scheduled")
                    else:
                        delay = min(delay, until_due)
            except (OSError, sqlite3.Error):
                _LOG.exception("Ошибка проверки новостного расписания")
            self._wake.wait(delay)

    def run_now(self):
        started = self._launch("manual")
        return started, self.status()

    def _launch(self, trigger):
        with self._lifecycle:
            if self._closed.is_set():
                return False
            lock = self._execution_lock()
            if lock is None:
                return False
            handed_off = False
            try:
                now = int(self.clock())
                with self._state() as db:
                    db.execute("BEGIN IMMEDIATE")
                    enabled, due = db.execute("SELECT enabled,due FROM schedule WHERE id=1").fetchone()
                    if trigger == "scheduled" and (not enabled or due > now):
                        return False
                    job = {"id": uuid4().hex, "trigger": trigger, "status": "running", "stage": "collect",
                           "model_profile": self._read_profile(db),
                           "started_at": _stamp(now), "finished_at": None, "collection": None,
                           "parsing": None, "error": None}
                    self._save(db, job)
                    if enabled and due <= now:
                        db.execute("UPDATE schedule SET due=?", (_next_due(due, now),))
                threading.Thread(target=self._execute, args=(job, lock),
                                 name="news-update", daemon=True).start()
                handed_off = True
                return True
            finally:
                if not handed_off:
                    lock.close()

    def _publish(self, job):
        with self._state() as db:
            self._save(db, job)

    def _collect(self):
        triggers = workspace.list_triggers(self.workspace_path) if self.workspace_path is not None else ()
        return poll_sources(self.news_db, load_sources(self.sources_path),
                            registry=load_registry(self.registry_db), per_source=self.per_source, triggers=triggers)

    def _parse(self, job):
        models = models_from_profile(job["model_profile"])
        stat = {"processed": 0, "scored_articles": 0, "estimates": 0, "remaining": None}
        job["parsing"] = stat
        # Bound this job to the initial backlog. A concurrently running standalone
        # collector can continue feeding the queue for the next job.
        budget = None
        eligible_at = int(time.time())
        previous_rejection = False
        while not self._closed.is_set():
            limit = self.batch_size if budget is None else min(budget, self.batch_size)
            report = parse_pending(self.news_db, self.registry_db, models, limit=limit,
                                   workspace_path=self.workspace_path, eligible_at=eligible_at,
                                   previous_rejection=previous_rejection)
            previous_rejection = report.get("ended_on_rejection", False)
            count = report["processed_now"]
            attempted = count + report["failed_attempts"]
            stat["processed"] += count
            stat["scored_articles"] += report["scored_articles_now"]
            stat["estimates"] += report["estimates_now"]
            stat["remaining"] = report["remaining"]
            if report["failed_attempts"]:
                stat["failed_attempts"] = stat.get("failed_attempts", 0) + report["failed_attempts"]
                errors = stat.setdefault("errors", [])
                errors.extend(report["errors"][:30 - len(errors)])
            self._publish(job)
            if budget is None:
                budget = report["remaining"] + count
            budget -= attempted
            if report.get("provider_unavailable") or not stat["remaining"] or attempted < limit or budget <= 0:
                break
        if stat.get("failed_attempts"):
            return f"Не удалось оценить публикаций: {stat['failed_attempts']}. Подробности приведены ниже."
        if stat["remaining"]:
            return "В очереди остаются статьи для следующей попытки."
        return None

    def _execute(self, job, lock):
        with closing(lock):
            problems = []
            try:
                try:
                    collection = self._collect()
                    job["collection"] = collection
                    if collection["failures"]:
                        problems.append(f"Неудачных загрузок: {collection['failures']}. "
                                        f"Сайтов с ошибками: {collection['failed_publishers']} из {collection['sources']}.")
                    deferred = collection.get("sources", 0) - collection.get("polled", 0)
                    if deferred > 0:
                        problems.append(f"Источники с отложенным опросом: {deferred}.")
                except Exception as exc:
                    problems.append(f"Сбор: {exc}")
                if not self._closed.is_set():
                    job["stage"] = "parse"
                    self._publish(job)
                    try:
                        message = self._parse(job)
                        if message:
                            problems.append(f"Оценка: {message}")
                    except Exception as exc:
                        problems.append(f"Оценка: {exc}")
                if self._closed.is_set():
                    result = "interrupted"
                    problems.append("Приложение было остановлено.")
                elif not problems:
                    result = "success"
                elif job["collection"] is not None or job["parsing"] is not None:
                    result = "partial"
                else:
                    result = "failed"
                now = int(self.clock())
                job.update(status=result, stage="done", finished_at=_stamp(now),
                           error=" ".join(problems)[:1600] or None)
                with self._state() as db:
                    db.execute("BEGIN IMMEDIATE")
                    self._save(db, job)
                    due = db.execute("SELECT due FROM schedule WHERE enabled=1").fetchone()
                    # A manual or long-running scheduled job covers ticks it spans.
                    if due and due[0] <= now:
                        db.execute("UPDATE schedule SET due=?", (_next_due(due[0], now),))
            finally:
                self._wake.set()

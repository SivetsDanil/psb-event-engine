"""Publish confirmed stream events to the workspace without replaying the corpus."""

import json
from contextlib import closing
from pathlib import Path

from portfolio import workspace

from .batch import _connect


SCHEMA = """
CREATE TABLE IF NOT EXISTS news_trigger_delivery (
    article_id TEXT PRIMARY KEY REFERENCES articles(id), run_id TEXT NOT NULL REFERENCES news_runs(id),
    event_codes TEXT NOT NULL, pending INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS news_trigger_pending ON news_trigger_delivery(article_id) WHERE pending=1;
CREATE TRIGGER IF NOT EXISTS news_trigger_source_changed AFTER UPDATE OF source_rank,url ON articles
WHEN NEW.source_rank IS NOT OLD.source_rank OR NEW.url IS NOT OLD.url
BEGIN
    UPDATE news_trigger_delivery SET pending=1 WHERE article_id=NEW.id;
END;
"""


def read_trigger_progress(news_db):
    """Articles admitted by each category and articles completed by the requested live run."""
    if news_db is None or not Path(news_db).exists():
        return {}
    with closing(_connect(news_db, "ro")) as db:
        db.execute("BEGIN")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "article_triggers" not in tables:
            return {}
        run = None
        for table in ("news_stream_requested", "news_stream_active"):
            if table in tables:
                run = db.execute(f"SELECT run_id FROM {table} WHERE slot='live'").fetchone()
                if run:
                    break
        if run and "news_done" in tables:
            rows = db.execute("""
                SELECT t.code, COUNT(*), COUNT(d.article_id)
                FROM article_triggers t LEFT JOIN news_done d ON d.article_id=t.article_id AND d.run_id=?
                GROUP BY t.code
            """, (run[0],))
        else:
            rows = db.execute("SELECT code,COUNT(*),0 FROM article_triggers GROUP BY code")
        return {code: (collected, processed) for code, collected, processed in rows}


def queue_signals(db, article, run_id, triggers, trace, scores):
    """Keep the original event/category decision in the same commit as the LLM scores."""
    by_event = {}
    for number, _, impact, excerpt, _ in scores:
        if impact is not None:
            by_event.setdefault(number, []).append(excerpt)
    event_codes = {}
    for number, excerpts in by_event.items():
        # A roundup can mention unrelated companies. Match the evidence for
        # each event separately. A headline can qualify a single-event story.
        decision = trace[number - 1]
        event = decision["event"]
        quotes = [event["quote"], (event.get("scope") or {}).get("quote"),
                  decision["scope"].get("quote"), *excerpts]
        quotes.extend(subject["quote"] for subject in event["subjects"])
        if len(trace) == 1:
            quotes.append(article["title"])
        codes = list(workspace.matching_triggers(triggers, "\n".join(filter(None, quotes))))
        if codes:
            event_codes[number] = codes
    if event_codes:
        db.execute("""INSERT OR IGNORE INTO news_trigger_delivery(article_id,run_id,event_codes)
                      VALUES(?,?,?)""", (article["id"], run_id, json.dumps(event_codes)))


def deliver_pending(db, workspace_path):
    """An interrupted write to either DB can be retried without another model call."""
    while True:
        with db:
            db.execute("BEGIN IMMEDIATE")
            article = db.execute("""
                SELECT a.*, d.run_id, d.event_codes FROM news_trigger_delivery d
                JOIN articles a ON a.id=d.article_id
                WHERE d.pending=1 ORDER BY d.article_id LIMIT 1
            """).fetchone()
            if article is None:
                return
            event_codes = json.loads(article["event_codes"])
            rows = db.execute("""
                WITH ranked AS (
                    SELECT m.inn, s.event_no, s.impact, ROW_NUMBER() OVER (
                        PARTITION BY m.inn, s.event_no ORDER BY (g.kind='direct') DESC
                    ) AS priority
                    FROM news_weighted_scores s JOIN news_audiences g ON g.id=s.audience_id
                    JOIN news_members m ON m.audience_id=g.id
                    WHERE s.run_id=? AND s.article_id=?
                )
                SELECT inn,event_no,impact FROM ranked WHERE priority=1 AND impact IS NOT NULL
                ORDER BY abs(impact) DESC,event_no
            """, (article["run_id"], article["id"]))
            signals = {}
            for inn, number, impact in rows:
                for code in event_codes.get(str(number), ()):
                    # One cell per company/category. Keep its strongest confirmed
                    # event in this article, using extraction order to break ties.
                    signals.setdefault(inn, {}).setdefault(code, impact)
            workspace.apply_stream_signals(workspace_path, article_id=article["id"],
                                           published_at=article["published_at"], source_url=article["url"],
                                           text=article["title"] + "\n" + article["text"], signals_by_inn=signals)
            db.execute("UPDATE news_trigger_delivery SET pending=0 WHERE article_id=?", (article["id"],))

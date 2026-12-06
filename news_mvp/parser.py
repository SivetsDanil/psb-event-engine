"""Incremental, restartable processing of the collector's SQLite inbox."""

import hashlib
import json
import re
import time
import uuid
from contextlib import closing
from datetime import date
from functools import lru_cache
from pathlib import Path

from .batch import SCHEMA, _connect, _evaluate, _json, _persist_article
from .funnel import load_registry
from .gradio_qwen import QwenRequestRejected
from . import trigger_signals


# Store the LLM's discrete score once. This ordinary SQLite view exposes the
# final score even to external readers, including after a provenance correction.
STREAM_SCHEMA = """
CREATE TABLE IF NOT EXISTS news_stream_active (
    slot TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES news_runs(id),
    as_of TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS news_stream_requested (
    slot TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES news_runs(id)
);
CREATE TABLE IF NOT EXISTS news_stream_work (
    run_id TEXT NOT NULL REFERENCES news_runs(id),
    article_id TEXT NOT NULL REFERENCES articles(id), token TEXT,
    available_at INTEGER NOT NULL, attempts INTEGER NOT NULL, last_error TEXT,
    PRIMARY KEY(run_id, article_id)
);
CREATE INDEX IF NOT EXISTS news_stream_by_date ON articles(published_at, id);
"""

_TRUST = "min(1.0, 1.5 / a.source_rank)"
_WEIGHTED = f"""
    SELECT s.run_id, s.article_id, s.event_no, s.audience_id, s.excerpt, s.is_global,
           s.impact AS raw_impact, a.source_rank, {_TRUST} AS source_weight,
           s.impact * {_TRUST} AS impact
    FROM news_scores s JOIN articles a ON a.id=s.article_id
    WHERE a.source_rank >= 1"""
_VIEW = "CREATE VIEW news_weighted_scores AS" + _WEIGHTED
STREAM_SCHEMA += "CREATE VIEW IF NOT EXISTS news_weighted_scores AS" + _WEIGHTED + ";"


def _install_weights(db):
    """Keep the permanent SQL view and previously delivered trigger cells in sync."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT sql FROM sqlite_master WHERE name='news_weighted_scores' AND type='view'").fetchone()
        if old and old[0] == _VIEW:
            return
        db.execute("DROP VIEW IF EXISTS news_weighted_scores")
        db.execute(_VIEW)
        if old and db.execute("SELECT 1 FROM sqlite_master WHERE name='news_trigger_delivery'").fetchone():
            db.execute("UPDATE news_trigger_delivery SET pending=1")


def refresh_stored_weights(news_db, workspace_path):
    """Upgrade an existing stream without calling the collector or a model."""
    if not Path(news_db).is_file():
        return
    with closing(_connect(news_db, "rw")) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='news_stream_active'").fetchone():
            return
        _install_weights(db)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='news_trigger_delivery'").fetchone():
            trigger_signals.deliver_pending(db, workspace_path)


def _signature(path):
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


@lru_cache(maxsize=2)
def _load_index(path, main_signature, wal_signature):
    # The change signatures avoid rebuilding the name/region index on every poll.
    # Hash the actual registry snapshot used in the funnel, including WAL rows.
    registry = load_registry(path)
    digest = hashlib.sha256()
    for profile in registry.by_inn.values():
        digest.update((_json(profile) + "\n").encode())
    return registry, digest.hexdigest()


def _index(path):
    path = Path(path).resolve()
    try:
        wal_signature = _signature(Path(str(path) + "-wal"))
    except FileNotFoundError:
        wal_signature = None
    return _load_index(path, _signature(path), wal_signature)


_UNFINISHED = """
    a.published_at <= ? AND a.source_rank >= 1 AND NOT EXISTS (
        SELECT 1 FROM news_done d WHERE d.run_id=? AND d.article_id=a.id)
"""


def _claim(db, run_id, through, token, lease, eligible_at, article_id=None, *, prefer_triggers=True):
    now = int(time.time())
    specific = " AND a.id=?" if article_id is not None else ""
    params = (run_id, through, run_id, eligible_at)
    if article_id is not None:
        params += (article_id,)
    params += (prefer_triggers,)
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""
            SELECT a.* FROM articles a
            LEFT JOIN news_stream_work w ON w.run_id=? AND w.article_id=a.id
            WHERE """ + _UNFINISHED + """ AND (w.available_at IS NULL OR w.available_at<=?)
        """ + specific + """
            ORDER BY (? AND EXISTS (SELECT 1 FROM article_triggers t WHERE t.article_id=a.id)) DESC,
                     coalesce(w.attempts,0), a.published_at, a.id LIMIT 1
        """, params).fetchone()
        if row is not None:
            db.execute("""
                INSERT INTO news_stream_work (run_id,article_id,token,available_at,attempts)
                VALUES (?,?,?,?,1)
                ON CONFLICT(run_id,article_id) DO UPDATE SET token=excluded.token,
                    available_at=excluded.available_at, attempts=news_stream_work.attempts+1
            """, (run_id, row["id"], token, now + lease))
    return dict(row) if row is not None else None


class _LeaseExpired(Exception):
    pass


def _renew(db, key, lease):
    with db:
        changed = db.execute("""
            UPDATE news_stream_work SET available_at=?
            WHERE run_id=? AND article_id=? AND token=?
        """, (int(time.time()) + lease, *key)).rowcount
    if not changed:
        raise _LeaseExpired()


def _release_failed(db, key, exc):
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT attempts FROM news_stream_work WHERE run_id=? AND article_id=? "
                         "AND token=?", key).fetchone()
        if row:
            # Exponential delay isolates a malformed article from the head of the queue.
            delay = min(3600, 30 * 2 ** min(row[0] - 1, 7))
            db.execute("UPDATE news_stream_work SET token=NULL, available_at=?, last_error=? "
                       "WHERE run_id=? AND article_id=? AND token=?",
                       (int(time.time()) + delay, str(exc)[:500], *key))


def _activate(db, slot, run_id, through):
    db.execute("""
        INSERT INTO news_stream_active SELECT slot,run_id,? FROM news_stream_requested
        WHERE slot=? AND run_id=?
        ON CONFLICT(slot) DO UPDATE SET run_id=excluded.run_id,
            as_of=CASE WHEN run_id=excluded.run_id THEN max(as_of,excluded.as_of)
                       ELSE excluded.as_of END
    """, (through, slot, run_id))


def parse_pending(news_db, registry_db, models, *, as_of=None, limit=50, article_id=None, workspace_path=None,
                  eligible_at=None, previous_rejection=False):
    """Process at most limit due articles. The model's horizon starts at publication.

    The cutoff controls admission of future articles. Advancing it does not
    force a second LLM evaluation of every article from the previous day.
    """
    if type(limit) is not int or limit < 1:
        raise ValueError("limit должен быть положительным целым")
    if Path(news_db).resolve() == Path(registry_db).resolve():
        raise ValueError("Корпус и реестр должны быть разными файлами")
    if workspace_path is not None and Path(workspace_path).resolve() in (Path(news_db).resolve(), Path(registry_db).resolve()):
        raise ValueError("Для триггеров нужен отдельный файл рабочей базы")
    through = date.today().isoformat() if as_of is None else date.fromisoformat(as_of).isoformat()
    from .collector import init_stream

    init_stream(news_db)
    registry, registry_digest = _index(registry_db)
    config = models.settings()
    identity = {"stream_version": 4, "horizon_from": "published_at", "registry_sha256": registry_digest,
                "models": config}
    settings = _json(identity)
    run_id = hashlib.sha256(settings.encode()).hexdigest()
    slot = "fixture" if config.get("provider") == "synthetic-fixtures" else "live"
    lease = max(600, int(2 * getattr(models, "timeout", 180)) + 60)
    processed, scored_articles, estimates = 0, 0, 0
    eligible_at = int(time.time()) if eligible_at is None else eligible_at
    consecutive_rejections = int(previous_rejection)
    provider_unavailable = False
    errors = []
    with closing(_connect(news_db, "rw")) as db:
        db.executescript(SCHEMA + STREAM_SCHEMA + trigger_signals.SCHEMA)
        _install_weights(db)
        # Older run keys included a presentation weight. Reuse their validated
        # raw scores when all settings that affect inference still match.
        previous_id = hashlib.sha256(_json({**identity, "source_weight": "2/(1+rank)"}).encode()).hexdigest()
        if db.execute("SELECT 1 FROM news_runs WHERE id=?", (previous_id,)).fetchone():
            run_id = previous_id
        if article_id is not None and not db.execute("SELECT 1 FROM articles WHERE id=?",
                                                     (article_id,)).fetchone():
            raise ValueError("Указанная публикация отсутствует в очереди")
        with db:
            db.execute("INSERT OR IGNORE INTO news_runs (id,settings) VALUES (?,?)",
                       (run_id, settings))
            db.execute("INSERT OR REPLACE INTO news_stream_requested VALUES (?,?)", (slot, run_id))
            active = db.execute("SELECT run_id FROM news_stream_active WHERE slot=?", (slot,)).fetchone()
            if (active is None or active["run_id"] == run_id or
                db.execute("SELECT 1 FROM news_scores WHERE run_id=? AND impact IS NOT NULL LIMIT 1",
                           (run_id,)).fetchone()):
                _activate(db, slot, run_id, through)
        for position in range(1 if article_id is not None else limit):
            token = uuid.uuid4().hex
            # Give near-term visibility to subscribed topics while reserving
            # every fifth slot of a regular batch for the general queue.
            article = _claim(db, run_id, through, token, lease, eligible_at, article_id,
                             prefer_triggers=(position + 1) % 5 != 0)
            if article is None:
                break
            key = (run_id, article["id"], token)
            try:
                # The collector already applied the configured keyword selection.
                # All providers see the text before any reliability multiplier.
                evidence = {k: article[k] for k in ("id", "title", "text", "published_at")}
                triggers = []
                if slot == "live":
                    triggers = [{"code": code, "keywords": json.loads(words)} for code, words in
                                db.execute("SELECT code,keywords FROM article_triggers WHERE article_id=?",
                                           (article["id"],))]
                scores, trace = _evaluate(evidence, registry, models, article["published_at"],
                                          bool(triggers), heartbeat=lambda: _renew(db, key, lease))
                with db:
                    held = db.execute("DELETE FROM news_stream_work WHERE run_id=? "
                                      "AND article_id=? AND token=?", key).rowcount
                    if held and _persist_article(db, run_id, article["id"], scores):
                        numeric = sum(impact is not None for _, _, impact, _, _ in scores)
                        if numeric:
                            _activate(db, slot, run_id, through)
                            if triggers:
                                trigger_signals.queue_signals(db, article, run_id, triggers, trace, scores)
                        processed += 1
                        scored_articles += int(numeric > 0)
                        estimates += numeric
                consecutive_rejections = 0
            except _LeaseExpired:
                continue
            except (ValueError, RuntimeError, OSError) as exc:
                _release_failed(db, key, exc)
                errors.append({"article_id": article["id"], "title": article["title"][:160], "message": str(exc)[:500]})
                # An unexplained rejection may be specific to the material.
                # A second consecutive rejection, quota or transport error stops this poll.
                consecutive_rejections = consecutive_rejections + 1 if isinstance(exc, QwenRequestRejected) else 0
                if consecutive_rejections >= 2 or not isinstance(exc, (ValueError, QwenRequestRejected)):
                    provider_unavailable = True
                    break
        total = db.execute("SELECT count(*) FROM articles WHERE published_at<=? "
                           "AND source_rank>=1", (through,)).fetchone()[0]
        remaining = db.execute("SELECT count(*) FROM articles a WHERE " + _UNFINISHED,
                               (through, run_id)).fetchone()[0]
        # A complete replacement (including one with no matches) is authoritative.
        # An unavailable new endpoint cannot hide the previous working scores.
        if not remaining:
            with db:
                _activate(db, slot, run_id, through)
        if workspace_path is not None and slot == "live":
            trigger_signals.deliver_pending(db, workspace_path)
    return {"run_id": run_id, "total": total, "done": total-remaining, "remaining": remaining,
            "processed_now": processed, "scored_articles_now": scored_articles,
            "estimates_now": estimates, "failed_attempts": len(errors), "errors": errors,
            "error": errors[0] if errors else None, "provider_unavailable": provider_unavailable,
            "ended_on_rejection": bool(consecutive_rejections)}


def read_latest_news_estimate(news_db):
    """One recent visible publication and a company whose card can display it."""
    if not Path(news_db).is_file():
        return None
    with closing(_connect(news_db, "ro")) as db:
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='news_stream_active'").fetchone():
            return None
        # Within a single event an individual decision (even null) overrides the group.
        # Pick one representative member rather than expanding nationwide news to every INN.
        row = db.execute(f"""
            SELECT a.title, a.url, a.source, a.published_at, s.excerpt, s.impact,
                   s.source_rank, member.inn, cfg.settings
            FROM news_stream_active r JOIN ({_WEIGHTED}) s ON s.run_id=r.run_id
            JOIN news_runs cfg ON cfg.id=r.run_id
            JOIN articles a ON a.id=s.article_id
            JOIN news_audiences g ON g.id=s.audience_id
            JOIN news_members member ON member.audience_id=g.id AND member.inn=(
                SELECT m.inn FROM news_members m WHERE m.audience_id=g.id
                AND (g.kind='direct' OR NOT EXISTS (
                    SELECT 1 FROM news_scores d WHERE d.run_id=s.run_id
                    AND d.article_id=s.article_id AND d.event_no=s.event_no
                    AND d.audience_id='inn:' || m.inn))
                ORDER BY m.inn LIMIT 1)
            WHERE r.slot='live' AND s.impact IS NOT NULL AND a.published_at<=r.as_of
                  AND date(a.published_at, '+1 year')>r.as_of
            ORDER BY a.published_at DESC, abs(s.impact) DESC, a.id, s.event_no, member.inn LIMIT 1
        """).fetchone()
        if not row:
            return None
        item = dict(row)
        item["model"] = _impact_model(item.pop("settings"))
        return item


def _impact_model(settings):
    return json.loads(settings).get("models", {}).get("models", {}).get("impact")


# The financial registry identifies grants without an award ID. Use a grant
# named in the evidence, or in the headline of a single scored event.
_GRANT = re.compile(r"\bгрант(?:а|у|ом|е|ы|ов|ам|ами|ах)?\b", re.IGNORECASE)


def _visible_events(db, inn, run_id, published_through, on_date, limit=-1):
    # Rank individual decisions (including NULL) ahead of the same group event
    # before removing unscored events. Apply the source multiplier only in the view.
    member_filter = "AND m.inn=:inn" if inn is not None else ""
    return db.execute(f"""
        WITH ranked AS (
            SELECT m.inn, s.*, g.kind, row_number() OVER (
                PARTITION BY m.inn, s.article_id, s.event_no
                ORDER BY (g.kind='direct') DESC, g.id
            ) AS priority
            FROM ({_WEIGHTED}) s JOIN news_audiences g ON g.id=s.audience_id
            JOIN news_members m ON m.audience_id=g.id
            JOIN articles a ON a.id=s.article_id
            WHERE s.run_id=:run_id {member_filter} AND (:through IS NULL OR
                  (a.published_at<=:through AND date(a.published_at, '+1 year')>:on_date))
        )
        SELECT r.inn, a.title, a.url, a.source, a.published_at, r.excerpt, r.raw_impact,
               r.source_rank, r.source_weight, r.impact,
               CASE WHEN r.is_global THEN 'global' ELSE r.kind END AS scope,
               NOT EXISTS (SELECT 1 FROM news_scores other WHERE other.run_id=r.run_id
                   AND other.article_id=r.article_id AND other.event_no<>r.event_no) AS single_event
        FROM ranked r JOIN articles a ON a.id=r.article_id
        WHERE r.priority=1 AND r.impact IS NOT NULL
        ORDER BY a.published_at DESC, abs(r.impact) DESC, a.id, r.event_no, r.inn LIMIT :limit
    """, {"inn": inn, "run_id": run_id, "through": published_through, "on_date": on_date, "limit": limit})


def _public_item(row):
    return {key: row[key] for key in row.keys() if key not in ("inn", "single_event")}


def _stream_items(db, inn, run_id, through, limit):
    return [_public_item(row) for row in _visible_events(db, str(inn), run_id, through, through, limit)]


def read_portfolio_news(news_db, *, inn=None, on_date=None, limit=10):
    """Return strongest signals by INN and, for one company, its card from the same snapshot.

    on_date is the evaluation day. Omit it to inspect the frozen live edition exactly as published.
    The limit on recent articles is for display only.
    """
    if type(limit) is not int or limit < 1:
        raise ValueError("limit должен быть положительным целым")
    card = {"status": "pending", "items": [], "as_of": None}
    strongest = {}
    if not Path(news_db).is_file():
        return strongest, card
    with closing(_connect(news_db, "ro")) as db:
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='news_stream_active'").fetchone():
            return strongest, card
        active = db.execute("SELECT run_id, as_of, settings FROM news_stream_active "
                            "JOIN news_runs ON id=run_id WHERE slot='live'").fetchone()
        if active is None:
            return strongest, card
        run_id, edition, settings = active
        day = on_date.isoformat() if on_date is not None else edition
        through = min(edition, day)
        card["as_of"] = through
        for row in _visible_events(db, inn, run_id, through, day):
            if inn is not None and len(card["items"]) < limit:
                card["items"].append(_public_item(row))
            # The presence of a grounded neutral observation is distinct from no match.
            signals = strongest.setdefault(row["inn"], {})
            impact = row["impact"]
            if impact == 0:
                continue
            kind = "negative" if impact < 0 else "positive"
            if impact > 0 and row["scope"] == "direct" and (
                _GRANT.search(row["excerpt"]) or (row["single_event"] and _GRANT.search(row["title"]))
            ):
                kind = "grant"
            if kind not in signals or abs(impact) > abs(signals[kind]["impact"]):
                signals[kind] = _public_item(row)
        if inn is not None:
            if card["items"]:
                card.update(status="ready", model=_impact_model(settings))
            elif not db.execute("SELECT 1 FROM articles a WHERE " + _UNFINISHED + " LIMIT 1",
                                (through, run_id)).fetchone():
                card["status"] = "empty"
    return strongest, card


def read_company_news(news_db, inn, *, limit=10):
    """Read recent items from the frozen active live edition."""
    return read_portfolio_news(news_db, inn=str(inn), limit=limit)[1]

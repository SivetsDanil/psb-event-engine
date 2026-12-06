"""Публикации и компании сохранённого учебного выпуска для основной страницы."""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from zipfile import ZipFile

from . import workspace
from .database import ROOT
from .registry import REGISTRY, read_registry_portfolio


SNAPSHOT = ROOT / "test cases" / "synthetic-news" / "snapshot.zip"
ARTICLE_PREFIX = "/synthetic-news/"


def _local_link(item, field):
    if item and item.get(field):
        item[field] = ARTICLE_PREFIX + Path(urlsplit(item[field]).path).name


@dataclass
class NewsExamples:
    registry: Path
    news: Path
    app: Path
    day: date
    inns: set
    archive: ZipFile

    def read_portfolio(self, segment, product, *, inn=None, **options):
        data = read_registry_portfolio(segment, product, self.registry, inn=inn, news_path=self.news,
                                       workspace_path=self.app, news_on=self.day, **options)
        rows = data["rows"]
        summaries = workspace.signal_summary(self.app, [r["inn"] for r in rows]) if rows and inn is None else {}
        for row in rows:
            row.update(synthetic=True, feedback=None, signals=summaries.get(row["inn"], []))
        if inn is not None and rows:
            company = rows[0]
            company["signals"] = workspace.company_signals(self.app, inn)
            for item in company["news"]["items"] + company["risk_evidence"].get("news_sources", []):
                _local_link(item, "url")
            for signal in company["signals"]:
                _local_link(signal["news"], "source_url")
        return data


@contextmanager
def open_news_examples(registry, live_inns):
    if registry.resolve() != REGISTRY.resolve() or not registry.is_file() or not SNAPSHOT.is_file():
        yield None
        return
    with TemporaryDirectory(prefix="psb-news-examples-") as tmp, ZipFile(SNAPSHOT) as archive:
        registry, news, app = (Path(archive.extract(name + ".sqlite3", tmp)) for name in ("registry", "news", "app"))
        day = date.fromisoformat(json.loads(archive.read("manifest.json"))["day"])
        with closing(sqlite3.connect(registry)) as db, db:
            inns = {inn for inn, in db.execute("SELECT inn FROM companies")}
            # При обновлении реестра реальное юрлицо сохраняет свою карточку и свою историю.
            occupied = inns.intersection(live_inns)
            db.executemany("DELETE FROM companies WHERE inn=?", ((inn,) for inn in occupied))
        yield NewsExamples(registry, news, app, day, inns - occupied, archive)

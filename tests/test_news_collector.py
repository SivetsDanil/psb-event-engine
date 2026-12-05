from contextlib import closing
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import URLError
import zipfile
from pathlib import Path

from news_mvp.collector import _fetch, init_stream, poll_sources
from news_mvp.publisher import article_from_page, discover
from news_mvp.sources import load_sources


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / "news.sqlite3"
        self.primary = {"name": "Источник", "url": "https://primary.test/list", "rank": 1}
        self.secondary = {"name": "Дайджест", "url": "https://repost.test/list", "rank": 3}
        self.url = "https://primary.test/e1"

    @staticmethod
    def _feed(url, full=True, text="МСП получили налоговую льготу."):
        body = f"<content>{text}</content>" if full else f"<summary>{text}</summary>"
        return (f'<feed><entry><link href="{url}"/><title>Налог для МСП</title>'
                f'<published>2026-07-12</published>{body}</entry></feed>').encode()

    def test_exact_duplicates_and_trust_change(self):
        def fetch(url, source, headers):
            story = url.replace("/list", "/item")
            return self._feed(story), None, url, {}
        stats = poll_sources(self.db, [self.secondary], fetch=fetch)
        self.assertEqual(stats["articles"], 1)
        stats = poll_sources(self.db, [self.primary,self.secondary], fetch=fetch)
        self.assertEqual((stats["duplicates"],stats["articles"],stats["failures"]), (1,0,0))
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(db.execute("SELECT source,source_rank,url FROM articles").fetchone(),
                             ("Источник",1,"https://primary.test/item"))
        poll_sources(self.db, [{**self.primary,"rank":4},self.secondary], fetch=fetch)
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(db.execute("SELECT source,source_rank FROM articles").fetchone(),
                             ("Дайджест", 3))

    def test_persistent_link_retried_after_listing_fails(self):
        def initial(url, source, headers):
            if url != self.primary["url"]:
                raise OSError("timeout")
            return self._feed(self.url, full=False), None, url, {"ETag": "first"}
        failed = poll_sources(self.db, [self.primary], fetch=initial, now=100)
        self.assertEqual((failed["failures"],failed["pending_urls"]), (1,1))
        def recover(url, source, headers):
            if url == self.primary["url"]:
                self.assertEqual(headers["If-None-Match"],"first")
                raise OSError("publisher down")
            page = "<article><h1>Налог для МСП</h1><p>МСП получили налоговую льготу.</p></article>"
            return page.encode(), "utf-8", url, {}
        stats = poll_sources(self.db, [self.primary], fetch=recover, now=131)
        self.assertEqual((stats["articles"],stats["pending_urls"],stats["failures"]),(1,0,1))
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(db.execute("SELECT published_at FROM articles").fetchone()[0], "2026-07-12")
        self.assertEqual(poll_sources(self.db, [self.primary], fetch=recover, now=132)["polled"], 0)

    def test_filter_and_conditional_poll(self):
        def feed(url, source, headers):
            if "If-Modified-Since" in headers:
                return None
            xml = self._feed(self.url, text="Прогноз погоды").replace("Налог для МСП".encode(), b"Weather")
            return xml,None,url,{"Last-Modified":"Wed, 01 Jul 2026 10:00:00 GMT"}
        for expected in [1,0]:
            stats = poll_sources(self.db,[self.primary],fetch=feed)
            self.assertEqual((stats["articles"],stats["filtered"],stats["failures"]),(0,expected,0))
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(db.execute("SELECT count(*) FROM publisher_links").fetchone()[0], 1)

    def test_connection_timeout_defers_same_host_without_losing_backlog(self):
        source = self.primary["url"]
        entries = "".join(f'<entry><link href="/story-{i}"/><title>Налог {i}</title>'
                          '<published>2026-07-12</published></entry>' for i in range(3))
        feed = ("<feed>" + entries + "</feed>").encode()
        calls = []

        def disconnected(url, *_):
            calls.append(url)
            if url == source and len(calls) == 1:
                return feed, None, url, {}
            raise URLError(TimeoutError("TLS handshake timed out"))

        first = poll_sources(self.db, [self.primary], fetch=disconnected, now=100)
        self.assertEqual(len(calls), 2)
        self.assertEqual((first["article_failures"], first["listing_failures"], first["failed_publishers"],
                          first["pending_urls"]), (1, 0, 1, 3))
        second = poll_sources(self.db, [self.primary], fetch=disconnected, now=131)
        self.assertEqual(calls[-1], source)
        self.assertEqual(len(calls), 3)
        self.assertEqual((second["failures"], second["listing_failures"], second["pending_urls"]), (1, 1, 3))
        page = "<article><p>МСП получили налоговую льготу.</p></article>".encode()
        def recovered(url, *_):
            return (feed if url == source else page), None, url, {}
        third = poll_sources(self.db, [self.primary], fetch=recovered, now=162)
        self.assertEqual((third["articles"], third["pending_urls"], third["failures"]), (3, 0, 0))

    def test_aviaport_directory_is_skipped_in_listing_and_older_queue(self):
        source = {"name": "АвиаПорт", "url": "https://www.aviaport.ru/news/", "rank": 3}
        section = source["url"] + "press-releases/"
        story = source["url"] + "novaya-liniya/"
        listing = f'<a href="{section}">Рубрика</a><a href="{story}">Новость</a>'.encode()
        self.assertEqual(discover(listing, None, source["url"]), [{"url": story}])
        init_stream(self.db)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO publisher_state(url,name,rank) VALUES(?,?,?)",
                       (source["url"], source["name"], 3))
            db.execute("INSERT INTO publisher_links(source_url,url) VALUES(?,?)", (source["url"],section))
        def fetch(url, *_):
            self.assertNotEqual(url, section)
            page = '<article><p>Налог для МСП</p></article><time datetime="2026-07-12"></time><h1>Налог</h1>'
            return (listing if url == source["url"] else page.encode()), None, url, {}
        result = poll_sources(self.db, [source], fetch=fetch)
        self.assertEqual((result["articles"],result["failures"],result["pending_urls"]), (1,0,0))

    def test_empty_http_200_reports_publisher_response(self):
        with patch("news_mvp.collector.build_opener") as opener:
            response = opener.return_value.open.return_value
            response.status = 200
            response.read.return_value = b""
            with self.assertRaisesRegex(ValueError, "пустой ответ"):
                _fetch(self.url, self.primary["url"], {})

    def test_trigger_only_admits_new_content_and_freezes_categories(self):
        triggers = [{"code": "sofas", "keywords": ["диван", "мебель"]},
                    {"code": "fabric", "keywords": ["шелк"]}]
        feed = {
            "old-filtered": ("Диван", "Выставка диванов."),
            "old-saved": ("Налоговая льгота для МСП", "Выставка диванов."),
        }
        def fetch(url, source, headers):
            entries = (f'<entry><link href="/{slug}"/><title>{title}</title>'
                       f'<published>2026-07-12</published><content>{body}</content></entry>'
                       for slug, (title, body) in feed.items())
            return ("<feed>" + "".join(entries) + "</feed>").encode(), None, url, {}

        before = poll_sources(self.db, [self.primary], fetch=fetch)
        self.assertEqual((before["articles"], before["filtered"]), (1, 1))
        feed.update({"repost": feed["old-saved"],
                     "new": ("ДИВАНЫ", "Для обивки выбрали шёлк."),
                     "unrelated": ("Погода", "Похолодание ожидается завтра.")})
        after = poll_sources(self.db, [self.primary], fetch=fetch, triggers=triggers)
        self.assertEqual((after["articles"], after["duplicates"], after["filtered"]), (1, 1, 1))
        poll_sources(self.db, [self.primary], fetch=fetch, triggers=triggers)
        with closing(sqlite3.connect(self.db)) as db:
            matches = db.execute("SELECT a.title,t.code,t.keywords FROM article_triggers t "
                                 "JOIN articles a ON a.id=t.article_id ORDER BY t.code").fetchall()
            self.assertEqual([(title, code, json.loads(words)) for title, code, words in matches],
                             [("ДИВАНЫ", "fabric", ["шелк"]), ("ДИВАНЫ", "sofas", ["диван"])])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM articles").fetchone()[0], 2)

    def test_custom_trigger_matches_downloaded_html_body(self):
        def fetch(url, source, headers):
            if url == source:
                listing = self._feed(self.url, full=False, text="Анонс").replace("Налог для МСП".encode(), b"Design")
                return listing, None, url, {}
            return "<article><h1>Design</h1><p>Поступление кресел.</p></article>".encode(), "utf-8", url, {}
        stats = poll_sources(self.db, [self.primary], fetch=fetch,
                             triggers=[{"code": "seats", "keywords": ["кресел"]}])
        self.assertEqual((stats["articles"], stats["failures"]), (1, 0))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT code FROM article_triggers").fetchall(), [("seats",)])

    def test_html_listing_body_and_external_origin(self):
        listing = b'<a href="/business/87?utm_medium=x#test">A</a><a href="/business/87">B</a>' \
                  b'<a href="https://other.ru/business/22">Else</a><a href="/contacts">C</a>'
        entries = discover(listing, None, "https://www.interfax.ru/business/")
        self.assertEqual(entries, [{"url":"https://www.interfax.ru/business/87"}])
        doc = ('<html><meta property="article:published_time" content="2026-11-04"/>'
               '<h1>Заголовок</h1><main><article itemprop="articleBody"><p>Тело</p>'
               '<aside>Реклама</aside><p>Второй абзац</p></article></main>'
               '<footer>Ссылки</footer></html>')
        value = article_from_page(doc.encode(), None, entries[0]["url"], {})
        self.assertEqual((value["title"],value["published_at"],value["text"]),
                         ("Заголовок","2026-11-04","Тело\nВторой абзац"))
        with self.assertRaisesRegex(ValueError,"дата выпуска"):
            article_from_page(b"<article><p>Story</p></article>",None,entries[0]["url"],{})

    def test_related_news_block_is_not_part_of_the_publication(self):
        page = ('<h1>История компании</h1><time datetime="2026-07-12"></time>'
                '<div class="news__detail inner">Открыт новый магазин.'
                '<div class="related_plot__block">Другие публикации '
                '<div class="news__detail__share">Поделиться</div> Банкротство другой компании</div></div>')
        article = article_from_page(page.encode(), None, self.url, {})
        self.assertEqual(article["text"], "Открыт новый магазин.")

    def test_xlsx_hyperlink_columns_and_default_catalogue(self):
        path = self.root / "sources.xlsx"
        ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        rel = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("xl/workbook.xml",f'<workbook {ns} {rel}><sheets><sheet name="Новостные источники" r:id="w"/></sheets></workbook>')
            archive.writestr("xl/_rels/workbook.xml.rels",'<Relationships><Relationship Id="w" Target="/xl/worksheets/sheet1.xml"/></Relationships>')
            archive.writestr("xl/worksheets/_rels/sheet1.xml.rels",'<Relationships><Relationship Id="s" Target="https://a.test/"/><Relationship Id="sample" Target="https://else.test/example"/></Relationships>')
            archive.writestr("xl/worksheets/sheet1.xml", f"""<worksheet {ns} {rel}><sheetData>
                <row><c r="A2" t="inlineStr"><is><t>Доверие</t></is></c><c r="B2" t="inlineStr"><is><t>Новостной источник</t></is></c></row>
                <row><c r="A3" t="inlineStr"><is><t>B · среднее</t></is></c><c r="B3" t="inlineStr"><is><t>Газета</t></is></c><c r="E3" t="inlineStr"><is><t>Пример</t></is></c></row></sheetData>
                <hyperlinks><hyperlink ref="B3" r:id="s"/><hyperlink ref="E3" r:id="sample"/></hyperlinks></worksheet>""")
        self.assertEqual(load_sources(path),[{"name":"Газета","rank":2,"url":"https://a.test/"}])
        default = load_sources()
        self.assertEqual([s["rank"] for s in default],[1]*6+[2]*3+[3])

    def test_simultaneous_start_of_workers(self):
        for i in range(5):
            path = self.root / f"concurrent-{i}.sqlite3"
            barrier = Barrier(4)
            def initialize(_):
                barrier.wait(timeout=5)
                init_stream(path)
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(initialize, range(4)))
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM articles").fetchone()[0], 0)

    def test_preserve_registry_and_upgrade_old_corpus(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE companies(inn TEXT)")
        with self.assertRaisesRegex(ValueError,"отдельный"):
            init_stream(self.db)
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(),
                             [("companies",)])
        other = self.root / "old.sqlite3"
        with closing(sqlite3.connect(other)) as db, db:
            db.execute("CREATE TABLE articles(id TEXT PRIMARY KEY,title,text,url,published_at,source)")
            db.execute("INSERT INTO articles VALUES('a','title','text','https://a.test','2026-01-01','a')")
        init_stream(other)
        with closing(sqlite3.connect(other)) as db, db:
            self.assertEqual(db.execute("SELECT id,source_rank FROM articles").fetchone(),("a", None))

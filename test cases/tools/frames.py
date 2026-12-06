"""Снять учебные публикации, журнал обработки и фактические данные двух SQLite-баз."""
import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "docs" / "event-demo"))
import status
from log_excerpt import case_logs

TITLES = ("Экспортный контракт", "Налоговая недоимка", "Компания с неверными реквизитами",
          "Посторонняя публикация", "Региональная поддержка отрасли", "Перепечатка контракта")
STEPS = ("Публикация", "Сбор", "Обработка", "Запись")
FILES = ("01-source.png", "02-collection.png", "03-processing.png", "04-result.png")
CSS = """
*{box-sizing:border-box} body{margin:0;color:#152b41;background:#f3f5f7;font:23px/1.38 'Roboto','DejaVu Sans',sans-serif}
header,main,footer{padding-left:70px;padding-right:70px}header{height:192px;background:#122c46;color:white;padding-top:33px}
.top,footer,.split,.bar{display:flex;align-items:center;justify-content:space-between;gap:22px}
.top{font-size:20px;letter-spacing:.04em;color:#dce6ee}.top b{font-weight:600;color:white}
h1{font-size:52px;line-height:1.15;font-weight:650;margin:22px 0 0;letter-spacing:-.025em}
nav{display:flex;height:60px;background:white;padding:0 70px;gap:44px;border-bottom:1px solid #d2dbe1}
nav span{font-size:20px;display:flex;align-items:center;color:#697785;border-bottom:4px solid transparent}
nav .on{color:#173752;border-color:#f07832;font-weight:bold}main{padding-top:30px}
main h2{font-size:33px;line-height:1.16;margin:0 0 18px;letter-spacing:-.017em}
.rows,section,table{background:white;border:1px solid #d5dee5;border-radius:14px;overflow:hidden}
section{padding:20px 25px;margin-bottom:14px}.rows{margin-bottom:14px}.row{display:grid;grid-template-columns:258px 1fr;align-items:start;padding:15px 24px;gap:18px}
.row+.row{border-top:1px solid #e3e9ed}.label{color:#486072;font-size:20px}.val{font-size:24px;font-weight:580;overflow-wrap:anywhere}
small,.note{font-size:18px;color:#506576}.note{margin-top:10px}.mono,code{font-family:'JetBrains Mono','DejaVu Sans Mono',monospace;font-size:.86em}
.chip{display:inline-block;padding:4px 13px;margin-right:6px;background:#e6edf3;color:#284a66;border-radius:8px;font-size:20px}
.good{color:#1c6748;background:#e4f1ea}.bad{color:#8a3733;background:#f7eae7}.muted{color:#596775;background:#eaf0f3}
.bar{justify-content:flex-start;margin-bottom:14px}.bar p{margin:0}iframe{width:100%;height:400px;background:white;border:1px solid #d5dee5;border-radius:14px}
table{border-collapse:separate;border-spacing:0;width:100%;margin-bottom:14px}td,th{text-align:left;border-bottom:1px solid #e3e9ed;padding:10px 16px;font-size:20px;vertical-align:top}
th{background:#e9eff3;color:#3a5265;font-weight:550;font-size:17px}tr:last-child td{border-bottom:0}
blockquote{font-size:22px;margin:0;border-left:4px solid #ef8244;padding:4px 16px;color:#29445b}
a{color:#19567c;text-decoration:underline}footer{position:fixed;bottom:0;left:0;right:0;min-height:66px;background:#e7edf1;color:#354d60;font-size:17px;border-top:1px solid #d1dce4}
footer strong{font-weight:650}.item{margin:0 0 8px}.item:last-child{margin:0}
.compact table,.compact section,.compact .bar{margin-bottom:9px}.compact section{padding:12px 19px}
.compact td{padding:6px 16px}.compact .note{margin-top:3px}
.with-log{min-height:100vh;display:flex;flex-direction:column}
.with-log header{height:auto;padding-top:18px;padding-bottom:16px}
.with-log h1{font-size:46px;margin-top:12px}
.with-log nav{height:50px;flex-shrink:0}
.with-log main{padding-top:18px;padding-bottom:17px;flex:1;display:flex;flex-direction:column}
.with-log main>div{margin-bottom:10px}
.with-log main h2{font-size:30px;margin-bottom:14px}
.with-log .row{padding:11px 22px}.with-log .val{font-size:22px}
.with-log .compact td{font-size:19px}.with-log .compact th{padding:6px 16px}
.with-log footer{position:static;min-height:50px}
.python-log{margin-top:auto;background:#142c40;color:#f0f6fa;border-radius:12px;
            border-left:4px solid #ec813d;padding:12px 20px 14px}
.python-log .log-heading{display:flex;align-items:baseline;justify-content:space-between;gap:20px;
                         border-bottom:1px solid #395164;padding-bottom:7px;margin-bottom:7px}
.log-heading strong{font-size:19px}.log-origin{font-size:17px;color:#bed0dc}
.python-log pre{margin:0;white-space:pre-wrap;overflow-wrap:anywhere;
                font:18px/1.38 'DejaVu Sans Mono',monospace;color:#eff5f9}
"""

def e(value):
    return escape(str(value), quote=True)


def badge(text, style=""):
    return f'<span class="chip {style}">{e(text)}</span>'


def rows(pairs):
    return '<div class="rows">' + "".join(
        f'<div class="row"><span class="label">{e(label)}</span><span class="val">{value}</span></div>'
        for label, value in pairs) + "</div>"


def table(headers, values):
    return "<table><tr>" + "".join(f"<th>{e(h)}</th>" for h in headers) + "</tr>" + "".join(
        "<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>" for row in values) + "</table>"


def log_panel(excerpt):
    if not excerpt:
        return ""
    origin, lines = excerpt
    if not lines:
        return ""
    output = e("\n".join(lines))
    return (f'<aside class="python-log"><div class="log-heading"><strong>Вывод Python</strong>'
            f'<span class="log-origin">{e(origin)}</span></div><pre>{output}</pre></aside>')


def page(index, step, heading, body, mode, excerpt=None):
    nav = "".join(f'<span class="{"on" if i == step else ""}">{i+1} · {s}</span>' for i, s in enumerate(STEPS))
    panel = log_panel(excerpt)
    return f"""<!doctype html><html lang="ru"><meta charset="utf-8"><style>{CSS}</style>
    <body class="{'with-log' if panel else ''}">
    <header><div class="top"><b>ПСБ &nbsp; / &nbsp; Движок событий</b><span>Демонстрационный стенд · Кейс {index+1} из 6</span></div>
    <h1>{e(TITLES[index])}</h1></header><nav>{nav}</nav><main><h2>{e(heading)}</h2><div>{body}</div>{panel}</main>
    <footer><span><strong>Источник доказательства</strong> &nbsp;·&nbsp; {e(("Учебный издатель", "Снимок очереди", "Журнал и очередь", "SQLite после обработки")[step])}</span>
    <span>{e(mode if step >= 2 else "Учебные публикации и реестр")}</span></footer></html>"""


def links_for(news):
    return {Path(urlsplit(row["url"]).path).stem: row for row in news.execute("""
        SELECT l.*,s.name AS publisher,s.rank AS publisher_rank FROM publisher_links l
        JOIN publisher_state s ON s.url=l.source_url ORDER BY l.id""")}


def source(root, code, link):
    article = (root / "site" / f"{code}.html").read_text(encoding="utf-8")
    return ("Исходная публикация", f'<div class="bar">{badge(link["publisher"])}'
            f'<code>{e(link["url"])}</code></div><iframe sandbox="" srcdoc="{e(article)}"></iframe>')


def collection(db, code, links):
    link = links[code]
    key = link["article_id"]
    duplicate = bool(key and code == "A-copy" and key == links["A"]["article_id"])
    state = {"saved":"Сохранена", "filtered":"Отфильтрована", "pending":"В очереди загрузки"}[link["status"]]
    pairs = [("URL публикации", "<code>"+e(link["url"])+"</code>"),
             ("Источник и ранг", e(f"{link['publisher']} · {link['publisher_rank']}")),
             ("Статус ссылки", badge(state, "good" if key else "muted") + f"<code>{e(link['status'])}</code>")]
    if key:
        a = db.execute("SELECT source,source_rank FROM articles WHERE id=?", (key,)).fetchone()
        matches = [r[0] for r in db.execute("SELECT code FROM article_triggers WHERE article_id=? ORDER BY code", (key,))]
        if duplicate:
            pairs.append(("ID оригинала / копии", f"<code>{key[:16]}… &nbsp;=&nbsp; {links['A']['article_id'][:16]}…</code>"))
            pairs.append(("Источник статьи", e(f"{a['source']} · выбранный ранг {a['source_rank']}")))
        else:
            pairs.append(("ID статьи", f"<code>{e(key)}</code>"))
        pairs.append(("Категории при сборе", "".join(badge(x) for x in matches) or "Нет совпадений"))
    else:
        pairs.append(("ID статьи", "<code>NULL</code>"))
    return ("Состояние после опроса лент", rows(pairs))


def trace_blocks(log):
    blocks = {}
    key = None
    for line in log.splitlines():
        start = re.match(r"^\[([0-9a-f]{8})\] В работе:", line)
        if start:
            key = start[1]
            blocks.setdefault(key, []).append([])
        elif key and line.strip().startswith(("LLM 1", "Цитата:", "Реестр:", "LLM 2", "Завершён разбор:")):
            blocks[key][-1].append(line.strip())
    return blocks


def source_id_note(code, links):
    if code == "D":
        return "Сборщик отклонил ссылку на этапе отбора: filtered. В очередь парсера статья не поступила."
    key = links["A"]["article_id"]
    return (f"Оригинал и перепечатка связаны с одним идентификатором {key[:16]}…. "
            "Парсер обрабатывает запись корпуса, общую для обоих URL.")


def processing(code, link, links, blocks, state, error):
    key = link["article_id"]
    if (code == "D" and link["status"] == "filtered") or (
            code == "A-copy" and key and key == links["A"]["article_id"]):
        pairs = [("Путь публикации", e(source_id_note(code, links)))]
        pairs.append(("Отдельная статья для URL", badge("Не создана", "muted")))
        if key:
            pairs.append(("Общий разбор A", e(state)))
        return "Граница обработки", rows(pairs)
    chunks = blocks.get(key[:8], []) if key else []
    if not chunks or not chunks[-1]:
        pairs = [("Состояние разбора", e(state)), ("Наблюдаемые этапы", "В журнале нет завершённых промежуточных этапов для этой статьи.")]
        if error:
            pairs.append(("Причина последней ошибки", e(error)))
        return "Данные обработчика", rows(pairs)
    current = chunks[-1]
    pairs = []
    for line in current:
        if line.startswith("LLM 1"):
            pairs.append(("Извлечённый факт", e(line.partition(": ")[2])))
        elif line.startswith("Цитата:"):
            pairs.append(("Цитата модели", "<blockquote>"+e(line.partition(": ")[2])+"</blockquote>"))
        elif line.startswith("Реестр:"):
            pairs.append(("Кандидаты из реестра", e(line.partition(": ")[2])))
        elif line.startswith("LLM 2"):
            pairs.append(("Решение об оценке", e(line.partition(": ")[2])))
    if not pairs:
        pairs = [("След обработки", e(current[-1]))]
    if error:
        pairs.append(("Причина последней ошибки", e(error)))
    return "Наблюдаемые этапы разбора", rows(pairs)


def outcome(code, link, links, current, app, registry, version, active, state, error):
    key = link["article_id"]
    if key is None and link["status"] == "filtered":
        return ("Сигнал не записан", rows([("Ссылка", "<code>"+e(link["url"])+"</code>"),
                ("Состояние в очереди", badge("filtered","muted")), ("Запись статьи", "Отсутствует"),
                ("Оценка и триггер", "У отфильтрованной ссылки нет статьи, к которой можно привязать оценку.")]))
    if not key:
        return "Обработка не завершена", rows([("Состояние ссылки", e(link["status"]))])
    scores = status.estimates(current, version, key)
    numbers = [s for s in scores if s["impact"] is not None]
    cells = status.attributed_signals(app, key)
    duplicate = code == "A-copy" and key == links["A"]["article_id"]
    if duplicate:
        count = current.execute("SELECT COUNT(*) FROM publisher_links WHERE article_id=?", (key,)).fetchone()[0]
        a = current.execute("SELECT source,source_rank FROM articles WHERE id=?", (key,)).fetchone()
        return ("Перепечатка связана с оригиналом", rows([
            ("Ссылок на общую статью", e(count)), ("Идентификатор", f"<code>{e(key)}</code>"),
            ("Источник для оценки", e(f"{a['source']} · ранг {a['source_rank']}")),
            ("Состояние общего разбора", e(state)),
            ("Записи общей статьи", e(f"Числовые оценки по ИНН: {len(numbers)}. Заполненные ячейки: {len(cells)}."))]))
    if state != "завершён":
        return ("Окончательное решение ещё не получено", rows([("Состояние разбора", e(state)),
            ("Числовых оценок по ИНН", e(len(numbers))), ("Ячеек от статьи", e(len(cells))),
            ("Последняя ошибка", e(error or "В базе нет сообщения об ошибке."))]))
    head = "Оценка записана" if numbers else "Числовая оценка не записана"
    body = f'<div class="bar">{badge("Разбор завершён", "good")}{badge(f"Оценки по ИНН: {len(numbers)}")}{badge(f"Ячейки: {len(cells)}")}</div>'
    if scores:
        data = []
        for s in scores:
            r = registry.execute("SELECT name,region,okved FROM companies WHERE inn=?", (s["inn"],)).fetchone()
            url = "http://127.0.0.1:8877/company?source=registry&amp;inn=" + e(s["inn"])
            data.append((f'<a href="{url}">{e(s["inn"])}</a> · {e(r["name"] if r else "")}', e(r["region"] if r else "—"),
                         e(r["okved"] if r else "—"), e(status.number(s["impact"]))))
        body += table(("ИНН и компания", "Регион", "ОКВЭД", "Влияние"), data)
        if scores[0]["excerpt"]:
            body += f'<section><blockquote>{e(scores[0]["excerpt"])}</blockquote></section>'
    if cells:
        actions = [(r["inn"],r["title"],r["action"]) for r,v in cells if v is not None]
        body += table(("ИНН", "Записанная категория", "Действие менеджера"), [[e(v) for v in x] for x in actions])
    if not scores:
        summary = [("Статья в корпусе", f"<code>{e(key[:24])}…</code>"),
                   ("Итог в БД", "Разбор завершён без связанной оценки для ИНН.")]
        text = current.execute("SELECT text FROM articles WHERE id=?", (key,)).fetchone()[0]
        if code == "C" and "9900000994" in text:
            known = registry.execute("SELECT COUNT(*) FROM companies WHERE inn='9900000994'").fetchone()[0]
            names = [r[0] for r in registry.execute("SELECT inn FROM companies WHERE clean_name=? ORDER BY inn",
                                                     ("Учебный Меридиан",))]
            summary.extend([("ИНН из публикации", e(f"9900000994 · совпадений в реестре: {known}")),
                            ("Совпадения по названию", e("Учебный Меридиан · " + ", ".join(names)))])
        if code == "E" and "Тульской области" in text and "71.12" in text:
            reference = [r[0] for r in registry.execute(
                "SELECT inn FROM companies WHERE region=? AND okved=? ORDER BY inn", ("Тульская","71.12"))]
            summary.extend([("Ожидалось по условиям", e("Тульская область · ОКВЭД 71.12 · " + ", ".join(reference))),
                            ("Проверка кейса", badge("Групповая оценка отсутствует","bad"))])
        body += rows(summary)
    if code == "E":
        recipients = {s["inn"] for s in scores}
        control = [f"{r['inn']} · {r['region']} · {r['okved']}" for r in registry.execute(
            "SELECT inn,region,okved FROM companies ORDER BY inn") if r["inn"] not in recipients]
        if control:
            body += '<div class="note"><b>Без оценки от этой статьи:</b> '+e("  /  ".join(control))+"</div>"
    if active != version:
        body += '<div class="note">Опубликованная версия отличается от версии этого разбора.</div>'
    return head, ('<div class="compact">' + body + "</div>" if len(scores) > 1 else body)


def capture(root, dest, indices):
    trace = root / "stages.log"
    log = trace_blocks(trace.read_text(encoding="utf-8")) if trace.is_file() else {}
    firefox = shutil.which("firefox")
    if not firefox:
        raise SystemExit("Для снимков требуется Firefox.")
    with ExitStack() as stack, tempfile.TemporaryDirectory() as tmp:
        collected = status.open_readonly(stack, root / "collected/news.sqlite3")
        current = status.open_readonly(stack, root / "news.sqlite3")
        app = status.open_readonly(stack, root / "app.sqlite3")
        registry = status.open_readonly(stack, root / "registry.sqlite3")
        if any(db is None for db in (collected,current,app,registry)):
            raise SystemExit("Нужны снимок очереди и три базы демонстрационного прогона.")
        inputs = links_for(collected)
        links = links_for(current)
        version = status.live_version(current, "news_stream_requested")
        active = status.live_version(current, "news_stream_active")
        mode_file = root / "evidence-mode.txt"
        if mode_file.is_file():
            mode = mode_file.read_text(encoding="utf-8").strip()
        elif version:
            settings = json.loads(current.execute("SELECT settings FROM news_runs WHERE id=?", (version,)).fetchone()[0])
            model = settings["models"]
            mode = f"{model.get('provider','LLM')} · {model.get('models',{}).get('impact','модель не указана')}"
        else:
            mode = "Подключение модели не зафиксировано"
        folder = Path(tmp)
        profile = folder / "firefox-profile"
        profile.mkdir()
        for i in indices:
            code = status.CASES[i]
            dest_case = dest / f"case{i+1}"
            dest_case.mkdir(parents=True, exist_ok=True)
            excerpts, transcript = case_logs(root, code)
            (dest_case / "python.log").write_text(transcript, encoding="utf-8")
            link = links[code]
            state,error = status.job_result(current, version, link["article_id"]) if link["article_id"] else ("нет статьи", None)
            screens = (source(root,code,inputs[code]), collection(collected,code,inputs),
                       processing(code,link,links,log,state,error), outcome(code,link,links,current,app,registry,version,active,state,error))
            for idx,(heading,body) in enumerate(screens):
                html = folder / "frame.html"
                html.write_text(page(i,idx,heading,body,mode,excerpts.get(idx)), encoding="utf-8")
                output = dest_case/FILES[idx]
                subprocess.run([firefox,"--headless","--no-remote","--profile",str(profile),"--window-size","1440,900",
                                "--screenshot",str(output.resolve()),html.as_uri()], check=True, capture_output=True, timeout=45)
                if not output.is_file():
                    raise RuntimeError(f"Firefox не создал {output}")
            print(dest_case, flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("run", type=Path)
    cli.add_argument("--out", required=True, type=Path)
    cli.add_argument("--case", type=int, choices=range(1,7))
    args = cli.parse_args()
    capture(args.run.resolve(),args.out.resolve(),[args.case-1] if args.case else range(6))

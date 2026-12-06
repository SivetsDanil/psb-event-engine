"""Диаграммы C4 «Портфель МСП»: модель в коде и отрисовка в SVG без сторонних библиотек.

    py -3 docs/architecture/c4.py         пересобрать context.svg, container.svg, component.svg
    py -3 docs/architecture/c4.py --png   ещё и PNG через Edge или Chrome без окна

Править нужно описания ниже: элементы (Node), связи (Link) с точками излома и места подписей.
Цвет связи задаёт протокол из LINK_KINDS, легенда собирается из тех видов, что есть на схеме.
"""

import argparse
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
FONT = "'Segoe UI', Inter, Roboto, Arial, sans-serif"
INK, MUTED, HALO = "#16263b", "#5e6f84", "#ffffff"

# Вид связи: цвет и подпись в легенде. Подпись на стрелке дублирует протокол текстом.
LINK_KINDS = {
    "ui": ("#d4541e", "Работа в браузере · HTML-страницы"),
    "http": ("#1f5fa8", "HTTP · JSON — API приложения на 127.0.0.1"),
    "web": ("#9a6a12", "HTTPS · RSS / Atom / HTML — новостные сайты"),
    "llm": ("#7048b8", "HTTPS · JSON — LLM (Qwen, Ollama или API банка)"),
    "sql": ("#16806a", "SQL · SQLite — локальные файлы в data/"),
    "call": ("#4f5f73", "Вызов функции Python внутри процесса"),
}

# Вид элемента: заливка, обводка, цвет текста и подпись в легенде.
NODE_KINDS = {
    "person": ("#1d3a5c", "#1d3a5c", "#ffffff", "Человек"),
    "system": ("#24578a", "#24578a", "#ffffff", "Наша система"),
    "container": ("#3a73aa", "#3a73aa", "#ffffff", "Контейнер"),
    "component": ("#dce9f6", "#7f9fc0", INK, "Компонент"),
    "external": ("#8a95a4", "#8a95a4", "#ffffff", "Внешняя система"),
    "db": ("#3a73aa", "#3a73aa", "#ffffff", "База данных"),
    "external_db": ("#8a95a4", "#8a95a4", "#ffffff", "Внешние данные"),
}


@dataclass
class Node:
    id: str
    kind: str
    box: Tuple[int, int, int, int]          # x, y, ширина, высота
    title: str
    tech: str
    text: str = ""                          # переносы строк — вручную через \n


@dataclass
class Link:
    kind: str
    points: List[Tuple[int, int]]           # от начала к концу, последняя точка — острие стрелки
    label: str = ""                         # описание, переносы через \n
    tech: str = ""                          # протокол и формат
    at: Optional[Tuple[int, int]] = None    # точка подписи; по умолчанию середина самого длинного отрезка
    anchor: str = "middle"
    hops: Tuple[Tuple[int, int], ...] = ()  # точки на горизонтальных отрезках, где линия перепрыгивает другую


@dataclass
class Boundary:
    box: Tuple[int, int, int, int]
    title: str
    tech: str
    kind: str = "system"                    # system — пунктир с подписью снизу; pipeline — заливка с подписью сверху


@dataclass
class Diagram:
    name: str
    size: Tuple[int, int]
    title: str
    subtitle: str
    nodes: List[Node]
    links: List[Link]
    boundaries: List[Boundary] = field(default_factory=list)


# ---------------------------------------------------------------- уровень 1: контекст
CONTEXT = Diagram(
    "context", (1680, 900),
    "Портфель МСП — контекст системы",
    "Уровень 1 · контекст: кто работает с системой и с какими внешними системами она обменивается данными",
    nodes=[
        Node("manager", "person", (60, 190, 320, 230), "Менеджер банка", "Человек",
             "Видит риски и рекомендации\nпо компаниям МСП, отмечает,\nполезен ли совет"),
        Node("admin", "person", (60, 560, 320, 230), "Администратор", "Человек",
             "Добавляет триггеры новостей,\nзапускает сбор, выбирает\nмодель, видит риски"),
        Node("app", "system", (690, 250, 400, 520), "Портфель МСП", "Программная система",
             "Находит события о компаниях\nМСП в новостях, привязывает\nих к ИНН, оценивает риск\nи доход банка, показывает\nменеджеру, что делать"),
        Node("sources", "external", (1300, 170, 330, 170), "Источники новостей", "Внешняя система",
             "Новостные сайты и разделы\nиз каталога с рангом доверия"),
        Node("registry", "external", (1300, 430, 330, 170), "Реестр МСП · ФНС", "Внешние данные",
             "ИНН, регион, ОКВЭД,\nотчётность, налоговый долг"),
        Node("llm", "external", (1300, 690, 330, 170), "LLM · Qwen", "Внешняя система",
             "Извлекает факты, проверяет\nохват, оценивает влияние"),
    ],
    links=[
        Link("ui", [(380, 275), (690, 275)], "Смотрит списки и карточки,\nотмечает полезность", "браузер · HTML"),
        Link("ui", [(690, 365), (380, 365)], "Риски и рекомендации\nпо компаниям", "HTML · JSON"),
        Link("ui", [(380, 640), (690, 640)], "Добавляет триггеры,\nзапускает сбор", "браузер · HTML · JSON"),
        Link("ui", [(690, 730), (380, 730)], "Риски, статус сбора,\nотметки менеджеров", "HTML · JSON · CSV"),
        Link("web", [(1090, 300), (1300, 300)], "Забирает публикации\nраз в 12 часов", "HTTPS · RSS/HTML"),
        Link("sql", [(1090, 515), (1300, 515)], "Сверяет ИНН, регион,\nОКВЭД, финансы", "SQL · копия в SQLite"),
        Link("llm", [(1090, 730), (1300, 730)], "Факты, охват и оценка\nвлияния новости", "HTTPS · JSON"),
    ],
)

# ---------------------------------------------------------------- уровень 2: контейнеры
CONTAINER = Diagram(
    "container", (1760, 990),
    "Портфель МСП — контейнеры",
    "Уровень 2 · контейнеры: из каких запускаемых частей состоит система и как они связаны",
    nodes=[
        Node("manager", "person", (40, 150, 290, 210), "Менеджер банка", "Человек",
             "Смотрит риски\nи рекомендации"),
        Node("admin", "person", (40, 560, 290, 210), "Администратор", "Человек",
             "Триггеры, сбор, модель"),
        Node("web", "container", (540, 160, 330, 300), "Веб-интерфейс", "Контейнер: HTML, CSS, JavaScript",
             "Менеджер: списки, карточка,\n✓ / ✗ полезности.\nАдминка: триггеры, запуск\nсбора, модель, портфель\nподробно"),
        Node("backend", "container", (1000, 160, 330, 300), "Backend", "Контейнер: Python 3.9, http.server",
             "JSON API, расписание сбора,\nразбор новостей, индекс\nриска и доход банка"),
        Node("db", "db", (1450, 140, 270, 340), "Хранилище сигналов", "Контейнер: SQLite",
             "news.sqlite3 — очередь\nстатей, оценки, цитаты\n\napp.sqlite3 — триггеры,\nсигналы, отметки\n\n*.jobs — расписание"),
        Node("sources", "external", (600, 780, 320, 160), "Источники новостей", "Внешняя система",
             "Сайты и разделы, каталог\ndata/news_sources.json"),
        Node("registry", "external_db", (1010, 770, 320, 180), "Реестр МСП", "Внешние данные · копия drones.db",
             "ИНН, регион, ОКВЭД,\nотчётность ФНС"),
        Node("llm", "external", (1420, 780, 300, 160), "LLM · Qwen", "Внешняя система",
             "Gradio API, Ollama\nили API банка"),
    ],
    boundaries=[Boundary((470, 95, 1270, 440), "Портфель МСП", "Программная система")],
    links=[
        Link("ui", [(330, 215), (540, 215)], "Смотрит списки,\nставит ✓ / ✗", "браузер", at=(400, 186)),
        Link("ui", [(540, 300), (330, 300)], "Риски и\nрекомендации", "HTML", at=(400, 345)),
        Link("ui", [(330, 610), (640, 610), (640, 460)], "Триггеры, запуск сбора,\nвыбор модели", "браузер · JSON",
             at=(470, 580)),
        Link("ui", [(720, 460), (720, 700), (330, 700)], "Риски, статус сбора,\nCSV отметок", "HTML · CSV",
             at=(525, 728)),
        Link("http", [(870, 245), (1000, 245)], "Запросы", "HTTP · JSON", at=(935, 220)),
        Link("http", [(1000, 345), (870, 345)], "Данные", "JSON", at=(935, 375)),
        Link("sql", [(1330, 300), (1450, 300)], "Читает\nи пишет", "SQL", at=(1390, 260)),
        Link("web", [(1080, 460), (1080, 620), (820, 620), (820, 780)], "Новые публикации", "HTTPS · RSS/HTML",
             at=(950, 588)),
        Link("sql", [(1170, 460), (1170, 770)], "Адресаты,\nотчётность", "SQL · только чтение",
             at=(1180, 660), anchor="start"),
        Link("llm", [(1260, 460), (1260, 620), (1570, 620), (1570, 780)], "3 задачи: факты,\nохват, оценка", "HTTPS · JSON",
             at=(1415, 580)),
    ],
)

# ---------------------------------------------------------------- уровень 3: компоненты Backend
COMPONENT = Diagram(
    "component", (1900, 1340),
    "Backend — компоненты",
    "Уровень 3 · компоненты: что внутри Backend и как новость проходит путь от сайта до оценки по ИНН",
    nodes=[
        Node("web", "container", (30, 170, 270, 170), "Веб-интерфейс", "Контейнер: HTML, CSS, JS",
             "Страницы менеджера\nи админки"),
        Node("router", "component", (420, 170, 340, 160), "Маршрутизатор", "Компонент: http.server · main.py",
             "Страницы и JSON API, приём\nотметок и новых триггеров"),
        Node("scoring", "component", (880, 170, 360, 160), "Скоринг портфеля", "Компонент: portfolio/*.py",
             "Индекс риска, сценарии\nдохода, подбор продукта"),
        Node("ticker", "component", (420, 500, 340, 160), "Планировщик", "Компонент: поток NewsJobs · jobs.py",
             "Запуск раз в 12 часов\nили по кнопке в админке"),
        Node("collector", "component", (880, 480, 360, 160), "1. Сборщик", "Компонент: collector.py, publisher.py",
             "Обходит каталог, оставляет\nстатьи с компаниями реестра\nи словами триггеров"),
        Node("parser", "component", (880, 730, 360, 150), "2. Парсер", "Компонент: parser.py, models.py",
             "Факт, участники\nи цитата из статьи"),
        Node("matching", "component", (880, 970, 360, 230), "3. Подбор", "Компонент: funnel.py, models.py",
             "Ищет адресата по ИНН, названию,\nрегиону, ОКВЭД. Одна компания,\nгруппа или отбросить\nпри широком круге.\nОценка влияния от −1 до +1"),
        Node("registry", "external_db", (1430, 150, 330, 200), "Реестр МСП", "Внешние данные · drones.db",
             "ИНН, название, регион,\nОКВЭД, отчётность"),
        Node("db", "db", (1430, 470, 330, 250), "Хранилище сигналов", "Контейнер: SQLite",
             "очередь статей, оценки\nи цитаты по ИНН, триггеры,\nсигналы, отметки"),
        Node("sources", "external", (1430, 790, 330, 150), "Источники новостей", "Внешняя система",
             "Сайты и разделы\nс рангом доверия"),
        Node("llm", "external", (1430, 1010, 330, 160), "LLM · Qwen", "Внешняя система",
             "Три задачи по JSON-схеме:\nфакты, охват, влияние"),
    ],
    boundaries=[Boundary((380, 110, 900, 1120), "Backend", "Контейнер: Python 3.9, стандартная библиотека"),
                Boundary((855, 415, 410, 800), "Конвейер новостей", "пайплайн: шаги 1 → 2 → 3 строго по очереди",
                         kind="pipeline")],
    links=[
        Link("http", [(300, 225), (420, 225)], "Запросы", "HTTP · JSON", at=(360, 200)),
        Link("http", [(420, 295), (300, 295)], "Страницы,\nданные", "HTML · JSON", at=(360, 335)),
        Link("call", [(760, 250), (880, 250)], "Списки,\nкарточки", "вызов", at=(820, 215)),
        Link("sql", [(1240, 250), (1430, 250)], "Отчётность,\nдолги", "SQL", at=(1335, 205)),
        Link("call", [(590, 330), (590, 500)], "Запуск по кнопке,\nрасписание", "вызов", at=(580, 420),
             anchor="end"),
        Link("call", [(760, 560), (855, 560)], "Запуск\nконвейера", "вызов", at=(808, 525)),
        Link("sql", [(1240, 510), (1300, 510), (1300, 320), (1430, 320)], "Названия\nкомпаний", "SQL",
             at=(1365, 352)),
        Link("sql", [(740, 330), (740, 385), (1360, 385), (1360, 520), (1430, 520)],
             "Оценки новостей, триггеры, отметки", "SQL · SQLite", at=(1030, 355), hops=((1300, 385),)),
        Link("sql", [(1240, 595), (1430, 595)], "Очередь статей", "SQL", at=(1335, 625)),
        Link("web", [(1200, 640), (1200, 690), (1330, 690), (1330, 850), (1430, 850)], "Новые\nпубликации",
             "HTTPS · RSS/HTML", at=(1340, 750), anchor="start"),
        Link("call", [(1060, 640), (1060, 730)], "Через очередь\nв базе", "", at=(1070, 690), anchor="start"),
        Link("llm", [(1240, 875), (1390, 875), (1390, 1050), (1430, 1050)], "Факты", "HTTPS · JSON",
             at=(1380, 950), anchor="end"),
        Link("call", [(1060, 880), (1060, 970)], "Событие и\nучастники", "JSON", at=(1070, 920), anchor="start"),
        Link("llm", [(1240, 1130), (1430, 1130)], "Охват\nи оценка", "HTTPS · JSON", at=(1335, 1160)),
        Link("sql", [(1180, 1200), (1180, 1240), (1820, 1240), (1820, 630), (1760, 630)],
             "Новость приписана компании или группе: оценка и цитата", "SQL", at=(1500, 1210)),
        Link("sql", [(1000, 1200), (1000, 1275), (1860, 1275), (1860, 250), (1760, 250)],
             "Кандидаты по ИНН, названию, региону, ОКВЭД", "SQL · только чтение", at=(1430, 1302)),
    ],
)

DIAGRAMS = (CONTEXT, CONTAINER, COMPONENT)


# ---------------------------------------------------------------- отрисовка
def _text(x, y, lines, size, color, weight="400", anchor="middle", halo=False, gap=1.32):
    out = []
    for index, line in enumerate(lines):
        if not line:
            continue
        style = f'font-size="{size}" font-weight="{weight}" fill="{color}" text-anchor="{anchor}"'
        if halo:
            style += f' stroke="{HALO}" stroke-width="5" stroke-linejoin="round" paint-order="stroke"'
        out.append(f'<text x="{x}" y="{y + index * size * gap:.1f}" {style}>{escape(line)}</text>')
    return out


def _node(node):
    fill, stroke, ink, _ = NODE_KINDS[node.kind]
    x, y, w, h = node.box
    out = [f'<g id="{node.id}">']
    if node.kind == "person":
        head = 34
        body_y = y + head + 6
        out.append(f'<rect x="{x}" y="{body_y}" width="{w}" height="{h - head - 6}" rx="26" fill="{fill}"/>')
        out.append(f'<circle cx="{x + w / 2}" cy="{y + head}" r="{head}" fill="{fill}" stroke="#ffffff" stroke-width="4"/>')
        region = (y + 2 * head + 6, y + h - 10)
    elif node.kind in ("db", "external_db"):
        ry = 18
        out.append(f'<path d="M{x},{y + ry} v{h - 2 * ry} a{w / 2},{ry} 0 0 0 {w},0 v{-(h - 2 * ry)}" '
                   f'fill="{fill}" stroke="{stroke}"/>')
        out.append(f'<ellipse cx="{x + w / 2}" cy="{y + ry}" rx="{w / 2}" ry="{ry}" fill="{fill}" stroke="#ffffff" '
                   f'stroke-opacity=".55" stroke-width="2"/>')
        region = (y + 2 * ry + 4, y + h - ry)
    else:
        out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="{fill}" stroke="{stroke}" '
                   f'stroke-width="1.5"/>')
        region = (y + 8, y + h - 8)
    # Текстовый блок центрируется по высоте свободной части фигуры.
    lines = node.text.split("\n") if node.text else []
    block = 26 + (26 + (len(lines) - 1) * 14.5 * 1.32 if lines else 0)
    top = region[0] + (region[1] - region[0] - block) / 2 + 15
    cx = x + w / 2
    sub = "#d8e3ef" if ink == "#ffffff" else MUTED
    out += _text(cx, top, [node.title], 20, ink, "700")
    out += _text(cx, top + 22, [f"[{node.tech}]"], 13, sub)
    out += _text(cx, top + 50, lines, 14.5, ink)
    out.append("</g>")
    return out


def _boundary(boundary):
    x, y, w, h = boundary.box
    if boundary.kind == "pipeline":
        return [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="18" fill="#eef4fb" stroke="#8fb0d3" '
                f'stroke-width="2"/>',
                *_text(x + 20, y + 28, [boundary.title], 17, INK, "700", "start"),
                *_text(x + 20, y + 47, [f"[{boundary.tech}]"], 13, MUTED, anchor="start")]
    return [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="16" fill="none" stroke="#7d8ea3" '
            f'stroke-width="2" stroke-dasharray="10 7"/>',
            *_text(x + 18, y + h - 34, [boundary.title], 17, INK, "700", "start"),
            *_text(x + 18, y + h - 14, [f"[{boundary.tech}]"], 13, MUTED, anchor="start")]


def _label_point(points):
    best = max(zip(points, points[1:]), key=lambda pair: abs(pair[1][0] - pair[0][0]) + abs(pair[1][1] - pair[0][1]))
    (x1, y1), (x2, y2) = best
    return (x1 + x2) / 2, (y1 + y2) / 2 - (14 if y1 == y2 else 0)


def _link_path(link, radius=8):
    parts = [f"M{link.points[0][0]},{link.points[0][1]}"]
    for (x1, y1), (x2, y2) in zip(link.points, link.points[1:]):
        step = 1 if x2 > x1 else -1
        on_segment = sorted((hx for hx, hy in link.hops if y1 == y2 == hy and min(x1, x2) < hx < max(x1, x2)),
                            key=lambda hx: (hx - x1) * step)
        for hx in on_segment:
            # Полукруг над пересечением: линия «перепрыгивает» вертикальную.
            parts.append(f"L{hx - step * radius},{y1} A{radius},{radius} 0 0 {1 if step > 0 else 0} {hx + step * radius},{y1}")
        parts.append(f"L{x2},{y2}")
    return " ".join(parts)


def _link(link):
    color = LINK_KINDS[link.kind][0]
    path = _link_path(link)
    out = [f'<path d="{path}" fill="none" stroke="{HALO}" stroke-width="8" stroke-linejoin="round"/>',
           f'<path d="{path}" fill="none" stroke="{color}" stroke-width="2.4" stroke-linejoin="round" '
           f'marker-end="url(#arrow-{link.kind})"/>']
    return out


def _link_label(link):
    color = LINK_KINDS[link.kind][0]
    x, y = link.at or _label_point(link.points)
    lines = [line for line in link.label.split("\n") if line]
    out = _text(x, y - (len(lines) - 1) * 15, lines, 13.5, INK, "500", link.anchor, halo=True, gap=1.15)
    if link.tech:
        out += _text(x, y + 16, [f"[{link.tech}]"], 12.5, color, "700", link.anchor, halo=True)
    return out


def _legend(diagram, y):
    width = diagram.size[0]
    node_kinds = [kind for kind in NODE_KINDS if any(node.kind == kind for node in diagram.nodes)]
    link_kinds = [kind for kind in LINK_KINDS if any(link.kind == kind for link in diagram.links)]
    out = [f'<line x1="40" y1="{y - 26}" x2="{width - 40}" y2="{y - 26}" stroke="#dbe2ea"/>']
    out += _text(40, y, ["Элементы"], 13, MUTED, "700", "start")
    x = 130
    for kind in node_kinds:
        fill, stroke, _, label = NODE_KINDS[kind]
        if kind in ("db", "external_db"):
            out.append(f'<path d="M{x},{y - 12} v10 a9,4 0 0 0 18,0 v-10" fill="{fill}"/>'
                       f'<ellipse cx="{x + 9}" cy="{y - 12}" rx="9" ry="4" fill="{fill}" stroke="#fff"/>')
        elif kind == "person":
            out.append(f'<circle cx="{x + 9}" cy="{y - 7}" r="8" fill="{fill}"/>')
        else:
            out.append(f'<rect x="{x}" y="{y - 14}" width="18" height="14" rx="3" fill="{fill}" stroke="{stroke}"/>')
        out += _text(x + 26, y, [label], 13, INK, anchor="start")
        x += 26 + len(label) * 7.6 + 26
    y += 30
    out += _text(40, y, ["Связи"], 13, MUTED, "700", "start")
    x, row = 130, 0
    for kind in link_kinds:
        color, label = LINK_KINDS[kind]
        step = 46 + len(label) * 7.1 + 30
        if x + step > width - 40:
            x, row = 130, row + 1
        yy = y + row * 26
        out.append(f'<line x1="{x}" y1="{yy - 5}" x2="{x + 34}" y2="{yy - 5}" stroke="{color}" stroke-width="3" '
                   f'marker-end="url(#arrow-{kind})"/>')
        out += _text(x + 46, yy, [label], 13, INK, anchor="start")
        x += step
    return out


def render(diagram):
    width, height = diagram.size
    legend_y = height + 46
    total = legend_y + 90
    defs = "".join(
        f'<marker id="arrow-{kind}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="9" markerHeight="9" '
        f'markerUnits="userSpaceOnUse" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="{color}"/></marker>'
        for kind, (color, _) in LINK_KINDS.items())
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{total}" viewBox="0 0 {width} {total}" '
             f'font-family="{FONT}">',
             f'<title>{escape(diagram.title)}</title><defs>{defs}</defs>',
             f'<rect width="{width}" height="{total}" fill="#ffffff"/>']
    parts += _text(40, 52, [diagram.title], 28, INK, "700", "start")
    parts += _text(40, 82, [diagram.subtitle], 15.5, MUTED, anchor="start")
    for boundary in diagram.boundaries:
        parts += _boundary(boundary)
    for link in diagram.links:
        parts += _link(link)
    for node in diagram.nodes:
        parts += _node(node)
    for link in diagram.links:
        parts += _link_label(link)
    parts += _legend(diagram, legend_y)
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def find_browser():
    for name in ("msedge", "chrome", "google-chrome", "chromium"):
        if shutil.which(name):
            return shutil.which(name)
    for path in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                 r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                 r"C:\Program Files\Google\Chrome\Application\chrome.exe"):
        if Path(path).is_file():
            return path
    raise SystemExit("Для PNG нужен Microsoft Edge или Google Chrome")


def export_png(svg_path, width, height, scale=1.5):
    with tempfile.TemporaryDirectory() as profile:
        subprocess.run([find_browser(), "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                        f"--user-data-dir={profile}", f"--window-size={width},{height}",
                        f"--force-device-scale-factor={scale}", f"--screenshot={svg_path.with_suffix('.png')}",
                        svg_path.as_uri()], check=True, timeout=120, capture_output=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--png", action="store_true", help="сохранить PNG рядом с SVG")
    args = parser.parse_args()
    for diagram in DIAGRAMS:
        target = HERE / f"{diagram.name}.svg"
        content = render(diagram)
        target.write_text(content, encoding="utf-8")
        print(target.name)
        if args.png:
            total = diagram.size[1] + 136
            export_png(target, diagram.size[0], total)
            print(target.with_suffix(".png").name)


if __name__ == "__main__":
    sys.exit(main())

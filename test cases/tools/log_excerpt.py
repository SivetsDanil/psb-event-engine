"""Выдержки из журналов прогона и stdout штатной проверки сохранённых снимков."""

import io
import json
import re
import sys
from contextlib import redirect_stdout
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "docs" / "event-demo"))
import status


def status_output(directory, code):
    output = io.StringIO()
    with redirect_stdout(output):
        status.report(directory, code)
    return output.getvalue()


def first_line(text, prefix):
    return next((line.strip() for line in text.splitlines() if line.lstrip().startswith(prefix)), "")


def article_traces(text, article_id):
    """В одном журнале могут встречаться несколько попыток и статьи соседних кейсов."""
    if not article_id:
        return []
    marker = re.escape(f"[{article_id[:8]}] В работе:")
    return [m[0].rstrip() for m in re.finditer(
        "^" + marker + r"[^\n]*(?:\n(?:  |Завершён разбор:)[^\n]*)*", text, re.MULTILINE)]


def read_optional(path):
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def case_logs(root, code):
    before = status_output(root / "collected", code)
    after = status_output(root, code)
    row_before = first_line(before, f"{code} |")
    row_after = first_line(after, f"{code} |")
    article_id = first_line(before, "ID: ").removeprefix("ID: ")
    collect = read_optional(root / "collect.json")
    parse = read_optional(root / "parse.json")
    log = read_optional(root / "stages.log")
    traces = article_traces(log, article_id)
    current = traces[-1] if traces else ""
    attempt = root / "attempt-1"
    prior_parse = read_optional(attempt / "parse.json")
    prior_traces = article_traces(read_optional(attempt / "stages.log"), article_id)
    prior_error = next((entry["message"] for entry in json.loads(prior_parse or "{}").get("errors", [])
                        if entry["article_id"] == article_id), "")

    sections = [f"Кейс {code}. Вывод Python для демонстрационного выпуска.",
                "Отчёты collect.json и parse.json относятся ко всему выпуску. "
                "В блоках stages.log приведены вызовы для выбранного идентификатора статьи. "
                "Во время исходного прогона наблюдатель docs/event-demo/show_run.py фиксировал вызов "
                "news_mvp/batch.py::_evaluate, возврат news_mvp/funnel.py::Registry.match и решение "
                "news_mvp/models.py::check_decisions при наличии кандидатов. "
                "Блоки status.py получены повторным чтением снимков SQLite при подготовке кадров."]
    if collect:
        sections.append("news_mvp/collector.py · результат poll_sources · collect.json\n" + collect.rstrip())
    sections.append(f'docs/event-demo/status.py · снимок после сбора · collected --detail {code}\n' + before.rstrip())
    if prior_parse:
        if prior_traces:
            sections.append("Первая попытка · attempt-1/stages.log\n" + "\n\n".join(prior_traces))
        sections.append("news_mvp/parser.py · первая попытка · attempt-1/parse.json\n" + prior_parse.rstrip())
    if traces:
        trace_title = "docs/event-demo/show_run.py · исходная трасса · stages.log"
        if "та же статья, что A" in row_after:
            trace_title += " · общий разбор оригинала A"
        sections.append(trace_title + "\n" + "\n\n".join(traces))
    if parse:
        sections.append("news_mvp/parser.py · результат parse_pending · parse.json\n" + parse.rstrip())
    sections.append(f'docs/event-demo/status.py · конечный снимок · --detail {code}\n' + after.rstrip())

    # На кадры идут только фрагменты перечисленных выше оригиналов.
    counts = re.search(r'"discovered": \d+, "articles": \d+, "duplicates": \d+, "filtered": \d+', collect)
    batch_line = counts[0] if counts else first_line(collect, '"articles"')
    source_line = first_line(before, "Категории при сборе:") or first_line(before, "http")
    collected = ("collector.py · collect.json / status.py · снимок", [batch_line, row_before, source_line])
    if traces:
        header = current.splitlines()[0].strip()
        candidates = first_line(current, "Реестр:")
        score_line = first_line(current, "LLM 2")
        decision = score_line or first_line(current, "Завершён разбор:")
        modules = "funnel.py + models.py" if score_line else "funnel.py"
        processed = (modules + " · stages.log", [header, candidates, decision])
        if prior_error:
            processed = ("attempt-1/parse.json → stages.log", [prior_error, candidates, decision])
        elif "та же статья, что A" in row_after:
            processed = ("status.py + stages.log · общая статья A", [row_after, header, decision])
    else:
        processed = ("status.py · снимок SQLite", [row_after, first_line(after, "Последняя ошибка разбора:")])
    result_lines = [first_line(after, "Разбор live"), row_after, first_line(after, "Итог:") or first_line(after, "http")]
    entries = [collected, processed, ("status.py · конечный снимок SQLite", result_lines)]
    excerpts = {i: (source, [line for line in lines if line]) for i, (source, lines) in enumerate(entries, 1)}
    return excerpts, "\n\n".join(sections) + "\n"

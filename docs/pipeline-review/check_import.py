"""Прогон присланного pipeline.py на вымышленных данных и локальном HTTP-сервере."""

import argparse
import importlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import zipfile
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


PRINT_SHOP = "9900001010"
CAFE = "0100001022"
THIRD = "9900001035"


def xml_archive(documents):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("sample.xml", ("<Файл>" + "".join(documents) + "</Файл>").encode("utf-8"))
    return output.getvalue()


def company(inn, label, okved):
    return (f'<Документ ДатаСост="10.11.2026" КатСубМСП="1">'
            f'<ОргВклМСП ИННЮЛ="{inn}" НаимОрг="{label}"/><СведМН КодРегион="01"/>'
            f'<СвОКВЭД><СвОКВЭДОсн КодОКВЭД="{okved}"/></СвОКВЭД></Документ>')


def fixtures():
    records = [company(PRINT_SHOP, "Учебная типография", "18.12"), company(CAFE, "Учебное кафе", "56.10"),
               '<Документ><ИПВклМСП ИННФЛ="000000000184"/></Документ>']
    taxpayer = f'<СведНП ИННЮЛ="{PRINT_SHOP}" НаимОрг="Учебная типография"/>'
    debt = (f'<Документ ДатаСост="01.11.2026">{taxpayer}'
            '<СведНедоим НаимНалог="А" СумНедНалог="1000" СумПени="50" СумШтраф="0" ОбщСумНедоим="1050"/>'
            '<СведНедоим НаимНалог="Б" СумНедНалог="2000" СумПени="100" СумШтраф="0" ОбщСумНедоим="2100"/>'
            '</Документ>')
    accounts = (f'<Документ ДатаСост="31.12.2025">{taxpayer}'
                '<СведДохРасх СумДоход="1200000" СумРасход="900000"/></Документ>')
    # В опубликованном CSV заголовки позиционные. Для проверки распознавания заголовка достаточно пустой строки данных.
    csv_header = ",".join(f"G{i}" for i in range(1, 15))
    return {
        "/msp.zip": xml_archive(records), "/next.zip": xml_archive(records + [company(THIRD, "Учебная пекарня", "10.71")]),
        "/debt.zip": xml_archive([debt]), "/income.zip": xml_archive([accounts]),
        "/officers.csv": (csv_header + "\n" + ",".join(["1"] + [""] * 13) + "\n").encode("utf-8"),
    }


def run_pipeline(script, folder, base, archives):
    folder.mkdir(exist_ok=True)
    keys = ("MSP_URL", "DEBTAM_URL", "DISQUALIFIED_URL", "REVEXP_URL")
    config = "[FNS]\n" + "".join(f"{key}={base}/{name}\n" for key, name in zip(keys, archives))
    (folder / "config.ini").write_text(config, encoding="utf-8")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PIP_NO_INDEX="1", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
    return subprocess.run([sys.executable, str(script)], cwd=folder, env=env, capture_output=True,
                          encoding="utf-8", timeout=45)


def db_rows(folder, sql):
    path = (folder / "MSP.db").resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(sql).fetchall()


def probe(script, work):
    payloads = fixtures()
    visited = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            visited.append(self.path)
            if self.path not in payloads:
                self.send_error(503)
                return
            body = payloads[self.path]
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    endpoints = ["msp.zip", "debt.zip", "officers.csv", "income.zip"]
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            good = work / "complete"
            good.mkdir()
            (good / "bortnik_grants.csv").write_text(f"inn;project\n{PRINT_SHOP};A\n{CAFE};B\n", encoding="utf-8")
            (good / "pres_grants.csv").write_text(f"inn;project\n{PRINT_SHOP};A\n;B\n", encoding="utf-8")
            first = run_pipeline(script, good, base, endpoints)
            if first.returncode:
                raise RuntimeError(first.stdout + first.stderr)
            result = {
                "first_exit": first.returncode,
                "registry_by_type": db_rows(good, "SELECT type,COUNT(*) FROM final_ml_data GROUP BY type"),
                "print_shop_debt_flag_amount_income_expense": db_rows(
                    good, f"SELECT has_tax_debt,tax_debt_sum,revenue_sum,expense_sum FROM final_ml_data WHERE inn='{PRINT_SHOP}'"),
                "grants_flags_by_inn": db_rows(good, "SELECT inn,has_grants,has_pres_grant FROM final_ml_data ORDER BY inn"),
                "sources_marked_ok": [s.strip() for s in first.stdout.splitlines() if "[OK] ZIP" in s or "[OK] CSV" in s],
                "tables": db_rows(good, "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"),
            }
            try:
                db_rows(good, "SELECT inn,name FROM companies LIMIT 1")
            except sqlite3.OperationalError as error:
                result["app_startup_query"] = str(error)

            second = run_pipeline(script, good, base, ["next.zip", *endpoints[1:]])
            result["new_snapshot"] = {"exit": second.returncode, "next_zip_requested": "/next.zip" in visited,
                                      "stored_count": db_rows(good, "SELECT COUNT(*) FROM final_ml_data")[0][0]}

            partial = work / "no-enrichment"
            failed = run_pipeline(script, partial, base, ["msp.zip", "unavailable.zip", "unavailable.csv", "unavailable.zip"])
            result["enrichment_503"] = {"exit": failed.returncode, "final_message": failed.stdout.strip().splitlines()[-1],
                                        "debt_and_officer_flags": db_rows(partial,
                                            "SELECT has_tax_debt,has_disqualified_director FROM final_ml_data")}
            empty = work / "all-unavailable"
            failed = run_pipeline(script, empty, base, ["unavailable.zip"] * 4)
            result["all_503"] = {"exit": failed.returncode, "final_message": failed.stdout.strip().splitlines()[-1],
                                 "stored_count": db_rows(empty, "SELECT COUNT(*) FROM final_ml_data")[0][0]}
            return result
        finally:
            server.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pipeline", type=Path, help="Путь к проверяемому pipeline.py")
    script = parser.parse_args().pipeline.resolve(strict=True)
    for module in ("requests", "pandas", "openpyxl"):
        importlib.import_module(module)  # Проверка окружения до запуска автоустановки в присланном файле.
    with tempfile.TemporaryDirectory(prefix="psb-import-review-") as temp:
        print(json.dumps(probe(script, Path(temp)), ensure_ascii=False, indent=2))

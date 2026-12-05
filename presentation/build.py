"""Собрать презентацию в один независимый HTML и, по желанию, в PDF.

    python presentation/build.py         пересобрать psb-msp-defense.html
    python presentation/build.py --pdf   ещё и psb-msp-defense.pdf (Edge или Chrome без окна)

Править нужно deck.src.html: скриншоты и данные графиков подключаются из assets/
и при сборке встраиваются в итоговый файл, который открывается без сети и без папки assets.
"""

import argparse
import base64
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "deck.src.html"
OUTPUT = HERE / "psb-msp-defense.html"
PDF = HERE / "psb-msp-defense.pdf"
# Короткая колода для питча — та же обложка, шесть слайдов.
DECKS = ((SOURCE, OUTPUT, PDF),
         (HERE / "pitch.src.html", HERE / "psb-msp-pitch.html", HERE / "psb-msp-pitch.pdf"))
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".svg": "image/svg+xml"}
BROWSERS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
)


def inline(html: str) -> str:
    def image(match):
        path = HERE / match.group(1)
        data = base64.b64encode(path.read_bytes()).decode("ascii")
        return f'src="data:{MIME[path.suffix.lower()]};base64,{data}"'

    def script(match):
        code = (HERE / match.group(1)).read_text(encoding="utf-8")
        return "<script>\n" + code.replace("</script", "<\\/script") + "\n</script>"

    html = re.sub(r'src="(assets/[^"]+\.(?:png|jpe?g|webp|svg))"', image, html)
    html = re.sub(r'<script src="(assets/[^"]+\.js)"></script>', script, html)
    if "assets/" in html:
        leftover = sorted(set(re.findall(r'assets/[^"\s)]+', html)))
        raise SystemExit("Остались ссылки на внешние файлы: " + ", ".join(leftover))
    return html


def find_browser() -> str:
    for name in ("msedge", "chrome", "google-chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    for path in BROWSERS:
        if Path(path).is_file():
            return path
    raise SystemExit("Для PDF нужен Microsoft Edge или Google Chrome")


def export_pdf(html: Path, pdf: Path) -> None:
    with tempfile.TemporaryDirectory() as profile:
        subprocess.run([
            find_browser(), "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={profile}",
            "--no-pdf-header-footer", "--virtual-time-budget=10000", f"--print-to-pdf={pdf}", html.as_uri(),
        ], check=True, timeout=240, capture_output=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pdf", action="store_true", help="напечатать PDF после сборки HTML")
    args = parser.parse_args()
    for source, output, pdf in DECKS:
        output.write_text(inline(source.read_text(encoding="utf-8")), encoding="utf-8")
        print(f"{output.name}: {output.stat().st_size / 1024:.0f} КБ")
        if args.pdf:
            export_pdf(output, pdf)
            print(f"{pdf.name}: {pdf.stat().st_size / 1024:.0f} КБ")


if __name__ == "__main__":
    sys.exit(main())

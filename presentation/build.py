"""Собрать презентацию финальной защиты в самостоятельный файл.

    python presentation/build.py         пересобрать HTML финальной защиты
    python presentation/build.py --pdf   дополнительно сохранить PDF
    python presentation/build.py --all   то же для длинного черновика deck.src.html

Исходники: final.src.html — финальная защита на 5 минут (psb-msp-final.html),
deck.src.html — длинный черновик защиты с подробными расчётами (psb-msp-defense.html). Второй чек-поинт заморожен в checkpoint-2/ в том виде, в котором его показали;
его не пересобираем: pitch.src.html с показанной версией не совпадает.
При сборке скриншоты и данные графиков из assets/ встраиваются в каждый HTML. Радар риска
сначала записывается картинкой assets/radar.svg из assets/chart-data.js: он виден и в исходнике,
и в превью мессенджеров и почты, где JavaScript не запускается.
"""

import argparse
import base64
import html as htmllib
import json
import math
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
FINAL = HERE / "final.src.html"
DECKS = ((FINAL, HERE / "psb-msp-final.html", HERE / "psb-msp-final.pdf"), (SOURCE, OUTPUT, PDF))
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".svg": "image/svg+xml"}
RADAR_SECTORS = ("Фото и аэросъёмка", "Обучение", "Метрология", "Производство ЛА", "Приборы", "Авиаперевозки")
BROWSERS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
)


def write_radar() -> None:
    """Радар: сектор — вид деятельности, удалённость от центра — индекс риска. Луч вращается на CSS,
    при «уменьшить движение» в системе стоит на месте. Файл самодостаточен: стили и шрифты внутри."""
    raw = (HERE / "assets" / "chart-data.js").read_text(encoding="utf-8")
    points = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])["radar"]
    cx = cy = 320
    big_r, r0 = 262, 22
    step, start = 2 * math.pi / len(RADAR_SECTORS), -math.pi / 2

    def radius(risk):
        return r0 + (big_r - r0) * risk / 100

    def xy(r, a):
        return f"{cx + r * math.cos(a):.1f}", f"{cy + r * math.sin(a):.1f}"

    out = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="-48 0 744 640" width="744" height="640">',
        "<style>.ring{fill:none;stroke:rgba(255,255,255,.2)}.axis{stroke:rgba(255,255,255,.1)}"
        "text{font-family:'Segoe UI Variable Text','Segoe UI',system-ui,-apple-system,Roboto,Arial,sans-serif;font-weight:600}"
        ".lbl{font-size:20px;fill:#e8ebf7;dominant-baseline:central}"
        ".pct{font-size:17px;fill:#cdd3ee;font-variant-numeric:tabular-nums;paint-order:stroke;stroke:#141f5c;stroke-width:3px;stroke-linejoin:round}"
        f".sweep{{transform-origin:{cx}px {cy}px;animation:spin 9s linear infinite}}@keyframes spin{{to{{transform:rotate(360deg)}}}}"
        "@media (prefers-reduced-motion:reduce){.sweep{animation:none}}</style>",
    ]
    out += [f'<circle cx="{cx}" cy="{cy}" r="{radius(p):.1f}" class="ring"/>' for p in (25, 50, 75, 100)]
    for k in range(len(RADAR_SECTORS)):
        x, y = xy(big_r, start + k * step)
        out.append(f'<line x1="{cx}" y1="{cy}" x2="{x}" y2="{y}" class="axis"/>')
    out.append('<g class="sweep">')
    width = 0.045
    for k in range(16):
        a2 = start - k * width
        (x1, y1), (x2, y2) = xy(big_r, a2 - width), xy(big_r, a2)
        out.append(f'<path fill="#ff8a50" fill-opacity="{0.2 * (1 - k / 16):.3f}" '
                   f'd="M{cx},{cy}L{x1},{y1}A{big_r},{big_r} 0 0 1 {x2},{y2}Z"/>')
    out.append(f'<line x1="{cx}" y1="{cy}" x2="{cx}" y2="{cy - big_r}" stroke="#ffa26b" stroke-opacity=".55" stroke-width="1.5"/>')
    out.append("</g><g>")
    for sector, risk, jitter in points:
        a = start + sector * step + step * (0.05 + 0.9 * jitter)
        x, y = xy(radius(risk) + ((jitter * 7919) % 1 - 0.5) * 3, a)
        fill = "#ffa26b" if risk >= 65 else "#d8662f" if risk >= 40 else "#9a5333"
        out.append(f'<circle cx="{x}" cy="{y}" r="{2.8 if risk >= 65 else 2.2}" fill="{fill}"/>')
    out.append("</g>")
    for p in (25, 50, 75, 100):
        out.append(f'<text x="{cx - 8}" y="{cy - radius(p) - 5:.1f}" class="pct" text-anchor="end">{p} %</text>')
    for k, name in enumerate(RADAR_SECTORS):
        a = start + (k + 0.5) * step
        anchor = "start" if math.cos(a) > 0.25 else "end" if math.cos(a) < -0.25 else "middle"
        x, y = f"{cx + (big_r + 12) * math.cos(a):.1f}", f"{cy + (big_r + 22) * math.sin(a):.1f}"
        out.append(f'<text x="{x}" y="{y}" class="lbl" text-anchor="{anchor}">{htmllib.escape(name)}</text>')
    out.append("</svg>\n")
    (HERE / "assets" / "radar.svg").write_text("".join(out), encoding="utf-8")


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
    # Edge молча не перезаписывает PDF, открытый в другой программе. Проверяем заранее.
    if pdf.exists():
        try:
            pdf.open("r+b").close()
        except PermissionError:
            raise SystemExit(f"{pdf.name} открыт в другой программе. Закройте его и запустите сборку снова.")
    with tempfile.TemporaryDirectory() as profile:
        subprocess.run([
            find_browser(), "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={profile}",
            "--no-pdf-header-footer", "--virtual-time-budget=10000", f"--print-to-pdf={pdf}", html.as_uri(),
        ], check=True, timeout=240, capture_output=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pdf", action="store_true", help="напечатать PDF после сборки HTML")
    parser.add_argument("--all", action="store_true", help="пересобрать и длинный черновик deck.src.html")
    args = parser.parse_args()
    write_radar()
    for source, output, pdf in DECKS if args.all else DECKS[:1]:
        output.write_text(inline(source.read_text(encoding="utf-8")), encoding="utf-8")
        print(f"{output.name}: {output.stat().st_size / 1024:.0f} КБ")
        if args.pdf:
            export_pdf(output, pdf)
            print(f"{pdf.name}: {pdf.stat().st_size / 1024:.0f} КБ")


if __name__ == "__main__":
    sys.exit(main())

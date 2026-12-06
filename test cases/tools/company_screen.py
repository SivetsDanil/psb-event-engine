"""Снять штатную страницу компании из изолированных данных прогона. Нужен Firefox."""

import argparse
import base64
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from main import PortfolioHandler


@contextmanager
def serve_card(run):
    class Card(PortfolioHandler):
        workspace_path = run / "app.sqlite3"

    with ThreadingHTTPServer(("127.0.0.1", 0), Card) as server:
        server.registry_db = run / "registry.sqlite3"
        server.news_db = run / "news.sqlite3"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()


@contextmanager
def browser():
    """Marionette встроена в Firefox. Отдельный профиль удаляется после съёмки."""
    with socket.socket() as available:
        available.bind(("127.0.0.1", 0))
        port = available.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="psb-firefox-") as profile:
        Path(profile, "user.js").write_text(f'user_pref("marionette.port", {port});\n', encoding="utf-8")
        proc = subprocess.Popen(["firefox", "--headless", "--no-remote", "--profile", profile,
                                 "--marionette", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(150):
                try:
                    sock = socket.create_connection(("127.0.0.1", port), timeout=.4)
                    break
                except OSError:
                    if proc.poll() is not None:
                        raise RuntimeError("Firefox завершился при запуске")
                    time.sleep(.1)
            else:
                raise TimeoutError("Firefox не открыл порт Marionette")
            with sock, sock.makefile("rb") as stream:
                sock.settimeout(20)

                def read():
                    size = bytearray()
                    while True:
                        char = stream.read(1)
                        if char == b":":
                            return json.loads(stream.read(int(size)))
                        if not char:
                            raise ConnectionError("Соединение с Firefox закрыто")
                        size.extend(char)

                number = 0

                def command(action, **params):
                    nonlocal number
                    number += 1
                    body = json.dumps([0, number, "WebDriver:" + action, params]).encode()
                    sock.sendall(str(len(body)).encode() + b":" + body)
                    _, _, error, result = read()
                    if error:
                        raise RuntimeError(error["message"])
                    return result.get("value")

                read()
                command("NewSession")
                yield command
        finally:
            proc.terminate()
            proc.wait(timeout=10)


OPEN_ARTICLE = """
const article = Array.from(document.querySelectorAll('#signals .signal:first-child a'))
  .find(link => new URL(link.href).pathname.endsWith('/' + arguments[0] + '.html'));
if (!article) return false;
for (let node = article.parentElement; node; node = node.parentElement) {
  if (node.tagName === 'DETAILS') node.open = true;
}
return true;
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Каталог с тремя SQLite-файлами учебного прогона")
    parser.add_argument("--case", type=int, choices=(1, 2, 5), nargs="+", default=[1, 2],
                        help="1 и 2 для основного выпуска, 5 для отдельного уточнённого выпуска E")
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    root = args.run.resolve()
    if not all((root / name).is_file() for name in ("app.sqlite3", "news.sqlite3", "registry.sqlite3")):
        parser.error("Для съёмки нужен завершённый прогон с данными компаний, новостей и триггеров")
    cases = {1: ("A", "9900000017"), 2: ("B", "9900000024"), 5: ("E", "9900000017")}
    with serve_card(root) as base, browser() as command:
        command("SetWindowRect", width=1440, height=986)
        for case in args.case:
            slug, inn = cases[case]
            command("Navigate", url=base + "/company?" + urlencode({"source": "registry", "inn": inn}))
            for _ in range(25):
                if command("ExecuteScript", script=OPEN_ARTICLE, args=[slug]):
                    break
                time.sleep(.2)
            else:
                raise RuntimeError(f"В карточке {inn} не появилась подтверждённая публикация {slug}")
            command("ExecuteScript", script="document.querySelector('#signals').scrollIntoView({block:'nearest'});", args=[])
            # Штатная анимация входа длится 0,4 с. Снимок делается после её окончания.
            command("ExecuteAsyncScript", script="""const done = arguments[arguments.length - 1];
                Promise.all(document.getAnimations().map(animation => animation.finished.catch(() => {})))
                  .then(() => requestAnimationFrame(() => done(true)));""", args=[])
            png = base64.b64decode(command("TakeScreenshot", full=False))
            folder = args.out / f"case{case}"
            if case == 5:
                folder = folder / "clarified"
            output = folder / "05-company.png"
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(png)
            print(output)


if __name__ == "__main__":
    main()

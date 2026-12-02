import argparse
import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parent
FILES = (
    ".dockerignore", ".env.example", ".gitignore", "Dockerfile", "compose.yaml",
    "README.md", "ACCEPTANCE.md", "DELIVERY.md", "LAN-ACCEPTANCE.md", "prepare_lan.py", "provision_lan.py",
    "verify_lan.py",
    "server.py", "release_server.py", "test_mvp.py", "test_release.py", "start-release.cmd", "start-demo.cmd",
    "deploy/init-db.sh", "deploy/nginx.conf",
    "web/index.html", "web/app.js", "web/style.css",
    "web/release/index.html", "web/release/landing.css", "web/release/report.html",
    "web/release/console.html", "web/release/console.css", "web/release/console.js",
)


def main():
    parser = argparse.ArgumentParser(description="Собрать архив поставки Р135")
    parser.add_argument("--lan-report", help="Имя протокола LAN-RESULT-XXXXXXXX.md в папке проекта")
    args = parser.parse_args()
    files = FILES
    if args.lan_report:
        if not re.fullmatch(r"LAN-RESULT-[0-9A-F]{8}\.md", args.lan_report):
            parser.error("Укажите имя файла серии LAN-RESULT без пути.")
        if not (ROOT / args.lan_report).is_file():
            parser.error(f"Протокол {args.lan_report} отсутствует в папке проекта.")
        files = (*files, args.lan_report)
    destination = ROOT / "shifr-svyaz-r135-delivery.zip"
    temporary = destination.with_suffix(".zip.tmp")
    with ZipFile(temporary, "w", ZIP_DEFLATED) as archive:
        for item in files:
            archive.write(ROOT / item, "shifr-svyaz-r135/" + item)
    with ZipFile(temporary) as archive:
        if invalid := archive.testzip():
            raise RuntimeError(f"Invalid file in archive: {invalid}")
    temporary.replace(destination)
    print(destination)


if __name__ == "__main__":
    main()

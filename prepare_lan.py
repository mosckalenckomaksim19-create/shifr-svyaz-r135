"""Prepare the local Docker Compose test stand on a private IPv4 address."""

import argparse
import ipaddress
import os
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent
TLS = ROOT / "deploy" / "tls"
CA = ROOT / "deploy" / "lan-ca"
ENV = ROOT / ".env"
PRIVATE_RANGES = tuple(ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
SERVICES = ("nginx", "postgres", "mattermost")


def openssl_path():
    if command := shutil.which("openssl"):
        return command
    git_root = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git"
    for candidate in (git_root / "usr/bin/openssl.exe", git_root / "mingw64/bin/openssl.exe"):
        if candidate.is_file():
            return str(candidate)
    raise SystemExit("OpenSSL не найден. Нужен OpenSSL в PATH или установленный Git for Windows.")


def run(*args, **options):
    return subprocess.run(args, cwd=ROOT, check=True, **options)


def prepare_certificates(address, previous_address=None):
    certificate = TLS / "fullchain.pem"
    key = TLS / "privkey.pem"
    ca_certificate = CA / "r135-lan-ca.cer"
    ca_der = CA / "r135-lan-ca.der"
    existing = (certificate, key, ca_certificate, ca_der)
    if any(path.exists() for path in existing):
        if not all(path.is_file() for path in existing):
            raise SystemExit("В deploy найдена неполная настройка TLS. Сначала проверьте существующие файлы.")
        if previous_address is None:
            run(openssl_path(), "verify", "-CAfile", str(ca_certificate), "-verify_ip", address, str(certificate))
            return
        run(openssl_path(), "verify", "-CAfile", str(ca_certificate), "-verify_ip", previous_address, str(certificate))

    openssl = openssl_path()
    with tempfile.TemporaryDirectory(prefix="r135-lan-", dir=ROOT) as directory:
        temp = Path(directory)
        ca_key, ca_pem = temp / "ca.key", temp / "ca.pem"
        server_key, request = temp / "server.key", temp / "server.csr"
        leaf, extensions = temp / "server.pem", temp / "extensions.cnf"
        der = temp / "ca.der"
        extensions.write_text(
            "[server]\nbasicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n"
            f"subjectAltName=IP:{address}\n",
            encoding="ascii",
        )
        run(openssl, "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256",
            "-days", "30", "-subj", "/CN=R135 Temporary LAN Test CA", "-keyout", str(ca_key),
            "-out", str(ca_pem), "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign")
        run(openssl, "req", "-new", "-newkey", "rsa:2048", "-nodes", "-sha256",
            "-subj", f"/CN={address}", "-keyout", str(server_key), "-out", str(request))
        run(openssl, "x509", "-req", "-in", str(request), "-CA", str(ca_pem), "-CAkey", str(ca_key),
            "-CAcreateserial", "-out", str(leaf), "-days", "30", "-sha256",
            "-extfile", str(extensions), "-extensions", "server")
        run(openssl, "verify", "-CAfile", str(ca_pem), "-verify_ip", address, str(leaf))
        run(openssl, "x509", "-in", str(ca_pem), "-outform", "DER", "-out", str(der))
        TLS.mkdir(parents=True, exist_ok=True)
        CA.mkdir(parents=True, exist_ok=True)
        if previous_address is not None and certificate.exists():
            backup = Path(tempfile.mkdtemp(prefix="previous-", dir=CA))
            for path in existing:
                shutil.copy2(path, backup / path.name)
        for source, destination in zip((leaf, server_key, ca_pem, der), existing):
            source.replace(destination)


def prepare_env(address):
    if ENV.exists():
        return
    values = {
        "R135_HOST": address,
        "R135_POSTGRES_PASSWORD": secrets.token_hex(24),
        "R135_MM_DB_PASSWORD": secrets.token_hex(24),
        "R135_HANDOFF_DB_PASSWORD": secrets.token_hex(24),
        "R135_MATTERMOST_TEAM_ID": "",
    }
    with ENV.open("x", encoding="ascii", newline="\n") as file:
        for key, value in values.items():
            file.write(f"{key}={value}\n")


def update_env_address(previous_address, address):
    old_line = f"R135_HOST={previous_address}".encode("ascii")
    new_line = f"R135_HOST={address}".encode("ascii")
    lines = ENV.read_bytes().splitlines(keepends=True)
    index = next(i for i, line in enumerate(lines) if line.rstrip(b"\r\n") == old_line)
    lines[index] = new_line + lines[index][len(old_line):]
    with tempfile.TemporaryDirectory(prefix="r135-env-", dir=ROOT) as directory:
        updated = Path(directory) / "stand.env"
        updated.write_bytes(b"".join(lines))
        updated.replace(ENV)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address", required=True, type=ipaddress.IPv4Address, help="IPv4 сетевого адаптера ПК")
    parser.add_argument("--change-address", action="store_true", help="Обновить адрес тестового стенда и его TLS")
    parser.add_argument("--start", action="store_true", help="Поднять PostgreSQL, Mattermost и Nginx")
    args = parser.parse_args()
    if not any(args.address in network for network in PRIVATE_RANGES):
        parser.error("Укажите частный IPv4-адрес из ipconfig.")
    address = str(args.address)
    previous_address = None
    if ENV.is_file():
        host_lines = [line for line in ENV.read_text(encoding="utf-8").splitlines() if line.startswith("R135_HOST=")]
        if len(host_lines) != 1:
            parser.error("В существующем .env должна быть одна строка R135_HOST.")
        current_address = host_lines[0].partition("=")[2]
        if current_address != address:
            if not args.change_address:
                parser.error("В .env указан другой R135_HOST. Для смены адреса тестового стенда укажите --change-address.")
            try:
                previous_address = str(ipaddress.IPv4Address(current_address))
            except ipaddress.AddressValueError:
                parser.error("--change-address рассчитан на тестовый стенд с IPv4 в R135_HOST.")
    if args.start:
        platform = run("docker", "info", "--format", "{{.OSType}}", capture_output=True, text=True)
        if platform.stdout.strip() != "linux":
            parser.error("Docker Desktop должен использовать Linux containers.")
    prepare_certificates(address, previous_address)
    if previous_address is None:
        prepare_env(address)
    else:
        update_env_address(previous_address, address)
    run("docker", "compose", "config", "-q")
    if args.start:
        for service in SERVICES:
            print(f"Проверяю образ {service}…", flush=True)
            try:
                run("docker", "compose", "pull", "--policy", "missing", service)
            except subprocess.CalledProcessError:
                raise SystemExit(
                    f"Загрузка образа {service} прервана. Повторите команду запуска после восстановления соединения с Docker Hub."
                ) from None
        try:
            run("docker", "compose", "up", "-d", "--pull", "never", *SERVICES)
            if previous_address is not None:
                run("docker", "compose", "restart", "nginx")
            run("docker", "compose", "ps")
        except subprocess.CalledProcessError:
            raise SystemExit("Контейнеры не запустились. Проверьте сообщение Docker выше.") from None
    print(f"Mattermost: https://{address}/")
    print(f"Пульт после создания команды: https://{address}/shift/console/")
    print("Открытый сертификат тестового CA: deploy/lan-ca/r135-lan-ca.der")


if __name__ == "__main__":
    main()

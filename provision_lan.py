"""Configure the private Mattermost team and start the R135 handoff service."""

import getpass
import ipaddress
import json
import re
import ssl
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

from prepare_lan import CA, ENV, PRIVATE_RANGES, ROOT, run


TEAM = {"name": "shifr-r135", "display_name": "Шифр-связь Р135", "type": "I", "allow_open_invite": False}
CHANNELS = {
    "r135-general": "Общая диспетчерская",
    "r135-incidents": "Аварии и инциденты",
    "r135-biryulyovo": "Перегон Бирюлёво",
    "r135-schedule": "График движения МСК",
}


class APIError(Exception):
    def __init__(self, path, status, message):
        self.status = status
        super().__init__(f"Mattermost {path} (HTTP {status}): {message}")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, message, headers, new_url):
        return None


class Mattermost:
    def __init__(self, address):
        self.origin = f"https://{address}"
        context = ssl.create_default_context(cafile=str(CA / "r135-lan-ca.cer"))
        self.opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context), NoRedirect())
        self.token = None

    def request(self, path, body=None, optional=False):
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(self.origin + "/api/v4" + path, data=payload, headers=headers)
        try:
            with self.opener.open(request, timeout=8) as response:
                token = response.headers.get("Token")
                if path == "/users/login" and token:
                    self.token = token
                data = response.read()
                return json.loads(data) if data else None
        except HTTPError as error:
            if optional and error.code == 404:
                return None
            try:
                message = json.load(error).get("message", "неизвестная ошибка")
            except ValueError:
                message = "сервер ещё не готов или вернул ответ без JSON"
            raise APIError(path, error.code, message) from None

    def ensure_member(self, collection, user_id, **extra):
        if self.request(f"{collection}/{user_id}", optional=True) is None:
            self.request(collection, {"user_id": user_id, **extra})

    def ensure_user(self, username):
        email = username + "@r135.test"
        user = self.request("/users/username/" + username, optional=True)
        if user is None:
            password = getpass.getpass(f"Новый пароль {username}: ")
            if len(password) < 12:
                raise ValueError(f"Используйте для {username} пароль длиной от 12 символов.")
            if getpass.getpass("Повторите пароль: ") != password:
                raise ValueError("Пароли не совпадают.")
            user = self.request("/users", {"email": email, "username": username, "password": password})
        if user.get("email") != email or user.get("delete_at") or user.get("roles") != "system_user":
            raise ValueError(f"Аккаунт {username} уже занят или не является обычной тестовой учётной записью.")
        return user["id"]

    def provision(self, configured_team):
        self.request("/system/ping")
        login = input("Логин или почта администратора Mattermost: ").strip()
        try:
            admin = self.request("/users/login", {"login_id": login, "password": getpass.getpass("Пароль администратора: ")})
            if not self.token or "system_admin" not in admin.get("roles", "").split():
                raise ValueError("Для настройки нужна учётная запись системного администратора Mattermost.")
            if configured_team:
                team = self.request("/teams/" + configured_team)
            else:
                team = self.request("/teams/name/" + TEAM["name"], optional=True) or self.request("/teams", TEAM)
            if team["name"] != TEAM["name"] or team["type"] != "I":
                raise ValueError("Для этого прогона нужна закрытая команда shifr-r135.")
            team_id = team["id"]
            user_ids = [self.ensure_user(username) for username in ("shift-a", "shift-b")]
            for user_id in user_ids:
                self.ensure_member(f"/teams/{team_id}/members", user_id, team_id=team_id)
            for name, display_name in CHANNELS.items():
                channel = self.request(f"/teams/{team_id}/channels/name/{name}", optional=True)
                if channel is None:
                    channel = self.request("/channels", {
                        "team_id": team_id, "name": name, "display_name": display_name, "type": "P",
                    })
                if channel["type"] != "P" or channel["delete_at"]:
                    raise ValueError(f"Канал {name} должен быть закрытым и активным.")
                for user_id in user_ids:
                    self.ensure_member(f"/channels/{channel['id']}/members", user_id)
            return team_id
        finally:
            if self.token:
                try:
                    self.request("/users/logout", {})
                except (APIError, URLError):
                    pass
                self.token = None

    def wait_console(self):
        url = self.origin + "/shift/console/"
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                with self.opener.open(url, timeout=4) as response:
                    if b'id="task-form"' in response.read():
                        return url
            except (URLError, TimeoutError):
                time.sleep(2)
        raise ValueError("HTTPS-страница пульта пока не отвечает. Проверьте docker compose --profile handoff logs --tail=60 handoff nginx.")


def main():
    lines = ENV.read_text(encoding="utf-8").splitlines(keepends=True)
    hosts = [line.partition("=")[2].strip() for line in lines if line.startswith("R135_HOST=")]
    teams = [i for i, line in enumerate(lines) if line.startswith("R135_MATTERMOST_TEAM_ID=")]
    if len(hosts) != 1 or len(teams) != 1:
        raise ValueError("В .env должны быть по одной строке R135_HOST и R135_MATTERMOST_TEAM_ID.")
    address = ipaddress.IPv4Address(hosts[0])
    if not any(address in network for network in PRIVATE_RANGES):
        raise ValueError("Запустите настройку на частном IPv4-адресе испытательного стенда.")
    index = teams[0]
    configured = lines[index].partition("=")[2].strip()
    if configured and not re.fullmatch(r"[a-z0-9]{26}", configured):
        raise ValueError("Проверьте R135_MATTERMOST_TEAM_ID в .env.")
    mattermost = Mattermost(address)
    team_id = mattermost.provision(configured)
    if not configured:
        lines[index] = f"R135_MATTERMOST_TEAM_ID={team_id}\n"
        with tempfile.TemporaryDirectory(prefix="r135-team-", dir=ROOT) as directory:
            updated = Path(directory) / "stand.env"
            updated.write_text("".join(lines), encoding="utf-8", newline="\n")
            updated.replace(ENV)
    print("Закрытая команда, четыре канала и учётные записи shift-a и shift-b настроены.", flush=True)
    run("docker", "compose", "--profile", "handoff", "up", "-d", "--build", "handoff")
    run("docker", "compose", "--profile", "handoff", "ps")
    print("Пульт проверен по HTTPS: " + mattermost.wait_console())


if __name__ == "__main__":
    try:
        main()
    except (APIError, OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from None

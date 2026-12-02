"""Verify R135 through the deployed HTTPS console API with two test users."""

import argparse
import getpass
import ipaddress
import json
import ssl
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone
from http.cookiejar import CookieJar
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, HTTPSHandler, ProxyHandler, Request, build_opener

from prepare_lan import CA, ENV, PRIVATE_RANGES, ROOT, run
from provision_lan import NoRedirect


MOSCOW = timezone(timedelta(hours=3))


class APIError(Exception):
    def __init__(self, path, status, message):
        self.status = status
        super().__init__(f"{path} (HTTP {status}): {message}")


class Shift:
    def __init__(self, origin, context, username, password):
        self.origin = origin
        self.username = username
        self.password = password
        self.opener = build_opener(
            ProxyHandler({}), HTTPSHandler(context=context), NoRedirect(), HTTPCookieProcessor(CookieJar())
        )
        self.actor = None

    def request(self, path, body=None):
        headers = {"Accept": "application/json"}
        if self.actor:
            headers["X-R135-Actor"] = self.actor
        payload = None
        if body is not None:
            headers |= {"Origin": self.origin, "Content-Type": "application/json"}
            payload = json.dumps(body).encode("utf-8")
        request = Request(self.origin + "/shift/api/" + path, data=payload, headers=headers)
        try:
            with self.opener.open(request, timeout=6) as response:
                return json.load(response)
        except HTTPError as error:
            try:
                data = json.load(error)
                message = data.get("error", "ошибка сервера") if isinstance(data, dict) else "ошибка сервера"
            except ValueError:
                message = "сервер вернул ответ без JSON"
            raise APIError(path, error.code, message) from None

    def login(self):
        self.actor = None
        self.request("login", {"username": self.username, "password": self.password})
        profile = self.request("me")
        if not profile.get("mattermost"):
            raise ValueError("Пульт работает вне режима Mattermost. Проверьте конфигурацию handoff.")
        self.actor = profile["user"]
        return profile

    def chat(self, room, peer=""):
        return self.request("desk/chat?" + urlencode({"room": room, "peer": peer}))["messages"]

    def send(self, body, room, peer=""):
        self.request("desk/chat", {"body": body, "room": room, "peer": peer})

    def tasks(self):
        return self.request("tasks")["tasks"]


def must(condition, message):
    if not condition:
        raise ValueError(message)


def log_in(shift, timeout=65):
    deadline = time.monotonic() + timeout
    while True:
        try:
            return shift.login()
        except APIError as error:
            if error.status not in (502, 503, 504) or time.monotonic() >= deadline:
                raise
        except (URLError, TimeoutError):
            if time.monotonic() >= deadline:
                raise
        time.sleep(2)


def one_task(shift, marker):
    matches = [task for task in shift.tasks() if task["description"].startswith(marker + " ")]
    must(len(matches) == 1, f"{shift.username}: карточка {marker} отсутствует или найдена несколько раз.")
    return matches[0]


def verify_records(sender, recipient, marker):
    expected_group = {f"{marker} общий {index:02d}" for index in range(1, 6)}
    expected_direct = {f"{marker} личный {index:02d}" for index in range(6, 11)}
    for room, peer, expected in (("general", "", expected_group), ("direct", sender.actor, expected_direct)):
        delivered = {message["body"] for message in recipient.chat(room, peer) if message["sender"] == sender.actor}
        must(expected <= delivered, f"Канал {room}: отсутствуют контрольные сообщения.")
    incidents = recipient.chat("incidents")
    must(any(
        incident["sender"] == sender.actor and incident["body"] == marker + " учебный инцидент"
        and incident["severity"] == "high" and incident["location"] == "Учебный участок А"
        for incident in incidents
    ), "Инцидент с ожидаемыми приоритетом и местом отсутствует.")
    expected_events = [("pending", sender.actor), ("accepted", recipient.actor), ("done", recipient.actor)]
    out, incoming = one_task(sender, marker), one_task(recipient, marker)
    must(out["id"] == incoming["id"] and out["state"] == incoming["state"] == "done",
         "В двух сеансах должна быть одна и та же выполненная карточка.")
    for task in (out, incoming):
        must([(row["state"], row["actor"]) for row in task["events"]] == expected_events,
             "В журнале должны быть передача, приём и выполнение с ожидаемыми авторами.")
        times = [datetime.fromisoformat(row["created"]) for row in task["events"]]
        must(times == sorted(times), "Время событий передачи смены должно идти по порядку.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restart", action="store_true", help="Перезапустить контейнеры тестового стенда и сверить записи")
    args = parser.parse_args()
    hosts = [line.partition("=")[2].strip() for line in ENV.read_text(encoding="utf-8").splitlines()
             if line.startswith("R135_HOST=")]
    must(len(hosts) == 1, "В .env должна быть одна строка R135_HOST.")
    address = ipaddress.IPv4Address(hosts[0])
    must(any(address in subnet for subnet in PRIVATE_RANGES), "Требуется частный IPv4-адрес тестового стенда.")
    origin = f"https://{address}"
    context = ssl.create_default_context(cafile=str(CA / "r135-lan-ca.cer"))
    sender, recipient = [
        Shift(origin, context, username, getpass.getpass(f"Пароль {username}: "))
        for username in ("shift-a", "shift-b")
    ]
    profile, _ = log_in(sender), log_in(recipient)
    must(sender.actor != recipient.actor and recipient.actor in profile["members"], "Обе смены должны быть участниками команды.")

    marker = "LAN-R135-" + uuid.uuid4().hex[:8].upper()
    print(f"Две смены вошли по HTTPS. Записи прогона: {marker}", flush=True)
    for index in range(1, 6):
        sender.send(f"{marker} общий {index:02d}", "general")
    for index in range(6, 11):
        sender.send(f"{marker} личный {index:02d}", "direct", recipient.actor)
    sender.request("desk/incident", {
        "body": marker + " учебный инцидент", "severity": "high", "location": "Учебный участок А",
    })
    sender.request("tasks", {
        "train": "2418", "sector": "А", "event_at": datetime.now(MOSCOW).strftime("%Y-%m-%dT%H:%M"),
        "description": marker + " учебная задача", "next_action": "Уточнить время у дежурного",
        "priority": "high", "recipient": recipient.actor,
    })
    task = one_task(recipient, marker)
    must(task["state"] == "pending", "Новая карточка должна ждать приёма.")
    task_id = task["id"]
    try:
        sender.request(f"tasks/{task_id}/accept", {})
    except APIError as error:
        if error.status != 403:
            raise
    else:
        raise ValueError("Отправителю разрешено принять свою задачу.")
    recipient.request(f"tasks/{task_id}/accept", {})
    must(one_task(sender, marker)["state"] == "accepted", "Отправитель должен увидеть подтверждение приёма.")
    recipient.request(f"tasks/{task_id}/complete", {})
    verify_records(sender, recipient, marker)
    print("Получены 5 общих и 5 личных сообщений. Инцидент и три записи журнала подтверждены.", flush=True)

    restart_evidence = "Не проверено в этом прогоне."
    if args.restart:
        run("docker", "compose", "--profile", "handoff", "restart", "postgres", "mattermost", "handoff", "nginx")
        log_in(sender)
        log_in(recipient)
        verify_records(sender, recipient, marker)
        restart_evidence = "Сообщения, инцидент, карточка и журнал доступны после перезапуска четырёх контейнеров."
        print(restart_evidence, flush=True)

    result = ROOT / f"LAN-RESULT-{marker.removeprefix('LAN-R135-')}.md"
    result.write_text(
        f"# Сетевой прогон Р135\n\n"
        f"- Дата и время: {datetime.now(MOSCOW):%d.%m.%Y %H:%M} МСК.\n"
        f"- Адрес: `{origin}/shift/console/`.\n"
        f"- Метка записей: `{marker}`.\n"
        "- Две независимые учётные записи прошли вход по HTTPS с проверкой сертификата.\n"
        "- Mattermost: доставлены 5 общих и 5 личных сообщений, инцидент прочитан получателем.\n"
        "- Передача смены: карточку видят обе смены, отправитель не может её принять, авторы и время доступны в журнале.\n"
        f"- Перезапуск: {restart_evidence}\n\n"
        "Этот прогон выполнен одним клиентским компьютером через API. "
        "Отдельный прогон в браузере на двух физических устройствах и проверка отключения интернета остаются самостоятельными испытаниями.\n",
        encoding="utf-8",
    )
    print("Протокол: " + result.name)


if __name__ == "__main__":
    try:
        main()
    except (APIError, OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from None

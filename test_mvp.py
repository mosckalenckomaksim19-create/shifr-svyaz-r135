import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import CookieJar
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

import server


PASSWORD = "Test-password-r135"


class Client:
    def __init__(self, base):
        self.base = base
        self.opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))

    def request(self, path, body=None, origin=None, actor=None):
        headers = {}
        if body is not None:
            headers = {"Content-Type": "application/json", "Origin": origin or self.base}
        if actor is not None:
            headers["X-R135-Actor"] = actor
        req = Request(self.base + path, None if body is None else json.dumps(body).encode(), headers)
        try:
            response = self.opener.open(req, timeout=5)
        except HTTPError as exc:
            response = exc
        with response:
            data = response.read()
            return response.status, json.loads(data) if response.headers.get_content_type() == "application/json" else data

    def login(self, username, password=PASSWORD):
        return self.request("/api/login", {"username": username, "password": password})


class QuietHandler(server.Handler):
    def log_request(self, *args):
        pass


class MVPTest(unittest.TestCase):
    def setUp(self):
        descriptor, name = tempfile.mkstemp(prefix="r135-", suffix=".sqlite3")
        os.close(descriptor)
        path = Path(name)
        self.addCleanup(path.unlink, missing_ok=True)
        self.enterContext(patch.multiple(server, DATABASE="", SQLITE_PATH=path, ORIGIN="", MATTERMOST=""))
        with server.Handler.auth_lock:
            server.Handler.auth_failures.clear()
        server.init()
        for username in ("shift-a", "shift-b", "auditor"):
            server.create_account(username, PASSWORD)
        self.httpd = None
        self.addCleanup(self.stop)
        self.start()

    def start(self, port=0):
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", port), QuietHandler)
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever)
        self.thread.start()

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.thread.join()
            self.httpd = None

    def signed_in(self, username):
        client = Client(self.base)
        self.assertEqual(client.login(username)[0], 200)
        return client

    def incoming(self, client):
        status, response = client.request("/api/tasks")
        self.assertEqual(status, 200)
        return response["tasks"]

    def handoff(self, client, **changes):
        task = {
            "recipient": "shift-b",
            "train": "2418",
            "sector": "Участок А",
            "event_at": "2026-12-01T15:40",
            "description": "Уточнить время прибытия",
            "next_action": "Проверить отметку о прибытии",
            "priority": "high",
        }
        return client.request("/api/tasks", task | changes)[0]

    def test_assets_and_authentication(self):
        client = Client(self.base)
        for path, content in (("/", b"<html"), ("/app.js", b'api("tasks")'), ("/style.css", b":root")):
            status, body = client.request(path)
            self.assertEqual(status, 200)
            self.assertIn(content, body)
        self.assertEqual(client.request("/api/me")[0], 401)
        self.assertEqual(client.login("shift-a", "wrong")[0], 401)
        self.assertEqual(client.login("shift-a")[0], 200)
        self.assertEqual(client.request("/api/me")[1]["user"], "shift-a")
        self.assertEqual(client.request("/api/logout", {})[0], 200)
        self.assertEqual(client.request("/api/me")[0], 401)

    def test_ten_messages_and_private_conversation(self):
        outgoing = self.signed_in("shift-a")
        incoming = self.signed_in("shift-b")
        third_party = self.signed_in("auditor")
        expected = [f"Контрольное сообщение {i}" for i in range(10)]
        for index, body in enumerate(expected):
            self.assertEqual(outgoing.request("/api/messages", {"recipient": "shift-b" if index % 2 else "", "body": body})[0], 200)
        self.assertEqual([msg["body"] for msg in incoming.request("/api/messages")[1]["messages"]], expected)
        self.assertEqual([msg["body"] for msg in third_party.request("/api/messages")[1]["messages"]], expected[::2])

    def test_tab_with_previous_account_cannot_use_replaced_session(self):
        client = self.signed_in("shift-a")
        self.assertEqual(client.login("shift-b")[0], 200)
        requests = (
            ("/api/tasks", None),
            ("/api/messages", {"body": "Отправлено из старой вкладки"}),
            ("/api/logout", {}),
        )
        for endpoint, body in requests:
            status, result = client.request(endpoint, body, actor="shift-a")
            self.assertEqual((status, result["code"]), (409, "session_changed"))
        self.assertEqual(client.request("/api/me")[1]["user"], "shift-b")
        self.assertEqual(client.request("/api/messages", actor="shift-b")[1]["messages"], [])

    def test_full_handoff_and_rejected_actions(self):
        outgoing = self.signed_in("shift-a")
        incoming = self.signed_in("shift-b")
        third_party = self.signed_in("auditor")
        self.assertEqual(self.handoff(outgoing, event_at="2026-13-01T15:40"), 400)
        self.assertEqual(self.handoff(outgoing, next_action=""), 400)
        self.assertEqual(self.handoff(outgoing, recipient="shift-a"), 400)
        self.assertEqual(outgoing.request("/api/messages", {"body": "Внешний запрос"}, origin="https://invalid.example")[0], 403)
        self.assertEqual(self.handoff(outgoing), 200)
        task, = self.incoming(incoming)
        endpoint = "/api/tasks/" + task["id"]
        self.assertEqual(task["state"], "pending")
        self.assertEqual(task["next_action"], "Проверить отметку о прибытии")
        self.assertEqual(self.incoming(third_party), [])
        self.assertEqual(third_party.request(endpoint + "/accept", {})[0], 404)
        self.assertEqual(outgoing.request(endpoint + "/accept", {})[0], 403)
        self.assertEqual(incoming.request(endpoint + "/complete", {})[0], 409)
        self.assertEqual(incoming.request(endpoint + "/accept", {})[0], 200)
        self.assertEqual(self.incoming(outgoing)[0]["state"], "accepted")
        self.assertEqual(incoming.request(endpoint + "/complete", {})[0], 200)
        completed, = self.incoming(outgoing)
        self.assertEqual(completed["state"], "done")
        self.assertEqual([(event["state"], event["actor"]) for event in completed["events"]], [
            ("pending", "shift-a"), ("accepted", "shift-b"), ("done", "shift-b"),
        ])

    def test_parallel_accept_is_recorded_once(self):
        outgoing = self.signed_in("shift-a")
        sessions = [self.signed_in("shift-b") for _ in range(2)]
        self.assertEqual(self.handoff(outgoing), 200)
        endpoint = "/api/tasks/" + self.incoming(outgoing)[0]["id"] + "/accept"
        ready = threading.Barrier(2)

        def accept(client):
            ready.wait(timeout=5)
            return client.request(endpoint, {})[0]

        with ThreadPoolExecutor(2) as pool:
            statuses = sorted(pool.map(accept, sessions))
        self.assertEqual(statuses, [200, 409])
        self.assertEqual([e["state"] for e in self.incoming(outgoing)[0]["events"]], ["pending", "accepted"])

    def test_persistence_after_restart(self):
        outgoing = self.signed_in("shift-a")
        incoming = self.signed_in("shift-b")
        self.assertEqual(self.handoff(outgoing), 200)
        self.assertEqual(outgoing.request("/api/messages", {"body": "Сохранить после перезапуска"})[0], 200)
        endpoint = "/api/tasks/" + self.incoming(incoming)[0]["id"] + "/accept"
        self.assertEqual(incoming.request(endpoint, {})[0], 200)
        port = self.httpd.server_port
        self.stop()
        server.init()
        self.start(port)
        self.assertEqual(incoming.request("/api/me")[0], 200)
        self.assertEqual(self.incoming(outgoing)[0]["state"], "accepted")
        self.assertEqual(incoming.request("/api/messages")[1]["messages"][0]["body"], "Сохранить после перезапуска")


if __name__ == "__main__":
    unittest.main()

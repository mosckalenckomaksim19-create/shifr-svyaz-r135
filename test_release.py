import threading
import unittest

import release_server
import server
import test_mvp


class QuietReleaseHandler(release_server.ReleaseHandler):
    def log_request(self, *args):
        pass


class ReleaseTest(test_mvp.MVPTest):
    def start(self, port=0):
        release_server.initialize()
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", port), QuietReleaseHandler)
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever)
        self.thread.start()

    def test_delivery_pages_and_assets(self):
        client = test_mvp.Client(self.base)
        for path, content in (
            ("/", b'href="console/"'),
            ("/landing.css", b".topbar"),
            ("/console/", b"tasksListContainer"),
            ("/console/console.css", b".shift-layout"),
            ("/console/console.js", b"api(\"desk/incident\""),
            ("/report", b'id="tests"'),
        ):
            status, body = client.request(path)
            self.assertEqual(status, 200)
            self.assertIn(content, body)

    def test_named_channels_and_persisted_incident(self):
        sender = self.signed_in("shift-a")
        recipient = self.signed_in("shift-b")
        for room in release_server.ROOMS:
            response, _ = sender.request("/api/desk/chat", {"room": room, "body": "Контрольное " + room})
            self.assertEqual(response, 200)
        event = {"severity": "high", "location": "Учебный участок", "body": "Проверка канала"}
        self.assertEqual(sender.request("/api/desk/incident", event)[0], 200)
        self.assertEqual(sender.request("/api/desk/incident", event | {"severity": "invalid"})[0], 400)
        port = self.httpd.server_port
        self.stop()
        self.start(port)
        for room in release_server.ROOMS:
            messages = recipient.request("/api/desk/chat?room=" + room)[1]["messages"]
            self.assertEqual(messages[0]["body"], "Контрольное " + room)
            self.assertEqual(len(messages), 2 if room == "incidents" else 1)
            if room == "incidents":
                self.assertEqual({key: messages[-1][key] for key in event}, event)

    def test_private_dialog_and_incident_authentication(self):
        anonymous = test_mvp.Client(self.base)
        alice = self.signed_in("shift-a")
        bob = self.signed_in("shift-b")
        outsider = self.signed_in("auditor")
        self.assertEqual(anonymous.request("/api/desk/chat?room=incidents")[0], 401)
        private = {"room": "direct", "peer": "shift-b", "body": "Личное сообщение"}
        self.assertEqual(alice.request("/api/desk/chat", private)[0], 200)
        self.assertEqual(bob.request("/api/desk/chat?room=direct&peer=shift-a")[1]["messages"][0]["body"], private["body"])
        self.assertEqual(outsider.request("/api/desk/chat?room=direct&peer=shift-a")[1]["messages"], [])
        self.assertEqual(outsider.request("/api/desk/chat?room=direct&peer=shift-b")[1]["messages"], [])
        self.assertEqual(alice.request("/api/desk/chat", private | {"peer": "shift-a"})[0], 400)


if __name__ == "__main__":
    unittest.main()

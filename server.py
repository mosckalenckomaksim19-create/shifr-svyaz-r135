import argparse
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener


ROOT = Path(__file__).resolve().parent
DATABASE = os.getenv("R135_DATABASE_URL", "")
SQLITE_PATH = Path(os.getenv("R135_DB", str(ROOT / "data" / "r135.sqlite3")))
MATTERMOST = os.getenv("R135_MATTERMOST_URL", "").rstrip("/")
ORIGIN = os.getenv("R135_ORIGIN", "").rstrip("/")
TEAM = os.getenv("R135_MATTERMOST_TEAM_ID", "")
SESSION_AGE = 8 * 3600
LOCAL_HTTP = build_opener(ProxyHandler({}))
SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (id TEXT PRIMARY KEY, credential TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
    sid TEXT PRIMARY KEY, actor TEXT NOT NULL, auth_token TEXT NOT NULL, expires BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY, sender TEXT NOT NULL, recipient TEXT NOT NULL, body TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, sender TEXT NOT NULL, recipient TEXT NOT NULL, train TEXT NOT NULL,
    sector TEXT NOT NULL, event_at TEXT NOT NULL, description TEXT NOT NULL, next_action TEXT NOT NULL,
    priority TEXT NOT NULL, state TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    task TEXT NOT NULL REFERENCES tasks(id), state TEXT NOT NULL, actor TEXT NOT NULL, created TEXT NOT NULL,
    PRIMARY KEY (task, state)
);
"""


class APIError(Exception):
    def __init__(self, status, message, code=None):
        self.status = status
        self.code = code
        super().__init__(message)


@contextmanager
def db():
    if DATABASE:
        import psycopg
        from psycopg.rows import dict_row

        conn = psycopg.connect(DATABASE, row_factory=dict_row)
    else:
        SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(SQLITE_PATH, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
    try:
        with conn:
            yield lambda sql, params=(): conn.execute(sql.replace("?", "%s") if DATABASE else sql, params)
    finally:
        conn.close()


def init():
    with db() as run:
        for statement in SCHEMA.split(";"):
            if statement.strip():
                run(statement)


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1).hex()


def create_account(username, password):
    if not re.fullmatch(r"[a-z0-9._-]{3,48}", username) or not 12 <= len(password) <= 128:
        raise ValueError("Логин: 3–48 латинских символов. Пароль: 12–128 символов.")
    salt = secrets.token_bytes(16)
    with db() as run:
        if run("SELECT id FROM accounts WHERE id=?", (username,)).fetchone():
            return False
        run("INSERT INTO accounts VALUES (?, ?)", (username, salt.hex() + ":" + password_hash(password, salt)))
    return True


def mm(path, token="", body=None):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = Request(MATTERMOST + "/api/v4" + path, None if body is None else json.dumps(body).encode(), headers)
    try:
        with LOCAL_HTTP.open(req, timeout=5) as response:
            return json.load(response), response.headers.get("Token", "")
    except HTTPError as exc:
        if exc.code in (400, 401, 403, 404):
            raise APIError(401, "Mattermost не подтвердил доступ.") from exc
        raise APIError(503, "Mattermost временно недоступен.") from exc
    except (URLError, TimeoutError, ValueError) as exc:
        raise APIError(503, "Mattermost временно недоступен.") from exc


def teammates(token):
    if not MATTERMOST:
        with db() as run:
            return {row["id"]: row["id"] for row in run("SELECT id FROM accounts ORDER BY id")}
    members = {}
    for page in range(10):
        users, _ = mm(f"/users?in_team={TEAM}&page={page}&per_page=100", token)
        members.update({user["id"]: user["username"] for user in users if not user.get("delete_at") and not user.get("is_bot")})
        if len(users) < 100:
            break
    return members


def login(username, password):
    if MATTERMOST:
        user, token = mm("/users/login", body={"login_id": username, "password": password})
        if not token or user.get("delete_at") or user["id"] not in teammates(token):
            raise APIError(403, "Вход доступен участникам рабочей команды.")
        return user["id"], token
    with db() as run:
        row = run("SELECT credential FROM accounts WHERE id=?", (username,)).fetchone()
    salt, expected = row["credential"].split(":") if row else ("0" * 32, "0" * 128)
    if not hmac.compare_digest(password_hash(password, bytes.fromhex(salt)), expected) or not row:
        raise APIError(401, "Неверный логин или пароль.")
    return username, ""


def field(data, name, limit, required=True):
    value = data.get(name, "")
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise APIError(400, "Проверьте заполнение поля " + name + ".")
    return value.strip()


class Handler(BaseHTTPRequestHandler):
    auth_failures = {}
    auth_lock = threading.Lock()

    def reply(self, status, payload, mime="application/json; charset=utf-8", cookie=None):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(payload)

    def cookie(self, sid, age):
        secure = "; Secure" if ORIGIN.startswith("https://") else ""
        path = "/shift/" if MATTERMOST else "/"
        return f"r135_session={sid}; Path={path}; Max-Age={age}; HttpOnly; SameSite=Strict{secure}"

    def session_id(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        return cookie["r135_session"].value if "r135_session" in cookie else ""

    def authorize(self):
        with db() as run:
            row = run("SELECT actor, auth_token FROM sessions WHERE sid=? AND expires>?", (self.session_id(), int(time.time()))).fetchone()
        if row is None:
            raise APIError(401, "Войдите в систему.")
        if MATTERMOST:
            user, _ = mm("/users/me", row["auth_token"])
            if user.get("delete_at") or user["id"] != row["actor"] or row["actor"] not in teammates(row["auth_token"]):
                raise APIError(403, "Вход доступен участникам рабочей команды.")
        return row["actor"], row["auth_token"]

    def data(self):
        origin = self.headers.get("Origin")
        expected = ORIGIN or "http://" + self.headers.get("Host", "")
        if origin != expected:
            raise APIError(403, "Источник запроса не совпадает с адресом стенда.")
        if self.headers.get_content_type() != "application/json":
            raise APIError(415, "Ожидается JSON.")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192:
                raise APIError(413, "Недопустимый размер запроса.")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError()
            return data
        except (ValueError, UnicodeError) as exc:
            raise APIError(400, "Некорректный запрос.") from exc

    def start_session(self, data):
        username = field(data, "username", 128)
        password = field(data, "password", 128)
        if password != data["password"]:
            password = data["password"]
        now = int(time.time())
        key = self.client_address[0]
        with self.auth_lock:
            recent = {ip: hits for ip, hits in self.auth_failures.items() if hits and hits[-1] > now - 60}
            hits = [when for when in recent.get(key, []) if when > now - 60]
            if len(hits) >= 20:
                raise APIError(429, "Слишком много попыток. Повторите через минуту.")
            recent[key] = hits + [now]
            self.auth_failures.clear()
            self.auth_failures.update(recent)
        actor, token = login(username, password)
        with self.auth_lock:
            if now in self.auth_failures.get(key, ()):
                self.auth_failures[key].remove(now)
        sid = secrets.token_urlsafe(32)
        with db() as run:
            run("DELETE FROM sessions WHERE expires<=? OR sid=?", (now, self.session_id()))
            run("INSERT INTO sessions VALUES (?, ?, ?, ?)", (sid, actor, token, now + SESSION_AGE))
        self.reply(200, {"user": actor}, cookie=self.cookie(sid, SESSION_AGE))

    def get_api(self, path, actor, token):
        if path == "/api/me":
            return {"user": actor, "members": teammates(token), "mattermost": bool(MATTERMOST)}
        with db() as run:
            if path == "/api/messages" and not MATTERMOST:
                rows = run("SELECT * FROM messages WHERE recipient='' OR sender=? OR recipient=? ORDER BY created DESC, id DESC LIMIT 200", (actor, actor))
                return {"messages": list(reversed([dict(row) for row in rows]))}
            if path == "/api/tasks":
                rows = run("""SELECT t.*, e.state AS event_state, e.actor AS event_actor, e.created AS event_created
                    FROM tasks t JOIN events e ON e.task=t.id WHERE t.sender=? OR t.recipient=?
                    ORDER BY t.created DESC, t.id DESC,
                        CASE e.state WHEN 'pending' THEN 0 WHEN 'accepted' THEN 1 ELSE 2 END""", (actor, actor))
                tasks = {}
                for row in rows:
                    values = dict(row)
                    event = {key: values.pop("event_" + key) for key in ("state", "actor", "created")}
                    tasks.setdefault(values["id"], dict(values, events=[]))["events"].append(event)
                return {"tasks": list(tasks.values())}
        raise APIError(404, "Раздел не найден.")

    def post_api(self, path, data, actor, token):
        if path == "/api/logout":
            with db() as run:
                run("DELETE FROM sessions WHERE sid=?", (self.session_id(),))
            if MATTERMOST:
                try:
                    mm("/users/logout", token, {})
                except APIError:
                    pass
            self.reply(200, {"ok": True}, cookie=self.cookie("", 0))
            return
        if path == "/api/messages" and not MATTERMOST:
            recipient = field(data, "recipient", 64, required=False)
            if recipient and (recipient == actor or recipient not in teammates(token)):
                raise APIError(400, "Выберите получателя.")
            with db() as run:
                run("INSERT INTO messages VALUES (?, ?, ?, ?, ?)", (uuid.uuid4().hex, actor, recipient, field(data, "body", 1000), stamp()))
        elif path == "/api/tasks":
            recipient = field(data, "recipient", 64)
            if recipient == actor or recipient not in teammates(token):
                raise APIError(400, "Выберите другого участника команды.")
            event_at = field(data, "event_at", 20)
            try:
                datetime.strptime(event_at, "%Y-%m-%dT%H:%M")
            except ValueError as exc:
                raise APIError(400, "Укажите дату и время события.") from exc
            priority = field(data, "priority", 10)
            if priority not in ("normal", "high"):
                raise APIError(400, "Выберите приоритет.")
            values = [field(data, key, limit) for key, limit in (("train", 32), ("sector", 100), ("description", 1000), ("next_action", 500))]
            task_id, created = uuid.uuid4().hex, stamp()
            with db() as run:
                run("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (task_id, actor, recipient, values[0], values[1], event_at, values[2], values[3], priority, "pending", created))
                run("INSERT INTO events VALUES (?, ?, ?, ?)", (task_id, "pending", actor, created))
        elif match := re.fullmatch(r"/api/tasks/([a-f0-9]{32})/(accept|complete)", path):
            task_id, action = match.groups()
            before, after = ("pending", "accepted") if action == "accept" else ("accepted", "done")
            with db() as run:
                task = run("SELECT sender, recipient FROM tasks WHERE id=?", (task_id,)).fetchone()
                if task is None or actor not in (task["sender"], task["recipient"]):
                    raise APIError(404, "Карточка не найдена.")
                if actor != task["recipient"]:
                    raise APIError(403, "Действие доступно принимающей смене.")
                updated = run("UPDATE tasks SET state=? WHERE id=? AND state=?", (after, task_id, before))
                if updated.rowcount != 1:
                    raise APIError(409, "Статус уже изменился. Обновите список.")
                run("INSERT INTO events VALUES (?, ?, ?, ?)", (task_id, after, actor, stamp()))
        else:
            raise APIError(404, "Раздел не найден.")
        self.reply(200, {"ok": True})

    def dispatch(self, post=False):
        path = urlsplit(self.path).path
        files = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}
        try:
            if not post and path in files:
                name, mime = files[path]
                self.reply(200, (ROOT / "web" / name).read_bytes(), mime + "; charset=utf-8")
                return
            if not path.startswith("/api/"):
                raise APIError(404, "Раздел не найден.")
            data = self.data() if post else {}
            if post and path == "/api/login":
                self.start_session(data)
                return
            if post and path == "/api/logout":
                try:
                    actor, token = self.authorize()
                except APIError:
                    actor, token = "", ""
            else:
                actor, token = self.authorize()
            expected_actor = self.headers.get("X-R135-Actor")
            if expected_actor is not None and expected_actor != actor:
                raise APIError(409, "Активная учётная запись изменилась в другой вкладке.", "session_changed")
            if post:
                self.post_api(path, data, actor, token)
            else:
                self.reply(200, self.get_api(path, actor, token))
        except APIError as exc:
            payload = {"error": str(exc)}
            if exc.code:
                payload["code"] = exc.code
            self.reply(exc.status, payload)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            self.log_error("Unhandled %s", type(exc).__name__)
            self.reply(500, {"error": "Ошибка сервера."})

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch(post=True)


def main(handler=Handler, initialize=init):
    parser = argparse.ArgumentParser(description="Шифр-связь, учебный стенд")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--add-user")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--open", action="store_true", help="Открыть локальную страницу после запуска")
    args = parser.parse_args()
    if MATTERMOST and (not ORIGIN.startswith("https://") or not re.fullmatch(r"[a-z0-9]{26}", TEAM)):
        parser.error("Для Mattermost укажите HTTPS-адрес R135_ORIGIN и ID команды R135_MATTERMOST_TEAM_ID.")
    if args.demo and (MATTERMOST or args.host != "127.0.0.1"):
        parser.error("Режим --demo предназначен для localhost.")
    if args.open and args.host != "127.0.0.1":
        parser.error("--open доступен для локального запуска.")
    initialize()
    if args.add_user:
        password = getpass.getpass("Пароль: ")
        if password != getpass.getpass("Повторите пароль: "):
            parser.error("Пароли различаются.")
        print("Учётная запись создана." if create_account(args.add_user, password) else "Учётная запись уже существует.")
        return
    if args.demo:
        for user in ("shift-a", "shift-b"):
            if create_account(user, "Demo-" + user + "-2026"):
                print(user + " / Demo-" + user + "-2026", flush=True)
    server = ThreadingHTTPServer((args.host, args.port), handler)
    if args.open:
        import webbrowser

        webbrowser.open(f"http://127.0.0.1:{server.server_port}/")
    print(f"Шифр-связь: {args.host}:{server.server_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

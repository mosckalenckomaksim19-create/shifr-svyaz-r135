"""Server for the R135 dispatcher console and handover materials."""

import uuid
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import server


ROOT = server.ROOT / "web" / "release"
ROOMS = {
    "general": "r135-general",
    "incidents": "r135-incidents",
    "biryulyovo": "r135-biryulyovo",
    "schedule": "r135-schedule",
}
SEVERITIES = ("warning", "high", "critical")
SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_messages (
    id TEXT PRIMARY KEY, room TEXT NOT NULL, sender TEXT NOT NULL, recipient TEXT NOT NULL,
    body TEXT NOT NULL, severity TEXT NOT NULL, location TEXT NOT NULL, created TEXT NOT NULL
)
"""
FILES = {
    "/": ("index.html", "text/html"),
    "/landing.css": ("landing.css", "text/css"),
    "/console/": ("console.html", "text/html"),
    "/console/console.css": ("console.css", "text/css"),
    "/console/console.js": ("console.js", "text/javascript"),
    "/report": ("report.html", "text/html"),
}


def conversation(data, actor, token):
    room = server.field(data, "room", 24)
    if room in ROOMS:
        return room, ""
    if room == "direct":
        peer = server.field(data, "peer", 64)
        if peer != actor and peer in server.teammates(token):
            return room, peer
    raise server.APIError(400, "Выберите доступный канал или собеседника.")


def channel_id(room, peer, actor, token, create=False):
    if room == "direct":
        if create:
            channel, _ = server.mm("/channels/direct", token, [actor, peer])
        else:
            direct_name = "__".join(sorted((actor, peer)))
            channels, _ = server.mm("/users/" + actor + "/teams/" + server.TEAM + "/channels", token)
            channel = next((item for item in channels if item["type"] == "D" and item["name"] == direct_name), None)
            if channel is None:
                return None
    else:
        slug = ROOMS[room]
        try:
            channel, _ = server.mm("/teams/" + server.TEAM + "/channels/name/" + slug, token)
        except server.APIError as error:
            if error.status == 401:
                raise server.APIError(503, "Добавьте пользователя в рабочий канал Mattermost " + slug + ".") from error
            raise
    return channel["id"]


def read_chat(room, peer, actor, token):
    if server.MATTERMOST:
        channel = channel_id(room, peer, actor, token)
        if channel is None:
            return []
        page, _ = server.mm("/channels/" + channel + "/posts?page=0&per_page=50", token)
        messages = []
        for post_id in reversed(page["order"]):
            post = page["posts"][post_id]
            props = post.get("props") or {}
            severity = str(props.get("r135_severity", ""))
            messages.append({
                "id": post_id, "sender": post["user_id"], "body": post["message"],
                "severity": severity if severity in SEVERITIES else "",
                "location": str(props.get("r135_location", "")),
                "created": datetime.fromtimestamp(post["create_at"] / 1000, timezone.utc).isoformat(),
            })
        return messages

    with server.db() as run:
        if room == "general":
            rows = run("""SELECT id, sender, body, '' AS severity, '' AS location, created
                FROM messages WHERE recipient='' ORDER BY created DESC, id DESC LIMIT 50""")
        elif room == "direct":
            rows = run("""SELECT id, sender, body, '' AS severity, '' AS location, created
                FROM messages WHERE (sender=? AND recipient=?) OR (sender=? AND recipient=?)
                ORDER BY created DESC, id DESC LIMIT 50""", (actor, peer, peer, actor))
        else:
            rows = run("""SELECT id, sender, body, severity, location, created FROM desk_messages
                WHERE room=? ORDER BY created DESC, id DESC LIMIT 50""", (room,))
        return list(reversed([dict(row) for row in rows]))


def write_chat(room, peer, actor, token, body, severity="", location=""):
    if server.MATTERMOST:
        channel = channel_id(room, peer, actor, token, create=True)
        post = {"channel_id": channel, "message": body}
        if severity:
            post["props"] = {"r135_severity": severity, "r135_location": location}
        server.mm("/posts", token, post)
        return

    message_id, created = uuid.uuid4().hex, server.stamp()
    with server.db() as run:
        if room in ("general", "direct"):
            run("INSERT INTO messages VALUES (?, ?, ?, ?, ?)", (message_id, actor, peer, body, created))
        else:
            run("INSERT INTO desk_messages VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (message_id, room, actor, peer, body, severity, location, created))


class ReleaseHandler(server.Handler):
    def dispatch(self, post=False):
        path = urlsplit(self.path).path
        if not post and path in FILES:
            name, mime = FILES[path]
            try:
                payload = (ROOT / name).read_bytes()
            except OSError:
                self.reply(500, {"error": "Файлы комплекта поставки недоступны."})
                return
            self.reply(200, payload, mime + "; charset=utf-8")
            return
        super().dispatch(post)

    def get_api(self, path, actor, token):
        if path == "/api/desk/chat":
            query = {key: values[0] for key, values in parse_qs(urlsplit(self.path).query).items()}
            room, peer = conversation(query, actor, token)
            return {"messages": read_chat(room, peer, actor, token)}
        return super().get_api(path, actor, token)

    def post_api(self, path, data, actor, token):
        if path == "/api/desk/chat":
            room, peer = conversation(data, actor, token)
            write_chat(room, peer, actor, token, server.field(data, "body", 1000))
        elif path == "/api/desk/incident":
            severity = server.field(data, "severity", 16)
            if severity not in SEVERITIES:
                raise server.APIError(400, "Выберите приоритет инцидента.")
            location = server.field(data, "location", 160)
            body = server.field(data, "body", 1000)
            write_chat("incidents", "", actor, token, body, severity, location)
        else:
            return super().post_api(path, data, actor, token)
        self.reply(200, {"ok": True})


def initialize():
    server.init()
    with server.db() as run:
        run(SCHEMA)


if __name__ == "__main__":
    server.main(handler=ReleaseHandler, initialize=initialize)

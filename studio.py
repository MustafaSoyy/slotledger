"""Loopback-only account dashboard using the same transaction engine as ledger.py."""
import hashlib
import hmac
import secrets
import sqlite3
from contextlib import closing
from http.cookies import SimpleCookie, CookieError
from pathlib import Path
import json
import re
import time

from ledger import Handler, SCHEMA, ThreadingHTTPServer, reserve, valid_name, unique_json_object

PAGE = Path(__file__).with_name("studio.html")
TABLES = """
CREATE TABLE IF NOT EXISTS users (
    name TEXT PRIMARY KEY, salt BLOB NOT NULL, digest BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS owners (
    booking INTEGER PRIMARY KEY, name TEXT NOT NULL
);
"""


def digest(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)


def availability(db, data):
    """Find the earliest fitting half-open interval without taking a hold."""
    if set(data) != {"room", "start", "minutes"}:
        return 400, {"error": "Expected room, start and minutes."}
    room, start, minutes = data["room"], data["start"], data["minutes"]
    if (room not in ("Lab-A", "Lab-B", "Lab-C") or type(start) is not int
            or not 0 <= start < 253402300800 or type(minutes) is not int
            or minutes not in (30, 60, 90)):
        return 400, {"error": "Invalid room, time or duration."}
    duration = minutes * 60
    candidate = start
    rows = db.execute("""SELECT start,end FROM bookings
        WHERE room=? AND cancelled=0 AND end>? ORDER BY start,end""", (room, start))
    for left, right in rows:
        if candidate + duration <= left:
            break
        # Round up to the next minute the datetime-local input can represent.
        candidate = max(candidate, (right + 59) // 60 * 60)
    if candidate + duration >= 253402300800:
        return 422, {"error": "No displayable time in this range."}
    return 200, {"room": room, "start": candidate, "end": candidate + duration}


class Studio(Handler):
    def do_GET(self):
        if self.path != "/":
            return self.respond()
        page = PAGE.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(page)

    def authenticate(self, db, data):
        name, password = data.get("name"), data.get("password")
        if not valid_name(name) or not isinstance(password, str) or not 10 <= len(password) <= 128:
            return 400, {"error": "Use a valid username and 10–128 password characters."}
        if self.path == "/register":
            salt = secrets.token_bytes(16)
            try:
                db.execute("INSERT INTO users VALUES(?,?,?)", (name, salt, digest(password, salt)))
            except sqlite3.IntegrityError:
                return 409, {"error": "Name unavailable."}
        else:
            user = db.execute("SELECT salt,digest FROM users WHERE name=?", (name,)).fetchone()
            if not user or not hmac.compare_digest(user[1], digest(password, user[0])):
                return 401, {"error": "Incorrect username or password."}
        token = secrets.token_hex(32)
        db.execute("DELETE FROM sessions WHERE expires <= ?", (time.time(),))
        db.execute("INSERT INTO sessions VALUES(?,?,?)", (token, name, int(time.time()) + 3600))
        self.cookie = f"sid={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=3600"
        return 200, {"name": name}

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        if hasattr(self, "cookie"):
            self.send_header("Set-Cookie", self.cookie)
        super().end_headers()

    def dispatch(self, db):
        expected = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != expected or self.headers.get("Origin", "http://" + expected) != "http://" + expected:
            return 403, {"error": "Open the local dashboard at http://" + expected}
        if self.command != "GET" and self.headers.get("X-Studio") != "1":
            return 403, {"error": "Missing dashboard header."}
        if self.command == "POST":
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 4096 or self.headers.get_content_type() != "application/json":
                return 400, {"error": "Expected a small JSON object."}
            data = json.loads(self.rfile.read(size), object_pairs_hook=unique_json_object)
            if not isinstance(data, dict):
                return 400, {"error": "Expected an object."}
            if self.path in ("/register", "/login"):
                return self.authenticate(db, data)
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            sid = cookie["sid"].value
        except (CookieError, KeyError):
            sid = ""
        user = db.execute("SELECT name FROM sessions WHERE id=? AND expires>?", (sid, time.time())).fetchone()
        if not user:
            return 401, {"error": "Please sign in."}
        name = user[0]
        if self.command == "POST" and self.path == "/availability":
            return availability(db, data)
        if self.command == "POST" and self.path == "/logout":
            db.execute("DELETE FROM sessions WHERE id=?", (sid,))
            self.cookie = "sid=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict"
            return 200, {}
        if self.path == "/bookings" and self.command == "GET":
            rows = db.execute("""SELECT b.id,room,start,end,o.name=? FROM bookings b
                                 JOIN owners o ON o.booking=b.id WHERE cancelled=0 ORDER BY start,id""", (name,))
            return 200, {"name": name, "items": [dict(zip(("id", "room", "start", "end", "mine"), r)) for r in rows]}
        if self.path == "/bookings" and self.command == "POST":
            key = self.headers.get("Idempotency-Key")
            if not valid_name(key):
                return 400, {"error": "Missing or invalid retry key."}
            token = hashlib.sha256(f"{name}:{key}".encode()).hexdigest()
            status, result = reserve(db, token, data)
            if status == 201:
                db.execute("INSERT INTO owners VALUES(?,?)", (result["id"], name))
            return status, result
        match = re.fullmatch(r"/bookings/([1-9][0-9]{0,18})", self.path)
        if self.command == "DELETE" and match:
            updated = db.execute("""UPDATE bookings SET cancelled=1 WHERE id=? AND cancelled=0
                AND id IN (SELECT booking FROM owners WHERE name=?)""", (match[1], name))
            if updated.rowcount:
                return 200, {"cancelled": True}
        return 404, {"error": "Booking or route unavailable."}


def studio(path="studio.db", port=8081, *, host="127.0.0.1"):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(SCHEMA + TABLES)
    app = ThreadingHTTPServer((host, port), Studio)
    app.database = path
    return app


if __name__ == "__main__":
    with studio() as app:
        print("Open http://127.0.0.1:8081")
        app.serve_forever()

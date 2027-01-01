"""Local booking service. Each request owns one SQLite connection."""
import json
import re
import sqlite3
from urllib.parse import parse_qs
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCHEMA = """
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY,
    token TEXT UNIQUE NOT NULL,
    room TEXT NOT NULL,
    start INTEGER NOT NULL,
    end INTEGER NOT NULL CHECK(end > start),
    cancelled INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS active_page ON bookings(start,id) WHERE cancelled=0;
CREATE INDEX IF NOT EXISTS active ON bookings(room, start, end) WHERE cancelled=0;
"""


def valid_name(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value)


def unique_json_object(pairs):
    """Reject duplicate keys rather than silently accepting the last value."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def reserve(db, token, data):
    if not valid_name(token) or not isinstance(data, dict) or set(data) != {"room", "start", "end"}:
        return 400, {"error": "Expected Idempotency-Key and room, start, end"}
    room, start, end = data["room"], data["start"], data["end"]
    if not valid_name(room) or not all(type(t) is int for t in (start, end)) or not 0 <= start < end < 2**63:
        return 400, {"error": "Invalid room or Unix second range"}

    # Take the write lock before reading so two clients cannot both see a free slot.
    db.execute("BEGIN IMMEDIATE")
    prior = db.execute("SELECT id, room, start, end FROM bookings WHERE token=?", (token,)).fetchone()
    if prior:
        if prior[1:] != (room, start, end):
            return 409, {"error": "Key reused with different booking"}
        return 200, {"id": prior[0]}
    if db.execute("""SELECT 1 FROM bookings
                     WHERE cancelled=0 AND room=? AND start < ? AND end > ?""",
                  (room, end, start)).fetchone():
        return 409, {"error": "Slot occupied"}
    row = db.execute("INSERT INTO bookings(token,room,start,end) VALUES(?,?,?,?)",
                     (token, room, start, end))
    return 201, {"id": row.lastrowid}


def list_bookings(db, query):
    """Filter by overlap with a half-open interval, optionally scoped to one room."""
    fields = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=5)
    if fields.keys() - {"room", "start", "end", "limit", "after"} or any(len(v) != 1 for v in fields.values()):
        return 400, {"error": "Use room, start, end, limit and after at most once each"}
    clauses = ["cancelled=0"]
    values = []
    if "room" in fields:
        room = fields["room"][0]
        if not valid_name(room):
            return 400, {"error": "Invalid room"}
        clauses.append("room=?")
        values.append(room)
    if "start" in fields or "end" in fields:
        bounds = [fields.get(key, [""])[0] for key in ("start", "end")]
        if not all(re.fullmatch(r"[0-9]{1,19}", value) for value in bounds):
            return 400, {"error": "Use both start and end in Unix seconds"}
        start, end = map(int, bounds)
        if not start < end < 2**63:
            return 400, {"error": "Invalid interval"}
        clauses.extend(["start < ?", "end > ?"])
        values.extend([end, start])
    limit = fields.get("limit", [None])[0]
    if limit is not None and (not re.fullmatch("[1-9][0-9]{0,2}", limit) or int(limit) > 100):
        return 400, {"error": "limit must be 1 to 100"}
    if "after" in fields:
        cursor = fields["after"][0]
        if limit is None or not re.fullmatch(r"[0-9]{1,19}:[1-9][0-9]{0,18}", cursor):
            return 400, {"error": "Use after=start:id together with limit"}
        pair = tuple(map(int, cursor.split(":")))
        if max(pair) >= 2**63:
            return 400, {"error": "Cursor out of range"}
        clauses.append("(start,id) > (?,?)")
        values.extend(pair)
    sql = "SELECT id,room,start,end FROM bookings WHERE " + " AND ".join(clauses)
    sql += " ORDER BY start,id"
    if limit is not None:
        sql += " LIMIT ?"
        values.append(int(limit) + 1)
    records = [dict(zip(("id", "room", "start", "end"), row))
               for row in db.execute(sql, values)]
    if limit is None:
        return 200, records
    cursor = None
    if len(records) > int(limit):
        records.pop()
        cursor = f"{records[-1]['start']}:{records[-1]['id']}"
    return 200, {"items": records, "next": cursor}


class Handler(BaseHTTPRequestHandler):
    timeout = 10  # Bound idle reads from local clients.

    def dispatch(self, db):
        # Loopback binding alone does not prevent DNS-rebinding requests.
        allowed_hosts = {f"127.0.0.1:{self.server.server_port}",
                         f"localhost:{self.server.server_port}"}
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        if host not in allowed_hosts or (origin is not None and origin != "http://" + host):
            return 403, {"error": "Expected a local request"}
        path, _, query = self.path.partition("?")
        if path == "/bookings" and self.command == "GET":
            return list_bookings(db, query)
        if self.path == "/bookings":
            if self.command == "POST":
                if self.headers.get_content_type() != "application/json":
                    return 415, {"error": "Expected application/json"}
                lengths = self.headers.get_all("Content-Length", [])
                if self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,4}", lengths[0]):
                    return 400, {"error": "Expected one valid Content-Length and no Transfer-Encoding"}
                size = int(lengths[0])
                if not 0 < size <= 4096:
                    return 400, {"error": "Expected 1–4096 bytes"}
                raw = self.rfile.read(size)
                if len(raw) != size:
                    return 400, {"error": "Incomplete request body"}
                data = json.loads(raw, object_pairs_hook=unique_json_object)
                return reserve(db, self.headers.get("Idempotency-Key"), data)
        match = re.fullmatch(r"/bookings/([1-9][0-9]{0,18})", self.path)
        if match and self.command == "DELETE":
            booking_id = int(match[1])
            if booking_id >= 2**63:
                return 404, {"error": "Unknown resource"}
            row = db.execute("UPDATE bookings SET cancelled=1 WHERE id=?", (booking_id,))
            if row.rowcount:
                return 200, {"cancelled": True}
        return 404, {"error": "Unknown resource"}

    def respond(self):
        try:
            with closing(sqlite3.connect(self.server.database)) as db, db:
                status, body = self.dispatch(db)
        except (ValueError, RecursionError):
            status, body = 400, {"error": "Malformed request"}
        except sqlite3.OperationalError:
            status, body = 503, {"error": "Storage unavailable"}
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = do_DELETE = respond


class BookingServer(ThreadingHTTPServer):
    # Accept an eight-client burst without overflowing the small default queue.
    request_queue_size = 32


def server(path="ledger.db", port=8080):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(SCHEMA)
    httpd = BookingServer(("127.0.0.1", port), Handler)
    httpd.database = path
    return httpd


if __name__ == "__main__":
    with server() as app:
        app.serve_forever()

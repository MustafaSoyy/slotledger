import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from threading import Barrier, Thread

from ledger import server


class BookingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        app = server(folder.name + "/test.db", 0)
        self.port = app.server_port
        Thread(target=app.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(app.server_close)
        self.addCleanup(app.shutdown)

    def request(self, key="a", start=10, end=20, room="Lab", method="POST", suffix=""):
        client = HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            data = json.dumps(dict(room=room, start=start, end=end))
            client.request(method, "/bookings" + suffix, data,
                           {"Content-Type": "application/json", "Idempotency-Key": key})
            result = client.getresponse()
            return result.status, json.loads(result.read())
        finally:
            client.close()

    def test_room_and_overlap_filters(self):
        self.request()
        self.request("b", 20, 30)
        self.request("c", 12, 18, "Gym")
        self.assertEqual(self.request(method="GET", suffix="?room=Lab&start=15&end=20"),
                         (200, [{"id": 1, "room": "Lab", "start": 10, "end": 20}]))
        self.assertEqual(len(self.request(method="GET", suffix="?start=15&end=21")[1]), 3)
        self.request(method="DELETE", suffix="/1")
        self.assertEqual(self.request(method="GET", suffix="?room=Lab&start=10&end=20"), (200, []))

    def test_cursor_across_ties_and_cancelled_boundary(self):
        for room in ("A", "B", "C"):
            self.assertEqual(self.request(room, room=room)[0], 201)
        self.request("later", 30, 40)
        def page(params):
            status, data = self.request(method="GET", suffix="?start=10&end=25&limit=2"+params)
            self.assertEqual(status, 200)
            return data
        first = page("")
        self.assertEqual([x["id"] for x in first["items"]], [1, 2])
        self.assertEqual(first["next"], "10:2")
        self.request(method="DELETE", suffix="/2")
        last = page("&after="+first["next"])
        self.assertEqual([x["id"] for x in last["items"]], [3])
        self.assertIsNone(last["next"])

    def test_invalid_page(self):
        for query in ("limit=0", "limit=101", "limit=1&limit=1", "after=0:1",
                      "limit=1&after=bad", "limit=1&after=0:9223372036854775808"):
            with self.subTest(query=query):
                self.assertEqual(self.request(method="GET", suffix="?"+query)[0], 400)

    def test_invalid_filters(self):
        for query in ("room=", "room=A&room=B", "start=1", "start=9&end=8",
                      "start=1&end=9223372036854775808", "typo=1"):
            with self.subTest(query=query):
                self.assertEqual(self.request(method="GET", suffix="?" + query)[0], 400)

    def simultaneous_requests(self, keys):
        gate = Barrier(len(keys), timeout=10)

        def attempt(key):
            gate.wait()
            return self.request(key)

        with ThreadPoolExecutor(len(keys)) as pool:
            return list(pool.map(attempt, keys))

    def test_race(self):
        results = self.simultaneous_requests([str(i) for i in range(8)])
        self.assertEqual(sorted(status for status, _ in results), [201] + [409] * 7)
        self.assertEqual(len(self.request(method="GET")[1]), 1)

    def test_concurrent_retries_return_one_booking_id(self):
        results = self.simultaneous_requests(["retry"] * 8)
        self.assertCountEqual(results, [(201, {"id": 1})] + [(200, {"id": 1})] * 7)
        self.assertEqual(self.request(method="GET"),
                         (200, [{"id": 1, "room": "Lab", "start": 10, "end": 20}]))

    def test_same_key_cannot_book_two_different_rooms_concurrently(self):
        # Different rooms rule out a time conflict. Only the shared key can conflict.
        gate = Barrier(2, timeout=10)

        def book(room):
            gate.wait()
            return self.request("shared", room=room)

        rooms = ["Lab", "Gym"]
        with ThreadPoolExecutor(2) as pool:
            results = dict(zip(rooms, pool.map(book, rooms)))

        self.assertCountEqual([status for status, _ in results.values()], [201, 409])
        winner = next(room for room, (status, _) in results.items() if status == 201)
        loser = next(room for room in rooms if room != winner)
        receipt = results[winner][1]
        self.assertEqual(self.request("shared", room=winner), (200, receipt))
        self.assertEqual(self.request("shared", room=loser)[0], 409)
        self.assertEqual(self.request(method="GET"),
                         (200, [{"id": receipt["id"], "room": winner, "start": 10, "end": 20}]))

    def test_conflict_does_not_consume_key(self):
        self.assertEqual(self.request("first")[0], 201)
        self.assertEqual(self.request("second")[0], 409)
        self.assertEqual(self.request(method="DELETE", suffix="/1")[0], 200)
        self.assertEqual(self.request("second"), (201, {"id": 2}))
        self.assertEqual(self.request("second"), (200, {"id": 2}))
        self.assertEqual(len(self.request(method="GET")[1]), 1)

    def test_retry(self):
        self.assertEqual(self.request(), (201, {"id": 1}))
        self.assertEqual(self.request(), (200, {"id": 1}))
        self.assertEqual(self.request(end=30)[0], 409)

    def test_boundaries(self):
        self.request()
        for a, b in [(0, 11), (12, 14), (0, 25), (19, 25)]:
            self.assertEqual(self.request("b", a, b)[0], 409)
        self.assertEqual(self.request("b", 20, 25)[0], 201)
        self.assertEqual(self.request("c", room="Gym")[0], 201)

    def test_cancel_and_rebook(self):
        self.request()
        self.assertEqual(self.request(method="DELETE", suffix="/1")[0], 200)
        self.assertEqual(self.request()[0], 200)
        self.assertEqual(self.request(method="GET")[1], [])
        self.assertEqual(self.request("b")[0], 201)

    def test_bad_input(self):
        for start in (True, None, -1, 20, 22, "10"):
            self.assertEqual(self.request(start=start)[0], 400)
        self.assertEqual(self.request("")[0], 400)

    def test_duplicate_json_keys_do_not_create_booking(self):
        client = HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            client.request("POST", "/bookings",
                           '{"room":"Lab","room":"Gym","start":10,"end":20}',
                           {"Content-Type": "application/json", "Idempotency-Key": "duplicate"})
            response = client.getresponse()
            self.assertEqual(response.status, 400)
            response.read()
        finally:
            client.close()
        self.assertEqual(self.request(method="GET")[1], [])
        self.assertEqual(self.request(key="duplicate")[0], 201)

    def test_nonlocal_host_and_origin_are_rejected(self):
        for headers in ({"Host": "external.example"},
                        {"Origin": "https://external.example"}):
            with self.subTest(headers=headers):
                client = HTTPConnection("127.0.0.1", self.port, timeout=10)
                try:
                    client.request("POST", "/bookings",
                                   '{"room":"Lab","start":10,"end":20}',
                                   {"Content-Type": "application/json", "Idempotency-Key": "blocked", **headers})
                    response = client.getresponse()
                    self.assertEqual(response.status, 403)
                    response.read()
                finally:
                    client.close()
        self.assertEqual(self.request(method="GET")[1], [])
        self.assertEqual(self.request(key="blocked")[0], 201)

    def test_ambiguous_request_framing_does_not_write(self):
        import socket
        for headers in (b"Content-Length: 2\r\nContent-Length: 2", b"Content-Length: 2\r\nTransfer-Encoding: chunked"):
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as client:
                client.sendall(b"POST /bookings HTTP/1.0\r\nHost: 127.0.0.1:" + str(self.port).encode()
                               + b"\r\nContent-Type: application/json\r\n" + headers + b"\r\n\r\n{}")
                self.assertIn(b" 400 ", client.makefile("rb").readline())
        self.assertEqual(self.request(method="GET")[1], [])


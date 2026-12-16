import json
import tempfile
import unittest
from http.client import HTTPConnection
from threading import Thread

from studio import studio


class Accounts(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        app = studio(folder.name + '/db', 0)
        self.port = app.server_port
        Thread(target=app.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(app.server_close)
        self.addCleanup(app.shutdown)

    def call(self, path, cookie='', body=None, method='POST'):
        conn = HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.request(method, path, json.dumps(body or {}), {
                'Content-Type': 'application/json', 'X-Studio': '1',
                'Cookie': cookie, 'Idempotency-Key': 'same'
            })
            response = conn.getresponse()
            return response.status, response.getheader('Set-Cookie', '').split(';')[0], json.load(response)
        finally:
            conn.close()

    def register(self, name):
        status, cookie, _ = self.call('/register', body=dict(name=name, password='example-only'))
        self.assertEqual(status, 200)
        return cookie

    def test_ownership_and_key_scope(self):
        a, b = self.register('A'), self.register('B')
        slot = dict(room='Lab-A', start=10, end=20)
        self.assertEqual(self.call('/bookings', a, slot)[0], 201)
        self.assertEqual(self.call('/bookings', a, slot)[0], 200)
        self.assertEqual(self.call('/bookings', b, slot)[0], 409)
        self.assertEqual(self.call('/bookings/1', b, method='DELETE')[0], 404)
        self.assertEqual(self.call('/bookings/1', a, method='DELETE')[0], 200)
        self.assertEqual(self.call('/bookings/1', a, method='DELETE')[0], 404)
        self.assertEqual(self.call('/bookings', b, slot)[0], 201)

    def test_logout(self):
        cookie = self.register('A')
        self.assertEqual(self.call('/logout', cookie)[0], 200)
        self.assertEqual(self.call('/bookings', cookie, method='GET')[0], 401)

    def test_duplicate_and_login(self):
        self.register('A')
        data = dict(name='A', password='example-only')
        self.assertEqual(self.call('/register', body=data)[0], 409)
        self.assertEqual(self.call('/login', body=data)[0], 200)
        data['password'] += 'x'
        self.assertEqual(self.call('/login', body=data)[0], 401)

    def test_duplicate_json_keys_are_rejected(self):
        def send(path, raw, cookie=""):
            conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
            try:
                conn.request("POST", path, raw, {
                    "Content-Type": "application/json", "X-Studio": "1",
                    "Cookie": cookie, "Idempotency-Key": "duplicate"
                })
                response = conn.getresponse()
                response.read()
                return response.status
            finally:
                conn.close()

        self.assertEqual(send("/register", '{"name":"A","name":"B","password":"example-only"}'), 400)
        self.assertEqual(self.call("/login", body=dict(name="B", password="example-only"))[0], 401)
        cookie = self.register("A")
        self.assertEqual(send("/bookings", '{"room":"Lab","room":"Gym","start":10,"end":20}', cookie), 400)
        self.assertEqual(self.call("/bookings", cookie, method="GET")[2]["items"], [])
        self.assertEqual(self.call("/bookings", cookie, dict(room="Lab", start=10, end=20))[0], 201)

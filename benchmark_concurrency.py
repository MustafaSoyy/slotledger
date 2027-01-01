"""Exercise real localhost HTTP clients and a disposable SQLite database."""
import json
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from statistics import median
from threading import Barrier, Thread
from time import perf_counter

from ledger import server


def batch(port, start, same_key, workers=8):
    gate = Barrier(workers, timeout=10)
    payload = json.dumps(dict(room='Lab', start=start, end=start+1))

    def post(i):
        token = f"slot-{start}-{0 if same_key else i}"
        client = HTTPConnection('127.0.0.1', port, timeout=10)
        try:
            gate.wait()
            before = perf_counter()
            client.request('POST', '/bookings', payload, {
                'Content-Type': 'application/json', 'Idempotency-Key': token})
            response = client.getresponse()
            data = json.loads(response.read())
            return response.status, data.get('id'), 1000 * (perf_counter()-before)
        finally:
            client.close()

    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(post, range(workers)))
    statuses = Counter(row[0] for row in rows)
    if statuses != {201: 1, (200 if same_key else 409): workers-1}:
        raise AssertionError(statuses)
    ids = {key for status, key, _ in rows if status in (200, 201)}
    if len(ids) != 1 or None in ids:
        raise AssertionError(ids)
    return [elapsed for _, _, elapsed in rows]


def run(rounds=10):
    with tempfile.TemporaryDirectory() as directory:
        with server(str(Path(directory) / 'load.db'), 0) as app:
            thread = Thread(target=app.serve_forever, daemon=True)
            thread.start()
            try:
                for mode in (False, True):
                    times = []
                    for i in range(rounds):
                        times.extend(batch(app.server_port, 2*i+int(mode), mode))
                    print('retries' if mode else 'competing clients',
                          len(times), 'requests, median', round(median(times), 2),
                          'ms, max', round(max(times), 2), 'ms')
            finally:
                app.shutdown()
                thread.join()


if __name__ == '__main__':
    run()

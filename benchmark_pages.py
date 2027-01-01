"""Read-only query benchmark on synthetic, in-memory reservations."""
import sqlite3
from statistics import median
from time import perf_counter

from ledger import SCHEMA, list_bookings


def benchmark(count=50000, repeats=9):
    db = sqlite3.connect(':memory:')
    try:
        db.executescript(SCHEMA)
        db.executemany('INSERT INTO bookings(token,room,start,end) VALUES (?,?,?,?)',
                       ((str(i), 'Lab', 2*i, 2*i+1) for i in range(count)))
        for query in ('', 'limit=50', 'limit=50&after=50000:25001'):
            elapsed = []
            for _ in range(repeats):
                start = perf_counter()
                status, body = list_bookings(db, query)
                elapsed.append(1000 * (perf_counter()-start))
                assert status == 200
                assert len(body['items'] if query else body) == (50 if query else count)
                del body
            print(f'{query or "all"}: {median(elapsed):.3f} ms median')
    finally:
        db.close()


if __name__ == '__main__':
    benchmark()

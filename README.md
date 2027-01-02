# SlotLedger

[![Tests](https://github.com/MustafaSoyy/slotledger/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/MustafaSoyy/slotledger/actions/workflows/test.yml)

Can two people book the same lab at once? This local HTTP service makes availability checks and writes one SQLite transaction. The [integration suite](test_ledger.py) races eight clients against one time slot and checks both the HTTP responses and the final schedule.

[![SlotLedger reservation dashboard](https://raw.githubusercontent.com/MustafaSoyy/MustafaSoyy/main/booking.png)](studio.html)

## Start with Docker Compose

```sh
git clone https://github.com/MustafaSoyy/slotledger.git
cd slotledger
docker compose up --build --wait
```

Open **http://127.0.0.1:8081** and create a local demo account. The container runs as an unprivileged user. Studio listens on the host loopback interface and stores its SQLite database in a named volume. Stop it with `docker compose down`. The next launch reuses the same bookings and accounts.

[Container checks](.github/workflows/test.yml) register an account, replace the container and sign back in. The Python instructions below also work without Docker.

## Try the opening finder

In Studio, reserve Lab-A at 10:00 for an hour. Keep the original start time and choose **Find next opening**. On an otherwise empty schedule the result starts at 11:00. **Use this time** fills the form. Only **Reserve** writes a booking.

```mermaid
flowchart TD
  A["Requested room, start and duration"] --> B["Scan active intervals by start time"]
  B --> C{"Does the gap fit?"}
  C -->|No| D["Advance to the occupied interval's end"]
  D --> B
  C -->|Yes or no intervals remain| E["Preview without a hold"]
  E --> F["Reserve in a write transaction"]
  F --> G{"Still available?"}
  G -->|Yes| H["Commit booking"]
  G -->|No| I["Return HTTP 409"]
```

The authenticated `POST /availability` endpoint accepts a room, Unix start second and duration in minutes (30, 60 or 90). Adjacent bookings are allowed. The scan uses constant extra memory and visits at most the remaining active intervals for that room. See [integration tests](test_studio.py).

## Studio · account dashboard

Run `python studio.py` with Python 3.12+ and open **http://127.0.0.1:8081**. Create a disposable demo account, choose a lab and reserve a time. Open a private window with a second account and try the same slot. Only the first account can cancel it. Once released, the second can book it.

Studio uses a separate `studio.db`, salted scrypt password hashes and one-hour HTTP-only sessions. It scopes retry keys to each user and commits ownership in the same transaction as the booking. The shared schedule hides other account names. Use only locally with demo data. There is no TLS, recovery process or rate limiting.

Run `python -m unittest -v` for the API and account suites. The optional [browser check](check_ui.py) requires Google Chrome and Python Playwright. Run `python check_ui.py` to exercise registration, reservation, a conflicting request, cancellation and sign-out against a temporary database.

## Filter the standalone schedule

With the standalone server running, request `GET /bookings?room=Lab&start=10&end=20` to list active reservations overlapping seconds 10 through 19. A reservation ending at 10 or starting at 20 stays outside the result. Omit the room to search all rooms, or omit both times to see the full schedule for one room. Invalid filters return HTTP 400.

## Standalone API · no accounts

Python 3.12+, standard library only. Run `python -m unittest -v` and then `python ledger.py`. In another terminal:

```bash
curl -i http://127.0.0.1:8080/bookings \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: lab-001' \
  -d '{"room":"lab-A","start":1800000000,"end":1800003600}'
curl http://127.0.0.1:8080/bookings
curl -X DELETE http://127.0.0.1:8080/bookings/1
```

On a fresh database the first request returns 201 and `{"id":1}`. Before deleting, repeat it for 200 or change only the key for 409. GET lists active bookings sorted by start time. DELETE releases the slot but keeps the original key bound to its ID. Use a new key to rebook.

## What happens when eight requests arrive together?

Run `python -m unittest -v test_ledger` with Python 3 from the repository root. Each test starts a local HTTP server with a fresh SQLite database.

| Same room and time | Expected HTTP responses | Active bookings |
| --- | --- | --- |
| Eight different keys | One 201 Created, seven 409 Conflict | 1 |
| Eight copies of one key and payload | One 201 Created, seven 200 OK with the same ID | 1 |

A lost response can make a client retry a successful request. Checking the key before testing for overlap lets that client recover its booking ID. A different client competing for the same slot gets a conflict. A failed attempt can reuse its key once the slot becomes free.

### What if two rooms share one key?

[This regression test](test_ledger.py#L91-L109) starts two requests together for different rooms. Both rooms are free, so an overlap check alone would allow both bookings. The shared key must allow exactly one. Either room can win. Retrying the winner must return its original ID, while retrying the other room must still return 409. A final GET checks which room was actually stored.

```sh
python -m unittest -v test_ledger.BookingTests.test_same_key_cannot_book_two_different_rooms_concurrently
```

[Integration tests](test_ledger.py) · [Transaction implementation](ledger.py#L37-L57)

## Design decisions

- Room names and keys accept 1–64 ASCII letters, digits, underscores or hyphens. Times are nonnegative integer Unix seconds. The end is exclusive so adjacent bookings are valid.
- BEGIN IMMEDIATE serializes writers before checking overlaps. An index covers active intervals. This trades write throughput for a simple invariant on a single machine.
- Only successful reservations consume keys. A reused key with a different payload returns 409. Storage failures return 503.
- Standalone API only. No accounts or authorization. Anyone with access can cancel a booking. The database retains cancelled records and GET returns all active records unless a limit is supplied.

## Architecture

[Read the architecture, design trade-offs and verification scenarios](docs/ARCHITECTURE.md).

## Paging the standalone API

Request `GET /bookings?room=Lab&limit=50`. The response has an `items` array and a `next` cursor. Keep the same filters and pass the returned cursor as `after` on the next request, for example `?room=Lab&limit=50&after=1800000000:17`. Stop when `next` is null. Valid page sizes are 1–100. Without a limit the original list response is unchanged.

The cursor orders records by start time and ID, so equal times in different rooms are stable even if the boundary booking is cancelled. Each page reads live data. New entries before a cursor will only appear after restarting the scan.

Run `python benchmark_pages.py` for a 50,000-record synthetic read workload. One local run (nine samples, in-memory SQLite) took 95.6 ms median to materialize all rows, 0.049 ms for the first 50 and 0.053 ms for a page halfway through. These measurements exclude HTTP and serialization and compare different amounts of work.

## Concurrent HTTP workload

Run `python benchmark_concurrency.py` with Python 3. The benchmark starts a temporary loopback server and runs 20 bursts of eight requests against a disposable SQLite file. Ten bursts use competing keys, ten repeat a single key. The script verifies status counts and the shared booking ID, then prints median and maximum request duration for each scenario. Server access logs go to stderr.

On one local Python 3.12 run the default accept queue produced a maximum of 1,037 ms. With the queue set to 32, three runs completed 480 requests with a highest observed duration of 83.41 ms. Scheduling and hardware affect these numbers. The queue buffers incoming connections and does not parallelize SQLite writes.

## FastAPI and PostgreSQL

Use a dedicated empty PostgreSQL database with default READ COMMITTED isolation. This optional service is separate from Studio and does not migrate SQLite records. All writers must use this gateway. A transaction locks the request key first, then the room. Concurrent retries replay the original ID. Cancelled keys remain reserved.

```sh
python -m pip install -r requirements-api.txt
export DATABASE_URL=postgresql://127.0.0.1/slotledger
export MEMBER_KEY=$(openssl rand -hex 32)
export ADMIN_KEY=$(openssl rand -hex 32)
uvicorn gateway:app --host 127.0.0.1 --port 8090
```

Open [Swagger UI](http://127.0.0.1:8090/docs). Authorize using the member key to create and list bookings or the admin key to also cancel them. Use a fresh Idempotency-Key for each new request. The list shows 100 active records at a time, with the last ID as the next after parameter. These are shared demo roles with a global key space. Keep the demo local. Run `python verify_gateway.py` against a disposable database only.

### Scheduled snapshots

Install matching PostgreSQL client tools. Set PGHOST, PGDATABASE and PGUSER in a private cron environment and use a protected .pgpass. Add the following entry with absolute paths adjusted for your host.

```cron
15 2 * * * BACKUP_DIR=/srv/private/slots /usr/bin/python3 /srv/slotledger/backup.py
```

The job snapshots public.slots, checks the archive catalog and publishes a private timestamped file. Monitor disk space and apply your retention policy. Restore into an empty database using `pg_restore --exit-on-error -d restored FILE.dump`. CI checks the restored record count. No production schedule is installed by cloning the project.

[Contribution guide](CONTRIBUTING.md) · [Reporting concerns](SECURITY.md) · [Changes](CHANGELOG.md)

## Operations panel

[Try a browser simulation](https://mustafasoyy.github.io/slot-demo/) with disposable sample data. For the database-backed version open http://127.0.0.1:8090/admin after launching the FastAPI service. Connect with a member key to create and retry reservations, or an administrator key to cancel. The simulator illustrates sequential outcomes. Use verify_gateway.py for real concurrent database checks.

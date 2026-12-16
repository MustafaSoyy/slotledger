# Architecture and engineering decisions

SlotLedger is a loopback-only reservation prototype. It demonstrates an atomic booking invariant with SQLite rather than a distributed production service.

## Components and data flow

```mermaid
flowchart TD
  Client[HTTP client] --> API[ledger.py / Handler]
  Browser[Local browser] --> Studio[studio.py / Studio]
  Studio --> Session[Session and owner checks]
  API --> Reserve[reserve]
  Session --> Reserve
  Reserve --> DB[(SQLite)]
  Session --> DB
```

The standalone server and Studio use separate databases by default. Each HTTP request opens its own SQLite connection. The context manager commits successful operations and rolls back exceptions. Studio associates the booking owner in the same transaction as a successful reservation.

## Invariant and decisions

- Reservations are half-open intervals: a booking ending at time T does not conflict with a booking starting at T.
- `BEGIN IMMEDIATE` acquires the write lock before reading overlaps. The overlap predicate is `start < requested_end AND end > requested_start`. This serializes writers and avoids a check-then-insert race.
- A unique token binds a successful reservation to its original payload. Studio hashes the account name and retry key together before invoking the shared reservation function.
- Cancellation marks the record inactive instead of deleting it. Retried original keys still identify the original booking; a new key is required for rebooking.
- The standalone JSON decoder now rejects duplicate object keys before attempting a transaction.

## Verification

Run `python -m unittest -v` on Python 3.12+.

| Scenario | Evidence |
| --- | --- |
| Eight simultaneous requests for one slot | `test_race`: one 201, seven 409, one active booking |
| Retry and changed payload | `test_retry` |
| Boundary and room isolation | `test_boundaries` |
| Cancellation and rebooking | `test_cancel_and_rebook` |
| Invalid fields and ambiguous JSON | `test_bad_input`, `test_duplicate_json_keys_do_not_create_booking` |
| Account/session integration | `test_studio.py` |

[Automated PR checks](https://github.com/MustafaSoyy/slotledger/actions/runs/49832478945)

## Trade-offs and limitations

SQLite is deliberately chosen for simplicity; concurrent writes are serialized. There is no distributed locking, unbounded GET responses are not paginated, and the demo should not be exposed to the internet. Studio has password hashing and local session checks, but no TLS, recovery or rate limiting. The standalone API does not authenticate users. Duplicate-key rejection currently applies to the standalone API, not Studio.

## Review questions

1. What could happen if the overlap query were performed before acquiring a write lock?
2. Why are the interval comparisons strict rather than inclusive?
3. Why does an idempotency key survive cancellation?
4. What additional changes would be necessary for multi-host deployment?

This document describes the implementation and known limits. It was prepared with AI assistance for maintenance and technical study.

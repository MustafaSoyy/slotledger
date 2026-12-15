# SlotLedger

Can two people book the same lab at once? This local HTTP service makes availability checks and writes one SQLite transaction. The [integration suite](test_ledger.py) races eight clients against one time slot and checks both the HTTP responses and the final schedule.

## Run locally

Python 3.12+, standard library only. Run `python -m unittest -v` and then `python ledger.py`. In another terminal:

```bash
curl -i http://127.0.0.1:8080/bookings \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: lab-001' \
  -d '{"room":"lab-A","start":1800000000,"end":1800003600}'
curl http://127.0.0.1:8080/bookings
curl -X DELETE http://127.0.0.1:8080/bookings/1
```

On a fresh database the first request returns 201 and `{"id":1}`. Before deleting, repeat it for 200 or change only the key for 409. GET lists active bookings sorted by start time. DELETE releases the slot but keeps the original key bound to its ID. Use a new key to rebook.

## Design decisions

- Room names and keys accept 1–64 ASCII letters, digits, underscores or hyphens. Times are nonnegative integer Unix seconds. The end is exclusive so adjacent bookings are valid.
- BEGIN IMMEDIATE serializes writers before checking overlaps. An index covers active intervals. This trades write throughput for a simple invariant on a single machine.
- Only successful reservations consume keys. A reused key with a different payload returns 409. Storage failures return 503.
- Local demo only. No accounts or authorization. Anyone with access can cancel a booking. The database retains cancelled records and GET is unpaginated.

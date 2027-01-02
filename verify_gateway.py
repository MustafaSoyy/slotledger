"""Use a new disposable database. No existing records are deleted."""
import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from fastapi.testclient import TestClient
from gateway import app

member = {"X-API-Key": os.environ["MEMBER_KEY"]}
admin = {"X-API-Key": os.environ["ADMIN_KEY"]}
room = uuid4().hex
slot = dict(room=room, start=10, end=20)

with TestClient(app) as client:
    def create(i, data=slot):
        return client.post("/bookings", json=data,
                           headers={**member, "Idempotency-Key": room + str(i)})

    assert client.get("/bookings").status_code in (401, 403)
    assert create(0, dict(slot, end=10)).status_code == 422
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(create, range(8)))
    codes = [r.status_code for r in results]
    assert codes.count(201) == 1 and codes.count(409) == 7, codes
    index = codes.index(201)
    booking = results[index].json()["id"]
    retry = create(index)
    assert retry.status_code == 200 and retry.json()["id"] == booking
    assert create(index, dict(slot, room="Other")).status_code == 409
    assert client.get("/bookings", headers=member).json()
    route = f"/bookings/{booking}"
    assert client.delete(route, headers=member).status_code == 403
    assert client.delete(route, headers=admin).status_code == 200
    assert create(index).status_code == 409
    assert create(100).status_code == 201
    print("Concurrent booking, replay, validation and roles passed")

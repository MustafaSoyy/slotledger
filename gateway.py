"""Optional PostgreSQL service. Uses a separate schema from the SQLite demos."""
from contextlib import asynccontextmanager
import os
import secrets

import psycopg
from fastapi import FastAPI, Depends, Header, HTTPException, Response, Security
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ConfigDict, Field, model_validator

DDL = """
CREATE TABLE IF NOT EXISTS slots (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    request_key text UNIQUE NOT NULL,
    room text NOT NULL,
    starts bigint NOT NULL,
    ends bigint NOT NULL CHECK(ends > starts),
    cancelled boolean NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS active_slots ON slots(room, starts, ends) WHERE NOT cancelled;
"""
key = APIKeyHeader(name="X-API-Key")
name_pattern = r"^[A-Za-z0-9_-]{1,64}$"


class Slot(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    room: str = Field(pattern=name_pattern)
    start: int = Field(ge=0, lt=2**63)
    end: int = Field(gt=0, lt=2**63)

    @model_validator(mode="after")
    def ordered(self):
        if self.end <= self.start:
            raise ValueError("End must be after start")
        return self


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5)


@asynccontextmanager
async def lifespan(app):
    member, admin = (os.environ[k] for k in ("MEMBER_KEY", "ADMIN_KEY"))
    if member == admin or any(len(v) < 32 or not v.isascii() for v in [member, admin]):
        raise RuntimeError("Set distinct ASCII keys of at least 32 characters")
    with connect() as db:
        db.execute(DDL)
    yield


app = FastAPI(title="SlotLedger", version="1.0.0", lifespan=lifespan)


def role(value: str = Security(key)):
    for label in ("ADMIN", "MEMBER"):
        if secrets.compare_digest(value.encode(), os.environ[label + "_KEY"].encode()):
            return label
    raise HTTPException(403, "Invalid key")


@app.post("/bookings", status_code=201, responses={200: {"description": "Replay"}})
def book(slot: Slot, response: Response, token: str = Header(alias="Idempotency-Key", pattern=name_pattern),
         access: str = Depends(role)):
    with connect() as db:
        # Always acquire key, then room, using separate advisory lock namespaces.
        db.execute("SELECT pg_advisory_xact_lock(1,hashtext(%s))", (token,))
        prior = db.execute("SELECT id,room,starts,ends,cancelled FROM slots WHERE request_key=%s",
                           (token,)).fetchone()
        if prior:
            if prior[1:4] != (slot.room, slot.start, slot.end) or prior[4]:
                raise HTTPException(409, "Request key unavailable")
            response.status_code = 200
            return {"id": prior[0]}
        db.execute("SELECT pg_advisory_xact_lock(2,hashtext(%s))", (slot.room,))
        if db.execute("""SELECT 1 FROM slots WHERE room=%s AND NOT cancelled
                         AND starts < %s AND ends > %s""",
                      (slot.room, slot.end, slot.start)).fetchone():
            raise HTTPException(409, "Slot occupied")
        row = db.execute("""INSERT INTO slots(request_key,room,starts,ends)
                            VALUES (%s,%s,%s,%s) RETURNING id""",
                         (token, slot.room, slot.start, slot.end)).fetchone()
        return {"id": row[0]}


@app.get("/bookings")
def schedule(after: int = 0, access: str = Depends(role)):
    with connect() as db:
        return rows(db, after)


def rows(db, after):
    records = db.execute("""SELECT id,room,starts,ends FROM slots
                            WHERE NOT cancelled AND id>%s ORDER BY id LIMIT 100""",
                         (after,)).fetchall()
    return [dict(zip(("id","room","start","end"), r)) for r in records]


@app.delete("/bookings/{booking_id}")
def cancel(booking_id: int, access: str = Depends(role)):
    if access != "ADMIN":
        raise HTTPException(403, "Admin required")
    with connect() as db:
        if not db.execute("UPDATE slots SET cancelled=true WHERE id=%s AND NOT cancelled",
                          (booking_id,)).rowcount:
            raise HTTPException(404, "Booking unavailable")
    return {"cancelled": True}


@app.get("/admin", include_in_schema=False)
def dashboard():
    from pathlib import Path
    from fastapi.responses import FileResponse
    return FileResponse(Path(__file__).with_name("admin.html"), media_type="text/html")

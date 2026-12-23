"""Private HTTPS service on the web VM. Never mounted on the public FastAPI app."""
import os
import secrets
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator, model_validator

from app.database import SessionLocal
from app import queue, trials

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)


@app.middleware("http")
async def guard(request: Request, call_next):
    token = os.getenv("OJ_WORKER_TOKEN", "")
    if len(token) < 32:
        return JSONResponse({}, 503)
    if not secrets.compare_digest(request.headers.get("authorization", "").encode(), f"Bearer {token}".encode()):
        return JSONResponse({}, 401)
    size = request.headers.get("content-length", "")
    # Up to 10,000 compact numeric triples plus the escaped verdict message.
    limit = 524288 if request.url.path == "/v1/result" else 131072
    if "transfer-encoding" in request.headers or not size.isdecimal() or len(size) > 7 or int(size) > limit:
        return JSONResponse({}, 413)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


class Worker(BaseModel):
    model_config = {"extra": "forbid"}
    worker: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")


class Claim(Worker):
    timing_version: Literal[1] | None = None  # An old API rejects the new worker before it leases a job.
    kinds: list[Literal["judge", "rejudge"]] = Field(min_length=1, max_length=2)


class Attempt(Worker):
    job_id: int = Field(ge=-2147483647, le=2147483647)
    lease: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("job_id")
    @classmethod
    def nonzero_id(cls, value: int) -> int:
        if value == 0:
            raise ValueError("Invalid job identifier")
        return value


Measurement = Annotated[int, Field(ge=0, le=2147483647, strict=True)]


class Timing(BaseModel):
    model_config = {"extra": "forbid"}
    count: int = Field(ge=1, le=10000, strict=True)
    cpu_limit: int = Field(ge=1, le=2147483647, strict=True)
    wall_limit: int = Field(ge=1, le=3 * 2147483647 + 2, strict=True)
    cases: list[tuple[Measurement, Measurement, Measurement] | None] = Field(min_length=1, max_length=10000)


class Result(Attempt):
    timing: Timing | None = None
    result: Literal["AC", "WA", "TLE", "MLE", "RE", "CE", "SE"]
    detail: str = Field(max_length=16000)
    runtime_ms: int = Field(ge=0, le=2147483647, strict=True)
    memory_kb: int = Field(ge=0, le=2147483647, strict=True)

    @model_validator(mode="after")
    def check_metrics(self):
        if self.timing is None:
            return self
        data = self.timing
        rows = data.cases
        if (self.job_id < 0 or self.result in {"SE", "CE"} or len(rows) > data.count
                or (self.result == "AC" and len(rows) != data.count)
                or data.wall_limit <= data.cpu_limit
                or None in rows[:-1] or (rows[-1] is None and self.result != "RE")
                or sum(r[0] for r in rows if r) != self.runtime_ms
                or max((r[2] for r in rows if r), default=0) != self.memory_kb):
            raise ValueError("Inconsistent case measurements")
        return self


@app.post("/v1/claim")
def claim(body: Claim, request: Request):
    with SessionLocal.begin() as db:
        # Encode before committing so a serialization failure cannot consume a job.
        job = queue.claim(db, body.worker, body.kinds)
        if job is None and "judge" in body.kinds and request.headers.get("X-OJ-Code-Run") == "1":
            job = trials.claim(db, body.worker)
        return JSONResponse(job)


class RunResult(Worker):
    run_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    lease: str = Field(pattern=r"^[0-9a-f]{64}$")
    result: Literal["OK", "TLE", "MLE", "RE", "CE", "SE"]
    stdout: str = Field(max_length=12000)
    stderr: str = Field(max_length=4000)
    runtime_ms: int = Field(ge=0, le=2147483647, strict=True)
    memory_kb: int = Field(ge=0, le=2147483647, strict=True)
    truncated: bool


@app.post("/v1/run-result")
def run_result(body: RunResult):
    with SessionLocal.begin() as db:
        trials.complete(db, body)
    return {"ok": True}


@app.post("/v1/heartbeat")
def heartbeat(body: Attempt | Worker):
    with SessionLocal.begin() as db:
        if isinstance(body, Attempt) and body.job_id < 0:
            trials.reference_update(db, body)
        elif isinstance(body, Attempt):
            pair = queue.owned(db, body.worker, body.job_id, body.lease)
            if not pair:
                raise HTTPException(409)
            pair[1].lease_until = queue.now() + queue.LEASE
        trials.purge(db, queue.now())
        queue.log(db, body.worker, "heartbeat", "Isolate worker online")
    return {"ok": True}


@app.post("/v1/result")
def result(body: Result):
    with SessionLocal.begin() as db:
        if body.job_id < 0:
            trials.reference_update(db, body, finished=True)
        elif not queue.complete(db, body.worker, body.job_id, body.lease, body.result, body.detail,
                              body.runtime_ms, body.memory_kb, body.timing):
            raise HTTPException(409)
    return {"ok": True}

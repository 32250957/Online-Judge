"""Outbound-only judge service. No database, shared filesystem or web credentials."""
import http.client
import json
import logging
import os
import signal
import ssl
import threading
import time
from urllib.parse import urlsplit

from app.judge import judge_cases, run_custom
from app.judge_isolate import wall_limit_seconds

LOG = logging.getLogger("oj-worker")
STOP = threading.Event()
HEARTBEAT = 25
MAX_RESPONSE = 200 * 1024 * 1024
NETWORK_ERRORS = (OSError, http.client.HTTPException, ValueError)


class Obsolete(Exception):
    pass


class Client:
    def __init__(self):
        url = urlsplit(os.environ["OJ_JUDGE_API_URL"])
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or url.path not in ("", "/") or url.query or url.fragment):
            raise ValueError("OJ_JUDGE_API_URL must be an HTTPS origin")
        self.host, self.port = url.hostname, url.port or 443
        self.context = ssl.create_default_context(cafile=os.environ["OJ_JUDGE_CA"])
        self.token = os.environ.pop("OJ_WORKER_TOKEN")
        if len(self.token) < 32:
            raise ValueError("Missing worker token")
        self.name = os.getenv("OJ_WORKER_NAME", "judge-1")

    def post(self, endpoint, **data):
        conn = http.client.HTTPSConnection(self.host, self.port, timeout=20, context=self.context)
        try:
            conn.request("POST", "/v1/" + endpoint,
                         json.dumps(dict(worker=self.name, **data), ensure_ascii=False).encode(),
                         {"Content-Type": "application/json", "Authorization": "Bearer " + self.token,
                          "X-OJ-Code-Run": "1"})
            response = conn.getresponse()
            if response.status == 409:
                raise Obsolete
            if response.status != 200:
                raise OSError(f"Judge API {endpoint} returned HTTP {response.status}")
            payload = response.read(MAX_RESPONSE + 1)
            if len(payload) > MAX_RESPONSE:
                raise ValueError("Job exceeds response limit")
            return json.loads(payload)
        finally:
            conn.close()


def renew(client, identity, finished, obsolete):
    while not finished.wait(HEARTBEAT):
        try:
            client.post("heartbeat", **identity)
        except Obsolete:
            obsolete.set()
            return
        except NETWORK_ERRORS:
            LOG.warning("Lease renewal failed for job %s", identity["job_id"])


def judge_one(client, kinds):
    job = client.post("claim", kinds=kinds, timing_version=1)
    if job is None:
        return False
    if "run_id" in job:
        identity = dict(run_id=job.pop("run_id"), lease=job.pop("lease"))
        try:
            verdict, out, err, ms, kb = run_custom(**job)
        except Exception:
            LOG.exception("Scratch execution failed")
            verdict, out, err, ms, kb = "SE", "", "실행 워커 오류", 0, 0
        for attempt in range(3):
            try:
                client.post("run-result", **identity, result=verdict, stdout=out[:12000], stderr=err[:4000],
                            runtime_ms=ms, memory_kb=kb, truncated=len(out) > 12000 or len(err) > 4000)
                return True
            except Obsolete:
                return True
            except NETWORK_ERRORS:
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)
    identity = dict(job_id=job.pop("job_id"), lease=job.pop("lease"))
    finished, obsolete = threading.Event(), threading.Event()
    thread = threading.Thread(target=renew, args=(client, identity, finished, obsolete), daemon=True)
    thread.start()
    try:
        try:
            samples = []
            verdict, detail, ms, kb = judge_cases(**job, measurements=samples)
        except Exception:
            LOG.exception("Execution error for job %s", identity["job_id"])
            verdict, detail, ms, kb = "SE", "채점 워커 내부 오류", 0, 0
        if verdict == "SE":
            ms, kb = 0, 0
        timing = None
        if samples and verdict not in {"CE", "SE"} and identity["job_id"] > 0:
            timing = dict(cases=samples, count=len(job["cases"]), cpu_limit=job["time_limit"],
                          wall_limit=wall_limit_seconds(job["time_limit"]))
        for attempt in range(4):
            if obsolete.is_set():
                return True
            try:
                client.post("result", **identity, result=verdict, detail=detail[:16000],
                            runtime_ms=ms, memory_kb=kb, timing=timing)
                return True
            except Obsolete:
                return True
            except NETWORK_ERRORS:
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)
    finally:
        finished.set()
        thread.join()


def main():
    logging.basicConfig(level=logging.INFO)
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    client = Client()
    kinds = sorted({k.strip() for k in os.getenv("OJ_WORKER_JOB_TYPES", "judge,rejudge").split(",")})
    if not set(kinds) <= {"judge", "rejudge"}:
        raise ValueError("Unknown job type")
    heartbeat_due = 0
    while not STOP.is_set():
        try:
            if time.monotonic() >= heartbeat_due:
                client.post("heartbeat")
                heartbeat_due = time.monotonic() + HEARTBEAT
            if not judge_one(client, kinds):
                STOP.wait(1)
        except NETWORK_ERRORS as exc:
            LOG.warning("Judge API unavailable (%s), retrying", type(exc).__name__)
            STOP.wait(5)


if __name__ == "__main__":
    main()

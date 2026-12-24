import os
import random
import time
from datetime import datetime, timedelta, timezone
import psycopg2

DB_URL = os.getenv(
    "LIVE_DATABASE_URL",
    "postgresql://postgres:postgres@localhost:5432/live_db",
)
INTERVAL_SEC = float(os.getenv("INGEST_INTERVAL_SEC", "3"))
RETENTION_HOURS = int(os.getenv("RETENTION_HOURS", "24"))

REGIONS = ["us-east", "eu-central", "ap-south"]
SERVICES = ["checkout-api", "search-svc", "auth-gateway"]

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS service_telemetry (
    id BIGSERIAL PRIMARY KEY,
    region TEXT NOT NULL,
    service TEXT NOT NULL,
    latency_ms DOUBLE PRECISION,
    requests_per_min INTEGER NOT NULL,
    error_rate DOUBLE PRECISION NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_service_telemetry_recorded_at
    ON service_telemetry (recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_service_telemetry_region_time
    ON service_telemetry (region, recorded_at DESC);
"""


def connect_with_retry(url: str, max_attempts: int = 10):
    for attempt in range(1, max_attempts + 1):
        try:
            conn = psycopg2.connect(url)
            conn.autocommit = True
            return conn
        except psycopg2.OperationalError as exc:
            print(f"[ingester] DB not ready ({attempt}/{max_attempts}): {exc}")
            time.sleep(2)
    raise RuntimeError("Could not connect to live_db after retries.")


def generate_row(region: str, service: str):
    is_spike = random.random() < 0.08
    is_null_latency = random.random() < 0.03

    base_latency = {"us-east": 48, "eu-central": 62, "ap-south": 75}[region]
    if is_null_latency:
        latency_ms = None
    elif is_spike:
        latency_ms = round(base_latency + random.uniform(180, 420), 2)
    else:
        latency_ms = round(max(12.0, base_latency + random.uniform(-18, 35)), 2)

    requests_per_min = random.randint(120, 650) + (random.randint(200, 400) if is_spike else 0)
    error_rate = round(
        random.uniform(2.5, 9.5) if is_spike else random.uniform(0.05, 1.2), 3
    )

    return (region, service, latency_ms, requests_per_min, error_rate)


def main():
    conn = connect_with_retry(DB_URL)
    with conn.cursor() as cur:
        cur.execute(SCHEMA_SQL)

    print(f"[ingester] Streaming into {DB_URL} every {INTERVAL_SEC}s...")
    tick = 0
    while True:
        tick += 1
        rows = [
            generate_row(region, service)
            for region in REGIONS
            for service in SERVICES
        ]
        try:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO service_telemetry
                        (region, service, latency_ms, requests_per_min, error_rate)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    rows,
                )
                # Prune old rows every ~100 ticks to keep Docker disk bounded
                if tick % 100 == 0:
                    cutoff = datetime.now(timezone.utc) - timedelta(hours=RETENTION_HOURS)
                    cur.execute(
                        "DELETE FROM service_telemetry WHERE recorded_at < %s",
                        (cutoff,),
                    )
            print(f"[ingester] tick={tick} inserted={len(rows)}")
        except psycopg2.Error as exc:
            print(f"[ingester] DB error: {exc}; reconnecting...")
            conn = connect_with_retry(DB_URL)

        time.sleep(INTERVAL_SEC)


if __name__ == "__main__":
    main()
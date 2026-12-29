import os
import subprocess
import time

import psycopg
import pytest

from pg_stallcheck.scratch import Scratch


@pytest.fixture(scope="session")
def dsn():
    if given := os.environ.get("PG_STALLCHECK_TEST_DSN"):
        yield given
        return
    image = f"postgres:{os.environ.get('POSTGRES_VERSION', '18')}-alpine"
    start = ["docker", "run", "-d", "--rm", "-e", "POSTGRES_PASSWORD=test", "-p", "127.0.0.1:0:5432"]
    name = f"pg-stallcheck-test-{os.getpid()}"
    subprocess.run([*start, "--name", name, image], check=True, capture_output=True)
    try:
        port = subprocess.run(["docker", "port", name, "5432"], check=True, capture_output=True, text=True)
        address = f"postgresql://postgres:test@127.0.0.1:{port.stdout.strip().rsplit(':', 1)[1]}/postgres"
        wait_until_ready(address)
        yield address
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)


def wait_until_ready(address):
    deadline = time.monotonic() + 60
    while True:
        try:
            psycopg.connect(address, connect_timeout=2).close()
            return
        except psycopg.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)


@pytest.fixture
def scratch(dsn):
    with Scratch(dsn) as scratch:
        yield scratch

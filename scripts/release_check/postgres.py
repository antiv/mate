"""The copy of production: a PostgreSQL container on loopback, restored from a dump."""

import os
import secrets
import socket
import subprocess
import time
import uuid
from typing import List, Tuple

# What the copy must not do on its own: run a trigger, answer Slack, send an alert
DISABLE = (
    ("triggers", "UPDATE agent_triggers SET is_enabled = false WHERE is_enabled"),
    ("channel integrations", "UPDATE channel_integrations SET is_active = false WHERE is_active"),
    ("alert rules", "UPDATE alert_rules SET is_enabled = false WHERE is_enabled"),
)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def dump_versions(path: str) -> Tuple[str, str]:
    """(server version, pg_dump version) from the header of a custom-format dump."""
    with open(path, "rb") as f:
        head = f.read(4096)
    if head[:5] != b"PGDMP":
        raise ValueError(f"{path} is not a custom-format dump (pg_dump -Fc)")
    major, minor, int_size = head[5], head[6], head[8]
    pos = 11
    pos += 1 if (major, minor) >= (1, 15) else 1 + int_size  # compression: a byte, before 1.15 an int
    pos += 7 * (1 + int_size)  # when the dump was taken

    def string() -> str:
        nonlocal pos
        negative, length = head[pos], int.from_bytes(head[pos + 1:pos + 1 + int_size], "little")
        pos += 1 + int_size
        if negative:
            return ""
        value = head[pos:pos + length].decode("utf-8", "replace")
        pos += length
        return value

    string()  # the database's name
    return string(), string()


def docker(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], check=check, capture_output=True, text=True)


class Postgres:
    """PostgreSQL of the dump's version, on a free port of 127.0.0.1."""

    def __init__(self, dump: str, image: str = "", restore_image: str = "") -> None:
        self.dump = os.path.abspath(dump)
        server, pg_dump = dump_versions(self.dump)
        self.server_version = server
        self.image = image or f"postgres:{server}"
        # pg_restore reads only archives of its own version or older
        self.restore_image = restore_image or f"postgres:{pg_dump.split('.')[0]}"
        self.name = f"mate-release-check-{uuid.uuid4().hex[:8]}"
        self.password = secrets.token_urlsafe(24)
        self.port = free_port()
        self.database = "mate"
        self.started = False

    def start(self) -> None:
        docker("run", "-d", "--name", self.name, "-e", f"POSTGRES_PASSWORD={self.password}",
               "-e", f"POSTGRES_DB={self.database}", "-p", f"127.0.0.1:{self.port}:5432", self.image)
        self.started = True
        deadline = time.time() + 120
        while time.time() < deadline:
            # Over TCP: the image's first, setup server listens only on its socket
            if docker("exec", "-e", f"PGPASSWORD={self.password}", self.name, "psql", "-h", "127.0.0.1",
                      "-U", "postgres", "-d", self.database, "-c", "SELECT 1", check=False).returncode == 0:
                return
            time.sleep(1)
        raise RuntimeError(f"PostgreSQL in {self.name} did not start")

    def restore(self) -> List[str]:
        """Restores the dump. Returns what pg_restore skipped, such as another platform's roles."""
        result = docker("run", "--rm", "--network", f"container:{self.name}",
                        "-e", f"PGPASSWORD={self.password}", "-v", f"{self.dump}:/dump.pgdump:ro",
                        self.restore_image, "pg_restore", "-h", "127.0.0.1", "-U", "postgres",
                        "-d", self.database, "--no-owner", "--no-privileges", "/dump.pgdump", check=False)
        errors = [line for line in result.stderr.splitlines() if "error:" in line]
        if not self.scalar("SELECT to_regclass('public.agents_config') IS NOT NULL") == "t":
            raise RuntimeError("The dump has no agents_config table:\n" + "\n".join(errors[:20]))
        return errors

    def disable(self) -> List[Tuple[str, int]]:
        """Turns off what would act outside the copy. Returns how many rows each statement changed."""
        return [(label, int(self.scalar(f"WITH changed AS ({statement} RETURNING 1) SELECT count(*) FROM changed")))
                for label, statement in DISABLE]

    def migrations(self) -> List[str]:
        """The migrations the copy has, oldest first."""
        if self.scalar("SELECT to_regclass('public.schema_migrations') IS NOT NULL") != "t":
            return []
        return self.scalar("SELECT version FROM schema_migrations ORDER BY version").split()

    def scalar(self, sql: str) -> str:
        return docker("exec", "-e", f"PGPASSWORD={self.password}", self.name, "psql", "-h", "127.0.0.1",
                      "-U", "postgres", "-d", self.database, "-v", "ON_ERROR_STOP=1", "-A", "-t",
                      "-c", sql).stdout.strip()

    def env(self) -> dict:
        return {"DB_TYPE": "postgresql", "DB_HOST": "127.0.0.1", "DB_PORT": str(self.port),
                "DB_NAME": self.database, "DB_USER": "postgres", "DB_PASSWORD": self.password}

    def remove(self) -> None:
        if self.started:
            docker("rm", "-f", "-v", self.name, check=False)

"""Shared RabbitMQ settings for the central server and branch clients."""

import os
import re
import socket
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent


def _load_env_file():
    """Load simple KEY=VALUE settings from the project .env if present."""
    env_file = PROJECT_ROOT / ".env"
    if not env_file.is_file():
        return
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if value and value[0:1] == value[-1:] and value.startswith(("'", '"')):
            value = value[1:-1]
        os.environ.setdefault(key, value)


_load_env_file()

RABBITMQ_HOST = os.getenv("RABBITMQ_HOST", "localhost")
RABBITMQ_PORT = int(os.getenv("RABBITMQ_PORT", "5672"))
RABBITMQ_USER = os.getenv("RABBITMQ_USER", "branch_client")
RABBITMQ_PASSWORD = os.getenv("RABBITMQ_PASSWORD", "change-this-password")


def default_branch_id():
    """Use an explicit branch label, or derive a stable unique one per PC."""
    configured = os.getenv("BRANCH_ID", "").strip()
    if configured:
        return configured
    machine = re.sub(r"[^A-Za-z0-9_-]", "_", socket.gethostname())[:70]
    return f"BRANCH_{machine}"


def connection_parameters():
    """Build credentials and network settings shared by all project scripts."""
    import pika

    credentials = pika.PlainCredentials(RABBITMQ_USER, RABBITMQ_PASSWORD)
    return pika.ConnectionParameters(
        host=RABBITMQ_HOST,
        port=RABBITMQ_PORT,
        credentials=credentials,
        heartbeat=30,
        blocked_connection_timeout=30,
    )

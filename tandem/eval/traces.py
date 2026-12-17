"""Accumulate Tandem traces in a chosen directory or named rclone remote."""

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4


def bucket_file() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "tandem/trace-bucket"


def trace_bucket() -> str:
    if "TANDEM_TRACE_BUCKET" in os.environ:
        return os.environ["TANDEM_TRACE_BUCKET"]
    config = bucket_file()
    return config.read_text().strip() if config.exists() else ""


def save_trace(bucket: str, record: dict[str, Any]) -> None:
    remote = re.match(r"^[\w.-]+:", bucket)
    key = f"{record['started_at'][:10]}/{record['kind']}-{record['id']}.jsonl"
    if remote:
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        root = state / "tandem/pending"
    else:
        root = Path(bucket).expanduser()
    path = root / key
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("x") as output:
        print(json.dumps(record, ensure_ascii=False), file=output)
    if remote:
        try:
            subprocess.run(
                ["rclone", "copyto", str(path), f"{bucket.rstrip('/')}/{key}"],
                check=True,
                timeout=60,
                capture_output=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Tandem trace upload failed ({type(exc).__name__}). Saved at {path}", file=sys.stderr)
        else:
            path.unlink()


@contextmanager
def recording(kind: str, *, trace_id: str | None = None, **fields: Any) -> Generator[dict[str, Any]]:
    """Keep interrupted calls too. Never make a completed press look retryable on a write error."""
    bucket = trace_bucket()
    if not bucket:
        yield fields
        return
    record = dict(
        version=1, id=trace_id or uuid4().hex, started_at=datetime.now(UTC).isoformat(), kind=kind, data=fields
    )
    try:
        yield fields
    except BaseException as exc:
        record["error"] = type(exc).__name__
        raise
    finally:
        record["ended_at"] = datetime.now(UTC).isoformat()
        try:
            save_trace(bucket, record)
        except OSError as exc:
            print(f"Tandem could not save trace {record['id']}. {exc}", file=sys.stderr)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--set", metavar="DEST", help="Absolute directory or configured remote:bucket/prefix")
    group.add_argument("--off", action="store_true")
    args = parser.parse_args()
    if args.set:
        dest = args.set
        if not re.match(r"^[\w.-]+:[^/]", dest):
            path = Path(dest).expanduser()
            if not path.is_absolute():
                parser.error("Choose an absolute directory or a named rclone remote and bucket")
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            dest = str(path)
        config = bucket_file()
        config.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        config.write_text(dest + "\n")
    if args.off:
        bucket_file().unlink(missing_ok=True)
    print(trace_bucket() or "Trace collection is off")

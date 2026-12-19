"""Run Tandem workspace checks in a fresh local QEMU guest."""

import argparse
import json
import subprocess
import tempfile
import time
from io import BufferedRWPair
from pathlib import Path

from tandem.eval.vm.boot import check_host
from tandem.eval.vm.host import guest_session, read_display, record_environment
from tandem.eval.vm.protocol import read_message, send_message
from tandem.eval.vm.workspaces import CASES, rescore_run, visible_workspace


def capture(qmp: BufferedRWPair, path: Path, expected: int, *, unchanged: bool = False) -> int | None:
    """Allow repaint on a switch. Observe the full quiet window on a no-op."""
    deadline = time.monotonic() + (1.2 if unchanged else 3)
    previous = None
    while True:
        frame = read_display(qmp, path.parent)
        seen = visible_workspace(frame)
        settled = seen != expected if unchanged else seen == previous == expected
        if settled or time.monotonic() >= deadline:
            frame.save(path)
            return seen if unchanged or seen == previous else None
        previous = seen
        time.sleep(0.12)


def exercise(events: BufferedRWPair, qmp: BufferedRWPair, output: Path, live: bool) -> None:
    """Compare action receipts against an independently captured screen route."""
    prior = 1
    if capture(qmp, output / "00-start.png", 1) != 1:
        raise RuntimeError("Workspace one is not visible at startup")
    for index, case in enumerate(CASES, 1):
        request = case.request(live)
        name = case.name
        expected = case.expected(live)
        send_message(events, request)
        try:
            step = read_message(events)
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"{name}: no guest receipt ({exc})") from exc
        path = output / f"{index:02}-{name}.png"
        seen = capture(qmp, path, expected, unchanged=prior == expected)
        passed = case.accepts(step, seen, live, prior=prior)
        prior = expected
        row = dict(
            case=name, request=request, receipt=step, expected=expected, visible=seen, image=path.name, passed=passed
        )
        with (output / "results.jsonl").open("a") as log:
            print(json.dumps(row), file=log)
        print(name, "PASS" if passed else "FAIL", "workspace", seen, flush=True)
        if not passed:
            raise RuntimeError(f"{name}: expected workspace {expected}, saw {seen}. Receipt: {step}")


def main() -> None:
    """Default to dry-run navigation even inside the VM."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rescore", type=Path, help="check an existing run without starting QEMU")
    mode.add_argument("--live", action="store_true", help="execute inside the disposable guest only")
    parser.add_argument("--output", type=Path, default=Path.home() / ".local/state/tandem/vm")
    args = parser.parse_args()
    if args.rescore:
        try:
            rescore_run(args.rescore)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.exit(1, f"Cannot verify {args.rescore}: {exc}\n")
        return
    try:
        check_host()
    except (OSError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    args.output.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(dir=args.output.resolve(), prefix="run-"))
    print(output, flush=True)
    try:
        record_environment(output, args.live)
        with guest_session(output) as (events, qmp):
            exercise(events, qmp, output, args.live)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
        parser.exit(1, f"VM run failed: {exc}\nSee {output}/boot.log\n")


if __name__ == "__main__":
    main()

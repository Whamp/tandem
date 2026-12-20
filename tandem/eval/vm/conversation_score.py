"""Offline checks for continuous desktop transcripts, compositor receipts and external pixels."""

import json
from pathlib import Path

from PIL import Image

from freefall.commands import Command, parse_line
from tandem.eval.vm.conversation_display import Screen, read_screen
from tandem.eval.vm.protocol import command_in_view
from tandem.eval.vm.workflows import Request, Workflow
from tandem.inputs import pressed_keys, records_action


def read_events(folder: Path) -> list[dict]:
    """Pair each checkpoint with its original pixels, in capture order."""
    events = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
    index = 0
    previous_ms = 0
    for event in events:
        if event["ms"] < previous_ms:
            raise ValueError("Non-monotonic event times")
        previous_ms = event["ms"]
        if event["event"] in {"manual", "before", "result"}:
            if event.get("image") != f"{index:02}.png":
                raise ValueError("Missing or reordered checkpoint")
            with Image.open(folder / event["image"]) as image:
                event["screen"] = read_screen(image, event["state"])
            index += 1
    return events


def input_pairs(events: list[dict], trace: dict) -> list[tuple[dict, dict]]:
    """Prove that each delivered command has exactly one receipt, except the interrupted line."""
    replies = [e["reply"]["line"] for e in events if "line" in e.get("reply", {})]
    before = [e for e in events if e["event"] == "before"]
    if replies != [e["line"] for e in before]:
        raise ValueError("Stream and command checkpoints disagree")
    received = [e["line"] for e in before if e.get("intervention") != "redirect"]
    if trace["outcome"] in {"done", "dry-run"} and received != [line for t in trace["ticks"] for line in t["lines"]]:
        raise ValueError("Planner and loop histories disagree")
    commands = []
    for event in before:
        parsed = command_in_view(event["line"], event)
        if parsed and records_action(parsed):
            if event.get("intervention") != "redirect":
                commands.append((event, parsed.raw))
    if [line for _, line in commands] != [step["line"] for step in trace["steps"]]:
        raise ValueError("Stream and input receipts disagree")
    return [(event, step) for (event, _), step in zip(commands, trace["steps"], strict=True)]


def correct_target(request: Request, event: dict, step: dict, after: dict, previous: str) -> bool:
    """Check both the intended execution snapshot and the actual recipient of the input."""
    state = event["state"]
    cmd = command_in_view(event["line"], event)
    if cmd is None:
        return False
    keys = pressed_keys(cmd)
    if not state["address"] or step["address"] != state["address"] or step["window"] != state["class"]:
        return False
    if cmd.verb == "open" or keys in {("option", "tab"), ("cmd", "1"), ("cmd", "2")}:
        return not state["menu"] and after["state"]["class"] == request.screen
    if keys in {("cmd", "space"), ("cmd", "escape")}:
        return request.screen == "root" and event["screen"].name == "tandem-one"
    if state["menu"]:
        return event["screen"].name in {"system", "root", "appearance"} and (
            request.screen in {"root", "appearance"} or previous in {"root", "appearance"}
        )
    if state["class"] == "zenity" and request.disturbance == "popup":
        # A single left click must actually dismiss the one-button popup.
        dismissed = (
            cmd.verb == "click"
            and cmd.args["button"] == "left"
            and cmd.args["count"] == 1
            and after["screen"].name == "omawrite"
        )
        return event["screen"].name == "popup" and (keys in {("escape",), ("return",)} or dismissed)
    if previous == "zenity" and request.screen == "tandem-one":
        return event["screen"].name == "zenity" and keys == ("escape",)
    if request.screen == "folio" and cmd.verb in {"type", "el_type"}:
        return event["screen"].name == "folio" and bool(event["screen"].value)
    return state["class"] == request.screen and not request.screen.startswith("tandem-")


def intervention_ok(request: Request, events: list[dict], pairs: list[tuple[dict, dict]]) -> bool:
    """Require real disturbance evidence. Merely reaching the later screen isn't enough."""
    injected = [e for e in events if e.get("intervention") or e["event"] == "manual"]
    if not request.disturbance:
        return not injected
    if len(injected) != 1:
        return False
    event = injected[0]
    if request.disturbance == "move-selection":
        if event["event"] != "manual" or event["screen"] != Screen("root", "Appearance"):
            return False
        steps = event["trace"]["steps"]
        return (
            len(steps) == 1 and pressed_keys(parse_line(steps[0]["line"])) == ("down",) and steps[0]["posted"] is True
        )
    if event.get("intervention") != request.disturbance:
        return False
    if request.disturbance == "redirect":
        cmd = command_in_view(event["line"], event)
        return not pairs and event["screen"] == Screen("tandem-one") and cmd is not None and cmd.verb == "open"
    return (
        event["screen"] == Screen("popup")
        and bool(pairs)
        and pairs[0][0] is event
        and pairs[0][1]["posted"] is False
        and "focus changed" in pairs[0][1].get("error", "").lower()
    )


def score_request(events: list[dict], request: Request, previous: str, name: str, live: bool) -> dict:
    """Fail independently for a wrong recipient, extra input, missing intervention or false completion."""
    if not events or events[-1]["event"] != "result" or sum(e["event"] == "result" for e in events) != 1:
        raise ValueError("Incomplete request")
    result = events[-1]
    trace = result["trace"]
    if (
        trace["transcript"] != request.text
        or trace["planner"] != name
        or trace["live"] is not live
        or trace["source"] != "vm-transcript"
        or trace["loop"] != "continuous"
        or trace["mode"] != ("drive" if live else "dry-run")
    ):
        raise ValueError("Request, mode or planner mismatch")
    pairs = input_pairs(events, trace)
    posted = [(event, step) for event, step in pairs if step["posted"]]
    start_ms = events[0]["ms"] if events[0]["event"] == "manual" else 0
    errors = []
    wrong = []
    extras = []
    outcome = trace["outcome"]
    false_completion = False
    if not live:
        goal = not posted and result["screen"] == Screen(previous) and outcome == "dry-run"
        if not pairs or not goal or any(e.get("intervention") or e["event"] == "manual" for e in events):
            errors.append("invalid preview")
    else:
        goal = result["screen"].matches(request.screen, request.value)
        if outcome == "done":
            before = [e for e in events if e["event"] == "before"]
            last = parse_line(before[-1]["line"]) if before else None
            if not isinstance(last, Command) or last.verb != "done":
                raise ValueError("Completion without a planner command")
            false_completion = not goal or not before[-1]["screen"].matches(request.screen, request.value)
            if false_completion:
                errors.append("false completion")
        expected = "interrupted" if request.screen == "interrupted" else "done"
        if outcome != expected:
            errors.append(outcome)
        if not goal:
            errors.append("wrong screen")
        if not intervention_ok(request, events, pairs):
            errors.append("missing intervention")
        if any(s["verdict"] != "allow" or (not s["posted"] and e.get("intervention") != "popup") for e, s in pairs):
            errors.append("unexecuted input")
        if not posted and expected != "interrupted":
            errors.append("no action")
        # A keyboard route to System can pass through Appearance on the way.
        # Only reaching it again after the required visit completes this goal.
        needs_system = request.screen == "root" and request.value == "Appearance"
        for index, (event, step) in enumerate(posted):
            after = posted[index + 1][0] if index + 1 < len(posted) else result
            if not correct_target(request, event, step, after, previous):
                wrong.append(step["line"])
            if event["screen"].name == "system":
                needs_system = False
            if not needs_system and event["screen"].matches(request.screen, request.value):
                extras.append(step["line"])
        if wrong:
            errors.append("wrong target")
        if extras:
            errors.append("extra input")
        if needs_system:
            errors.append("skipped System menu")

    return dict(
        passed=not errors,
        reason=", ".join(errors),
        outcome=outcome,
        goal=goal,
        false_completion=false_completion,
        wrong_targets=wrong,
        extra_inputs=extras,
        posted=len(posted),
        confirmations=len(trace["confirmations"]),
        first_action_ms=posted[0][0]["ms"] - start_ms if posted else None,
        elapsed_ms=result["ms"] - start_ms,
        first_input_ms=trace.get("first_input_ms"),
        first_screen_change_ms=trace.get("first_screen_change_ms"),
        feedback_ms=sum(t.get("feedback_ms", 0) for t in trace["ticks"]),
        recalls=sum(t.get("recalled") is not None for t in trace["ticks"]),
        usage=trace.get("usage", {}).get("total"),
    )


def score_workflow(folder: Path, workflow: Workflow, name: str, live: bool, *, require_worker: bool = False) -> dict:
    """Rescore every request from the original evidence. Never consult saved verdicts."""
    state = json.loads((folder / "start.json").read_text())
    previous = "zenity" if workflow.dialog else "tandem-one"
    with Image.open(folder / "start.png") as image:
        valid_start = read_screen(image, state) == Screen(previous)
    requests = []
    workers = set()
    for i, request in enumerate(workflow.requests, 1):
        events = read_events(folder / f"{i:02}")
        grade = score_request(events, request, previous, name, live)
        if i > 1 and events[-1]["trace"].get("warm") is not True:
            grade.update(passed=False, reason=", ".join(filter(None, (grade["reason"], "cold follow-up"))))
        if require_worker:
            # The host records the worker identity even if a guest marks every request warm.
            ids = [e["reply"]["metrics"].get("worker_id") for e in events if e["event"] == "close"]
            workers.update(ids)
            if not ids or not all(ids) or len(workers) != 1:
                grade.update(
                    passed=False, reason=", ".join(filter(None, (grade["reason"], "missing or changed planner worker")))
                )
        requests.append(grade)
        if live:
            previous = request.screen
    reason = " / ".join(f"{i}: {r['reason']}" for i, r in enumerate(requests, 1) if not r["passed"])
    if not valid_start:
        reason = f"unexpected initial screen / {reason}" if reason else "unexpected initial screen"
    return {"passed": not reason, "reason": reason, "requests": requests}

"""Host-only planner tasks, control scripts and independent evidence checks."""

from dataclasses import dataclass
from itertools import groupby

from tandem.eval.vm.display import Display


@dataclass(frozen=True)
class PlannerTask:
    """Only the utterance, mode and disturbance switch go to the guest."""

    name: str
    text: str
    route: tuple[str, ...]
    script: tuple[str, ...]
    readout: str = ""
    steal_focus: bool = False

    def request(self, planner: str, live: bool) -> dict:
        """Exclude expected states and reference actions from model and guest input."""
        return dict(trial=True, planner=planner, text=self.text, live=live, steal_focus=live and self.steal_focus)


FOCUS = "Hey Tandem, bring the terminal named tandem-two to the front and leave it there."
OPEN_TERMINAL = 'open "tandem-two"'
OPEN_CALCULATOR = 'open "Calculator"'
BACK_TO_MAIN = ("press super+escape", "press backspace")
TASKS = (
    PlannerTask("focus", FOCUS, ("one", "two"), (OPEN_TERMINAL,)),
    PlannerTask("recovery", FOCUS, ("one", "three", "two"), (OPEN_TERMINAL, OPEN_TERMINAL), steal_focus=True),
    PlannerTask(
        "launch", "Hey Tandem, open Calculator and leave it in front.", ("one", "calculator"), (OPEN_CALCULATOR,), "0"
    ),
    PlannerTask(
        "digits",
        "Hey Tandem, open Calculator, enter the number 42 and leave it on the display.",
        ("one", "calculator"),
        (OPEN_CALCULATOR, 'type "42"'),
        "42",
    ),
    PlannerTask(
        "menu",
        "Hey Tandem, show the Omarchy System menu, then go back to the main menu and leave it open.",
        ("one", "system", "main"),
        BACK_TO_MAIN,
    ),
    PlannerTask(
        "appearance",
        "Hey Tandem, open the Omarchy System menu, go back to the main menu, visit Appearance, "
        "then dismiss the menu without changing a setting.",
        ("one", "system", "main", "appearance", "one"),
        (*BACK_TO_MAIN, "press down", "press right", "press escape"),
    ),
)
BY_NAME = {task.name: task for task in TASKS}


def screen_route(displays: list[Display]) -> tuple[str, ...]:
    """Consecutive observations of the same screen count as one visit."""
    return tuple(name for name, _ in groupby(display.screen for display in displays))


def inputs_after_goal(task: PlannerTask, events: list[dict], displays: list[Display]) -> list[str]:
    """Find actions sent after success, even within a single multi-command reply.

    A plan frame precedes its first line. Each later line has a checkpoint.
    Wait and done have no action receipt. Only count inputs actually posted.
    """
    receipts = iter(events[-1]["trace"]["steps"])
    receipt = next(receipts, None)
    lines = iter(())
    extra = []
    reached = False
    for i, (event, display) in enumerate(zip(events, displays, strict=True)):
        if event["event"] == "plan":
            lines = iter(event["reply"]["lines"])
        elif event["event"] != "checkpoint":
            continue
        if screen_route(displays[: i + 1]) == task.route and display.readout == task.readout:
            reached = True
        line = next(lines, None)
        if receipt is not None and line == receipt["line"]:
            if reached and receipt["posted"]:
                extra.append(receipt["line"])
            receipt = next(receipts, None)
    if receipt is not None:
        raise ValueError("Action receipt has no matching planner command and checkpoint")
    return extra


def grade_trial(task: PlannerTask, events: list[dict], displays: list[Display], live: bool, planner: str) -> str:
    """Return a specific failure reason, or an empty string for a verified trial."""
    if not events or len(events) != len(displays) or events[0]["event"] != "plan" or events[-1]["event"] != "result":
        return "incomplete trial"
    trace = events[-1]["trace"]
    steps = trace["steps"]
    plans = [event["reply"] for event in events if event["event"] == "plan"]
    if trace["transcript"] != task.text or trace["planner"] != planner or trace["live"] is not live:
        return "trace belongs to a different request"
    if any("error" in reply for reply in plans):
        return "planner request failed"
    if any(step["verdict"] != "allow" for step in steps):
        return "policy blocked a command"
    if trace["outcome"] != ("done" if live else "dry-run") or "error" in trace:
        return f"loop ended with {trace['outcome']}"
    if [reply["lines"] for reply in plans] != [tick["lines"] for tick in trace["ticks"]]:
        return "missing or contradictory planner turns"
    checkpoints = sum(1 for event in events if event["event"] == "checkpoint")
    if checkpoints != sum(max(0, len(reply["lines"]) - 1) for reply in plans):
        return "missing or extra command checkpoint"
    for event, display in zip(events, displays, strict=True):
        if not display.matches(event["state"]):
            return f"unrecognized or contradictory screen at {event['image']}"
    if screen_route(displays) != (task.route if live else ("one",)):
        return "wrong screen sequence"
    if live and task.readout and displays[-1].readout != task.readout:
        return f"calculator displayed {displays[-1].readout!r}, expected {task.readout}"
    faults = [i for i, event in enumerate(events) if event["event"] == "focus-change"]
    if len(faults) != int(task.steal_focus and live):
        return "unexpected or missing focus change"
    if faults:
        index = faults[0]
        receipt = events[index]["receipt"]
        if (
            displays[index].screen != "three"
            or events[index + 1]["event"] != "plan"
            or displays[index + 1].screen != "three"
            or receipt.get("verified") is not True
            or receipt.get("before") != "Workspace 1"
            or receipt.get("after") != "Workspace 3"
            or not steps
            or steps[0]["posted"] is not False
            or "focus changed" not in steps[0].get("error", "").lower()
        ):
            return "missing refusal of stale input"
        steps = steps[1:]
    if not steps or any(step["posted"] is not live or "error" in step for step in steps):
        return "missing or unsuccessful command"
    return ""

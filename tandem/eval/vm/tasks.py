"""Host-only planner tasks, control scripts and independent evidence checks."""

from dataclasses import dataclass
from itertools import groupby

from freefall.commands import Command, parse_line
from tandem.eval.vm.display import Display
from tandem.inputs import changes_focus, records_action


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


def input_frames(events: list[dict]) -> list[tuple[int, str]]:
    """Pair each consumed desktop input with the screen preceding it.

    The first line uses the plan frame. Each later line uses its checkpoint.
    The loop can stop early at a refusal, a deliberate re-observation or done.
    """
    trace = events[-1]["trace"]
    starts = [i for i, event in enumerate(events) if event["event"] == "plan"]
    if len(starts) != len(trace["ticks"]):
        raise ValueError("missing planner turns")
    inputs = []
    ends = [*starts[1:], len(events) - 1]
    for start, end, tick in zip(starts, ends, trace["ticks"], strict=True):
        reply = events[start]["reply"]["lines"]
        lines = tick["lines"]
        if not lines or lines != reply[: len(lines)]:
            raise ValueError("contradictory planner turn")
        interrupted = events[end - 1]["event"] == "focus-change"
        checkpoints = events[start + 1 : end - 1 if interrupted else end]
        if len(checkpoints) != len(lines) - 1 or any(e["event"] != "checkpoint" for e in checkpoints):
            raise ValueError("missing or extra command checkpoint")
        commands = [parse_line(line) for line in lines]
        last = commands[-1]
        stopped = isinstance(last, Command) and (
            last.verb == "done" or (tick.get("reobserved") is True and changes_focus(last))
        )
        if len(lines) < len(reply) and not (interrupted or stopped):
            raise ValueError("incomplete planner turn")
        for offset, command in enumerate(commands):
            if isinstance(command, Command) and records_action(command):
                inputs.append((start + offset, command.raw))
    if [line for _, line in inputs] != [step["line"] for step in trace["steps"]]:
        raise ValueError("missing or contradictory action receipt")
    return inputs


@dataclass(frozen=True)
class TrialGrade:
    """Distinguish a clean trial from a goal followed by unwanted input."""

    reason: str = ""
    goal_reached: bool = False
    extra_inputs: tuple[str, ...] = ()


def grade_trial(task: PlannerTask, events: list[dict], displays: list[Display], live: bool, planner: str) -> TrialGrade:
    """Check the route and match every input to its original frame and receipt."""
    if not events or len(events) != len(displays) or events[0]["event"] != "plan" or events[-1]["event"] != "result":
        return TrialGrade("incomplete trial")
    trace = events[-1]["trace"]
    steps = trace["steps"]
    plans = [event["reply"] for event in events if event["event"] == "plan"]
    if trace["transcript"] != task.text or trace["planner"] != planner or trace["live"] is not live:
        return TrialGrade("trace belongs to a different request")
    if any("error" in reply for reply in plans):
        return TrialGrade("planner request failed")
    if any(step["verdict"] != "allow" for step in steps):
        return TrialGrade("policy blocked a command")
    if trace["outcome"] != ("done" if live else "dry-run") or "error" in trace:
        return TrialGrade(f"loop ended with {trace['outcome']}")
    try:
        frames = input_frames(events)
    except ValueError as exc:
        return TrialGrade(str(exc))
    for event, display in zip(events, displays, strict=True):
        if not display.matches(event["state"]):
            return TrialGrade(f"unrecognized or contradictory screen at {event['image']}")
    if screen_route(displays) != (task.route if live else ("one",)):
        return TrialGrade("wrong screen sequence")
    if live and task.readout and displays[-1].readout != task.readout:
        return TrialGrade(f"calculator displayed {displays[-1].readout!r}, expected {task.readout}")
    faults = [i for i, event in enumerate(events) if event["event"] == "focus-change"]
    if len(faults) != int(task.steal_focus and live):
        return TrialGrade("unexpected or missing focus change")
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
            return TrialGrade("missing refusal of stale input")
        steps = steps[1:]
    if not steps or any(step["posted"] is not live or "error" in step for step in steps):
        return TrialGrade("missing or unsuccessful command")
    if not live:
        return TrialGrade()

    # A repeated input can leave the correct screen visible. Count every
    # posted command after the first matching frame, even in the same turn.
    goal = next(
        i
        for i, display in enumerate(displays)
        if display.readout == task.readout and screen_route(displays[: i + 1]) == task.route
    )
    extra = tuple(
        line for (index, line), step in zip(frames, trace["steps"], strict=True) if index >= goal and step["posted"]
    )
    reason = "input after completion: " + ", ".join(extra) if extra else ""
    return TrialGrade(reason, goal_reached=True, extra_inputs=extra)

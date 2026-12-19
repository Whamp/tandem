"""Exercise the VM evaluator without a VM, a network, or desktop input."""

import json
from pathlib import Path

import pytest
from PIL import Image

from tandem.eval.vm.workspaces import CASES, rescore_run, visible_workspace


def test_split_screen_is_not_a_workspace():
    frame = Image.new("RGB", (100, 100), "#153e70")
    frame.paste("#7c2846", (50, 0, 100, 100))
    assert visible_workspace(frame) is None


def test_workspace_receipt_cannot_override_the_display():
    switch = CASES[1]
    receipt = {"target": "Workspace 2", "verified": True}
    assert switch.accepts(receipt, 2, True)
    assert not switch.accepts(receipt, 1, True)
    assert not switch.accepts(receipt, None, True)
    assert not switch.accepts(receipt, 1, False)
    assert not switch.accepts({**receipt, "error": "blocked"}, 2, True)
    assert not switch.accepts({**receipt, "target": "Workspace 1"}, 2, True)


def test_unchanged_display_alone_does_not_prove_stop_or_rejection():
    stop, partial = CASES[3:5]
    assert not stop.accepts({"target": "Workspace 1", "verified": False, "error": "timeout"}, 2, True)
    assert not partial.accepts({"error": "timeout"}, 2, True)
    assert not partial.accepts({"unmatched": True}, 1, True)


def test_rescore_requires_the_whole_route_and_reads_actual_pixels(tmp_path: Path):
    (tmp_path / "run.json").write_text('{"live":true}')
    blue = Image.new("RGB", (64, 48), "#153e70")
    red = Image.new("RGB", (64, 48), "#7c2846")
    blue.save(tmp_path / "00-start.png")
    steps = [
        (blue, {"target": "Workspace 2", "verified": False}),
        (red, {"target": "Workspace 2", "verified": True}),
        (red, {"target": "Workspace 2", "verified": True}),
        (red, {"target": "Workspace 1", "verified": False, "stopped": True}),
        (red, {"unmatched": True}),
        (blue, {"target": "Workspace 1", "verified": True}),
        (
            red,
            {
                "outcome": "done",
                "steps": [{"line": 'open "tandem-two"', "posted": True}],
                "image": True,
                "changed": True,
            },
        ),
    ]
    lines = []
    for i, (case, (frame, receipt)) in enumerate(zip(CASES, steps, strict=True), 1):
        frame.save(tmp_path / f"{i:02}-{case.name}.png")
        lines.append(
            json.dumps(
                dict(
                    case=case.name,
                    request=case.request(True),
                    visible=1 if frame is blue else 2,
                    receipt=receipt,
                    passed=True,
                )
            )
        )
    results = tmp_path / "results.jsonl"
    results.write_text("\n".join(lines[:-1]))
    with pytest.raises(ValueError):
        rescore_run(tmp_path)
    results.write_text("\n".join(lines))
    rescore_run(tmp_path)
    blue.save(tmp_path / "02-navigate.png")
    with pytest.raises(ValueError, match="navigate"):
        rescore_run(tmp_path)


def test_focus_needs_a_posted_command_and_fresh_image_even_when_screen_is_right():
    focus = CASES[-1]
    step = {"line": 'open "tandem-two"', "posted": True}
    receipt = {"outcome": "done", "steps": [step], "image": True, "changed": True}
    assert focus.accepts(receipt, 2, True)
    assert not focus.accepts({**receipt, "changed": False}, 2, True)
    assert not focus.accepts({**receipt, "steps": [step, step]}, 2, True)
    assert not focus.accepts({**receipt, "steps": [{**step, "posted": False}]}, 2, True)

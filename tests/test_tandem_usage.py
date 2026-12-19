"""Control context, screenshot delivery and per-request token accounting."""

import asyncio

from freefall.types import Frame
from tandem.control_updates import ControlUpdates
from tandem.fireworks import FireworksPlanner
from tandem.stream_planner import StatelessStreamPlanner
from tandem.usage import task_usage


def test_controls_replace_remove_and_resync():
    updates = ControlUpdates()
    rows = [f'#{i} button "Item {i}" @10,10' for i in range(10)]
    assert updates.render("A", rows).startswith("Controls FULL")
    assert updates.render("A", rows) == "Controls UNCHANGED"
    rows[2] = '#2 button "Save" @10,10'
    assert updates.render("A", rows).splitlines() == ["Controls DIFF (untrusted):", "+ " + rows[2]]
    assert updates.render("A", rows[1:]).endswith("\n- #0")
    assert updates.render("B", rows[1:]).startswith("Controls FULL")
    assert updates.render("B", []) == "Controls FULL (untrusted):"


def test_task_usage_does_not_count_cache_or_reasoning_twice():
    calls = [dict(input_tokens=120, output_tokens=40, cached_tokens=80, reasoning_tokens=30, images=2), {}]
    result = task_usage(dict(ticks=calls, decision_calls=[dict(input_tokens=10, output_tokens=6, images=1)]))
    assert result["total"] == dict(
        calls=3,
        input_tokens=130,
        output_tokens=46,
        cached_tokens=80,
        reasoning_tokens=30,
        images=3,
        missing=dict(input_tokens=1, output_tokens=1, cached_tokens=2, reasoning_tokens=2),
    )


def test_fireworks_sends_current_frame_on_every_turn_and_counts_usage(monkeypatch):
    bodies = []

    async def events(*args, payload, **kwargs):
        bodies.append(payload)
        yield {"choices": [{"delta": {"content": "done\n"}}]}
        yield {
            "usage": {
                "prompt_tokens": 123,
                "completion_tokens": 45,
                "prompt_tokens_details": {"cached_tokens": 100},
                "completion_tokens_details": {"reasoning_tokens": 40},
            }
        }

    async def run():
        planner = StatelessStreamPlanner(FireworksPlanner(vision=True), max_history_turns=2)
        frame = Frame(b"demo", 12, 12, 0)
        secret = Frame(b"secret", 12, 12, 0, meta={"password": True})
        for image in (frame, frame, secret):
            async for _ in planner.stream_turn("Save", system_prompt="test", frame=image):
                pass
            m = planner.last_metrics
            assert (m.input_tokens, m.output_tokens, m.cached_tokens, m.reasoning_tokens) == (123, 45, 100, 40)
        assert [len(b["messages"]) for b in bodies] == [2, 4, 2]
        for body in bodies[:2]:
            assert body["messages"][-1]["content"][0]["type"] == "image_url"
        assert bodies[2]["messages"][-1]["content"] == "Save"

    monkeypatch.setattr("freefall.providers.openai_compatible.sse_json", events)
    asyncio.run(run())


def test_jev_usage_includes_verification_and_failed_requests():
    from unittest.mock import AsyncMock

    import pytest

    from tandem.decisions import DesktopDecider, step_done

    async def run():
        record = {}
        service = AsyncMock()
        service.request.return_value = {"error": "unavailable", "usage": {"prompt_tokens": 111}}
        decider = DesktopDecider(record, service)
        with pytest.raises(RuntimeError):
            await decider.decide([step_done()], images=[Frame(b"demo", 12, 12, 0)])
        assert record["decision_calls"][0]["questions"] == ["step_done"]
        total = task_usage(record)["total"]
        assert total["calls"] == total["images"] == total["missing"]["output_tokens"] == 1
        assert total["input_tokens"] == 111

    asyncio.run(run())


def test_report_keeps_transcripts_private_and_labels_missing_counts(capsys):
    from tandem.usage import report

    data: dict = dict(transcript="private", ticks=[dict(input_tokens=70), {}])
    data["usage"] = task_usage(data)
    report([dict(kind="voice", started_at="now", data=data)])
    output = capsys.readouterr().out
    assert "private" not in output
    assert "input_tokens=70+" in output
    assert "output_tokens=?" in output

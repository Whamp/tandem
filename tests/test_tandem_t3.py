"""Exercise the actual Freefall dispatch path with a fake T3 service and no desktop or network."""

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from brain_host import as_brain_host

from freefall.commands import Command, parse_line
from freefall.providers.fake import FakeProvider
from freefall.safety.killswitch import KillSwitch
from freefall.safety.gate import Verdict, SafetyGate
from tandem import desktop, screen, t3, t3_route


WINDOW = {"address": "0x1", "pid": 5, "class": "unrelated", "at": [0, 0], "size": [400, 300]}
THREAD = {"threadId": "stable", "title": "Plan A", "status": "running", "model": "terra", "projectId": "project-a"}


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    as_brain_host(monkeypatch, "linux")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(side_effect=AssertionError("real input")))
    monkeypatch.setattr(desktop, "command", AsyncMock(return_value="[]"))
    monkeypatch.setattr(desktop, "active_window", AsyncMock(return_value=WINDOW))
    monkeypatch.setattr(desktop, "execute_input", AsyncMock(side_effect=AssertionError("UI fallback")))
    monkeypatch.setattr(screen, "active_window", AsyncMock(return_value=WINDOW))
    monkeypatch.setattr(screen, "screenshot", AsyncMock(return_value=(b"picture", (400, 300))))
    monkeypatch.setattr(screen, "accessible", AsyncMock(return_value=[]))


def client(live=True):
    c = desktop.OmarchyClient(
        dict(transcript="What is the latest T3 thread for Garden?", steps=[], live=live),
        {},
        KillSwitch(),
        lambda _: None,
    )
    c.t3.binary = "t3"
    c.t3.projects = {"Garden": "project-a"}
    return c


def test_streamed_lookup_reaches_planner_in_background_and_preserves_follow_up():
    async def run():
        c = client()
        provider = FakeProvider(script=['native "t3 list Garden"', 'native "t3 read T1"', 'say "Plan A uses terra"'])
        provider.name = "test-planner"
        rows = [THREAD, dict(THREAD, parentThreadId="stable", title="child")]
        with patch.object(
            c.t3,
            "call",
            side_effect=[{"threads": rows}, {**THREAD, "items": [{"role": "user", "text": "Find the best route"}]}],
        ) as call:
            response = await c.run(provider, AsyncMock(), "")
            assert call.await_count == 2
            assert call.await_args
            assert call.await_args.kwargs["threadId"] == "stable"
        assert response == "Plan A uses terra"
        assert "Find the best route" in provider.calls[-1]["messages"][-1].content
        assert "T0" in c.t3.planner_hint() and c.t3.thread("T0")["id"] == "stable"
        with pytest.raises(ValueError):
            c.t3.thread("T1")

    asyncio.run(run())


@pytest.mark.parametrize("allow", [False, True])
@pytest.mark.parametrize("operation", ["send T1 Fix the tests", "start Garden | Fix the tests"])
def test_t3_writes_require_targeted_approval_then_read_back(allow, operation):
    async def run():
        c = client()
        await c.refresh()
        c.brain = c.session.brain(model=FakeProvider())
        c.t3.threads["T1"] = {"project": "Garden", "title": "Plan A", "id": "stable"}
        with (
            patch.object(desktop, "ask_user", return_value=allow) as ask,
            patch.object(
                c.t3,
                "call",
                side_effect=([{"items": []}] if operation.startswith("send") else [])
                + [{"threadId": "stable"}, {**THREAD, "items": [{"text": "Fix the tests", "role": "user"}]}],
            ) as call,
        ):
            await c.brain.raw([f'native "t3 {operation}"'])
            ask.assert_awaited_once()
            assert ask.await_args
            assert "Garden" in ask.await_args.args[0] and "Fix the tests" in ask.await_args.args[0]
            if operation.startswith("send"):
                assert "Plan A" in ask.await_args.args[0]
            if allow:
                assert [entry.args[0] for entry in call.await_args_list[-2:]] == [
                    "t3_thread_send" if operation.startswith("send") else "t3_thread_launch",
                    "t3_thread_read",
                ]
                assert c.record["steps"][-1]["result"]["message_verified"]
            else:
                call.assert_not_awaited()

    asyncio.run(run())


def test_dry_run_never_contacts_t3():
    async def run():
        c = client(live=False)
        with patch.object(c.t3, "call") as call:
            decider = AsyncMock()
            decider.decide.return_value = []
            result = await c.run(FakeProvider(script='native "t3 list Garden"\ndone "preview"'), decider, "")
            assert "dry run" in result.lower()
            call.assert_not_awaited()

    asyncio.run(run())


def test_t3_rejects_unknown_destinations_and_stopped_requests():
    async def run():
        c = client()
        with patch.object(c.t3, "call") as call:
            for text in ("t3 send other-id hello", "t3 list /tmp", "t3 start bad | hello", "t3 shell reboot"):
                with pytest.raises(ValueError):
                    await c.t3.execute(text, c.stop)
            c.stop.trigger("handoff")
            with pytest.raises(RuntimeError):
                await c.t3.execute("t3 list Garden", c.stop)
            call.assert_not_awaited()
        assert not isinstance(parse_line('native "shell rm"'), Command)

    asyncio.run(run())


def test_mcp_reader_uses_nested_thread_metadata():
    async def run():
        c = client()
        c.t3.bridge = ["test-mcp"]
        with patch.object(
            t3,
            "mcp_tool",
            side_effect=[
                {"threads": [THREAD]},
                {"thread": THREAD, "items": [{"createdBy": "agent", "text": "The result"}]},
            ],
        ) as call:
            await c.t3.execute("t3 list garden", c.stop)
            result = await c.t3.execute("t3 read T1", c.stop)
            assert result["model"] == "terra" and result["messages"] == [{"role": "agent", "text": "The result"}]
            assert call.await_args
            assert call.await_args.args[-1]["threadId"] == "stable"

    asyncio.run(run())


def test_host_uses_the_matching_runtime_and_passes_messages_as_data(tmp_path, monkeypatch):
    monkeypatch.setenv("T3CODE_HOME", str(tmp_path))
    (tmp_path / "userdata").mkdir()
    (tmp_path / "userdata/server-runtime.json").write_text(json.dumps({"serverVersion": "nightly.1"}))
    path = tmp_path / "runtime/versions/nightly.1/t3"
    path.parent.mkdir(parents=True)
    path.touch()
    assert t3.host_cli() == str(path)
    with patch.object(t3, "command_bytes", return_value=b"thread-b\n") as send:
        result = asyncio.run(
            t3.host_tool(str(path), "t3_thread_launch", dict(projectId="project-a", message="--model other"))
        )
        send.assert_awaited_once_with(str(path), "thread", "start", "project-a", "-", stdin=b"--model other")
        assert result["threadId"] == "thread-b"


def test_identical_older_message_is_not_proof_of_delivery():
    async def run():
        c = client()
        c.t3.threads["T1"] = {"project": "Garden", "title": "Plan A", "id": "stable"}
        old = dict(threadId="stable", items=[dict(role="user", text="continue", runId="yesterday")])
        with patch.object(c.t3, "call", side_effect=[old, {"threadId": "stable"}, old]):
            result = await c.t3.execute("t3 send T1 continue", c.stop)
            assert not result["message_verified"]
            with pytest.raises(ValueError, match="Repeated"):
                await c.t3.execute("t3 send T1 continue", c.stop)

    asyncio.run(run())


def test_search_can_find_threads_beyond_first_page():
    async def run():
        c = client()
        older = dict(THREAD, title="Buried target", threadId="old")
        with patch.object(c.t3, "call", side_effect=[{"threads": [THREAD], "nextCursor": 1}, {"threads": [older]}]):
            result = await c.t3.execute("t3 list Garden | buried", c.stop)
        assert result["count"] == 1
        assert c.t3.thread(result["newest"][0]["handle"])["id"] == "old"

    asyncio.run(run())


def test_initial_focus_switch_uses_fresh_pixels_without_stale_controls():
    async def run():
        c = client()
        next_window = dict(WINDOW, address="0xfa", pid=7)
        with (
            patch.object(screen, "active_window", side_effect=[WINDOW, next_window, next_window]),
            patch.object(screen, "screenshot", side_effect=[(b"first", (400, 300)), (b"second", (400, 300))]),
            patch.object(screen, "accessible", return_value=[{"label": "obsolete", "role": "button"}]),
        ):
            view = await c.refresh()
        assert view.window == next_window and view.frame.jpeg == b"second" and not view.table.elements

    asyncio.run(run())


def test_t3_receipt_survives_an_interrupted_answer_and_ui_rechecks_focus():
    async def run():
        c = client()
        await c.refresh()
        c.brain = c.session.brain(model=FakeProvider())
        with patch.object(c.t3, "call", return_value={"threads": [THREAD]}):
            await c.brain.raw(['native "t3 list Garden"'])
        c.brain.feedback.clear()
        assert c.native_result in c.brain.hints and "Plan A" in c.native_result
        assert c.view
        frame = c.view.frame.seq
        with (
            patch.object(screen, "active_window", return_value=dict(WINDOW, address="0xa")),
            patch.object(c.session, "resolve") as resolve,
        ):
            await c.execute(dict(line="click 5 5", cmd_id="demo", frame_seq=frame))
            resolve.assert_called_once_with("demo", {"ok": False, "error": "stale_target"})
        assert not c.native_result

    asyncio.run(run())


def test_native_receipt_does_not_wait_for_pixels():
    async def run():
        c = client()
        provider = FakeProvider(script=['native "t3 list Garden"', 'say "Plan A"'])
        provider.name = "test-planner"
        with (
            patch.object(c.t3, "call", return_value={"threads": [THREAD]}),
            patch.object(c.session.ring, "wait_change_after", return_value=None) as wait,
        ):
            assert await c.run(provider, AsyncMock(), "") == "Plan A"
            wait.assert_not_awaited()

    asyncio.run(run())


def route_replies(*operations, confidence=0.99):
    pending = iter(operations)

    def reply(body):
        answers = {"addressed_to_agent": {"type": "noul", "noul": 0.99}}
        for name, spec in body["questions"].items():
            if name == "direct_press":
                answers[name] = {"type": "noul", "noul": 0.0}
            if spec["type"] == "choice":
                value = next(pending) if name == "read" else "Garden"
                probs = dict.fromkeys(spec["criteria"], 0.0)
                probs[value] = confidence
                probs[t3_route.OTHER] = 1 - confidence
                answers[name] = dict(type="choice", choice=value, probabilities=probs)
        return {"answers": answers}

    return reply


def test_jev_chains_reads_then_checks_followup_again_without_desktop():
    async def run():
        c = client()
        messages = []
        provider = FakeProvider(script="The work is in progress.")
        service = AsyncMock()
        service.request.side_effect = route_replies(t3_route.LATEST, t3_route.SELECTED)
        followup: dict[str, Any] = dict(transcript="What model is it?", steps=[], live=True)
        with (
            patch.object(desktop, "capture", side_effect=AssertionError("unrelated desktop")),
            patch.object(
                c.t3,
                "call",
                side_effect=[
                    {"threads": [THREAD, dict(THREAD, threadId="older", title="Elsewhere")]},
                    {**THREAD, "items": [{"role": "agent", "text": "We started"}]},
                    {**THREAD, "title": "Renamed", "status": "idle", "model": "other", "items": []},
                ],
            ) as call,
        ):
            for record in (c.record, followup):
                await desktop.assist(record, {}, provider, c.stop, messages.append, "", service, False, t3_session=c.t3)
                assert record["outcome"] == "answered"
                assert record["first_result_ms"] >= 0
            assert "running" in messages[1]
            assert c.record["summary"] == "The work is in progress."
            assert provider.calls[0]["images"] == 0 and len(provider.calls) == 1
            assert "We started" in provider.calls[0]["messages"][-1].content
            assert messages[-1] == "Last check · Plan A · running · terra"
            assert followup["last_check_ms"] <= followup["first_result_ms"]
            assert followup["summary"] == "Renamed · idle · other"
            assert [r.kwargs.get("threadId") for r in call.await_args_list] == [None, "stable", "stable"]
            assert service.request.await_count == 2

    asyncio.run(run())


@pytest.mark.parametrize("live,confidence", [(False, 1), (True, 0.6)])
def test_dry_or_uncertain_route_keeps_full_planner(live, confidence):
    async def run():
        c = client(live)
        service = AsyncMock()
        service.request.side_effect = route_replies(t3_route.LATEST, confidence=confidence)
        provider = FakeProvider(script='say "Which project?"')
        with patch.object(c.t3, "call") as call:
            await desktop.assist(c.record, {}, provider, c.stop, print, "", service, False, t3_session=c.t3)
            call.assert_not_awaited()
            assert provider.calls[0]["images"] == 1

    asyncio.run(run())


def test_stop_during_listing_prevents_followup_read():
    async def run():
        c = client()
        service = AsyncMock()
        service.request.side_effect = route_replies(t3_route.LATEST)

        def stop(*args, **kwargs):
            c.stop.trigger("stop")
            return {"threads": [THREAD]}

        with patch.object(c.t3, "call", side_effect=stop) as call, pytest.raises(RuntimeError, match="Stopped"):
            await desktop.assist(c.record, {}, FakeProvider(), c.stop, print, "", service, False, t3_session=c.t3)
        call.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize("allow", [True, False])
def test_jev_thread_count_obeys_freefall_verdict(allow):
    async def run():
        c = client()
        c.record["transcript"] = "How many agents are working in Garden?"
        service = AsyncMock()
        service.request.side_effect = route_replies(t3_route.COUNT)
        provider = FakeProvider()
        verdict = Verdict("allow" if allow else "deny", "test gate")
        rows = [THREAD, dict(THREAD, threadId="second", status="idle")]
        with (
            patch.object(c.t3, "call", return_value={"threads": rows}) as call,
            patch.object(SafetyGate, "assess", return_value=verdict) as gate,
        ):
            answer = desktop.assist(c.record, {}, provider, c.stop, print, "", service, True, t3_session=c.t3)
            if allow:
                assert await answer == "Garden · 1 of 2 threads running"
                call.assert_awaited_once()
            else:
                with pytest.raises(RuntimeError, match="Stopped"):
                    await answer
                call.assert_not_awaited()
            gate.assert_awaited_once()
            assert not provider.calls

    asyncio.run(run())

"""Session and scheduling regressions through the production loop, with no desktop or network."""

import asyncio
from unittest.mock import AsyncMock, Mock

from freefall.safety.killswitch import KillSwitch
from tandem.continuous import ContinuousLoop
from tandem.durable_planner import DurablePlanner
from tandem.native_hub import NativeHub
from test_tandem_continuous import ScriptedLoopPlanner, offline  # noqa: F401


class HelperPlanner(ScriptedLoopPlanner):
    def __init__(self, turns):
        super().__init__(turns)
        self.assistant = Mock()
        self.close = AsyncMock()


def make_loop(planner, *, live=True, providers=None, **kwargs):
    watcher = Mock()
    watcher.stop = AsyncMock()
    watcher.latest.return_value = None
    watcher.refresh_now = AsyncMock(return_value=None)
    traces = []
    loop = ContinuousLoop(
        planner=planner,
        native_hub=NativeHub(providers=providers or []),
        live=live,
        drive=False,
        names={},
        stop=KillSwitch(),
        watcher=watcher,
        on_trace=lambda _, trace: traces.append(trace),
        **kwargs,
    )
    return loop, traces


def test_long_conversation_uses_one_worker_even_past_old_token_and_turn_cutoffs():
    async def run():
        planner = DurablePlanner("go", "test", cwd=".")
        rpc = AsyncMock()
        planner._factory = lambda *_: rpc
        rpc.recv.side_effect = [
            event
            for _ in range(28)
            for event in ({"type": "message_end", "message": {"usage": {"input": 56000}}}, {"type": "agent_settled"})
        ]
        for _ in range(28):
            assert not [line async for line in planner.stream_turn("follow up", system_prompt="stable")]
        await planner.interrupt()
        assert planner.has_thread and planner.last_metrics.thread_turns == 28
        rpc.start.assert_awaited_once()
        await planner.close()

    asyncio.run(run())


def test_redirect_after_worker_loss_restores_unfinished_request_and_previous_result():
    async def run():
        planner = ScriptedLoopPlanner([['done "Map 57"'], ['type "obsolete"'], ['done "corrected"']])
        loop, traces = make_loop(planner)
        await loop.submit_speech("Hey Tandem, identify the route", wait=True)
        planner.delay_s = 0.05
        await loop.submit_speech("Use that map for Morgan, draft only")
        while len(planner.calls) < 2:
            await asyncio.sleep(0)
        await loop.on_speech_onset()
        planner.reset()
        await loop.submit_speech("Actually use the other map", wait=True)
        assert traces[1]["outcome"] == "interrupted" and not traces[1]["steps"]
        prompt = planner.calls[-1]["text"]
        assert "Map 57" in prompt and "Morgan, draft only" in prompt and "obsolete" not in prompt
        assert len({t["session_id"] for t in traces}) == 1

    asyncio.run(run())


def provider(name, execute):
    app = Mock(aliases=(), summary=name, help_text=name, execute=execute)
    app.name = name
    app.close = AsyncMock()
    app.available.return_value = True
    return app


def test_native_reads_overlap_with_streaming_and_block_unverified_suffix():
    async def run():
        lines = ['native "calendar today"', 'native "email recent"', 'native "spotify play"', 'done "premature"']

        class Stream(ScriptedLoopPlanner):
            async def stream_turn(self, *args, **kwargs):
                async for line in super().stream_turn(*args, **kwargs):
                    yield line
                    if line == lines[0]:
                        await asyncio.wait_for(first.wait(), 1)

        planner = Stream([lines, ['done "checked"']])
        first = asyncio.Event()
        second = asyncio.Event()

        async def read(text, stop):
            if text == "calendar today":
                first.set()
                await asyncio.wait_for(second.wait(), 1)
                return "Creative review"
            assert text == "email recent"
            second.set()
            return "Crit"

        apps = [provider(n, read) for n in ("calendar", "email", "spotify")]
        loop, traces = make_loop(planner, providers=apps)
        await loop.submit_speech("Hey Tandem, compare my calendar and email", wait=True)
        assert traces[0]["outcome"] == "done", traces[0].get("error")
        assert [s["line"] for s in traces[0]["steps"]] == lines[:2]
        assert "Creative review" in planner.calls[1]["text"] and "Crit" in planner.calls[1]["text"]
        assert traces[0]["ticks"][0]["parallel_peak"] == 2

    asyncio.run(run())


def use_screen(loop, password=False):
    from freefall.elements import ElementTable
    from freefall.types import Frame
    from tandem.screen import Snapshot
    from test_tandem_continuous import make_jpeg, WINDOW

    frame = Frame(make_jpeg()[0], 320, 200, 0, meta={"password": password})
    view = Snapshot(WINDOW, frame, ElementTable("test", 0, 320, 200, {}), {})
    loop.watcher.latest.return_value = view
    loop.watcher.refresh_now.return_value = view
    loop.watcher.windows.return_value = []
    loop.watcher.focus_since = 0
    loop.watcher.wait_for_change = AsyncMock(return_value=None)


def test_prefetch_overlaps_open_without_dispatching_stale_text(monkeypatch):
    async def run():
        opened = asyncio.Event()
        reading = asyncio.Event()

        async def fetch(*args):
            reading.set()
            await asyncio.wait_for(opened.wait(), 1)
            return "Crit"

        async def dispatch(cmd, *args):
            assert cmd.verb == "open"
            await asyncio.wait_for(reading.wait(), 1)
            opened.set()

        monkeypatch.setattr("tandem.continuous.execute_input", dispatch)
        planner = ScriptedLoopPlanner([['prefetch "calendar today"', 'open "Write"', 'type "wrong"'], ['done "Ready"']])
        loop, traces = make_loop(planner, providers=[provider("calendar", fetch)])
        use_screen(loop)
        await loop.submit_speech("Hey Tandem, open Write and check my calendar today", wait=True)
        assert traces[0]["outcome"] == "done", traces[0].get("error")
        assert opened.is_set() and "Crit" in planner.calls[-1]["text"]
        assert sorted(s["line"] for s in traces[0]["steps"]) == ['native "calendar today"', 'open "Write"']

    asyncio.run(run())


def test_jev_and_subagent_are_advisory_and_accounted():
    async def run():
        service = AsyncMock()
        service.request.return_value = {
            "answers": {k: {"type": "noul", "noul": 0.97} for k in ("dialog", "editable", "complete")},
            "usage": {"prompt_tokens": 100, "completion_tokens": 5},
        }
        helper = HelperPlanner([['native "spotify play"']])
        planner = HelperPlanner([["inspect", 'consult "Which region is selected?"'], ['done "Read"']])
        planner.assistant.return_value = helper
        loop, traces = make_loop(planner, service=service, jev_screen=True)
        use_screen(loop)
        await loop.submit_speech("Hey Tandem, check the selection", wait=True)
        assert not traces[0]["steps"]
        assert "spotify play" in planner.calls[-1]["text"]
        assert '"dialog": 0.97' in planner.calls[-1]["text"]
        helper.close.assert_awaited_once()
        assert traces[0]["usage"]["total"]["calls"] == 4
        assert traces[0]["usage"]["helpers"]["calls"] == 1
        assert service.request.await_count == 1
        assert set(service.request.await_args.args[0]["questions"]) == {"dialog", "editable", "complete"}

    asyncio.run(run())


def test_private_frame_never_reaches_helpers():
    async def run():
        service = AsyncMock()
        helper = HelperPlanner([["unknown"]])
        planner = HelperPlanner([["inspect", 'consult "What is selected?"'], ['done "unknown"']])
        planner.assistant.return_value = helper
        loop, traces = make_loop(planner, service=service, jev_screen=True)
        use_screen(loop, password=True)
        await loop.submit_speech("Hey Tandem, check selection", wait=True)
        assert traces[0]["outcome"] == "done"
        assert helper.calls[0]["frame"] is None
        service.request.assert_not_awaited()

    asyncio.run(run())


def test_interruption_cancels_pending_read_and_suppresses_old_result():
    async def run():
        reading = asyncio.Event()
        stopped = asyncio.Event()

        async def fetch(*args):
            reading.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        planner = HelperPlanner([['native "calendar today"'], ['done "OK"']])
        loop, traces = make_loop(planner, providers=[provider("calendar", fetch)])
        await loop.submit_speech("Hey Tandem, check calendar")
        await asyncio.wait_for(reading.wait(), 1)
        await loop.on_speech_onset()
        await asyncio.wait_for(loop.submit_speech("Never mind", wait=True), 1)
        assert stopped.is_set() and traces[0]["outcome"] == "interrupted"
        assert not traces[0]["steps"][0]["posted"]
        assert "Receipts:" not in planner.calls[-1]["text"]

    asyncio.run(run())


def test_speculation_cannot_write_or_bypass_dry_run():
    async def run():
        execute = AsyncMock()
        for live in [False, True]:
            planner = HelperPlanner([['prefetch "calendar add test"'], ['done "stop"']])
            loop, _ = make_loop(planner, live=live, providers=[provider("calendar", execute)])
            await loop.submit_speech("Hey Tandem, check calendar", wait=True)
        planner = HelperPlanner([['native "calendar today"', 'consult "help"']])
        planner.assistant = Mock()
        loop, _ = make_loop(planner, live=False, providers=[provider("calendar", execute)])
        await loop.submit_speech("Hey Tandem, check calendar", wait=True)
        execute.assert_not_awaited()
        planner.assistant.assert_not_called()

    asyncio.run(run())


def test_denied_prefetch_prevents_same_chunk_launch(monkeypatch):
    async def run():
        execute = AsyncMock()
        planner = ScriptedLoopPlanner([['prefetch "calendar today"', 'open "Write"']])
        loop, traces = make_loop(planner, providers=[provider("calendar", execute)])
        use_screen(loop)
        gate = Mock()
        gate.assess = AsyncMock()
        gate.finalize = AsyncMock(return_value=Mock(action="deny", reason="blocked"))
        monkeypatch.setattr(loop, "_build_gate", lambda: gate)
        await loop.submit_speech("Hey Tandem, check my calendar while opening Write", wait=True)
        assert traces[0]["outcome"] == "denied"
        assert [s["line"] for s in traces[0]["steps"]] == ['native "calendar today"']
        execute.assert_not_awaited()
        gate.assess.assert_awaited_once()

    asyncio.run(run())


def test_batch_only_reads_existing_browser_handles():
    from tandem.planner_work import read_provider

    assert read_provider('native "browser read B1"') == "browser"
    assert read_provider('native "web read https://example.org"') is None
    assert read_provider('native "browser open https://example.org"') is None


def test_speech_stops_read_even_without_final_transcript():
    async def run():
        reading = asyncio.Event()
        cancelled = asyncio.Event()

        async def fetch(*args):
            reading.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        planner = ScriptedLoopPlanner([['native "calendar today"']])
        loop, traces = make_loop(planner, providers=[provider("calendar", fetch)])
        await loop.submit_speech("Hey Tandem, read today's calendar")
        await asyncio.wait_for(reading.wait(), 1)
        await loop.on_speech_onset()
        await asyncio.wait_for(cancelled.wait(), 1)
        await loop.stop_all()
        assert traces[0]["outcome"] == "interrupted"

    asyncio.run(run())


def test_task_cost_includes_compaction_subagent_and_decision_once():
    from tandem.usage import task_usage

    call = {"input_tokens": 1000, "cached_tokens": 0, "output_tokens": 100}
    request = dict(
        rate_route="pi", ticks=[dict(call, compaction=call)], helpers=[call], decision_calls=[dict(reported_usd=0.0002)]
    )
    usage = task_usage(request)
    assert usage["total"]["calls"] == 4
    assert usage["cost"]["base_usd"] == 0.0047
    request["decision_calls"] = [{}]
    assert task_usage(request)["cost"] == dict(base_usd=None, known_usd=0.0045, unknown_calls=1)


def test_helper_eval_rejects_unrelated_peak_failed_or_late_consult():
    from tandem.eval.coordination import overlap_ms

    def span(provider, start=10, end=100, ok=True):
        return dict(source=provider, start_ms=start, end_ms=end, ok=ok)

    reads = [span("calendar"), span("email", 20, 110), span("help:calendar")]
    assert overlap_ms([{"reads": reads}, {"reads": [span("helper:1")]}], helper=True) == 0
    assert overlap_ms([{"reads": reads + [span("helper:1", ok=False)]}], helper=True) == 0
    assert overlap_ms([{"reads": reads + [span("helper:1", 100, 180)]}], helper=True) == 0
    assert overlap_ms([{"reads": reads + [span("helper:1", 40, 180)]}], helper=True) == 60


def test_inspection_prompt_advertises_only_available_tools():
    for cls in (ScriptedLoopPlanner, HelperPlanner):
        loop, _ = make_loop(cls([]), service=AsyncMock(), jev_screen=True)
        assert "inspect runs" in loop._system_prompt
        assert ('consult "' in loop._system_prompt) == (cls == HelperPlanner)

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


def test_more_than_four_native_reads_overlap_in_command_order():
    async def run():
        commands = [
            ("calendar", 'native "calendar today"', "Sync 14:00"),
            ("email", 'native "email recent"', "Blocker from Alex"),
            ("done", 'native "done open"', "Ship v2"),
            ("t3", 'native "t3 projects"', "Tandem"),
            ("signal", 'native "signal recent"', "On my way"),
            ("spotify", 'native "spotify status"', "Playing"),
        ]
        gate = asyncio.Event()
        started = 0

        async def execute(text, stop):
            nonlocal started
            started += 1
            if started == len(commands):
                gate.set()
            await asyncio.wait_for(gate.wait(), 1)
            for _, line, value in commands:
                if line == f'native "{text}"':
                    return value
            raise AssertionError(text)

        apps = [provider(name, execute) for name, _, _ in commands]
        planner = ScriptedLoopPlanner([[line for _, line, _ in commands], ['done "All six checked"']])
        loop, traces = make_loop(planner, providers=apps)
        await loop.submit_speech("Hey Tandem, check calendar, email, done, t3, signal, and spotify", wait=True)
        assert traces[0]["outcome"] == "done", traces[0].get("error")
        assert traces[0]["ticks"][0]["parallel_peak"] == 6
        assert [s["line"] for s in traces[0]["steps"]] == [line for _, line, _ in commands]
        receipt_prompt = planner.calls[1]["text"]
        positions = [receipt_prompt.index(value) for _, _, value in commands]
        assert positions == sorted(positions)
        assert len(loop.native.command_cards("check calendar email done t3 signal spotify")) == 6

    asyncio.run(run())


def test_more_than_two_subagents_overlap_with_reads_and_close_cleanly():
    async def run():
        barrier = asyncio.Event()
        active = 0
        helpers = []

        def make_helper():
            idx = len(helpers) + 1

            class SlowHelper(ScriptedLoopPlanner):
                async def stream_turn(self, *args, **kwargs):
                    nonlocal active
                    active += 1
                    if active == 6:
                        barrier.set()
                    await asyncio.wait_for(barrier.wait(), 1)
                    async for line in super().stream_turn(*args, **kwargs):
                        yield line

            helper = SlowHelper([[f"Answer-{idx}"]])
            helper.close = AsyncMock()
            helpers.append(helper)
            return helper

        async def read(text, stop):
            nonlocal active
            active += 1
            if active == 6:
                barrier.set()
            await asyncio.wait_for(barrier.wait(), 1)
            return f"Data:{text}"

        lines = [
            'native "calendar today"',
            'native "email recent"',
            'consult "Check option 1"',
            'consult "Check option 2"',
            'consult "Check option 3"',
            'consult "Check option 4"',
        ]
        planner = HelperPlanner([lines, ['done "Synthesized all 6"']])
        planner.assistant.side_effect = make_helper
        apps = [provider("calendar", read), provider("email", read)]
        loop, traces = make_loop(planner, providers=apps)
        await loop.submit_speech("Hey Tandem, check calendar, email, and four options", wait=True)
        assert traces[0]["outcome"] == "done", traces[0].get("error")
        assert traces[0]["ticks"][0]["parallel_peak"] == 6
        assert traces[0]["usage"]["helpers"]["calls"] == 4
        assert len(helpers) == 4 and all(h.close.await_count == 1 for h in helpers)
        reply_prompt = planner.calls[1]["text"]
        for expected in ("Data:calendar today", "Data:email recent", "Answer-1", "Answer-2", "Answer-3", "Answer-4"):
            assert expected in reply_prompt

    asyncio.run(run())


def test_shared_browser_bridge_and_duplicate_provider_still_serialize():
    from tandem.planner_work import read_provider

    assert read_provider('native "messages recent"') == "browser"
    assert read_provider('native "sms unread"') == "browser"
    assert read_provider('native "signal recent"') == "signal"

    async def run():
        seen = []

        async def execute(text, stop):
            seen.append(text)
            await asyncio.sleep(0.02)
            return f"ok:{text}"

        apps = [provider("browser", execute), provider("messages", execute)]
        planner = ScriptedLoopPlanner([['native "browser tabs"', 'native "messages recent"'], ['done "handled"']])
        loop, traces = make_loop(planner, providers=apps)
        await loop.submit_speech("Hey Tandem, check browser tabs and messages", wait=True)
        assert seen == ["browser tabs"]
        assert "duplicate provider in read batch" in planner.calls[1]["text"]
        assert "ok:browser tabs" in planner.calls[1]["text"]

    asyncio.run(run())


def test_interruption_cancels_many_reads_and_subagents_and_closes_every_helper():
    async def run():
        all_started = asyncio.Event()
        started = 0
        cancelled = 0
        helpers = []

        def make_helper():
            class HangingHelper(ScriptedLoopPlanner):
                async def stream_turn(self, *args, **kwargs):
                    nonlocal started, cancelled
                    started += 1
                    if started == 8:
                        all_started.set()
                    try:
                        await asyncio.Event().wait()
                    except asyncio.CancelledError:
                        cancelled += 1
                        raise
                    yield "never"

            helper = HangingHelper([])
            helper.close = AsyncMock()
            helpers.append(helper)
            return helper

        async def hang(text, stop):
            nonlocal started, cancelled
            started += 1
            if started == 8:
                all_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled += 1
                raise

        apps = [provider(n, hang) for n in ("calendar", "email", "done", "t3", "signal")]
        lines = [
            'native "calendar today"',
            'native "email recent"',
            'native "done open"',
            'native "t3 projects"',
            'native "signal recent"',
            'consult "Audit 1"',
            'consult "Audit 2"',
            'consult "Audit 3"',
        ]
        planner = HelperPlanner([lines, ['done "redirected"']])
        planner.assistant.side_effect = make_helper
        loop, traces = make_loop(planner, providers=apps)
        await loop.submit_speech("Hey Tandem, gather everything")
        await asyncio.wait_for(all_started.wait(), 1)
        await loop.on_speech_onset()
        await asyncio.wait_for(loop.submit_speech("Stop, never mind", wait=True), 1)
        assert traces[0]["outcome"] == "interrupted"
        assert cancelled == 8
        assert len(helpers) == 3 and all(h.close.await_count == 1 for h in helpers)

    asyncio.run(run())


def test_concurrency_eval_grades_reads_subagents_mixed_and_serial_mode(monkeypatch):
    from tandem.eval import concurrency

    # Speed up fixture delays for offline unit testing while keeping real overlap measurable.
    fast_specs = {k: {**v, "delay_s": 0.03} for k, v in concurrency.APP_SPECS.items()}
    monkeypatch.setattr(concurrency, "APP_SPECS", fast_specs)

    assert [o.total for o in concurrency.QUOTE_OPTIONS] == [2616, 2543, 2586, 2540, 2572, 2525]

    class WorkerPlanner(HelperPlanner):
        def __init__(self, turns, worker_id="w-1"):
            super().__init__(turns)
            self._worker_id = worker_id

        async def stream_turn(self, *args, **kwargs):
            async for line in super().stream_turn(*args, **kwargs):
                self.last_metrics.worker_id = self._worker_id
                yield line
            self.last_metrics.worker_id = self._worker_id

        async def finish_before_replan(self, stream):
            async for _ in stream:
                pass

    async def run():
        # 1. reads-7 unlimited passes with peak 7 and real I/O overlap; serial mode drops io_overlap_ms to 0.
        read_turns = [
            [
                'native "calendar today"',
                'native "email recent"',
                'native "done open"',
                'native "t3 projects"',
                'native "signal recent"',
                'native "executor status"',
                'native "spotify status"',
            ],
            [
                'done "Launch sync 14:30 in Redwood, blocker webhook timeout, card Finalize changelog, '
                'T3 Aurora, badge 13:45, cluster staging-west, track Night Drive"'
            ],
            ['done "10:15"'],
        ]
        for serial in (False, True):
            planner = WorkerPlanner(read_turns, "w-1")
            res = await concurrency.run_scenario(planner, "go-fast", "reads-7", serial=serial)
            assert res["correct"] is True
            assert res["one_worker"] is True
            if serial:
                assert res["io_overlap_ms"] == 0
                assert res["passed"] is False
            else:
                assert res["peak"] == 7
                assert res["io_overlap_ms"] > 0
                assert res["passed"] is True

        # 2. skydive-brief crosses both old ceilings (5 reads + 3 subagents + Write draft + redirect).
        def make_helper():
            h = ScriptedLoopPlanner([["2543"]])
            h.delay_s = 0.03
            h.close = AsyncMock()
            return h

        mixed_turns = [
            [
                'native "calendar today"',
                'native "email recent"',
                'native "done open"',
                'native "t3 projects"',
                'native "signal recent"',
                'consult "Alpha"',
                'consult "Beta"',
                'consult "Gamma"',
            ],
            ['open "Write"'],
            [
                'type "Launch sync 14:30 in Redwood, blocker webhook timeout, card Finalize changelog, T3 Aurora, badge 13:45, Beta $2543"'
            ],
            ['done "Drafted in Write"'],
            ["press ctrl+a", 'type "Launch sync 14:30 in Redwood, Gamma $2586"'],
            ['done "Updated Write"'],
        ]
        planner = WorkerPlanner(mixed_turns, "w-mix")
        planner.assistant.side_effect = make_helper
        res = await concurrency.run_scenario(planner, "go-fast", "skydive-brief")
        assert res["passed"] is True, res
        assert res["peak"] == 8
        assert res["turn1_helpers"] == 3
        assert res["no_reread_t2"] is True

    asyncio.run(run())


def test_durable_planner_multiplexes_midstream_forks_and_continues_from_adopted_fork():
    from freefall.providers.base import ProviderError
    from freefall.types import Frame
    from tandem.durable_planner import DurablePlanner
    from test_tandem_continuous import make_jpeg

    class FakeWorkerTransport:
        def __init__(self):
            self.sent: list[dict] = []
            self.inbox: asyncio.Queue[dict | None] = asyncio.Queue()
            self.started = False
            self.closed = False

        async def start(self):
            self.started = True

        async def send(self, payload):
            self.sent.append(payload)

        async def recv(self):
            return await self.inbox.get()

        async def close(self):
            self.closed = True
            await self.inbox.put(None)

        def stderr_tail(self):
            return ""

    async def run():
        transports: list[FakeWorkerTransport] = []

        def factory(argv, cwd):
            t = FakeWorkerTransport()
            transports.append(t)
            return t

        planner = DurablePlanner("go", "test", cwd=".", image_history=2, transport_factory=factory)
        same_jpeg = make_jpeg()[0]
        other_jpeg = make_jpeg()[0] + b"\x00"
        active_frame = Frame(same_jpeg, 320, 200, 0, meta={"password": False})
        other_frame = Frame(other_jpeg, 320, 200, 0, meta={"password": False})
        pw_frame = Frame(same_jpeg, 320, 200, 0, meta={"password": True})

        async def collect_assistant(assistant, q, frame=None):
            return [line async for line in assistant.stream_turn(q, system_prompt="analyst", frame=frame)]

        # 1. Start a streaming root turn, then launch 3 concurrent forked consults mid-stream on ONE worker.
        stream = planner.stream_turn("Check three items", system_prompt="ROOT PROMPT", frame=active_frame)
        root_next = asyncio.create_task(anext(stream))
        while len(transports) < 1 or not transports[0].sent:
            await asyncio.sleep(0)
        root_req = transports[0].sent[0]
        assert root_req["type"] == "prompt"
        assert len(root_req["images"]) == 1
        await transports[0].inbox.put({"type": "response", "id": root_req["id"], "success": True, "workerId": "w-1"})
        await transports[0].inbox.put(
            {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": 'consult "Q1"\n'}}
        )
        assert await root_next == 'consult "Q1"'

        a1, a2, a3 = planner.assistant(), planner.assistant(), planner.assistant()
        t1 = asyncio.create_task(collect_assistant(a1, "Q1", active_frame))
        t2 = asyncio.create_task(collect_assistant(a2, "Q2", pw_frame))
        t3 = asyncio.create_task(collect_assistant(a3, "Q3", other_frame))
        while len(transports[0].sent) < 4:
            await asyncio.sleep(0)

        assert len(transports) == 1
        fk1, fk2, fk3 = transports[0].sent[1:4]
        assert fk1["type"] == "fork_turn" and fk1["inheritContext"] is True and "systemPrompt" not in fk1
        assert "images" not in fk1 and fk1["hasFrame"] is True  # deduplicated active frame
        assert "images" not in fk2 and fk2["hasFrame"] is False  # password frame withheld
        assert len(fk3["images"]) == 1 and fk3["hasFrame"] is True  # distinct non-password frame sent

        # Reply out of order: Q3 finishes, Q2 is cancelled (per-fork abort), Q1 finishes.
        await transports[0].inbox.put(
            {
                "type": "fork_result",
                "id": fk3["id"],
                "forkId": fk3["forkId"],
                "ok": True,
                "text": "Ans-3",
                "usage": {"input": 50, "cacheRead": 1200, "output": 10},
                "images": 1,
                "workerId": "w-1",
            }
        )
        assert await t3 == ["Ans-3"]
        assert a3.last_metrics.input_tokens == 1250 and a3.last_metrics.cached_tokens == 1200

        t2.cancel()
        try:
            await t2
        except asyncio.CancelledError:
            pass
        assert any(m.get("type") == "abort" and m.get("id") == fk2["id"] for m in transports[0].sent)

        await transports[0].inbox.put(
            {
                "type": "fork_result",
                "id": fk1["id"],
                "forkId": fk1["forkId"],
                "ok": True,
                "text": "Ans-1",
                "usage": {"input": 40, "cacheRead": 1200, "output": 8},
                "images": 1,
                "workerId": "w-1",
            }
        )
        assert await t1 == ["Ans-1"]
        assert a1.last_metrics.worker_id == "w-1"

        # Finish the root streaming turn cleanly on the same worker.
        await transports[0].inbox.put(
            {"type": "message_end", "message": {"usage": {"input": 100, "output": 20}, "images": 1}}
        )
        await transports[0].inbox.put({"type": "agent_settled"})
        assert [line async for line in stream] == []

        # 2. Speculative branching: run two forks, adopt the winner, release the loser, and continue streaming.
        b_win = planner.branch()
        b_lose = planner.branch()
        ask_win = asyncio.create_task(b_win.ask("Explore option A"))
        ask_lose = asyncio.create_task(b_lose.ask("Explore option B"))
        while sum(1 for m in transports[0].sent if m.get("type") == "fork_turn") < 5:
            await asyncio.sleep(0)
        b_msgs = [m for m in transports[0].sent if m.get("type") == "fork_turn"][3:5]
        assert all(m["keep"] is True for m in b_msgs)
        await transports[0].inbox.put(
            {"type": "fork_result", "id": b_msgs[0]["id"], "forkId": b_msgs[0]["forkId"], "ok": True, "text": "Winner"}
        )
        await transports[0].inbox.put(
            {"type": "fork_result", "id": b_msgs[1]["id"], "forkId": b_msgs[1]["forkId"], "ok": True, "text": "Loser"}
        )
        assert await ask_win == "Winner"
        assert await ask_lose == "Loser"

        adopt_task = asyncio.create_task(b_win.adopt())
        while not any(m.get("type") == "adopt_fork" for m in transports[0].sent):
            await asyncio.sleep(0)
        adopt_msg = next(m for m in transports[0].sent if m.get("type") == "adopt_fork")
        assert adopt_msg["forkId"] == b_win.fork_id
        await transports[0].inbox.put(
            {
                "type": "fork_response",
                "id": adopt_msg["id"],
                "success": True,
                "forkId": b_win.fork_id,
                "workerId": "w-1",
            }
        )
        res = await adopt_task
        assert res["success"] is True and b_win.adopted is True

        rel_task = asyncio.create_task(b_lose.close())
        while not any(m.get("type") == "release_fork" for m in transports[0].sent):
            await asyncio.sleep(0)
        rel_msg = next(m for m in transports[0].sent if m.get("type") == "release_fork")
        assert rel_msg["forkId"] == b_lose.fork_id
        await transports[0].inbox.put({"type": "fork_response", "id": rel_msg["id"], "success": True})
        await rel_task

        # Closing an already-adopted branch is a no-op (must NOT release the active conversation).
        await b_win.close()
        assert sum(1 for m in transports[0].sent if m.get("type") == "release_fork") == 1

        # 3. Error propagation on a fork turn.
        a_err = planner.assistant()
        t_err = asyncio.create_task(collect_assistant(a_err, "Fail me"))
        while sum(1 for m in transports[0].sent if m.get("type") == "fork_turn") < 6:
            await asyncio.sleep(0)
        err_msg = [m for m in transports[0].sent if m.get("type") == "fork_turn"][5]
        await transports[0].inbox.put(
            {
                "type": "fork_result",
                "id": err_msg["id"],
                "forkId": err_msg["forkId"],
                "ok": False,
                "error": "rate_limit",
            }
        )
        try:
            await t_err
            raise AssertionError("expected ProviderError")
        except ProviderError as exc:
            assert "rate_limit" in str(exc)

        # 4. Warm-isolated mode keeps inheritContext=False and passes systemPrompt cleanly.
        planner.helper_mode = "warm"
        a_warm = planner.assistant()
        t_warm = asyncio.create_task(collect_assistant(a_warm, "Isolated Q"))
        while sum(1 for m in transports[0].sent if m.get("type") == "fork_turn") < 7:
            await asyncio.sleep(0)
        warm_msg = [m for m in transports[0].sent if m.get("type") == "fork_turn"][6]
        assert warm_msg["inheritContext"] is False and warm_msg["systemPrompt"] == "analyst"
        await transports[0].inbox.put(
            {"type": "fork_result", "id": warm_msg["id"], "forkId": warm_msg["forkId"], "ok": True, "text": "Iso"}
        )
        assert await t_warm == ["Iso"]
        assert len(transports) == 1

        await planner.close()
        assert transports[0].closed is True

    asyncio.run(run())


def test_durable_planner_unlimited_images_and_compaction_metrics():
    from freefall.types import Frame
    from tandem.durable_planner import DurablePlanner, parse_image_history

    assert parse_image_history("all") is None
    assert parse_image_history("unlimited") is None
    assert parse_image_history("0") == 0
    assert parse_image_history("3") == 3
    try:
        parse_image_history("-1")
        raise AssertionError("expected ValueError")
    except ValueError:
        pass

    class FakeWorkerTransport:
        def __init__(self):
            self.sent: list[dict] = []
            self.inbox: asyncio.Queue[dict | None] = asyncio.Queue()

        async def start(self):
            return None

        async def send(self, payload: dict):
            self.sent.append(payload)

        async def recv(self):
            return await self.inbox.get()

        async def close(self):
            await self.inbox.put(None)

        def stderr_tail(self):
            return ""

    async def run():
        transports: list[FakeWorkerTransport] = []

        def factory(argv, cwd):
            t = FakeWorkerTransport()
            transports.append(t)
            return t

        planner = DurablePlanner(
            "go",
            "test",
            cwd=".",
            image_history=None,
            compaction={"reserveTokens": 8192, "backgroundTokens": 16384},
            transport_factory=factory,
        )
        assert planner.supports_images is True
        argv = planner._argv("ROOT")
        assert argv[5] == "all"
        assert '"backgroundTokens":16384' in argv[7]

        frame = Frame(b"fake-jpeg-bytes", 320, 200, 0, meta={"password": False})

        # Turn 1 sends the image and reports active background compaction without blocking.
        s1 = planner.stream_turn("Turn 1", system_prompt="ROOT", frame=frame)
        t1 = asyncio.create_task(anext(s1))
        while not transports or not transports[0].sent:
            await asyncio.sleep(0)
        req1 = transports[0].sent[0]
        assert req1["hasFrame"] is True and len(req1["images"]) == 1
        await transports[0].inbox.put({"type": "response", "id": req1["id"], "success": True, "workerId": "w-all"})
        await transports[0].inbox.put(
            {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": 'done "ok"\n'}}
        )
        assert await t1 == 'done "ok"'
        await transports[0].inbox.put(
            {
                "type": "message_end",
                "message": {
                    "usage": {"input": 500, "cacheRead": 0, "output": 5},
                    "images": 1,
                    "compactionActive": True,
                    "compacted": False,
                },
            }
        )
        await transports[0].inbox.put({"type": "agent_settled"})
        assert [line async for line in s1] == []
        assert planner.last_metrics.compaction_active is True
        assert planner.last_metrics.compacted is False

        # Turn 2 with the exact same frame omits duplicate image bytes but keeps hasFrame=True for prefix cache!
        s2 = planner.stream_turn("Turn 2", system_prompt="ROOT", frame=frame)
        t2 = asyncio.create_task(anext(s2))
        while len(transports[0].sent) < 2:
            await asyncio.sleep(0)
        req2 = transports[0].sent[1]
        assert "images" not in req2 and req2["hasFrame"] is True
        await transports[0].inbox.put({"type": "response", "id": req2["id"], "success": True, "workerId": "w-all"})
        await transports[0].inbox.put(
            {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": 'done "ok2"\n'}}
        )
        assert await t2 == 'done "ok2"'
        await transports[0].inbox.put(
            {
                "type": "message_end",
                "message": {
                    "usage": {"input": 50, "cacheRead": 500, "output": 5},
                    "images": 1,
                    "compactionActive": False,
                    "compacted": True,
                },
            }
        )
        await transports[0].inbox.put({"type": "agent_settled"})
        assert [line async for line in s2] == []
        assert planner.last_metrics.compaction_active is False
        assert planner.last_metrics.compacted is True

        # Speculative branch with frame=None preserves the parent's cached image prefix.
        br = planner.branch()
        ask = asyncio.create_task(br.ask("Speculative"))
        while len(transports[0].sent) < 3:
            await asyncio.sleep(0)
        fk = transports[0].sent[2]
        assert fk["type"] == "fork_turn" and fk["hasFrame"] is True and fk["imageLimit"] == "all"
        assert "images" not in fk
        await transports[0].inbox.put(
            {"type": "fork_result", "id": fk["id"], "forkId": fk["forkId"], "ok": True, "text": 'done "spec"'}
        )
        assert await ask == 'done "spec"'
        await planner.close()

    asyncio.run(run())


def test_continuous_loop_speculative_open_adopts_on_match_and_discards_on_popup(monkeypatch):
    from freefall.elements import ElementTable
    from freefall.safety.killswitch import KillSwitch
    from freefall.types import Frame
    from tandem import continuous, screen
    from tandem.continuous import ContinuousLoop
    from tandem.speculative import matches_opened_target
    from tandem.stream_planner import TurnMetrics

    class FakeBranch:
        def __init__(self, planner, reply: str, delay_s: float = 0.04):
            self.planner = planner
            self.reply = reply
            self.delay_s = delay_s
            self.adopted = False
            self.closed = False
            self.last_metrics = TurnMetrics(input_tokens=400, cached_tokens=360, output_tokens=15, turn_ms=40)

        async def ask(self, text: str, *, frame=None, preserve_images: bool = True) -> str:
            self.planner.branch_prompts.append(text)
            await asyncio.sleep(self.delay_s)
            return self.reply

        async def adopt(self):
            self.adopted = True
            self.planner.adopted_count += 1
            return {"success": True}

        async def close(self):
            self.closed = True
            self.planner.closed_count += 1

    class SpeculativeFakePlanner:
        name = "spec-fake"
        supports_images = True
        has_thread = True

        def __init__(self, turns: list[list[str]], branch_reply: str):
            self.turns = list(turns)
            self.branch_reply = branch_reply
            self.stream_calls = 0
            self.branch_prompts: list[str] = []
            self.adopted_count = 0
            self.closed_count = 0
            self.last_metrics = TurnMetrics(input_tokens=300, cached_tokens=0, output_tokens=10, turn_ms=20)

        async def stream_turn(self, text: str, *, system_prompt: str, frame=None, extra_frames=()):
            self.stream_calls += 1
            self.last_metrics = TurnMetrics(input_tokens=300, cached_tokens=200, output_tokens=10, turn_ms=20)
            for line in self.turns.pop(0):
                yield line

        def branch(self):
            return FakeBranch(self, self.branch_reply)

        async def finish_before_replan(self, stream):
            async for _ in stream:
                pass

        async def interrupt(self):
            return None

    class DelayedOpenWatcher:
        def __init__(self, initial: screen.Snapshot, next_snap: screen.Snapshot, delay_s: float = 0.06):
            self.snap = initial
            self.next_snap = next_snap
            self.delay_s = delay_s
            self.focus_since = 0

        def set_active(self, active: bool):
            return None

        def latest(self):
            return self.snap

        async def refresh_now(self, refresh_windows: bool = False):
            return self.snap

        def windows(self):
            return [self.snap.window]

        async def wait_for_change(self, before_seq: int, timeout_s: float = 0.45):
            await asyncio.sleep(self.delay_s)
            self.snap = self.next_snap
            return self.snap

        async def ready_for_text(self):
            return True

    def make_snap(seq: int, cls: str, title: str, color: tuple[int, int, int]) -> screen.Snapshot:
        from io import BytesIO

        from PIL import Image

        buf = BytesIO()
        Image.new("RGB", (64, 40), color).save(buf, format="JPEG")
        return screen.Snapshot(
            window={"address": f"0x{seq}", "class": cls, "title": title},
            frame=Frame(buf.getvalue(), 64, 40, seq / 10.0, seq=seq, label=title),
            table=ElementTable(f"t{seq}", seq, 64, 40, {}),
            tokens={},
        )

    term_snap = make_snap(1, "Alacritty", "Terminal", (10, 10, 10))
    write_snap = make_snap(2, "omawrite", "Write - Untitled", (240, 240, 240))
    popup_snap = make_snap(2, "zenity", "Notification", (220, 40, 40))

    assert matches_opened_target(write_snap, "Write", {"write": "omawrite"}) is True
    assert matches_opened_target(popup_snap, "Write", {"write": "omawrite"}) is False

    executed: list[str] = []

    async def fake_execute(cmd, view, stop, mode, names, windows, held):
        executed.append(cmd.raw)

    monkeypatch.setattr(continuous, "execute_input", fake_execute)
    monkeypatch.setattr(screen, "active_window", AsyncMock(return_value=write_snap.window))

    async def run():
        async def allow_confirm(_summary: str) -> bool:
            return True

        # Case 1: Write opens as expected -> speculative branch overlaps wait_for_change, adopts, and finishes in 1 stream call!
        executed.clear()
        planner_hit = SpeculativeFakePlanner([['open "Write"']], 'type "Hello world"\ndone "Typed Hello world"')
        traces_hit: list[dict] = []
        loop_hit = ContinuousLoop(
            planner=planner_hit,
            names={"write": "omawrite"},
            live=True,
            drive=True,
            stop=KillSwitch(),
            status=lambda _: None,
            watcher=DelayedOpenWatcher(term_snap, write_snap),
            require_addressed_when_cold=False,
            confirm=allow_confirm,
            speculative_branching=True,
            on_trace=lambda _id, rec: traces_hit.append(rec),
        )
        await loop_hit.submit_speech("Open Write and type Hello world", wait=True)
        assert planner_hit.stream_calls == 1
        assert planner_hit.adopted_count == 1
        assert executed == ['open "Write"', 'type "Hello world"']
        assert traces_hit[0]["outcome"] == "done"
        assert traces_hit[0]["ticks"][0]["speculative"]["status"] == "adopted"
        assert traces_hit[0]["ticks"][0]["speculative"]["overlap_ms"] >= 30
        assert traces_hit[0]["ticks"][1]["speculative_adopted"]["target"] == "Write"

        # Case 2: Unexpected zenity popup steals focus -> speculative branch is discarded and Tick 2 runs normally!
        executed.clear()
        planner_miss = SpeculativeFakePlanner(
            [['open "Write"'], ["press escape"], ['done "Dismissed popup"']],
            'type "Should never run"\ndone "Wrong"',
        )
        traces_miss: list[dict] = []
        loop_miss = ContinuousLoop(
            planner=planner_miss,
            names={"write": "omawrite"},
            live=True,
            drive=True,
            stop=KillSwitch(),
            status=lambda _: None,
            watcher=DelayedOpenWatcher(term_snap, popup_snap),
            require_addressed_when_cold=False,
            confirm=allow_confirm,
            speculative_branching=True,
            on_trace=lambda _id, rec: traces_miss.append(rec),
        )
        await loop_miss.submit_speech("Open Write and type Hello world", wait=True)
        assert planner_miss.stream_calls == 3
        assert planner_miss.adopted_count == 0
        assert planner_miss.closed_count == 1
        assert 'type "Should never run"' not in executed
        assert executed == ['open "Write"', "press escape"]
        assert traces_miss[0]["ticks"][0]["speculative"]["status"] == "discarded"
        assert traces_miss[0]["ticks"][0]["speculative"]["reason"] == "focus_mismatch"

        # Case 3: Branch replies WAIT -> discarded cleanly and Tick 2 runs normally with the real screen.
        executed.clear()
        planner_wait = SpeculativeFakePlanner([['open "Write"'], ['done "Checked screen"']], "WAIT")
        traces_wait: list[dict] = []
        loop_wait = ContinuousLoop(
            planner=planner_wait,
            names={"write": "omawrite"},
            live=True,
            drive=True,
            stop=KillSwitch(),
            status=lambda _: None,
            watcher=DelayedOpenWatcher(term_snap, write_snap),
            require_addressed_when_cold=False,
            confirm=allow_confirm,
            speculative_branching=True,
            on_trace=lambda _id, rec: traces_wait.append(rec),
        )
        await loop_wait.submit_speech("Open Write and inspect it", wait=True)
        assert planner_wait.stream_calls == 2
        assert planner_wait.adopted_count == 0
        assert planner_wait.closed_count == 1
        assert traces_wait[0]["ticks"][0]["speculative"]["reason"] == "needs_view"
        assert any(h.get("kind") == "speculative_discarded" for h in traces_wait[0].get("helpers", []))

    asyncio.run(run())

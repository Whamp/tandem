"""Persistent local voice navigation on Omarchy. Run python -m tandem.voice --help."""

import argparse
import asyncio
import json
import os
import signal
import subprocess
import tempfile
from array import array
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing, nullcontext, suppress
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4

from freefall.audio.sources import read_wav
from freefall.audio.utterance import is_stop
from freefall.providers import chatgpt
from freefall.safety.killswitch import KillSwitch
from tandem.calibrate import build_frontend, load_audio_profile
from tandem.continuous import ContinuousLoop
from tandem.latency import RequestLatency
from tandem.decisions import DecisionService
from tandem.desktop import assist
from tandem.durable_planner import DEFAULT_IMAGE_HISTORY, DurablePlanner, parse_image_history
from tandem.eval.planner import DEEPSEEK, TERRA
from tandem.eval.traces import recording, trace_bucket
from tandem.feedback import remember
from tandem.usage import task_usage
from tandem.fireworks import FIREWORKS_BY_ID, FIREWORKS_MODELS, FireworksPlanner
from tandem.pi_planner import DEFAULT_PI_MODEL, DEFAULT_PI_THINKING, PiRpcPlanner
from tandem.screen import preload_controls
from tandem.speech import BatchTranscriberAdapter, StreamingTranscriber, speech_events
from tandem.stream_planner import LoopPlanner, PersistentTerraSession
from tandem.tts import (
    DEFAULT_TTS_SPEED,
    DEFAULT_TTS_VOICE,
    KokoroSpeaker,
    Speaker,
    has_pipewire_aec,
)
from tandem.intent import REQUEST, STOP, app_names, navigation_plan, normalize_voice, tts_toggle_intent
from tandem.omarchy import ask_user, destination, navigate
from tandem.voice_status import voice_status
from tandem.teaching import Teacher, sample
from tandem.t3 import T3Code

MODEL = "parakeet-unified-en-0.6b-Q8_0.gguf"
HANDY_VAD = Path("/usr/lib/Handy/resources/models/silero-vad-v6.2-F32.gguf")
CHUNK = 1024  # One Silero frame, 512 signed 16-bit samples at 16 kHz.
PAUSE_FRAMES = 13
PAUSE_MS = 32 * PAUSE_FRAMES
MAX_BYTES = 20 * 32000


def parakeet_path() -> Path:
    hub = Path(os.environ.get("HF_HUB_CACHE", Path.home() / ".cache/huggingface/hub"))
    repo = hub / "models--handy-computer--parakeet-unified-en-0.6b-gguf"
    files = [p for p in repo.glob(f"snapshots/*/{MODEL}") if p.is_file()]
    if not files:
        raise FileNotFoundError(f"Install {MODEL} in Handy first")
    return max(files, key=lambda p: p.stat().st_mtime)


async def audio_chunks(wav: Path | None, ready: Callable[[], None]) -> AsyncGenerator[bytes, None]:
    if wav:
        pcm, rate = read_wav(wav)
        if rate != 16000:
            raise ValueError("Expected a 16 kHz WAV")
        ready()
        pcm += bytes(32000)
        for i in range(0, len(pcm), CHUNK):
            yield pcm[i : i + CHUNK].ljust(CHUNK, b"\0")
        return
    proc = await asyncio.create_subprocess_exec(
        "parec",
        "--raw",
        "--client-name=Tandem",
        "--format=s16le",
        "--channels=1",
        "--rate=16000",
        "--latency-msec=40",
        stdout=asyncio.subprocess.PIPE,
    )
    assert proc.stdout
    try:
        first = await proc.stdout.readexactly(CHUNK)
        ready()
        yield first
        while True:
            yield await proc.stdout.readexactly(CHUNK)
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.terminate()
        await proc.communicate()


def samples(pcm: bytes) -> array:
    return array("f", (x / 32768 for x in array("h", pcm)))


async def utterances(
    chunks: AsyncIterator[bytes], voiced: Callable[[bytes], bool], status: Callable[[str], None]
) -> AsyncIterator[bytes]:
    """Keep the onset and wait for a speech pause, even when the room is loud."""
    lead: deque[bytes] = deque(maxlen=10)
    active = bytearray()
    consecutive = quiet = 0
    async for chunk in chunks:
        speaking = voiced(chunk)
        if not active:
            lead.append(chunk)
            consecutive = consecutive + 1 if speaking else 0
            if consecutive >= 2:
                active.extend(b"".join(lead))
                lead.clear()
                consecutive = quiet = 0
                status("Hearing speech")
            continue
        if len(active) < MAX_BYTES:
            active.extend(chunk)
        quiet = 0 if speaking else quiet + 1
        if quiet >= PAUSE_FRAMES:
            if len(active) >= MAX_BYTES:
                status("Request too long. Please repeat in a shorter phrase.")
            else:
                yield bytes(active)
            active.clear()


def save_voice(voice_id: str, data: dict[str, Any]) -> None:
    data["usage"] = task_usage(data)
    with recording("voice", trace_id=voice_id, **data):
        pass


class VoiceSession:
    def __init__(
        self,
        *,
        live: bool,
        planner: str,
        terra: chatgpt.ChatGPTProvider | None,
        status: Callable[[str], None] = print,
        loop_planner: LoopPlanner | None = None,
        speaker: Speaker | None = None,
        speak_enabled: bool = False,
        confirmations: bool = False,
        barge_in: str = "auto",
    ):
        self.live = live
        self.planner = planner
        self.legacy_provider = (
            FireworksPlanner(model=FIREWORKS_BY_ID[planner])
            if planner in FIREWORKS_BY_ID and loop_planner is None
            else terra
        )
        self.loop_planner = loop_planner
        self.status = status
        self.speaker = speaker
        self.speak_enabled = speak_enabled and speaker is not None
        self.confirmations = confirmations
        self.barge_in = barge_in
        self.has_aec = False
        self.names = app_names()
        service = DecisionService(proxied=planner in (DEEPSEEK, DEEPSEEK + "-fast") or planner in FIREWORKS_BY_ID)
        # The continuous loop can use a local wake phrase. Legacy planning requires Jev.
        self.service = service if loop_planner is None or service.can_launch else None
        self.jev_screen = False
        self.drive = False
        self.previous = ""
        self.queue_ms = 0
        self.pending_controls: asyncio.Task | None = None
        self.stop = KillSwitch()
        self.teacher: Teacher | None = None
        self.t3 = T3Code()
        self.continuous: ContinuousLoop | None = None

    async def handle(self, transcript: str, stt_ms: int, replay: bool) -> None:
        text = normalize_voice(transcript)
        start = perf_counter()
        voice_id = uuid4().hex
        teacher = self.teacher
        steps: list[dict[str, Any]] = []
        record: dict[str, Any] = dict(
            transcript=transcript,
            source="wav" if replay else "microphone",
            model=MODEL,
            live=self.live,
            stt_ms=stt_ms,
            queue_ms=self.queue_ms,
            pause_ms=PAUSE_MS,
            steps=steps,
            planner="local",
            outcome="pending",
        )

        def addressed():
            if teacher:
                teacher.begin_request(voice_id)
            with suppress(OSError):
                remember(voice_id, record)

        try:
            actions = navigation_plan(text, self.names)
            request = REQUEST.fullmatch(text)
            ambiguous_email = request and request[1] in {"email", "e mail", "my email", "my e mail"} and not actions
            if not actions and self.planner and not ambiguous_email and self.service is not None:
                record.update(planner=self.planner, effort="low")
                message = await assist(
                    record,
                    self.names,
                    self.legacy_provider,
                    self.stop,
                    self.status,
                    self.previous,
                    self.service,
                    self.drive,
                    teacher.observe if teacher else None,
                    addressed,
                    self.t3,
                    self.pending_controls,
                )
                self.status(message)
                return
            addressed()
            self.t3.selected = None
            record["plan"] = actions
            if not actions:
                record["outcome"] = "unresolved"
                if ambiguous_email:
                    self.status("Which app? Say “Open Google Mail” or “Open Proton Mail”.")
                else:
                    self.status("No matching destination. Try “Open my calendar”.")
                return
            if teacher:
                await sample(teacher.history)
            for label in actions:
                if self.live:
                    self.status(f"Opening {label}…")
                step: dict[str, Any] = {}
                steps.append(step)
                step["start_ms"] = round((perf_counter() - start) * 1000)
                await navigate(destination(label), self.stop, self.live, step, confirmations=self.confirmations)
            record["outcome"] = "verified" if self.live else "dry-run"
            self.status(("Verified " if self.live else "Would open ") + " → ".join(actions))
        except asyncio.CancelledError:
            record["outcome"] = "interrupted"
            raise
        except Exception as exc:
            record.update(outcome="failed", error=type(exc).__name__)
            self.status(f"Stopped this request. {exc}")
        finally:
            record["total_after_detection_ms"] = self.queue_ms + stt_ms + round((perf_counter() - start) * 1000)
            # The session can take the next command while rclone uploads this one.
            if record["outcome"] == "ignored" and teacher:
                teacher.ignored_speech = dict(t=perf_counter(), kind="ignored_speech", text=transcript)
            if record["outcome"] != "ignored":
                with suppress(OSError):
                    remember(voice_id, record)
                if teacher and not teacher.task and not self.stop.stopped:
                    teacher.tail = asyncio.create_task(teacher.after_request())
                self.previous = transcript
                asyncio.get_running_loop().run_in_executor(None, save_voice, voice_id, record)

    async def listen(
        self,
        chunks: AsyncIterator[bytes],
        transcribe: Callable[[bytes], str],
        *,
        voiced: Callable[[bytes], bool],
        replay: bool,
        preload: bool = False,
    ) -> None:
        # Keep hearing stop while one follow-up waits for fresh screen state.
        requests: asyncio.Queue[tuple[str, int, float]] = asyncio.Queue(maxsize=1)

        busy = False

        async def discard_controls():
            pending, self.pending_controls = self.pending_controls, None
            if pending:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)

        async def process() -> None:
            nonlocal busy
            while True:
                words, duration, queued = await requests.get()
                busy = True
                self.queue_ms = round((perf_counter() - queued) * 1000)
                self.stop = KillSwitch()
                try:
                    await self.handle(words, duration, replay)
                finally:
                    await discard_controls()
                    busy = False
                    requests.task_done()

        worker = asyncio.create_task(process())

        def interrupt():
            nonlocal worker
            self.stop.trigger("user demonstration")
            worker.cancel()
            if not requests.empty():
                requests.get_nowait()
                requests.task_done()
            self.stop = KillSwitch()
            worker = asyncio.create_task(process())

        teacher = self.teacher
        onset = 0

        def hearing(message):
            nonlocal onset
            if teacher:
                onset = teacher.generation
                if teacher.task:
                    return
            self.status(message)

        if teacher:
            teacher.interrupt = interrupt
        try:
            async for pcm in utterances(chunks, voiced, hearing):
                if preload and not busy and not (teacher and teacher.task) and not self.t3.selected:
                    await discard_controls()
                    self.pending_controls = asyncio.create_task(preload_controls())
                start = perf_counter()
                transcript = await asyncio.to_thread(transcribe, pcm)
                if teacher and teacher.generation != onset:
                    continue
                stt_ms = round((perf_counter() - start) * 1000)
                text = normalize_voice(transcript)
                if replay:
                    print(json.dumps(dict(transcript=transcript, stt_ms=stt_ms)))
                if text in STOP or is_stop(text):
                    self.stop.trigger("voice stop")
                    return
                if teacher and teacher.task:
                    if text in {"finish demonstration", "discard demonstration"}:
                        teacher.toggle(discard=text.startswith("discard"))
                    elif text:
                        teacher.events.append(dict(t=start, kind="narration", text=transcript))
                    continue
                if teacher and (text == "let me show you" or text.startswith("let me show you ")):
                    teacher.toggle(transcript)
                    continue
                if not text or (not self.planner and not REQUEST.fullmatch(text)):
                    self.status("No command recognized")
                    continue
                if requests.full():
                    self.status("Still working. Please repeat that request.")
                    continue
                requests.put_nowait((transcript, stt_ms, perf_counter()))
                if replay:
                    await requests.join()
        finally:
            self.stop.trigger("listener closed")
            await discard_controls()
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker

    async def listen_continuous(
        self,
        chunks: AsyncIterator[bytes],
        transcriber: StreamingTranscriber,
        *,
        voiced: Callable[[bytes], bool],
        replay: bool,
        preprocess: Callable[[bytes], bytes] | None = None,
        pause_frames: int | None = None,
    ) -> None:
        """Run the unified continuous perception and execution loop over streaming speech."""
        assert self.loop_planner is not None
        teacher = self.teacher

        def on_addressed(voice_id: str, record: dict[str, Any]) -> None:
            if teacher:
                teacher.begin_request(voice_id)
            with suppress(OSError):
                remember(voice_id, record)

        def on_trace(voice_id: str, record: dict[str, Any]) -> None:
            if record.get("outcome") == "ignored" and teacher:
                teacher.ignored_speech = dict(t=perf_counter(), kind="ignored_speech", text=record["transcript"])
            if record.get("outcome") != "ignored":
                with suppress(OSError):
                    remember(voice_id, record)
                if teacher and not teacher.task and not self.stop.stopped:
                    teacher.tail = asyncio.create_task(teacher.after_request())
                self.previous = str(record.get("transcript", ""))
                asyncio.get_running_loop().run_in_executor(None, save_voice, voice_id, record)

        def speak_if_enabled(text: str) -> None:
            if self.speak_enabled and self.speaker is not None:
                self.speaker.speak(text)

        loop = ContinuousLoop(
            planner=self.loop_planner,
            names=self.names,
            live=self.live,
            drive=self.drive,
            stop=self.stop,
            status=self.status,
            speak=speak_if_enabled if self.speaker is not None else None,
            on_barge_in=self.speaker.cancel if self.speaker is not None and self.barge_in != "off" else None,
            service=self.service,
            jev_screen=self.jev_screen,
            t3_client=self.t3,
            observe=teacher.observe if teacher else None,
            on_trace=on_trace,
            on_addressed=on_addressed,
            confirmations=self.confirmations,
        )
        self.continuous = loop
        onset_gen = 0
        running_loop = asyncio.get_running_loop()

        def interrupt_for_teacher() -> None:
            self.stop.trigger("user demonstration")
            running_loop.create_task(loop.interrupt(reason="user demonstration"))
            self.stop = KillSwitch()
            loop.stop = self.stop
            loop._bridge.stop = self.stop

        def hearing(message: str) -> None:
            nonlocal onset_gen
            if teacher:
                onset_gen = teacher.generation
                if teacher.task:
                    return
            self.status(message)

        if teacher:
            teacher.interrupt = interrupt_for_teacher

        idle = "Listening" if self.live else "Listening · dry run"
        speech_kwargs: dict[str, Any] = dict(
            voiced=voiced,
            status=hearing,
            idle_status=idle,
            preprocess=preprocess,
        )
        if pause_frames is not None:
            speech_kwargs["pause_frames"] = pause_frames
        await loop.start()
        try:
            async for event in speech_events(chunks, transcriber, **speech_kwargs):
                if event.kind == "onset":
                    await loop.on_speech_onset(None if replay else event.speech_start)
                    continue
                if event.kind == "empty":
                    loop.on_speech_empty()
                    continue
                if event.kind == "stop":
                    if replay:
                        print(json.dumps(dict(transcript=event.text, stt_ms=event.stt_ms, kind="stop")))
                    if self.speaker is not None:
                        self.speaker.cancel()
                    self.stop.trigger("voice stop")
                    await loop.interrupt(reason="voice stop")
                    return
                if event.kind == "partial":
                    continue
                # Finalized utterance.
                if teacher and teacher.generation != onset_gen:
                    self.status(idle)
                    continue
                transcript = event.text
                if self.speaker is not None and self.speaker.is_probable_echo(transcript):
                    self.status(idle)
                    continue
                text = normalize_voice(transcript)
                if replay:
                    print(json.dumps(dict(transcript=transcript, stt_ms=event.stt_ms)))
                if teacher and teacher.task:
                    if text in {"finish demonstration", "discard demonstration"}:
                        teacher.toggle(discard=text.startswith("discard"))
                    elif text:
                        teacher.events.append(dict(t=perf_counter(), kind="narration", text=transcript))
                    continue
                if teacher and (text == "let me show you" or text.startswith("let me show you ")):
                    teacher.toggle(transcript)
                    continue
                if not text:
                    self.status(idle)
                    continue
                tts_toggle = tts_toggle_intent(text)
                if tts_toggle is not None:
                    if not tts_toggle:
                        self.speak_enabled = False
                        if self.speaker is not None:
                            self.speaker.cancel()
                        self.status("Spoken replies off")
                    elif self.speaker is not None and await self.speaker.warm():
                        self.speak_enabled = True
                        self.status("Spoken replies on")
                        if not replay:
                            self.speaker.speak("Spoken replies on.")
                    else:
                        self.speak_enabled = False
                        self.status("Spoken replies unavailable")
                    continue
                # Fast local app/workspace switching while keeping the continuous loop's memory in sync.
                actions = navigation_plan(text, self.names)
                if actions:
                    if loop.active:
                        await loop.interrupt(reason="local navigation")
                    await self.handle(transcript, event.stt_ms, replay)
                    summary = ("Opened " if self.live else "Would open ") + " -> ".join(actions)
                    loop.note_external_action(transcript, summary)
                    continue
                await loop.submit_speech(
                    transcript,
                    stt_ms=event.stt_ms,
                    replay=replay,
                    wait=replay,
                    latency=RequestLatency(event.detected, speech_end=event.speech_end, hearing_ms=event.hearing_ms)
                    if not replay and event.detected is not None
                    else None,
                )
        finally:
            if self.speaker is not None:
                self.speaker.cancel()
            self.stop.trigger("listener closed")
            await loop.stop_all()
            self.continuous = None


async def run_voice(args: argparse.Namespace) -> None:
    with tempfile.TemporaryDirectory() as work, voice_status(work, enabled=args.notify, live=args.live) as status:
        terra = None
        loop_planner: LoopPlanner | None = None
        use_continuous = args.planner != "local" and not getattr(args, "legacy_loop", False)
        go_model = DEEPSEEK + "-fast" if use_continuous and getattr(args, "go_fast", None) is not False else DEEPSEEK
        fireworks_model = FIREWORKS_MODELS[getattr(args, "fireworks_tier", None) or "standard"]
        history = getattr(args, "image_history", DEFAULT_IMAGE_HISTORY)
        if history == "unset":
            history = DEFAULT_IMAGE_HISTORY
        if args.planner == "terra":
            if use_continuous and getattr(args, "terra_transport", "pi") == "pi":
                loop_planner = DurablePlanner(
                    "openai", TERRA, thinking=getattr(args, "effort", "low"), cwd=work, image_history=history
                )
            elif use_continuous:
                tier = (
                    None
                    if getattr(args, "service_tier", "fast") == "default"
                    else getattr(args, "service_tier", "fast")
                )
                loop_planner = PersistentTerraSession(
                    TERRA,
                    effort=getattr(args, "effort", "low"),
                    service_tier=tier,
                    codex_bin=chatgpt.find_codex(),
                    workdir=work,
                )
            else:
                terra = chatgpt.ChatGPTProvider(
                    TERRA, effort=getattr(args, "effort", "low"), codex_bin=chatgpt.find_codex(), workdir=work
                )
        elif args.planner == "go" and use_continuous:
            loop_planner = DurablePlanner("go", go_model, cwd=work, image_history=history)
        elif args.planner == "fireworks" and use_continuous:
            loop_planner = DurablePlanner("fireworks", fireworks_model, cwd=work, image_history=history)
        elif args.planner == "pi":
            loop_planner = PiRpcPlanner(
                model=getattr(args, "pi_model", DEFAULT_PI_MODEL),
                thinking=getattr(args, "thinking", DEFAULT_PI_THINKING),
                cwd=work,
            )
        planner = {
            "local": "",
            "terra": TERRA,
            "go": go_model,
            "fireworks": fireworks_model.rsplit("/", 1)[-1],
            "pi": getattr(args, "pi_model", DEFAULT_PI_MODEL),
        }[args.planner]
        speak_opt = getattr(args, "speak", None)
        speak_enabled = bool(speak_opt) if speak_opt is not None else False
        # Keep KokoroSpeaker attached in live mic mode (unless --no-speak) so voice commands can toggle TTS live.
        attach_speaker = speak_enabled or (bool(args.live and not args.wav) and speak_opt is not False)
        speaker: Speaker | None = (
            KokoroSpeaker(
                url=getattr(args, "tts_url", None),
                voice=getattr(args, "tts_voice", DEFAULT_TTS_VOICE),
                speed=getattr(args, "tts_speed", DEFAULT_TTS_SPEED),
            )
            if attach_speaker
            else None
        )
        confirm_opt = getattr(args, "confirm", None)
        session = VoiceSession(
            live=args.live,
            planner=planner,
            terra=terra,
            status=status,
            loop_planner=loop_planner,
            speaker=speaker,
            speak_enabled=speak_enabled,
            confirmations=bool(confirm_opt) if confirm_opt is not None else False,
            barge_in=getattr(args, "barge_in", "auto"),
        )

        session.jev_screen = getattr(args, "jev_screen", False)
        task = asyncio.current_task()
        assert task
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)

        if args.live and planner:
            if getattr(args, "background", False):
                session.drive = False
                if confirm_opt is None:
                    session.confirmations = False
            elif getattr(args, "ask_drive", False):
                consent = Path(os.environ["XDG_RUNTIME_DIR"]) / "tandem/drive-consent"
                disclosure = (
                    "Start with “Hey Tandem”. Speech during a task and for 30 seconds afterward can go to the planner. "
                    if session.service is None
                    else "Speech text can go to Jev on OpenRouter. The legacy loop can also send images and controls to Jev. "
                )
                if session.jev_screen:
                    disclosure += "Screen inspection can also send the focused window to Jev. "
                session.drive = consent.exists() or await ask_user(
                    "Allow Tandem to control the keyboard and mouse while listening until logout? "
                    f"{disclosure}The planner can receive requests, window titles, controls and focused window images. "
                    "Say “Stop listening” or run scripts/tandem off to stop. Cancel keeps background controls only."
                )
                if session.drive:
                    consent.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    consent.touch()
                if confirm_opt is None:
                    session.confirmations = True
            else:
                # Streamlined live default: direct Drive mode without modal consent/confirmation friction.
                session.drive = True
                if confirm_opt is None:
                    session.confirmations = False

        warm_target = loop_planner or terra
        warm = asyncio.create_task(warm_target.warm()) if warm_target else None
        try:
            if speaker is not None:
                session.has_aec = has_pipewire_aec()
                if session.speak_enabled:
                    await speaker.warm()
            if planner and session.service is not None:
                await session.service.start()
            if args.notify and not args.wav and trace_bucket():
                session.teacher = Teacher(status)
            await listen_with_parakeet(session, args.wav)
        finally:
            print("Listening off", flush=True)
            if speaker is not None:
                await speaker.close()
            if session.service is not None:
                await session.service.close()
            if isinstance(loop_planner, PiRpcPlanner):
                await loop_planner.close()
            if warm:
                warm.cancel()
                await asyncio.gather(warm, return_exceptions=True)
                if terra is not None or isinstance(loop_planner, PersistentTerraSession):
                    await chatgpt.close_all()


async def listen_with_parakeet(session: VoiceSession, wav: Path | None) -> None:
    """Load local audio models while the decision service starts."""
    import transcribe_cpp

    with (
        transcribe_cpp.Model(parakeet_path()) as model,
        # Short decoder steps stall on thread synchronization on a busy desktop.
        model.session(n_threads=min(4, os.cpu_count() or 1) if model.device.device_type == "cpu" else 1) as speech,
        transcribe_cpp.Model(HANDY_VAD, backend="cpu") as detector,
        detector.vad_session(n_threads=1) as vad,
        session.teacher.shortcuts() if session.teacher else nullcontext(),
    ):
        profile = load_audio_profile()
        hpf, gate = build_frontend(profile)
        last_rms = 0.0
        speaking_active = False

        def preprocess(pcm: bytes) -> bytes:
            nonlocal last_rms
            filtered, last_rms = hpf.process(pcm)
            return filtered

        def voiced(pcm: bytes) -> bool:
            nonlocal speaking_active
            prob = float(vad.stream_feed(samples(pcm)).probs[0])
            rms_boost = (
                2.2
                if (
                    session.speaker is not None
                    and session.speaker.in_echo_window
                    and session.barge_in == "auto"
                    and not session.has_aec
                )
                else 1.0
            )
            speaking_active = gate.evaluate(prob, last_rms, active=speaking_active, rms_boost=rms_boost)
            return speaking_active

        def legacy_voiced(pcm: bytes) -> bool:
            filtered, rms = hpf.process(pcm)
            prob = float(vad.stream_feed(samples(filtered)).probs[0])
            return gate.evaluate(prob, rms, active=False)

        def transcribe(pcm: bytes) -> str:
            return speech.run(samples(pcm)).text.strip()

        def ready() -> None:
            session.status("Listening" if session.live else "Listening · dry run")

        async with aclosing(audio_chunks(wav, ready)) as chunks:
            if session.loop_planner is not None:
                # Full-context Parakeet on GPU is both faster (~75-105 ms) and far more
                # accurate than low-context buffered streaming, while periodic partial
                # checks still catch mid-utterance "stop" immediately.
                await session.listen_continuous(
                    chunks,
                    BatchTranscriberAdapter(transcribe, check_partials=not wav),
                    voiced=voiced,
                    replay=bool(wav),
                    preprocess=preprocess,
                    pause_frames=profile.pause_frames,
                )
            else:
                await session.listen(
                    chunks,
                    transcribe,
                    voiced=legacy_voiced,
                    replay=bool(wav),
                    preload=bool(session.live and session.planner and not wav),
                )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wav", type=Path, help="Replay 16 kHz WAV instead of using the default microphone")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Run live desktop actions in direct Drive mode without confirmation popups by default",
    )
    parser.add_argument(
        "--confirm",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Opt into per-action confirmation prompts in live mode (default: off for --live, on for --ask-drive)",
    )
    parser.add_argument(
        "--background",
        action="store_true",
        help="Restrict --live to background/native actions without keyboard or mouse Drive",
    )
    parser.add_argument(
        "--speak",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Start with spoken Kokoro TTS replies enabled (default: off; say 'turn on text to speech' or 'TTS off' anytime)",
    )
    parser.add_argument(
        "--tts-url",
        default=None,
        help="Local Kokoro TTS endpoint (default: $TANDEM_TTS_URL or http://127.0.0.1:8880/v1/audio/speech)",
    )
    parser.add_argument(
        "--tts-voice",
        default=DEFAULT_TTS_VOICE,
        help=f"Kokoro voice name or blend (default: {DEFAULT_TTS_VOICE})",
    )
    parser.add_argument(
        "--tts-speed",
        type=float,
        default=DEFAULT_TTS_SPEED,
        help=f"Kokoro speech speed 0.5-2.0 (default: {DEFAULT_TTS_SPEED})",
    )
    parser.add_argument(
        "--barge-in",
        choices=["auto", "immediate", "off"],
        default="auto",
        help="How speech onset interrupts spoken replies (default: auto, echo-aware on speakers)",
    )
    parser.add_argument(
        "--planner",
        choices=["local", "terra", "go", "fireworks", "pi"],
        default="local",
        help="Optional planner for unresolved commands",
    )
    parser.add_argument(
        "--pi-model",
        default=DEFAULT_PI_MODEL,
        help=f"Model ID for --planner pi (default: {DEFAULT_PI_MODEL})",
    )
    parser.add_argument(
        "--thinking",
        default=DEFAULT_PI_THINKING,
        help=f"Thinking level for --planner pi (default: {DEFAULT_PI_THINKING})",
    )
    parser.add_argument(
        "--effort",
        default="low",
        help="Planner reasoning effort (default: low)",
    )
    parser.add_argument("--terra-transport", choices=["pi", "codex"], default="pi", help="Continuous Terra transport")
    parser.add_argument(
        "--service-tier",
        default="fast",
        help="Codex service tier for Terra (default: fast; use 'default' for standard)",
    )
    parser.add_argument(
        "--legacy-loop",
        action="store_true",
        help="Use the earlier turn-based Freefall Brain loop instead of the continuous loop",
    )
    parser.add_argument(
        "--ask-drive", action="store_true", help="Ask to enable foreground keyboard and pointer control"
    )
    parser.add_argument("--notify", action="store_true", help="Show the listening indicator")
    parser.add_argument(
        "--go-fast",
        action=argparse.BooleanOptionalAction,
        help="Use OpenCode Go Flash Fast (default for continuous Go)",
    )
    parser.add_argument(
        "--jev-screen",
        action="store_true",
        help="Allow planner-requested focused screenshots for batched Jev checks on OpenRouter",
    )
    parser.add_argument("--fireworks-tier", choices=FIREWORKS_MODELS, help="Fireworks service tier (default: standard)")
    parser.add_argument(
        "--vision", action="store_true", help="Enable screenshots for DeepSeek (already enabled by default)"
    )
    parser.add_argument(
        "--image-history",
        default="unset",
        help="Maximum screenshots per Pi Durable request (default: all, keeps every image; integer caps per request; 0 disables images)",
    )
    args = parser.parse_args()
    if args.image_history != "unset":
        try:
            args.image_history = parse_image_history(args.image_history)
        except ValueError:
            parser.error("--image-history requires a nonnegative count or 'all'")
        if (
            args.legacy_loop
            or args.planner not in ("terra", "go", "fireworks")
            or (args.planner == "terra" and args.terra_transport != "pi")
        ):
            parser.error("--image-history requires a nonnegative count or 'all' and a Pi Durable planner")
        if args.vision and args.image_history == 0:
            parser.error("--vision conflicts with --image-history 0")
    if args.fireworks_tier and (args.planner != "fireworks" or args.legacy_loop):
        parser.error("--fireworks-tier requires continuous Fireworks")
    if args.go_fast is not None and (args.planner != "go" or args.legacy_loop):
        parser.error("--go-fast requires the continuous Go planner")
    if args.vision and (args.planner not in ("fireworks", "go") or args.legacy_loop):
        parser.error("--vision requires continuous Fireworks or Go")
    if args.planner == "fireworks" and args.effort != "low":
        parser.error("Fireworks uses low reasoning effort")
    try:
        asyncio.run(run_voice(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    except Exception as exc:
        print(f"Voice unavailable. {exc}", flush=True)
        if args.notify:
            with suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    ["hyprctl", "notify", "3", "4000", "0", "Tandem could not start or keep listening"],
                    timeout=3,
                    check=False,
                )
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()

"""Offline checks for planner selection and screenshot replay scoring."""

import asyncio
from argparse import Namespace
from unittest.mock import AsyncMock

from freefall.types import Frame, Message
from tandem import voice
from tandem.desktop import GoPlanner
from tandem.eval import vision
from tandem.eval.vm.compare import create_planner
from tandem.durable_planner import DurablePlanner


def test_default_terra_uses_pi_in_voice_and_vm(monkeypatch, tmp_path):
    listen = AsyncMock()
    monkeypatch.setattr(voice, "listen_with_parakeet", listen)
    monkeypatch.setattr(voice.DecisionService, "start", AsyncMock())
    monkeypatch.setattr(DurablePlanner, "warm", AsyncMock())
    asyncio.run(voice.run_voice(Namespace(planner="terra", notify=False, live=False, wav=None)))
    assert listen.await_args is not None
    for planner in [listen.await_args.args[0].loop_planner, create_planner("terra", str(tmp_path))]:
        assert isinstance(planner, DurablePlanner)
        assert planner.model == "gpt-6.1-terra"
        assert planner.provider == "openai"
        assert planner.thinking == "low"


def test_go_fast_vision_keeps_session_and_reasoning_budget():
    go = GoPlanner(model=vision.ROUTES["go-fast"], vision=True)
    assert go.headers()["x-opencode-session"]
    payload = go.payload([Message("user", "Read")], [Frame(b"demo", 12, 12, 0)], 400)
    assert payload["reasoning_effort"] == "low"
    assert payload["max_tokens"] == 4096
    assert payload["messages"][-1]["content"][0]["type"] == "image_url"
    assert not GoPlanner().supports_images


def test_vision_target_requires_a_point_inside_the_control():
    box = (100, 200, 130, 240)
    assert vision.correct("101 220", box)
    assert not vision.correct("130 220", box)
    assert not vision.correct("click 101 220", box)
    assert not vision.correct("", box)
    assert vision.correct("APPS", "Apps")


def test_all_replay_steps_have_the_expected_pixel_space():
    from io import BytesIO

    from PIL import Image

    steps = [(task, i) for task, group in vision.cases() for i, _, _ in group]
    assert len(steps) == 22
    for task, i in steps:
        frame = vision.screenshot(task, i)
        with Image.open(BytesIO(frame.jpeg)) as image:
            assert image.size == (frame.width, frame.height) == (1024, 640)


def test_cost_counts_cache_once_and_leaves_subscription_unpriced():
    from tandem.eval.vision_cost import estimate

    usage = dict(input_tokens=2_000_000, cached_tokens=1_000_000, output_tokens=1_000_000, reasoning_tokens=500_000)
    assert estimate("go", usage) == 0.753
    assert estimate("pi", usage) is None
    assert estimate("go", {}) is None

"""Pi Durable worker with a bounded visual context for the continuous loop."""

import shutil
from collections.abc import AsyncGenerator
from pathlib import Path
from tandem.pi_planner import PiRpcPlanner
from tandem.fireworks import FIREWORKS_MODELS
from freefall.providers.base import ProviderError

DEFAULT_IMAGE_HISTORY = 2
WORKER = Path(__file__).with_name("durable") / "worker.mjs"


class DurablePlanner(PiRpcPlanner):
    def __init__(self, provider, model, *, cwd, image_history=DEFAULT_IMAGE_HISTORY, thinking="low"):
        if image_history < 0:
            raise ValueError("Image history must be nonnegative")
        if provider not in ("go", "fireworks", "openai"):
            raise ValueError("Unsupported provider")
        if provider != "openai" and thinking not in ("low", "medium", "high", "max"):
            raise ValueError("DeepSeek requires low reasoning or higher")
        super().__init__(model=model, thinking=thinking, cwd=cwd, max_thread_turns=None, max_thread_tokens=None)
        self.provider = provider
        self.rate_route = {
            ("openai", "gpt-6.1-terra"): "pi",
            ("go", "deepseek-v4.1-flash"): "go",
            ("go", "deepseek-v4.1-flash-fast"): "go-fast",
            **{("fireworks", model_id): route for route, model_id in FIREWORKS_MODELS.items()},
        }.get((provider, model))
        self.name = f"pi-durable:{provider}/{model}"
        self.image_history = image_history
        self.supports_images = image_history > 0

    async def warm(self):
        if not shutil.which("node") or not (WORKER.parent / "node_modules/@earendil-works/pi-durable").is_dir():
            raise ProviderError("Install Node and run npm ci --prefix tandem/durable")

    def _argv(self, system_prompt):
        return ["node", str(WORKER), self.provider, self.model, self.thinking, str(self.image_history), system_prompt]

    async def finish_before_replan(self, stream: AsyncGenerator[str, None]) -> None:
        """Let Pi commit the turn and usage without executing the remaining lines."""
        async for _ in stream:
            pass

    def assistant(self) -> "DurablePlanner":
        """Isolated analysis on the same provider, without desktop authority."""
        return DurablePlanner(
            self.provider, self.model, cwd=self.cwd, thinking=self.thinking, image_history=int(self.supports_images)
        )

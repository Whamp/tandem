"""Fireworks Nexus planner for desktop control."""

import os

from freefall.providers.openai_compatible import OpenAICompatibleProvider

FIREWORKS = "deepseek-v4p1-flash-1214-ultrafast"
BASE_URL = "https://api.fireworks.ai/inference/v1"


class FireworksPlanner(OpenAICompatibleProvider):
    def __init__(self, *, vision=False, model=f"accounts/fireworks/routers/{FIREWORKS}"):
        self.supports_images = vision
        super().__init__(
            model,
            os.getenv("FIREWORKS_NEXUS_API_KEY"),
            BASE_URL,
            reasoning_effort="low",
        )

    def payload(self, messages, images, max_tokens):
        # Fireworks counts reasoning against the same limit as the visible command.
        return super().payload(messages, images if self.supports_images else (), max(max_tokens, 4096))

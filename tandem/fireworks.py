"""Fireworks Nexus planner for text-only desktop control."""

import os

from freefall.providers.openai_compatible import OpenAICompatibleProvider

FIREWORKS = "deepseek-v4p1-flash-1214-ultrafast"
BASE_URL = "https://api.fireworks.ai/inference/v1"


class FireworksPlanner(OpenAICompatibleProvider):
    supports_images = False

    def __init__(self):
        super().__init__(
            f"accounts/fireworks/routers/{FIREWORKS}",
            os.getenv("FIREWORKS_NEXUS_API_KEY"),
            BASE_URL,
            reasoning_effort="low",
        )

    def payload(self, messages, images, max_tokens):
        # Fireworks counts reasoning against the same limit as the visible command.
        return super().payload(messages, (), max(max_tokens, 4096))

"""Fireworks Nexus planner for desktop control."""

import os

from freefall.providers.openai_compatible import OpenAICompatibleProvider

FIREWORKS_STANDARD = "deepseek-v4p1-flash-1214"
FIREWORKS = FIREWORKS_STANDARD + "-ultrafast"
FIREWORKS_MODELS = {
    "standard": f"accounts/fireworks/models/{FIREWORKS_STANDARD}",
    "ultrafast": f"accounts/fireworks/routers/{FIREWORKS}",
    "flex": f"accounts/fireworks/routers/{FIREWORKS_STANDARD}-flex",
}
FIREWORKS_BY_ID = {path.rsplit("/", 1)[-1]: path for path in FIREWORKS_MODELS.values()}
BASE_URL = "https://api.fireworks.ai/inference/v1"


class FireworksPlanner(OpenAICompatibleProvider):
    def __init__(self, *, vision=False, model=FIREWORKS_MODELS["standard"]):
        self.supports_images = vision
        super().__init__(
            model,
            os.getenv("FIREWORKS_NEXUS_API_KEY"),
            BASE_URL,
            reasoning_effort="low",
        )

    def payload(self, messages, images, max_tokens):
        payload = super().payload(messages, images if self.supports_images else (), max_tokens)
        payload.pop("max_tokens", None)
        return payload

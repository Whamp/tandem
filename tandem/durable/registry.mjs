import { randomUUID } from "node:crypto";
import { createModels, createProvider } from "@earendil-works/pi-ai/models";
import { openAICompletionsApi } from "@earendil-works/pi-ai/api/openai-completions.lazy";

export async function registryForModel(provider, modelId) {
  if (provider === "openai") {
    const { ModelRuntime } = await import("@earendil-works/pi-coding-agent");
    const models = await ModelRuntime.create({ modelsPath: null });
    if (!models.isUsingOAuth("openai")) throw Error("Pi OpenAI OAuth required");
    return models;
  }
  const models = createModels();
  const go = provider === "go";
  const baseUrl = go
    ? "https://opencode.ai/inference/go/openai/v1"
    : "https://api.fireworks.ai/inference/v1";
  models.setProvider(
    createProvider({
      id: provider,
      name: provider,
      baseUrl,
      api: openAICompletionsApi(),
      auth: {
        apiKey: {
          name: "Agent Vault",
          resolve: async () => ({ auth: { apiKey: "agent-vault" } }),
        },
      },
      models: [
        {
          id: modelId,
          name: modelId,
          api: "openai-completions",
          provider,
          baseUrl,
          headers: go ? { "x-opencode-session": randomUUID() } : {},
          reasoning: true,
          input: ["text", "image"],
          contextWindow: 131072,
          // Pi requires model metadata even though the request omits a token limit.
          maxTokens: 131072,
          cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
        },
      ],
    }),
  );
  return models;
}

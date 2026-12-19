import { visualContext } from "./history.mjs";
import { createInterface } from "node:readline";
import { randomUUID } from "node:crypto";
import { BACKGROUND_CONTEXT as ctx } from "@earendil-works/chord/context";
import { createModels, createProvider } from "@earendil-works/pi-ai/models";
import { openAICompletionsApi } from "@earendil-works/pi-ai/api/openai-completions.lazy";
import {
  AssistantEntry,
  Harness,
  MemoryStorage,
  createRegistry,
  defineExtension,
  GenerationTask,
  hook,
} from "@earendil-works/pi-durable";

const [provider, modelId, thinkingLevel, limit, instructions] =
  process.argv.slice(2);
const emit = (event) => console.log(JSON.stringify(event));
async function registryForModel() {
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
          maxTokens: 4096,
          cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
        },
      ],
    }),
  );
  return models;
}
let images = 0,
  hasFrame = false;
const registry = createRegistry();
registry.install(
  defineExtension({
    name: "tandem",
    hooks: [
      hook(GenerationTask, {
        beforeRequest({ messages }) {
          return { messages: visualContext(messages, Number(limit), hasFrame) };
        },
        beforeProviderRequest({ payload }) {
          images = (payload.messages ?? payload.input)
            .flatMap((m) => m.content ?? [])
            .filter((c) =>
              ["image_url", "input_image"].includes(c.type),
            ).length;
          if (provider === "openai") return;
          const { max_completion_tokens, ...body } = payload;
          return {
            payload: {
              ...body,
              max_tokens: 4096,
              reasoning_effort: thinkingLevel,
            },
          };
        },
      }),
    ],
  }),
);
const models = await registryForModel();
const harness = await Harness.open(
  new MemoryStorage(),
  { models, registry, settings: { retry: { maxRetries: 0 } } },
  ctx,
);
const root = await harness.root(ctx, {
  agent: {
    model: { provider, modelId },
    thinkingLevel,
    instructions,
    tools: [],
  },
});
for await (const line of createInterface({ input: process.stdin })) {
  const req = JSON.parse(line);
  if (req.type !== "prompt") continue;
  hasFrame = Boolean(req.images?.length);
  let sent = "";
  function stream(message) {
    if (!message) return;
    const text = message.content
      .filter((part) => part.type === "text")
      .map((part) => part.text)
      .join("");
    if (!text.startsWith(sent)) throw Error("Non-monotonic planner stream");
    if (text.length > sent.length)
      emit({
        type: "message_update",
        assistantMessageEvent: {
          type: "text_delta",
          delta: text.slice(sent.length),
        },
      });
    sent = text;
  }
  const watch = await root.watch(ctx);
  watch.start((call) => {
    if (call.kind === "value")
      stream(call.value.docs["pi.live"]?.generation?.message);
  });
  const content = [...(req.images ?? []), { type: "text", text: req.message }];
  const submission = await root.submit({ type: "input", content }, ctx);
  const settled = await submission.wait(ctx);
  await watch.stop();
  if (settled.status !== "done") throw Error("Generation failed");
  const answer = await root.commit(
    (tx) => tx.entry(AssistantEntry, settled.answer),
    ctx,
  );
  const msg = answer.model[0];
  stream(msg);
  emit({
    type: "message_end",
    message: { usage: msg.usage, images, stopReason: msg.stopReason },
  });
  emit({ type: "agent_settled" });
}
await harness.close(ctx);

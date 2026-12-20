import { deepSeekRequest } from "./request.mjs";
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

const [provider, modelId, thinkingLevel, limit, instructions] = process.argv.slice(2);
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
          // Pi requires model metadata even though the request omits a token limit.
          maxTokens: 131072,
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
            .filter((c) => ["image_url", "input_image"].includes(c.type)).length;
          if (provider === "openai") return;
          return { payload: deepSeekRequest(payload, thinkingLevel) };
        },
      }),
    ],
  }),
);
const models = await registryForModel();
const harness = await Harness.open(
  new MemoryStorage(),
  {
    models,
    registry,
    settings: { compaction: { enabled: true, backgroundTokens: 0 }, retry: { maxRetries: 0 } },
  },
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
const workerId = randomUUID();
async function startTurn(req) {
  emit({ type: "response", id: req.id, success: true, workerId });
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
    if (call.kind === "value") stream(call.value.docs["pi.live"]?.generation?.message);
  });
  const content = [...(req.images ?? []), { type: "text", text: req.message }];
  const submission = await root.submit({ type: "input", content }, ctx);
  return { submission, watch, stream, cancelled: false };
}

let previousUsage = {};
async function accountForCompaction(answer) {
  // The harness includes blocking summary generation in its cumulative usage.
  const current = Object.values((await harness.usage(ctx)).models)[0] ?? {};
  const extra = {};
  for (const k of ["input", "output", "cacheRead", "cacheWrite", "reasoning"]) {
    if (current[k] !== undefined)
      extra[k] = current[k] - (previousUsage[k] ?? 0) - (answer?.[k] ?? 0);
  }
  previousUsage = current;
  if (extra.input > 0 || extra.output > 0) emit({ type: "compaction_usage", usage: extra });
}

async function finishTurn(turn) {
  const settled = await turn.submission.wait(ctx);
  await turn.watch.stop();
  if (settled.status !== "done" && !turn.cancelled) throw Error("Generation failed");
  if (settled.status === "done") {
    const answer = await root.commit((tx) => tx.entry(AssistantEntry, settled.answer), ctx);
    const msg = answer.model[0];
    if (!turn.cancelled) turn.stream(msg);
    await accountForCompaction(msg.usage);
    emit({
      type: "message_end",
      message: { usage: msg.usage, images, stopReason: msg.stopReason },
    });
  }
  if (settled.status !== "done")
    previousUsage = Object.values((await harness.usage(ctx)).models)[0] ?? {};
  emit({ type: "agent_settled" });
}

// Keep reading control messages during generation. Abort just the active
// submission. The conversation and its compaction history belong to the listener.
let active;
for await (const line of createInterface({ input: process.stdin })) {
  const req = JSON.parse(line);
  if (req.type === "abort" && active) {
    active.cancelled = true;
    await root.abort(ctx);
    await active.done;
    active = undefined;
  } else if (req.type === "prompt") {
    await active?.done;
    active = await startTurn(req);
    active.done = finishTurn(active);
  }
}
if (active) {
  active.cancelled = true;
  await root.abort(ctx);
  await active.done;
}
await harness.close(ctx);

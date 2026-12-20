import { deepSeekRequest } from "./request.mjs";
import { visualContext } from "./history.mjs";
import { registryForModel } from "./registry.mjs";
import { createInterface } from "node:readline";
import { randomUUID } from "node:crypto";
import { BACKGROUND_CONTEXT as ctx } from "@earendil-works/chord/context";
import {
  AssistantEntry,
  Harness,
  LiveDoc,
  MemoryStorage,
  UsageDoc,
  createRegistry,
  defineExtension,
  GenerationTask,
  hook,
} from "@earendil-works/pi-durable";

function parseImageLimit(raw, fallback) {
  if (raw === null || raw === "all" || raw === "unlimited" || raw === Infinity) return Infinity;
  if (raw === undefined || raw === "") return fallback;
  const parsed = Number(raw);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : fallback;
}

const [provider, modelId, thinkingLevel, limit, rootInstructions, compactionJson] = process.argv.slice(2);
const defaultLimit = parseImageLimit(limit, 2);
// Enable Pi Durable's built-in non-blocking background compaction by default
// (reserveTokens=16384, keepRecentTokens=20000, backgroundTokens=32768 unless overridden).
const rootCompaction = {
  enabled: true,
  ...(compactionJson ? JSON.parse(compactionJson) : {}),
};
const emit = (event) => console.log(JSON.stringify(event));

// Per-conversation request state so concurrent forks never race on image limits or counts.
const convState = new Map();
let sessionCacheKey;
let active;

const registry = createRegistry();
registry.install(
  defineExtension({
    name: "tandem",
    hooks: [
      hook(GenerationTask, {
        beforeRequest({ messages }, api) {
          const st = convState.get(api.conversationId);
          const lim = st ? st.limit : defaultLimit;
          const hf = st ? st.hasFrame : false;
          return { messages: visualContext(messages, lim, hf) };
        },
        beforeProviderRequest({ payload }, api) {
          const st = convState.get(api.conversationId);
          const imgCount = (payload.messages ?? payload.input ?? [])
            .flatMap((m) => (Array.isArray(m.content) ? m.content : []))
            .filter((c) => ["image_url", "input_image"].includes(c.type)).length;
          if (st) st.images = imgCount;
          if (provider === "openai") {
            if (active && api.conversationId === active.id) {
              if (!sessionCacheKey && payload.prompt_cache_key) {
                sessionCacheKey = payload.prompt_cache_key;
              } else if (sessionCacheKey && payload.prompt_cache_key !== sessionCacheKey) {
                return { payload: { ...payload, prompt_cache_key: sessionCacheKey } };
              }
            } else if (st?.shareCacheKey && sessionCacheKey && payload.prompt_cache_key !== sessionCacheKey) {
              return { payload: { ...payload, prompt_cache_key: sessionCacheKey } };
            }
            return;
          }
          return { payload: deepSeekRequest(payload, thinkingLevel) };
        },
      }),
    ],
  }),
);

const models = await registryForModel(provider, modelId);
const harness = await Harness.open(
  new MemoryStorage(),
  {
    models,
    registry,
    settings: { compaction: rootCompaction, retry: { maxRetries: 0 } },
  },
  ctx,
);
active = await harness.root(ctx, {
  agent: {
    model: { provider, modelId },
    thinkingLevel,
    instructions: rootInstructions,
    tools: [],
  },
});
const workerId = randomUUID();

async function readConvUsage(conv) {
  return conv.commit(async (tx) => {
    const doc = await tx.doc(UsageDoc, conv.id);
    const first = Object.values(doc.models)[0];
    return first ? JSON.parse(JSON.stringify(first)) : {};
  }, ctx);
}

async function startTurn(req) {
  const conv = active;
  emit({ type: "response", id: req.id, success: true, workerId, conversationId: conv.id });
  convState.set(conv.id, {
    limit: defaultLimit,
    hasFrame: req.hasFrame !== undefined ? Boolean(req.hasFrame) : Boolean(req.images?.length),
    images: 0,
    shareCacheKey: true,
  });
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
  const watch = await conv.watch(ctx);
  watch.start((call) => {
    if (call.kind === "value") stream(call.value.docs["pi.live"]?.generation?.message);
  });
  const content = [...(req.images ?? []), { type: "text", text: req.message }];
  const submission = await conv.submit({ type: "input", content }, ctx);
  return { conv, submission, watch, stream, cancelled: false };
}

let previousUsage = {};
async function accountForCompaction(conv, answer) {
  // Read this conversation's own UsageDoc so concurrent forks never pollute compaction accounting.
  const current = await readConvUsage(conv);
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
    const answer = await turn.conv.commit((tx) => tx.entry(AssistantEntry, settled.answer), ctx);
    const msg = answer.model[0];
    if (!turn.cancelled) turn.stream(msg);
    await accountForCompaction(turn.conv, msg.usage);
    const imgs = convState.get(turn.conv.id)?.images ?? 0;
    const [compactions, view] = await Promise.all([
      turn.conv.commit(async (tx) => {
        const live = await tx.doc(LiveDoc, turn.conv.id);
        return (live.compactions ?? []).map((c) => ({ blocking: Boolean(c.blocking) }));
      }, ctx),
      turn.conv.context(ctx),
    ]);
    emit({
      type: "message_end",
      message: {
        usage: msg.usage,
        images: imgs,
        stopReason: msg.stopReason,
        compactionActive: compactions.length > 0,
        compactionBlocking: compactions.some((c) => c.blocking),
        compacted: Boolean(view.head),
      },
      entryId: settled.answer,
      conversationId: turn.conv.id,
    });
  }
  if (settled.status !== "done") previousUsage = await readConvUsage(turn.conv);
  emit({ type: "agent_settled" });
}

// Concurrent forked and isolated conversations live inside the same Harness.
const keptForks = new Map();
const runningByReqId = new Map();
const runningByForkId = new Map();

async function openForkConversation(req) {
  if (req.forkId && keptForks.has(req.forkId)) {
    return { conv: keptForks.get(req.forkId), forkedFrom: null };
  }
  const inheritContext = req.inheritContext !== false;
  let anchor = typeof req.at === "number" ? req.at : null;
  if (inheritContext && anchor === null) {
    const recent = await active.entries({}, 1, undefined, ctx);
    if (recent.items.length > 0) anchor = recent.items[0].id;
  }
  if (inheritContext && anchor !== null) {
    const agent = { compaction: { enabled: false } };
    if (typeof req.systemPrompt === "string") agent.instructions = req.systemPrompt;
    const conv = await active.fork(anchor, { ownership: { kind: "none" }, agent }, ctx);
    return { conv, forkedFrom: anchor };
  }
  const conv = await harness.createConversation(
    {
      ownership: { kind: "none" },
      agent: {
        model: { provider, modelId },
        thinkingLevel,
        instructions: typeof req.systemPrompt === "string" ? req.systemPrompt : rootInstructions,
        tools: [],
        compaction: { enabled: false },
      },
    },
    ctx,
  );
  return { conv, forkedFrom: null };
}

function startForkTurn(req) {
  const forkId = req.forkId || `fork-${randomUUID()}`;
  const reqId = req.id;
  const prevOnSameFork = runningByForkId.get(forkId);
  const entry = { forkId, reqId, conv: null, cancelled: false, done: null };
  runningByReqId.set(reqId, entry);
  runningByForkId.set(forkId, entry);

  entry.done = (async () => {
    try {
      if (prevOnSameFork) await prevOnSameFork.done;
      if (entry.cancelled) {
        emit({ type: "fork_result", id: reqId, forkId, ok: false, error: "aborted", workerId });
        return;
      }
      const { conv, forkedFrom } = await openForkConversation(req);
      entry.conv = conv;
      if (req.keep) keptForks.set(forkId, conv);
      if (entry.cancelled) {
        if (!req.keep) convState.delete(conv.id);
        emit({ type: "fork_result", id: reqId, forkId, ok: false, error: "aborted", workerId });
        return;
      }

      const imageLimit = parseImageLimit(req.imageLimit, defaultLimit);
      const hasFrame = req.hasFrame !== undefined ? Boolean(req.hasFrame) : Boolean(req.images?.length);
      convState.set(conv.id, {
        limit: imageLimit,
        hasFrame,
        images: 0,
        shareCacheKey: Boolean(forkedFrom !== null || (req.inheritContext !== false && req.forkId)),
      });

      const content = [...(req.images ?? []), { type: "text", text: req.message }];
      const submission = await conv.submit({ type: "input", content }, ctx);
      const settled = await submission.wait(ctx);
      const imgs = convState.get(conv.id)?.images ?? 0;

      if (settled.status !== "done") {
        const detail = settled.detail || settled.reason || settled.status || "fork generation failed";
        emit({
          type: "fork_result",
          id: reqId,
          forkId,
          conversationId: conv.id,
          forkedFrom,
          ok: false,
          error: entry.cancelled ? "aborted" : String(detail),
          images: imgs,
          workerId,
        });
        return;
      }

      const answer = await conv.commit((tx) => tx.entry(AssistantEntry, settled.answer), ctx);
      const msg = answer.model[0];
      const text = msg.content
        .filter((part) => part.type === "text")
        .map((part) => part.text)
        .join("");
      emit({
        type: "fork_result",
        id: reqId,
        forkId,
        conversationId: conv.id,
        entryId: settled.answer,
        forkedFrom,
        ok: true,
        text,
        usage: msg.usage,
        images: imgs,
        stopReason: msg.stopReason,
        workerId,
      });
    } catch (err) {
      emit({
        type: "fork_result",
        id: reqId,
        forkId,
        ok: false,
        error: err?.message || String(err),
        workerId,
      });
    } finally {
      if (runningByReqId.get(reqId) === entry) runningByReqId.delete(reqId);
      if (runningByForkId.get(forkId) === entry) runningByForkId.delete(forkId);
      if (!req.keep && entry.conv && !keptForks.has(forkId)) {
        convState.delete(entry.conv.id);
      }
    }
  })();
}

async function handleAdoptFork(req, currentTurn) {
  try {
    const forkId = req.forkId;
    const inflight = runningByForkId.get(forkId);
    if (inflight) await inflight.done;
    const conv = keptForks.get(forkId);
    if (!conv) {
      emit({ type: "fork_response", id: req.id, success: false, error: `unknown fork: ${forkId}`, workerId });
      return false;
    }
    if (currentTurn) await currentTurn.done;

    active = conv;
    keptForks.delete(forkId);
    await active.configure(
      {
        instructions: typeof req.instructions === "string" ? req.instructions : rootInstructions,
        compaction: rootCompaction,
      },
      ctx,
    );
    previousUsage = await readConvUsage(active);
    emit({
      type: "fork_response",
      id: req.id,
      success: true,
      forkId,
      conversationId: active.id,
      workerId,
    });
    return true;
  } catch (err) {
    emit({
      type: "fork_response",
      id: req.id,
      success: false,
      error: err?.message || String(err),
      workerId,
    });
    return false;
  }
}

async function handleReleaseFork(req) {
  const forkId = req.forkId;
  const inflight = runningByForkId.get(forkId);
  if (inflight) {
    inflight.cancelled = true;
    if (inflight.conv) await inflight.conv.abort(ctx).catch(() => {});
    await inflight.done;
  }
  const conv = keptForks.get(forkId);
  keptForks.delete(forkId);
  if (conv && conv.id !== active.id) convState.delete(conv.id);
  emit({ type: "fork_response", id: req.id, success: true, forkId, workerId });
}

// Keep reading control messages during generation so aborts and concurrent forks run immediately.
let activeTurn;
for await (const line of createInterface({ input: process.stdin })) {
  if (!line.trim()) continue;
  const req = JSON.parse(line);
  if (req.type === "abort") {
    const forkRun = req.id ? runningByReqId.get(req.id) : undefined;
    if (forkRun) {
      forkRun.cancelled = true;
      if (forkRun.conv) forkRun.conv.abort(ctx).catch(() => {});
    } else if (activeTurn) {
      activeTurn.cancelled = true;
      await active.abort(ctx);
      await activeTurn.done;
      activeTurn = undefined;
    }
  } else if (req.type === "prompt") {
    await activeTurn?.done;
    activeTurn = await startTurn(req);
    activeTurn.done = finishTurn(activeTurn);
  } else if (req.type === "fork_turn") {
    startForkTurn(req);
  } else if (req.type === "adopt_fork") {
    if (await handleAdoptFork(req, activeTurn)) activeTurn = undefined;
  } else if (req.type === "release_fork") {
    await handleReleaseFork(req);
  }
}

if (activeTurn) {
  activeTurn.cancelled = true;
  await active.abort(ctx, { background: true }).catch(() => {});
  await activeTurn.done;
} else {
  await active.abort(ctx, { background: true }).catch(() => {});
}
await Promise.allSettled(
  [...runningByReqId.values()].map(async (entry) => {
    entry.cancelled = true;
    if (entry.conv) await entry.conv.abort(ctx).catch(() => {});
    await entry.done;
  }),
);
await harness.close(ctx);

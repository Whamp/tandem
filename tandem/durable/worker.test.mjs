import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createInterface } from "node:readline";
import test from "node:test";
import { fileURLToPath } from "node:url";

const WORKER = fileURLToPath(new URL("./worker.mjs", import.meta.url));

test("worker handles fork control commands and closes cleanly on EOF", async () => {
  const child = spawn(
    process.execPath,
    [WORKER, "fireworks", "accounts/fireworks/models/deepseek-v4p1-flash-1214", "low", "2", "You are Tandem."],
    { stdio: ["pipe", "pipe", "pipe"] },
  );
  const events = [];
  const rl = createInterface({ input: child.stdout });
  rl.on("line", (line) => {
    if (line.trim()) events.push(JSON.parse(line));
  });

  child.stdin.write(JSON.stringify({ id: "a1", type: "adopt_fork", forkId: "missing" }) + "\n");
  child.stdin.write(JSON.stringify({ id: "r1", type: "release_fork", forkId: "missing" }) + "\n");
  child.stdin.write(JSON.stringify({ id: "ab1", type: "abort" }) + "\n");
  child.stdin.end();

  const [code] = await once(child, "exit");
  assert.equal(code, 0);
  assert.equal(events.length, 2);
  assert.equal(events[0].type, "fork_response");
  assert.equal(events[0].id, "a1");
  assert.equal(events[0].success, false);
  assert.match(events[0].error, /unknown fork/);
  assert.equal(events[1].type, "fork_response");
  assert.equal(events[1].id, "r1");
  assert.equal(events[1].success, true);
  assert.ok(events[1].workerId);
});

test("worker accepts unlimited image limit and custom compaction JSON cleanly", async () => {
  const compaction = JSON.stringify({ reserveTokens: 8192, keepRecentTokens: 4096, backgroundTokens: 16384 });
  const child = spawn(
    process.execPath,
    [
      WORKER,
      "fireworks",
      "accounts/fireworks/models/deepseek-v4p1-flash-1214",
      "low",
      "all",
      "You are Tandem.",
      compaction,
    ],
    { stdio: ["pipe", "pipe", "pipe"] },
  );
  const events = [];
  const rl = createInterface({ input: child.stdout });
  rl.on("line", (line) => {
    if (line.trim()) events.push(JSON.parse(line));
  });

  child.stdin.write(JSON.stringify({ id: "r2", type: "release_fork", forkId: "none" }) + "\n");
  child.stdin.end();

  const [code] = await once(child, "exit");
  assert.equal(code, 0);
  assert.equal(events.length, 1);
  assert.equal(events[0].success, true);
});

test("pi-durable runs background compaction without blocking active turns", async () => {
  const { BACKGROUND_CONTEXT: ctx } = await import("@earendil-works/chord/context");
  const { createModels, createProvider } = await import("@earendil-works/pi-ai/models");
  const { createAssistantMessageEventStream } = await import("@earendil-works/pi-ai/utils/event-stream");
  const { Harness, LiveDoc, MemoryStorage, createRegistry } = await import("@earendil-works/pi-durable");

  let summaryCalls = 0;
  let releaseSummary;
  const summaryStarted = new Promise((resolve) => {
    releaseSummary = resolve;
  });
  let finishSummary;
  const summaryGate = new Promise((resolve) => {
    finishSummary = resolve;
  });

  const makeMsg = (model, text, inputTokens) => ({
    role: "assistant",
    content: [{ type: "text", text }],
    api: model.api,
    provider: model.provider,
    model: model.id,
    usage: {
      input: inputTokens,
      output: 20,
      cacheRead: 0,
      cacheWrite: 0,
      totalTokens: inputTokens + 20,
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 },
    },
    stopReason: "stop",
    timestamp: Date.now(),
  });

  const runStream = (model, context) => {
    const stream = createAssistantMessageEventStream();
    const isSummarizer = context.messages?.some(
      (m) => m.role === "system" && String(m.content).includes("context summarization assistant"),
    );
    queueMicrotask(async () => {
      if (isSummarizer) {
        summaryCalls++;
        releaseSummary();
        await summaryGate;
        const msg = makeMsg(model, "## Goal\nCompacted background summary with ORBIT-42.", 500);
        stream.push({ type: "done", reason: "stop", message: msg });
      } else {
        // Report enough input tokens to cross background threshold (600) but stay below blocking (1000).
        const msg = makeMsg(model, "ok", 750);
        stream.push({ type: "done", reason: "stop", message: msg });
      }
      stream.end();
    });
    return stream;
  };
  const mockApi = { api: "mock-bg-compaction", stream: runStream, streamSimple: runStream };

  const models = createModels();
  models.setProvider(
    createProvider({
      id: "mock",
      name: "mock",
      baseUrl: "http://localhost",
      api: mockApi,
      auth: { apiKey: { name: "mock", resolve: async () => ({ auth: { apiKey: "k" } }) } },
      models: [
        {
          id: "mock-1",
          name: "mock-1",
          api: "mock-bg-compaction",
          provider: "mock",
          baseUrl: "http://localhost",
          reasoning: false,
          input: ["text", "image"],
          contextWindow: 1200,
          maxTokens: 200,
          cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
        },
      ],
    }),
  );

  // blocking = 1200 - 200 = 1000; background = 1000 - 400 = 600; keepRecentTokens = 50.
  const harness = await Harness.open(
    new MemoryStorage(),
    {
      models,
      registry: createRegistry(),
      settings: {
        compaction: { enabled: true, reserveTokens: 200, keepRecentTokens: 50, backgroundTokens: 400 },
        retry: { maxRetries: 0 },
      },
    },
    ctx,
  );
  const conv = await harness.root(ctx, {
    agent: { model: { provider: "mock", modelId: "mock-1" }, thinkingLevel: "off", instructions: "sys", tools: [] },
  });

  // Turn 1 establishes history and usage (750 tokens > 600 background threshold).
  const s1 = await conv.submit({ type: "input", content: [{ type: "text", text: "Turn 1: ORBIT-42 " + "a".repeat(250) }] }, ctx);
  assert.equal((await s1.wait(ctx)).status, "done");

  // Turn 2 crosses background threshold with a valid cut -> starts background compaction WITHOUT blocking Turn 2!
  const s2 = await conv.submit({ type: "input", content: [{ type: "text", text: "Turn 2: continue " + "b".repeat(250) }] }, ctx);
  const r2 = await s2.wait(ctx);
  assert.equal(r2.status, "done");
  await summaryStarted;
  const liveCompactions = await conv.commit(async (tx) => {
    const live = await tx.doc(LiveDoc, conv.id);
    return (live.compactions ?? []).map((c) => ({ blocking: Boolean(c.blocking) }));
  }, ctx);
  assert.equal(summaryCalls, 1);
  assert.ok(liveCompactions.length === 1 && liveCompactions[0].blocking === false);

  // Turn 3 ALSO completes while background compaction is still paused on summaryGate!
  const s3 = await conv.submit({ type: "input", content: [{ type: "text", text: "Turn 3: while compacting" }] }, ctx);
  assert.equal((await s3.wait(ctx)).status, "done");

  // Release background compaction and wait for the background task to commit its summary entry.
  finishSummary();
  for (let i = 0; i < 40; i++) {
    const viewAfter = await conv.context(ctx);
    if (viewAfter.head) {
      assert.equal(viewAfter.head.kind, "pi.compaction");
      await harness.close(ctx);
      return;
    }
    await new Promise((r) => setTimeout(r, 10));
  }
  assert.fail("expected background compaction summary entry as head");
});

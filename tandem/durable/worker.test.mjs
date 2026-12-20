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

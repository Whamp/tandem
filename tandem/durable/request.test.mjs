import assert from "node:assert/strict";
import test from "node:test";
import { deepSeekRequest } from "./request.mjs";

test("DeepSeek keeps low reasoning without an output cap from the SDK", () => {
  const request = { model: "deepseek", messages: [], stream: true };
  for (const key of ["max_tokens", "max_completion_tokens"]) {
    assert.deepEqual(deepSeekRequest({ ...request, [key]: 4096 }, "low"), {
      ...request,
      reasoning_effort: "low",
    });
  }
});

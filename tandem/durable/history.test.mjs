import test from "node:test";
import assert from "node:assert/strict";
import {visualContext} from "./history.mjs";

const image = data => ({type:"image", data});
const messages = [
  {role:"user",content:[image("old"),{type:"text",text:"request"}]},
  {role:"assistant",content:[{type:"thinking",thinking:"private"},{type:"text",text:"action"}]},
  {role:"user",content:[image("previous"),image("current"),{type:"text",text:"update"}]}
];
test("bound the request across messages and preserve text and stored history",()=>{
  for (const [limit,expected] of [[0,[]],[1,["current"]],[2,["previous","current"]],[3,["old","previous","current"]]]) {
    const parts=visualContext(messages,limit,true).flatMap(m=>m.content);
    assert.deepEqual(parts.filter(p=>p.type==="image").map(p=>p.data),expected);
    assert.deepEqual(parts.filter(p=>p.type!=="image").map(p=>p.text),["request","action","update"]);
  }
  assert.equal(messages[0].content[0].data,"old");
});
test("a protected or unavailable frame cannot substitute an old image",()=>{
  assert.ok(visualContext(messages,3,false).every(m=>m.content.every(p=>p.type!=="image")));
});
test("unlimited image history keeps every image across turns while stripping thinking",()=>{
  for (const limit of [null, Infinity, "all"]) {
    const out = visualContext(messages, limit, true);
    const parts = out.flatMap(m => m.content);
    assert.deepEqual(parts.filter(p => p.type === "image").map(p => p.data), ["old", "previous", "current"]);
    assert.deepEqual(parts.filter(p => p.type === "thinking"), []);
  }
});

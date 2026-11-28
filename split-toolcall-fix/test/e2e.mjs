// End-to-end check for fix-split-toolcalls.py.
//
// Feeds simulated OpenAI Responses streams through PI-Desktop's own parser and
// inspects the tool calls it produces.
//
//   node test/e2e.mjs <PI-Desktop>/resources/agent-runtime/chunks           expect the patch to be applied
//   node test/e2e.mjs <PI-Desktop>/resources/agent-runtime/chunks --expect-unpatched
//
// Exit code 0 means every case matched the expectation.
import { readdirSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const SIGNATURE = "OpenAI Responses stream ended before a terminal response event";
const dir = resolve(process.argv[2] ?? "/opt/PI-Desktop/resources/agent-runtime/chunks");
const expectUnpatched = process.argv.includes("--expect-unpatched");

// Locate the chunk that defines the parser and the exported async function itself.
async function loadParser() {
  for (const file of readdirSync(dir).filter((f) => f.endsWith(".js"))) {
    const src = readFileSync(join(dir, file), "utf8");
    if (!src.includes(SIGNATURE) || !src.includes("for await")) continue;
    const mod = await import(pathToFileURL(join(dir, file)).href);
    for (const fn of Object.values(mod)) {
      if (typeof fn === "function" && fn.constructor.name === "AsyncFunction" && fn.toString().includes(SIGNATURE)) {
        return { file, parse: fn };
      }
    }
  }
  throw new Error(`OpenAI Responses parser not found in ${dir}`);
}

const item = (id, name, args, status) => ({
  type: "function_call", id: `item_${id}`, call_id: `call_${id}`, name, arguments: args, status,
});
const completed = (id) => ({
  type: "response.completed",
  response: { id, status: "completed", usage: { input_tokens: 1, output_tokens: 1, total_tokens: 2 } },
});

// What the faulty proxy sends: every call becomes "<name> {}" followed by "tool <args>".
function splitStream(calls) {
  const events = [{ type: "response.created", response: { id: "r_split" } }];
  let i = 0;
  for (const [name, args] of calls) {
    events.push({ type: "response.output_item.added", output_index: i, item: item(i, name, "", "in_progress") });
    events.push({ type: "response.output_item.done", output_index: i, item: item(i, name, "{}", "completed") });
    i++;
    events.push({ type: "response.output_item.added", output_index: i, item: item(i, "tool", "", "in_progress") });
    events.push({ type: "response.function_call_arguments.delta", output_index: i, item_id: `item_${i}`, delta: args });
    events.push({ type: "response.output_item.done", output_index: i, item: item(i, "tool", args, "completed") });
    i++;
  }
  events.push(completed("r_split"));
  return events;
}

// What the faulty proxy sends for parallel calls to one tool: a single item whose
// arguments are several JSON objects back to back.
function concatenatedStream(name, argList) {
  const args = argList.join("");
  return [
    { type: "response.created", response: { id: "r_concat" } },
    { type: "response.output_item.added", output_index: 0, item: item(0, name, "", "in_progress") },
    { type: "response.function_call_arguments.delta", output_index: 0, item_id: "item_0", delta: args },
    { type: "response.output_item.done", output_index: 0, item: item(0, name, args, "completed") },
    completed("r_concat"),
  ];
}

// Both defects at once: "<name> {}" followed by a "tool" item with concatenated arguments.
function splitAndConcatenatedStream(name, argList) {
  const args = argList.join("");
  return [
    { type: "response.created", response: { id: "r_both" } },
    { type: "response.output_item.added", output_index: 0, item: item(0, name, "", "in_progress") },
    { type: "response.output_item.done", output_index: 0, item: item(0, name, "{}", "completed") },
    { type: "response.output_item.added", output_index: 1, item: item(1, "tool", "", "in_progress") },
    { type: "response.function_call_arguments.delta", output_index: 1, item_id: "item_1", delta: args },
    { type: "response.output_item.done", output_index: 1, item: item(1, "tool", args, "completed") },
    completed("r_both"),
  ];
}

// A well-behaved provider.
function normalStream(calls) {
  const events = [{ type: "response.created", response: { id: "r_normal" } }];
  calls.forEach(([name, args], i) => {
    events.push({ type: "response.output_item.added", output_index: i, item: item(i, name, "", "in_progress") });
    events.push({ type: "response.output_item.done", output_index: i, item: item(i, name, args, "completed") });
  });
  events.push(completed("r_normal"));
  return events;
}

async function run(parse, events) {
  const message = { role: "assistant", content: [], usage: {}, stopReason: "stop" };
  const model = { id: "test-model", cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 } };
  const stream = (async function* () { yield* events; })();
  await parse(stream, message, { push() {} }, model, {});
  const calls = message.content.filter((b) => b.type === "toolCall");
  const ids = new Set(calls.map((b) => b.id));
  if (ids.size !== calls.length) throw new Error(`duplicate tool call ids: ${calls.map((b) => b.id)}`);
  return calls.map((b) => [b.name, b.arguments]);
}

const cases = [
  {
    name: "split stream, one call",
    events: splitStream([["Read", '{"path":"docs/a.md"}']]),
    fixed: [["Read", { path: "docs/a.md" }]],
    broken: [["Read", {}], ["tool", { path: "docs/a.md" }]],
  },
  {
    name: "split stream, two parallel calls",
    events: splitStream([["Read", '{"path":"docs/a.md"}'], ["Bash", '{"command":"ls"}']]),
    fixed: [["Read", { path: "docs/a.md" }], ["Bash", { command: "ls" }]],
    broken: [["Read", {}], ["tool", { path: "docs/a.md" }], ["Bash", {}], ["tool", { command: "ls" }]],
  },
  {
    name: "concatenated arguments, two parallel calls",
    events: concatenatedStream("Write", ['{"path":"a.py","content":"x"}', '{"path":"b.py","content":"y"}']),
    fixed: [["Write", { path: "a.py", content: "x" }], ["Write", { path: "b.py", content: "y" }]],
    broken: [["Write", {}]],
  },
  {
    name: "concatenated arguments with braces and quotes inside strings",
    events: concatenatedStream("Write", [
      JSON.stringify({ path: "a.py", content: 'd = {"k": "}{"}\n' }),
      JSON.stringify({ path: "b.py", content: "s = '\\\\\"}'" }),
      JSON.stringify({ path: "c.py", content: "" }),
    ]),
    fixed: [
      ["Write", { path: "a.py", content: 'd = {"k": "}{"}\n' }],
      ["Write", { path: "b.py", content: "s = '\\\\\"}'" }],
      ["Write", { path: "c.py", content: "" }],
    ],
    broken: [["Write", {}]],
  },
  {
    name: "split and concatenated at once, three parallel calls",
    events: splitAndConcatenatedStream("Read", ['{"path":"a.gd","limit":150}', '{"path":"b.gd"}', '{"path":"c.py","offset":120}']),
    fixed: [["Read", { path: "a.gd", limit: 150 }], ["Read", { path: "b.gd" }], ["Read", { path: "c.py", offset: 120 }]],
    broken: [["Read", {}], ["tool", {}]],
  },
  {
    name: "normal stream, including a call without arguments",
    events: normalStream([["Read", '{"path":"x"}'], ["TodoWrite", "{}"], ["Glob", '{"pattern":"*"}']]),
    fixed: [["Read", { path: "x" }], ["TodoWrite", {}], ["Glob", { pattern: "*" }]],
    broken: [["Read", { path: "x" }], ["TodoWrite", {}], ["Glob", { pattern: "*" }]],
  },
];

const { file, parse } = await loadParser();
console.log(`parser: ${file} (expecting ${expectUnpatched ? "unpatched" : "patched"} behaviour)\n`);
let failures = 0;
for (const c of cases) {
  const got = await run(parse, c.events);
  const want = expectUnpatched ? c.broken : c.fixed;
  const ok = JSON.stringify(got) === JSON.stringify(want);
  if (!ok) failures++;
  console.log(`${ok ? "PASS" : "FAIL"}  ${c.name}\n      got:  ${JSON.stringify(got)}${ok ? "" : `\n      want: ${JSON.stringify(want)}`}`);
}
console.log(failures ? `\n${failures} case(s) failed` : "\nall cases passed");
process.exit(failures ? 1 : 0);

# Agent prompt: adapt the patch to a new PI-Desktop version

Use this prompt when `fix-split-toolcalls.py` reports that it cannot find the patch site, which usually means a
PI-Desktop update changed the minified code. Give it to a coding agent that can read and write files and run
commands.

Do not run it with an affected Gemini provider in an unpatched PI-Desktop: that agent's own tool calls would
fail in the same way. Use a different model or tool.

---

```text
Task: patch PI-Desktop (Electron app, installed at /opt/PI-Desktop unless told otherwise) so that tool calls
mangled by an upstream proxy are repaired before PI executes them.

## Background (already diagnosed; do not re-investigate)
- The provider uses the OpenAI Responses API style with streaming.
- Defect A: the proxy turns a function call into two consecutive function_call output items:
  1. name = the real tool name (e.g. "Read"), arguments = "{}"
  2. name = "tool" (or empty), arguments = the real arguments (e.g. {"path":"docs/a.md"})
  PI-Desktop executes both, and both fail.
- Defect B: parallel calls to the same tool arrive as ONE item whose arguments are several JSON objects back to
  back ({"path":"a",...}{"path":"b",...}). PI fails to parse them, sets arguments to {} and stores the raw text
  in the call's `argumentsError` after the line "Received arguments:".
- Do not change the provider configuration and do not add a proxy. Only patch PI's stream parser.

## Steps
1. In <install>/resources/agent-runtime/chunks/*.js, find the file that defines the OpenAI Responses stream
   parser: it contains "OpenAI Responses stream ended before a terminal response event" and a `for await`
   loop over stream events. Other chunks may only re-export it; patch the defining file.
2. In that file, find the finalizer that runs on "response.completed" / "response.incomplete". It sets usage
   and stopReason and contains an expression like
   `<msg>.content.some(h=>h.type==="toolCall")&&<msg>.stopReason==="stop"&&(<msg>.stopReason="toolUse")`.
   Variable names are minified; identify the variable holding the assistant message.
3. Append the JavaScript held in MERGE_SOURCE in fix-split-toolcalls.py to the END of the file (declarations are
   hoisted; keep ES module imports first). It defines __piMergeSplitToolCalls, which first splits
   concatenated arguments (defect B) into one call per JSON object, then merges split pairs (defect A).
4. Call `__piMergeSplitToolCalls(<msg>.content),` immediately before the `.content.some(...)` expression from
   step 2, so the merge runs after the stream completes and before tools are executed.
5. Back up the original as `<file>.orig` before writing. If the file already contains the current marker
   (see MARKER in the script), report "already patched" and stop.
6. Update the ANCHOR regular expression in fix-split-toolcalls.py so the script handles the new build, and keep
   its --check and --revert options working.

## Safety rules
- Develop and test on a COPY of the agent-runtime folder first. Touch the real install only after the copy passes.
- Writing under /opt needs root. Never type a password yourself; give the user the exact command to run.
- Do not read, print or store any API key or secret. Do not modify PI's database or secrets folder.
- Do not restart PI-Desktop; it would interrupt running sessions. Ask the user to do it.

## Required verification
- `node --check <file>` passes and the module can be imported.
- Run test/e2e.mjs from this repository against the copy:
  - before patching with `--expect-unpatched`: all cases pass (bug reproduced);
  - after patching without the flag: all cases pass (bug fixed, normal calls unchanged).
- `--revert` restores a file identical to the original (`cmp`).

## Final report
The file patched, the diff, test results before and after, the commands to apply / check / revert, a reminder
to restart PI-Desktop, and anything that could not be verified (for example, a live session with the real model).
```

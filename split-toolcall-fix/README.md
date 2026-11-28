# split-toolcall-fix

Fixes PI-Desktop tool calls that fail when a Gemini model is used through an OpenAI-compatible proxy that
mangles streamed function calls, either by splitting one call into two items or by concatenating several
parallel calls into one.

## Symptoms

With an affected provider, most tool calls in a session fail. There are two patterns.

**Calls failing in pairs** (defect A):

```
Read                                   Failed   Invalid arguments for Read: `path` is required
Used tools/art/extract_map.py          Failed   Tool tool not found
```

**A single call failing when the model wanted several of the same tool** (defect B), for example two
files written in parallel:

```
Wrote                                  Failed   Invalid arguments for tool "Write":
                                                Unexpected non-whitespace character after JSON at position 8909
```

In one real session, 344 of 372 tool calls (92%) made by the Gemini model failed this way, while GPT models
on the same session and machine were unaffected.

## Root cause

The problem is in the proxy, not in Gemini and not in PI-Desktop. Gemini streams a function call's name and
its arguments in separate chunks, and the affected proxy reassembles them incorrectly.

**Defect A: one call split into two.** Each chunk is emitted as its own function call:

| # | `name` | `arguments` | Result in PI |
|---|---|---|---|
| 1 | `Read` | `{}` | runs `Read` without a path and fails validation |
| 2 | `tool` (sometimes empty) | `{"path": "docs/a.md"}` | fails, no tool is named `tool` |

**Defect B: parallel calls concatenated into one.** When the model calls the same tool several times in
one turn, the proxy emits a single function call whose arguments are the JSON objects back to back:

```
name: "Write"
arguments: {"path": "a.py", "content": "..."}{"path": "b.py", "content": "..."}
```

This is not valid JSON, so PI rejects the call and neither file is written.

The behaviour was reproduced directly against the proxy, outside PI-Desktop:

| Proxy endpoint | Non-streaming | Streaming |
|---|---|---|
| `/v1/responses` | wrong: defect B | wrong: defect A, sometimes defect B |
| `/v1/chat/completions` | not tested | wrong: defect A |
| `/v1/messages` (Anthropic format) | correct | wrong: defect A |
| `/v1beta/models/...:generateContent` (Gemini format) | correct | wrong: defect A |

Every streaming endpoint is affected, so switching the provider's API style in PI-Desktop does not help.

## The fix

The script adds a repair step to PI-Desktop's OpenAI Responses stream parser
(`resources/agent-runtime/chunks/<hash>.js`). It runs once the response is complete, before PI decides which
tools to run, and fixes the assistant message in two passes:

1. **Split concatenated arguments (defect B).** If a tool call's arguments failed to parse and the raw text
   is two or more complete JSON objects back to back, the call is replaced by one call per object, all with
   the same tool name. The first keeps the original id; the others get a derived id (`<id>_part1`, ...).
   The splitter respects JSON strings, so braces and quotes inside file contents are handled correctly.
2. **Merge split calls (defect A).** A tool call with a real name and **no** arguments, immediately followed
   by a call named `tool` (or with an empty name) **with** arguments, becomes a single call with the first
   call's name and the second call's arguments.

Everything else passes through unchanged, including legitimate calls that take no arguments and arguments
that are invalid for any other reason.
The provider configuration, API keys and network traffic are not touched.

## Requirements

- PI-Desktop installed on Linux (default location `/opt/PI-Desktop`). Other platforms should work with
  `--dir`, but have not been tested.
- Python 3.8 or newer.
- Node.js 18 or newer, only for running the test.
- The affected provider configured with the **OpenAI Responses** API style. The patch covers that parser
  only; keep the provider on `/v1/responses`.

## Usage

Apply (writing to `/opt` requires root):

```bash
sudo python3 fix-split-toolcalls.py
```

Then fully quit and reopen PI-Desktop.

Check status:

```bash
python3 fix-split-toolcalls.py --check
```

Revert to the original file:

```bash
sudo python3 fix-split-toolcalls.py --revert
```

For a non-default install location, add `--dir /path/to/PI-Desktop` to any command.

### Upgrading from an earlier version of this patch

Run the apply command again. The script detects the older patch, rebuilds from the `.orig` backup and
applies the current version. `--check` reports `older patch, re-run to upgrade` until you do.

### After updating PI-Desktop

An update replaces the patched file. Run the apply command again. If the new build has changed the code
the script looks for, it reports that it could not find the patch site and modifies nothing.
In that case, see [PROMPT.md](PROMPT.md) for adapting the patch with a coding agent.

## Testing

`test/e2e.mjs` loads PI-Desktop's own parser and feeds it simulated streams that reproduce the proxy's
output. It does not call any network service.

```bash
# On an unpatched install, confirm the bug is reproduced:
node test/e2e.mjs /opt/PI-Desktop/resources/agent-runtime/chunks --expect-unpatched

# After patching, confirm the fix:
node test/e2e.mjs /opt/PI-Desktop/resources/agent-runtime/chunks
```

Expected output after patching:

```
PASS  split stream, one call
      got:  [["Read",{"path":"docs/a.md"}]]
PASS  split stream, two parallel calls
      got:  [["Read",{"path":"docs/a.md"}],["Bash",{"command":"ls"}]]
PASS  concatenated arguments, two parallel calls
      got:  [["Write",{"path":"a.py","content":"x"}],["Write",{"path":"b.py","content":"y"}]]
PASS  concatenated arguments with braces and quotes inside strings
      got:  [...]
PASS  normal stream, including a call without arguments
      got:  [["Read",{"path":"x"}],["TodoWrite",{}],["Glob",{"pattern":"*"}]]

all cases passed
```

Finally, after restarting PI-Desktop, start a session with the Gemini model and ask it to read a file.
The `Read` calls should no longer fail.

## Limitations

- Only the OpenAI Responses parser is patched. Chat Completions, Anthropic and Gemini API styles are not.
- The repair relies on the proxy's current output shapes described above. If a proxy mangles calls
  differently, this patch will not match them.
- Calls created by splitting concatenated arguments carry derived ids that the proxy never issued. This has
  not yet been verified in a live multi-turn session; a strict proxy could reject them on the next turn.
- A real tool literally named `tool` would be affected by the merge. PI-Desktop ships no such tool.
- The streaming UI may briefly show the two halves of a call before the merged call runs.

## How it was verified

- Split-call behaviour reproduced with direct requests to the proxy (table above).
- `test/e2e.mjs` run against PI-Desktop 0.23.0: the unpatched parser reproduces both defects, the patched
  parser produces correct calls, and well-formed calls are unchanged.
- Real failing arguments captured from a PI-Desktop session (two parallel `Write` calls, about 11 KB of
  Python source) are split into the two intended calls with their full contents.
- `--revert` restores a byte-identical copy of the original file.

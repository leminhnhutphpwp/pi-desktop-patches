# split-toolcall-fix

Fixes PI-Desktop tool calls that fail in pairs when a Gemini model is used through an OpenAI-compatible
proxy that splits each streamed function call into two items.

## Symptoms

With an affected provider, most tool calls in a session fail, and they fail in pairs:

```
Read                                   Failed   Invalid arguments for Read: `path` is required
Used tools/art/extract_map.py          Failed   Tool tool not found
```

In one real session, 344 of 372 tool calls (92%) made by the Gemini model failed this way, while GPT models
on the same session and machine were unaffected.

## Root cause

The problem is in the proxy, not in Gemini and not in PI-Desktop.

When streaming, Gemini sends a function call's name and its arguments in separate chunks. The affected
proxy does not reassemble them. Instead, it emits each chunk as its own function call:

| # | `name` | `arguments` | Result in PI |
|---|---|---|---|
| 1 | `Read` | `{}` | runs `Read` without a path and fails validation |
| 2 | `tool` (sometimes empty) | `{"path": "docs/a.md"}` | fails, no tool is named `tool` |

The behaviour was reproduced directly against the proxy, outside PI-Desktop:

| Proxy endpoint | Non-streaming | Streaming |
|---|---|---|
| `/v1/responses` | wrong: parallel calls merged into one item with concatenated arguments | wrong: split |
| `/v1/chat/completions` | not tested | wrong: split |
| `/v1/messages` (Anthropic format) | correct | wrong: split |
| `/v1beta/models/...:generateContent` (Gemini format) | correct | wrong: split |

Every streaming endpoint is affected, so switching the provider's API style in PI-Desktop does not help.

## The fix

The script adds one function to PI-Desktop's OpenAI Responses stream parser
(`resources/agent-runtime/chunks/<hash>.js`). When the response is complete, before PI decides which tools
to run, it scans the assistant message for this exact pattern:

- a tool call with a real name and **no** arguments, immediately followed by
- a tool call named `tool` (or with an empty name) **with** arguments,

and merges the pair into a single call that has the first call's name and the second call's arguments.

Everything else passes through unchanged, including legitimate calls that take no arguments.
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
PASS  normal stream, including a call without arguments
      got:  [["Read",{"path":"x"}],["TodoWrite",{}],["Glob",{"pattern":"*"}]]

all cases passed
```

Finally, after restarting PI-Desktop, start a session with the Gemini model and ask it to read a file.
The `Read` calls should no longer fail.

## Limitations

- Only the OpenAI Responses parser is patched. Chat Completions, Anthropic and Gemini API styles are not.
- The merge relies on the proxy's current output shape: an argument-less call followed by one named `tool`
  or with an empty name. If a proxy splits calls differently, this patch will not match them.
- A real tool literally named `tool` would be affected by the merge. PI-Desktop ships no such tool.
- The streaming UI may briefly show the two halves of a call before the merged call runs.

## How it was verified

- Split-call behaviour reproduced with direct requests to the proxy (table above).
- `test/e2e.mjs` run against PI-Desktop 0.23.0: the unpatched parser reproduces the bug, the patched parser
  produces correct calls, and well-formed calls are unchanged.
- `--revert` restores a byte-identical copy of the original file.

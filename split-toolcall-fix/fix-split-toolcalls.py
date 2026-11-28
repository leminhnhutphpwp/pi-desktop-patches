#!/usr/bin/env python3
"""Patch PI-Desktop to merge tool calls that an upstream proxy split in two.

Some OpenAI-compatible proxies that front Gemini emit every streamed function
call as two separate output items:

    1. name="Read", arguments="{}"                     (real name, no arguments)
    2. name="tool" (or ""), arguments='{"path": ...}'  (real arguments, wrong name)

PI-Desktop executes both and both fail. This patch adds a small merge step to
PI's OpenAI Responses stream parser so the pair becomes a single call
`Read {"path": ...}` before any tool runs. Calls that are not split are left
untouched.

Usage:
    sudo python3 fix-split-toolcalls.py            apply the patch
    python3      fix-split-toolcalls.py --check    report patch status
    sudo python3 fix-split-toolcalls.py --revert   restore the original file
    ... --dir /path/to/PI-Desktop                  non-default install location
"""
from __future__ import annotations

import argparse
import glob
import os
import re
import shutil
import sys

MARKER = "/*pi-split-toolcall-fix*/"
PARSER_SIGNATURE = "OpenAI Responses stream ended before a terminal response event"
MERGE_FN = "__piMergeSplitToolCalls"

MERGE_SOURCE = (
    MARKER
    + "function " + MERGE_FN + "(c){"
    "if(!Array.isArray(c))return;"
    "for(let i=0;i<c.length-1;i++){"
    "let a=c[i],b=c[i+1];"
    "if(a&&b&&a.type===\"toolCall\"&&b.type===\"toolCall\""
    "&&a.name&&a.name!==\"tool\""
    "&&(b.name===\"tool\"||!b.name)"
    "&&(!a.arguments||Object.keys(a.arguments).length===0)"
    "&&b.arguments&&Object.keys(b.arguments).length>0){"
    "b.name=a.name;"
    "if(a.namespace!==void 0&&b.namespace===void 0)b.namespace=a.namespace;"
    "c.splice(i,1);"
    "}}}\n"
)

# The finalizer of the Responses parser promotes stopReason "stop" to "toolUse"
# when the message contains tool calls. We run the merge right before that check,
# so it happens after the stream is complete and before any tool is executed.
# The variable holding the assistant message is minified, so it is captured.
ANCHOR = re.compile(
    r'(?P<msg>[A-Za-z_$][\w$]*)\.content\.some\((?P<p>[A-Za-z_$][\w$]*)=>(?P=p)\.type==="toolCall"\)'
    r'&&(?P=msg)\.stopReason==="stop"'
)


def find_targets(root: str) -> list[str]:
    chunks = os.path.join(root, "resources", "agent-runtime", "chunks")
    if not os.path.isdir(chunks):
        sys.exit(f"PI-Desktop agent runtime not found at {chunks}. Use --dir.")
    targets = []
    for path in sorted(glob.glob(os.path.join(chunks, "*.js"))):
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        if MARKER in src or (PARSER_SIGNATURE in src and ANCHOR.search(src)):
            targets.append(path)
    return targets


def apply(path: str) -> None:
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    if MARKER in src:
        print(f"already patched: {path}")
        return
    matches = list(ANCHOR.finditer(src))
    if len(matches) != 1:
        sys.exit(f"expected exactly one patch site in {path}, found {len(matches)}; nothing changed")
    m = matches[0]
    call = f"{MERGE_FN}({m.group('msg')}.content),"
    patched = src[: m.start()] + call + src[m.start():]
    # Function declarations are hoisted; appending keeps the ES module imports first.
    patched = patched.rstrip("\n") + "\n" + MERGE_SOURCE
    backup = path + ".orig"
    if not os.path.exists(backup):
        shutil.copy2(path, backup)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(patched)
    shutil.copymode(path, tmp)
    os.replace(tmp, path)
    print(f"patched: {path}")
    print(f"backup:  {backup}")


def revert(path: str) -> None:
    backup = path + ".orig"
    if not os.path.exists(backup):
        print(f"no backup found for {path}; nothing changed")
        return
    shutil.copy2(backup, path)
    os.remove(backup)
    print(f"restored: {path}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dir", default="/opt/PI-Desktop", help="PI-Desktop install directory")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="report patch status only")
    group.add_argument("--revert", action="store_true", help="restore the original file")
    args = ap.parse_args()

    targets = find_targets(args.dir)
    if not targets:
        sys.exit(
            "Could not locate the OpenAI Responses parser in this PI-Desktop build. "
            "The code layout has probably changed; nothing was modified. "
            "See PROMPT.md for adapting the patch to a new version."
        )
    for path in targets:
        if args.check:
            with open(path, encoding="utf-8") as fh:
                state = "patched" if MARKER in fh.read() else "not patched"
            print(f"{state}: {path}")
        elif args.revert:
            revert(path)
        else:
            apply(path)
    if not args.check:
        print("Restart PI-Desktop for the change to take effect.")


if __name__ == "__main__":
    main()

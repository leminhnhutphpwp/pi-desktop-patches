#!/usr/bin/env python3
"""Patch PI-Desktop to merge tool calls that an upstream proxy split in two.

Some OpenAI-compatible proxies that front Gemini mangle streamed function calls
in two ways:

  * one call split into two items:
        name="Read", arguments="{}"  then  name="tool" (or ""), arguments='{"path": ...}'
  * parallel calls to the same tool concatenated into one item:
        name="Write", arguments='{"path": "a", ...}{"path": "b", ...}'
  * both at once: name="Read", arguments="{}"  then  name="tool", arguments='{...}{...}{...}'

PI-Desktop rejects or misroutes these calls. This patch adds a repair step to
PI's OpenAI Responses stream parser that restores one well-formed call per
intended call before any tool runs. Well-formed calls are left untouched.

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

MARKER = "/*pi-split-toolcall-fix v3*/"
LEGACY_MARKERS = ("/*pi-split-toolcall-fix v2*/", "/*pi-split-toolcall-fix*/",)  # earlier versions, upgraded automatically
PARSER_SIGNATURE = "OpenAI Responses stream ended before a terminal response event"
MERGE_FN = "__piMergeSplitToolCalls"

# Repairs two proxy defects in the finished assistant message, before tools run:
#  1. Parallel calls concatenated into one item: arguments '{"a":1}{"b":2}' fail to
#     parse; PI keeps the raw text in argumentsError. Split it into one call per object.
#  2. One call split into two items: "<name> {}" followed by "tool"/"" with the
#     arguments. Merge the pair into a single call.
#  Both can happen at once: "<name> {}" followed by a "tool" item whose arguments
#  are concatenated. Every call split out of that item then takes "<name>".
MERGE_SOURCE = MARKER + r"""
function __piSplitJsonObjects(t){let out=[],depth=0,inStr=false,esc=false,start=-1;
for(let i=0;i<t.length;i++){let ch=t[i];
if(inStr){if(esc)esc=false;else if(ch==="\\")esc=true;else if(ch==='"')inStr=false;continue;}
if(ch==='"'){inStr=true;continue;}
if(ch==="{"){if(depth===0)start=i;depth++;}
else if(ch==="}"){depth--;if(depth<0)return null;if(depth===0){out.push(t.slice(start,i+1));start=-1;}}
else if(depth===0&&!/\s/.test(ch))return null;}
if(depth!==0||inStr||out.length<2)return null;
try{return out.map(x=>{let o=JSON.parse(x);if(typeof o!=="object"||o===null||Array.isArray(o))throw 0;return o;});}catch{return null;}}
function __piMergeSplitToolCalls(c){if(!Array.isArray(c))return;let groups=new Map();
for(let i=0;i<c.length;i++){let a=c[i];
if(!a||a.type!=="toolCall"||typeof a.argumentsError!=="string")continue;
let k=a.argumentsError.indexOf("Received arguments:\n");if(k<0)continue;
let parts=__piSplitJsonObjects(a.argumentsError.slice(k+20));if(!parts)continue;
let [cid,iid]=String(a.id).split("|");
let calls=parts.map((args,n)=>{let b={...a,arguments:args};delete b.argumentsError;
if(n>0)b.id=cid+"_part"+n+(iid!==void 0?"|"+iid+"_part"+n:"");return b;});
for(let b of calls)groups.set(b,calls);c.splice(i,1,...calls);i+=calls.length-1;}
for(let i=0;i<c.length-1;i++){let a=c[i],b=c[i+1];
if(a&&b&&a.type==="toolCall"&&b.type==="toolCall"&&a.name&&a.name!=="tool"&&(b.name==="tool"||!b.name)
&&(!a.arguments||Object.keys(a.arguments).length===0)&&!a.argumentsError
&&b.arguments&&Object.keys(b.arguments).length>0){
for(let x of groups.get(b)||[b])if(x.name==="tool"||!x.name){x.name=a.name;
if(a.namespace!==void 0&&x.namespace===void 0)x.namespace=a.namespace;}c.splice(i,1);}}}
"""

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
        if any(mk in src for mk in (MARKER, *LEGACY_MARKERS)) or (PARSER_SIGNATURE in src and ANCHOR.search(src)):
            targets.append(path)
    return targets


def apply(path: str) -> None:
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    if MARKER in src:
        print(f"already patched: {path}")
        return
    backup = path + ".orig"
    if any(mk in src for mk in LEGACY_MARKERS):
        if not os.path.exists(backup):
            sys.exit(f"{path} has an older version of this patch but no .orig backup; nothing changed")
        with open(backup, encoding="utf-8") as fh:
            src = fh.read()
        print(f"upgrading older patch: {path}")
    matches = list(ANCHOR.finditer(src))
    if len(matches) != 1:
        sys.exit(f"expected exactly one patch site in {path}, found {len(matches)}; nothing changed")
    m = matches[0]
    call = f"{MERGE_FN}({m.group('msg')}.content),"
    patched = src[: m.start()] + call + src[m.start():]
    # Function declarations are hoisted; appending keeps the ES module imports first.
    patched = patched.rstrip("\n") + "\n" + MERGE_SOURCE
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
                src = fh.read()
            if MARKER in src:
                state = "patched"
            elif any(mk in src for mk in LEGACY_MARKERS):
                state = "older patch, re-run to upgrade"
            else:
                state = "not patched"
            print(f"{state}: {path}")
        elif args.revert:
            revert(path)
        else:
            apply(path)
    if not args.check:
        print("Restart PI-Desktop for the change to take effect.")


if __name__ == "__main__":
    main()

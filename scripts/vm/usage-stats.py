#!/usr/bin/env python3
"""Token use of Claude Code transcripts over the last N hours, grouped by session.

Weights are relative units close to API price ratios: input 1, cache write 1.25,
cache read 0.1, output 5; Opus/Fable x5, Sonnet x3, Haiku x1 over a Haiku base.
"""
import glob, json, os, re, sys, time
from collections import defaultdict
from datetime import datetime, timezone

HOURS = float(sys.argv[1]) if len(sys.argv) > 1 else 48
since = time.time() - HOURS * 3600
root = os.path.expanduser("~/.claude/projects")
MODEL_X = {"opus": 5, "fable": 5, "sonnet": 3, "haiku": 1}


def family(model):
    for key in MODEL_X:
        if key in (model or ""):
            return key
    return "other"


def units(u, fam):
    raw = (u.get("input_tokens", 0) + 1.25 * u.get("cache_creation_input_tokens", 0)
           + 0.1 * u.get("cache_read_input_tokens", 0) + 5 * u.get("output_tokens", 0))
    return raw * MODEL_X.get(fam, 3) / 1e6


sessions = defaultdict(lambda: {"units": 0.0, "by": defaultdict(float), "turns": 0, "first": "", "proj": "",
                                "kind": "", "read": 0, "write": 0, "out": 0, "sub": 0.0, "maxctx": 0, "skills": set()})
seen = set()
BUCKET = [0.0]*4
for path in glob.glob(f"{root}/**/*.jsonl", recursive=True):
    if os.path.getmtime(path) < since:
        continue
    rel = os.path.relpath(path, root)
    parts = rel.split(os.sep)
    proj = parts[0]
    sub = "subagents" in parts
    sid = parts[1] if sub else os.path.splitext(parts[1])[0]
    key = (proj, sid)
    s = sessions[key]
    s["proj"] = proj
    try:
        lines = open(path, encoding="utf-8", errors="replace")
    except OSError:
        continue
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        ts = e.get("timestamp")
        if ts:
            try:
                if datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() < since:
                    continue
            except ValueError:
                pass
        if e.get("type") == "user" and not sub and not s["first"]:
            c = (e.get("message") or {}).get("content")
            text = c if isinstance(c, str) else " ".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
            if text.strip() and not text.startswith("<"):
                s["first"] = " ".join(text.split())[:90]
        if e.get("type") == "user" and not sub:
            c = json.dumps((e.get("message") or {}).get("content"))[:4000]
            for m in re.findall(r"[/$](develop-task|review-task|develop-draft|brainstorm-task|cross-review|project-master|project-scope|trim-diff|diff-review)\b", c):
                s["skills"].add(m)
        m = e.get("message") or {}
        u = m.get("usage")
        if e.get("type") != "assistant" or not u:
            continue
        mid = (m.get("id"), e.get("requestId"))
        if mid in seen:
            continue
        seen.add(mid)
        fam = family(m.get("model"))
        w = units(u, fam)
        s["units"] += w
        s["by"][fam] += w
        if sub:
            s["sub"] += w
        s["turns"] += 1
        s["read"] += u.get("cache_read_input_tokens", 0)
        s["write"] += u.get("cache_creation_input_tokens", 0)
        s["out"] += u.get("output_tokens", 0)
        ctx = u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
        s["maxctx"] = max(s["maxctx"], ctx)
        BUCKET[(0 if ctx<100e3 else 1 if ctx<200e3 else 2 if ctx<400e3 else 3)] += w

total = sum(s["units"] for s in sessions.values())
fam_total = defaultdict(float)
for s in sessions.values():
    for f, w in s["by"].items():
        fam_total[f] += w
print(f"host={os.uname().nodename} hours={HOURS:g} sessions={sum(1 for s in sessions.values() if s['units'])} units={total:.1f}")
print("by model:", {f: round(w, 1) for f, w in sorted(fam_total.items(), key=lambda x: -x[1])})
sub_total = sum(s["sub"] for s in sessions.values())
print(f"in subagents: {sub_total:.1f} ({100*sub_total/max(total,1e-9):.0f}%)")
read = sum(s["read"] for s in sessions.values()); write = sum(s["write"] for s in sessions.values()); out = sum(s["out"] for s in sessions.values())
print(f"tokens: cache read {read/1e6:.1f}M, cache write {write/1e6:.1f}M, output {out/1e6:.2f}M")
print("top sessions: units | % | turns | max ctx k | sub% | models | skills | project | first message")
for key, s in sorted(sessions.items(), key=lambda x: -x[1]["units"])[:int(os.environ.get("TOP", "22"))]:
    if not s["units"]:
        continue
    models = ",".join(f"{f}:{w:.0f}" for f, w in sorted(s["by"].items(), key=lambda x: -x[1]))
    print(f"{s['units']:6.1f} | {100*s['units']/total:4.1f} | {s['turns']:4d} | {s['maxctx']//1000:4d} | "
          f"{100*s['sub']/s['units']:3.0f} | {models} | {','.join(sorted(s['skills'])) or '-'} | {s['proj'][-40:]} | {s['first'][:70]}")

if os.environ.get("CATS"):
    cats = defaultdict(lambda: [0.0, 0])
    for (proj, sid), s in sessions.items():
        if not s["units"]:
            continue
        p = proj.lower()
        c = ("main chat (remote control)" if "bridge" in p else
             "final review" if "final-review" in p else
             "trigger review" if re.search(r"-review-\d+$", p) else
             "verify/copies" if re.search(r"verify|copies|copy", p) else
             "develop/worker" if re.search(r"worker|implement|develop|preflight|postflight|plan", p) else "other")
        cats[c][0] += s["units"]; cats[c][1] += 1
    print("by kind:", {k: (round(v[0], 1), v[1]) for k, v in sorted(cats.items(), key=lambda x: -x[1][0])})
    # what part of the spend is cache reads, and how much of it comes from turns over 200k context
    print(f"cache-read share of units ~ {100*0.1*read*4.6/1e6/max(total,1e-9):.0f}% (rough, opus-weighted)")

if os.environ.get("CATS"):
    print("units by context size of the turn: <100k, 100-200k, 200-400k, >400k:", [round(x,1) for x in BUCKET])

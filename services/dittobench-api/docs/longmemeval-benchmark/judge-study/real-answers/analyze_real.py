"""Judge panel on 1,000 real LongMemEval-S answers (prod Ditto and Ditto+CPM,
500 each, Gemini 3.1 Pro agent). Each arm's modal verdict over 3 replicates is
compared with GPT-4o@official on the identical answer.

  python3 -I analyze_real.py full.jsonl
"""
import collections
import json
import sys

rows = [json.loads(l) for l in open(sys.argv[1])]
REF = "openai/gpt-4o-2024-08-06@official"
calls = collections.Counter()
errs = collections.Counter()
by = collections.defaultdict(lambda: collections.defaultdict(list))
meta = {}
for r in rows:
    calls[r["model_arm"]] += 1
    if "error" in r:
        errs[r["model_arm"]] += 1
        continue
    by[r["model_arm"]][r["probe_id"]].append(r)
    meta[r["probe_id"]] = r


def modal(rs):
    y = sum(r["label"] for r in rs)
    return y * 2 > len(rs)


def complete(arm):
    return {p: rs for p, rs in by[arm].items() if len(rs) >= 3}


def kappa(a, b):
    n = len(a)
    if not n:
        return float("nan")
    po = sum(x == y for x, y in zip(a, b)) / n
    pa, pb = sum(a) / n, sum(b) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    return (po - pe) / (1 - pe) if pe < 1 else float("nan")


ref = {p: modal(rs) for p, rs in complete(REF).items()}
orig = {p: m["gold"] for p, m in meta.items()}
types = sorted({m["question_type"] for m in meta.values()})
arms = sorted(by, key=lambda a: a)

print(f"answers: {len(meta)}  arms: {len(arms)}  reference: {REF} (modal of 3)\n")
print("1. RESPONSE HEALTH")
print(f"{'arm':48} {'calls':>6} {'err%':>6} {'empty%':>7} {'unstable%':>9}")
for a in arms:
    lab = [r for rs in by[a].values() for r in rs]
    empty = sum(1 for r in lab if not (r["raw"] or "").strip())
    c = complete(a)
    unstable = sum(1 for rs in c.values() if len({r["label"] for r in rs[:3]}) > 1)
    print(f"{a:48} {calls[a]:6} {100*errs[a]/max(calls[a],1):6.1f} {100*empty/max(len(lab),1):7.1f} {100*unstable/max(len(c),1):9.2f}")

print("\n2. AGREEMENT WITH GPT-4o@official ON IDENTICAL ANSWERS")
print(f"{'arm':48} {'n':>5} {'agree%':>7} {'kappa':>6} {'yes%':>6}  " + " ".join(f"{t[:10]:>10}" for t in types))
for a in arms:
    c = complete(a)
    ps = [p for p in c if p in ref]
    x = [modal(c[p]) for p in ps]
    y = [ref[p] for p in ps]
    per = []
    for t in types:
        pt = [p for p in ps if meta[p]["question_type"] == t]
        per.append(f"{100*sum(modal(c[p]) == ref[p] for p in pt)/max(len(pt),1):10.1f}")
    print(f"{a:48} {len(ps):5} {100*sum(i == j for i, j in zip(x, y))/max(len(ps),1):7.1f} {kappa(x, y):6.3f} {100*sum(x)/max(len(x),1):6.1f}  " + " ".join(per))

print("\n3. GPT-4o@official TODAY vs THE ORIGINAL 4o VERDICTS (2026-12-14, same answers)")
ps = [p for p in ref if p in orig]
print(f"n={len(ps)} agree={100*sum(ref[p] == orig[p] for p in ps)/max(len(ps),1):.2f}%  "
      f"kappa={kappa([ref[p] for p in ps], [orig[p] for p in ps]):.3f}")

print("\n4. SYSTEM SCORES BY JUDGE (accuracy on the answers the arm labelled)")
print(f"{'arm':48} {'prod':>6} {'cpm':>6} {'gap':>6} {'paired n':>8} {'order':>6}")
for a in arms:
    c = complete(a)
    qs = sorted({p.split(':', 1)[1] for p in c})
    both = [q for q in qs if f"prod:{q}" in c and f"cpm:{q}" in c]
    if not both:
        continue
    sp = 100 * sum(modal(c[f"prod:{q}"]) for q in both) / len(both)
    sc = 100 * sum(modal(c[f"cpm:{q}"]) for q in both) / len(both)
    print(f"{a:48} {sp:6.1f} {sc:6.1f} {sp-sc:+6.1f} {len(both):8} {'prod>cpm' if sp > sc else 'cpm>=prod':>9}")

print("\n5. TEMPORAL-REASONING: where the arm and 4o disagree, which way")
for a in arms:
    c = complete(a)
    ps = [p for p in c if p in ref and meta[p]["question_type"] == "temporal-reasoning"]
    up = sum(1 for p in ps if modal(c[p]) and not ref[p])
    down = sum(1 for p in ps if not modal(c[p]) and ref[p])
    print(f"{a:48} n={len(ps):4}  arm yes / 4o no: {up:3}   arm no / 4o yes: {down:3}")

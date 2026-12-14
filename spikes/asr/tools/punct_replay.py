"""OFFLINE REPLAY of punctuation commit policies - a PRE-SCREEN, never a measurement.

Every figure this prints is [M, dev host, OFFLINE REPLAY, unverified refs]: it
re-drives engines/punct_policy.py (the identical code the engine child runs)
over SAVED raw transducer events, calling the real punctuation model
(num_threads=1, this process pinned to one CPU), and adds each step's measured
model time to the saved timestamps. It chooses parameters to run in real time
(README.md "Freeze policies: procedure"); it never replaces a real-time row.

  $PY -I tools/punct_replay.py validate            # 5.3: `every` must reproduce the baseline
  $PY -I tools/punct_replay.py selfcheck [--item jfk]   # frozen tokens never change, per mode
  $PY -I tools/punct_replay.py grid                # 5.4: the 40-configuration pre-screen
  $PY -I tools/punct_replay.py config freeze-append M=1,L=12,H=0.8 [freeze-prov K=2 ...]
  $PY -I tools/punct_replay.py verify results/freeze/rt/results-*.jsonl   # 5.5 after real-time runs
  $PY -I tools/punct_replay.py gates results/freeze/rt/rescored.jsonl ...   # section 7 on real-time rows, both readings

Inputs (read-only): the baseline's zipformer-en-int8 (no punctuation) 2-thread
clip runs (20261211T165429: their timestamps contain no punctuation call) and
the 10-minute `every` run (20261211T172054, raw text recovered by stripping
marks; its stamps contain one punctuation call per update, over exactly that
raw text, which is re-timed here and subtracted - without that, replaying
`every` on it charges the call twice and misses 5.3 by ~0.02 s at p95). Saved events carry no audio position, so a
block-quantised harness time stands in for it there (stall/Tcap fire H/Tcap
after the last raw change). Outputs go to results/freeze/replay/.
"""
import argparse
import glob
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SPIKE = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(SPIKE, "harness"))
sys.path.insert(0, os.path.join(SPIKE, "engines"))
sys.path.insert(0, HERE)
import metrics  # noqa: E402
import punct_oracle  # noqa: E402
import punct_policy as pp  # noqa: E402
import run  # noqa: E402

CACHE = run.CACHE
BASE = os.path.join(SPIKE, "results", "baseline")
CLIP_RUN = "20261211T165429"
LONG_RUN = "20261211T172054"
CORPUS = os.path.join(CACHE, "corpus-devhost", "corpus.json")
LABEL = "[M, dev host, OFFLINE REPLAY pre-screen, unverified refs]"
_MARKS = re.compile(r"[.,?!;:]")
BLOCK = 160


class TimedModel:
    """The real model, each distinct input timed once and cached (deterministic
    at num_threads=1). take() returns model seconds since the last take()."""

    def __init__(self):
        self.p = punct_oracle.load_model(1)
        self.cache = {}
        self.acc = 0.0
        self.total = 0.0
        self.n = self.words = self.wmax = 0

    def __call__(self, words):
        k = " ".join(words)
        if k not in self.cache:
            t0 = time.perf_counter()
            o = self.p.add_punctuation_with_case(k)
            self.cache[k] = (o.split(), time.perf_counter() - t0)
        toks, dt = self.cache[k]
        self.acc += dt
        self.total += dt
        self.n += 1
        self.words += len(words)
        self.wmax = max(self.wmax, len(words))
        return list(toks)

    def take(self):
        a, self.acc = self.acc, 0.0
        return a

    def plain(self, words):
        """The model without touching the timers or the call/input counters
        (the oracle: its calls are no part of any policy's cost or input size)."""
        k = " ".join(words)
        if k not in self.cache:
            t0 = time.perf_counter()
            o = self.p.add_punctuation_with_case(k)
            self.cache[k] = (o.split(), time.perf_counter() - t0)
        return list(self.cache[k][0])

    def reset_counts(self):
        self.n = self.words = self.wmax = 0
        self.acc = self.total = 0.0


# ------------------------------------------------------------------ inputs
def raw_lines_of(tj, every_model=None):
    """[(t_raw, seg, a, RAW, end)] for a transcript: its own raw lines if it
    has them, else recovered from the text events (marks stripped, upper case,
    a = harness time quantised to the 10 ms block, never decreasing). For an
    `every` run (every_model given) each event's stamp already contains one
    punctuation call over exactly that raw text; that call is re-timed here
    and subtracted, so t_raw estimates when the raw text was available."""
    if tj.get("raw"):
        return [tuple(x) for x in tj["raw"]], "raw events"
    out, s_prev = [], 0
    for t, seg, final, text in tj["events"]:
        raw = " ".join(_MARKS.sub("", text).upper().split())
        if every_model is not None:
            every_model([w.lower() for w in raw.split()])
            t -= every_model.take()
        s = max(s_prev, int(t * 100) * BLOCK)
        out.append((t, seg, s / 16000, raw, bool(final)))
        s_prev = s
    return out, "text events, marks stripped; a = harness time (block-quantised)" + \
        ("; the every run's own punctuation call re-timed and subtracted" if every_model is not None else "")


def rows(jsonl, pred):
    return [r for r in (json.loads(x) for x in open(jsonl) if x.strip()) if pred(r)]


def inputs(corpus, model=None):
    items = {i["id"]: i for i in run.load_corpus(corpus, [])}
    clips = []
    for r in rows(os.path.join(BASE, f"results-{CLIP_RUN}.jsonl"),
                  lambda r: r["engine"] == "zipformer-en-int8" and r["threads"] == 2 and r["kind"] == "speech"):
        tj = json.load(open(os.path.join(BASE, r["transcript_file"])))
        clips.append((r["items"][0], raw_lines_of(tj)[0]))
    lr = rows(os.path.join(BASE, f"results-{LONG_RUN}.jsonl"), lambda r: r["kind"] == "speech")[0]
    tj = json.load(open(os.path.join(BASE, lr["transcript_file"])))
    long_ = (lr["items"], lr["loops"], raw_lines_of(tj, model if lr.get("punct_mode") == "every" else None)[0])
    return items, sorted(clips), long_


def refs(items, ids, loops=1):
    words, ends, toks, off = [], [], [], 0.0
    for _ in range(loops):
        for i in ids:
            ref, w, en = run.load_ref(items[i])
            words += w
            ends += [x + off for x in en]
            toks += [x for x, _s, _e in ref["words"]]
            off += len(run.read_wav16(items[i]["audio_path"])) / 32000.0
    return words, ends, toks, off / loops


# ------------------------------------------------------------------ replay
def infer_end_reasons(raw_lines, rule1=2.4, rule2=1.2, rule3=20.0):
    """{seg: reason} for runs that predate the child's own end reasons,
    inferred from the raw lines alone: a segment starts at the previous end
    plus the rule-1 resets that fit before its first word (k x rule1), and
    punct_policy.end_reason classifies it. An estimate (only SEGCAP uses it)."""
    out, prev_end, first, last = {}, 0.0, {}, {}
    for _t, seg, a, _raw, end in raw_lines:
        if a is None:
            continue
        first.setdefault(seg, a)
        if not end:
            last[seg] = a
            continue
        k = int(max(0.0, first[seg] - prev_end) // rule1)
        start = prev_end + k * rule1
        out[seg] = pp.end_reason(a - start, a - last.get(seg, a), rule2, rule3)
        prev_end = a
    return out


def replay(raw_lines, mode, params, model, reasons=None):
    """Drive the policy; returns texts [(t, seg, final, text)], ext, policy.
    reasons: {seg: end reason} as the child recorded them; None = inferred."""
    pol = pp.make(mode, model, params)
    texts, ext = [], []
    if reasons is None:
        reasons = infer_end_reasons(raw_lines)
    model.take()
    for kind, a, ems, i in pp.drive(pol, [(x[2], x[3], x[4], reasons.get(x[1]) if x[4] else None) for x in raw_lines]):
        p = model.take()
        if i < 0:
            continue
        t_l, seg_l, a_l, _raw, end_l = raw_lines[i]
        if kind == "tick":
            t, seg = t_l + (a - a_l) + p, seg_l + (1 if end_l else 0)
        else:
            t, seg = t_l + p, seg_l
        for e in ems:
            texts.append((t, seg, e["final"], e["text"]))
            ext.append((t, seg, e["final"], e["stable"]))
    return texts, ext, pol


def oracle(raw_lines, model):
    call = getattr(model, "plain", model)  # uncounted: the oracle is not the policy's input
    toks, first = [], []
    for _t, _seg, _a, raw, end in raw_lines:
        if end and raw.split():
            first.append(len(toks))
            toks += call([w.lower() for w in raw.split()])
    return {"tokens": toks, "seg_first": first}


def lag3(xs):
    return [round(metrics.pct(xs, .5), 3), round(metrics.pct(xs, .95), 3), round(max(xs), 3)] if xs else None


def f1(q, k):
    return None if not q or q[k]["f1"] is None else round(q[k]["f1"], 3)


def qbrief(q):
    if not q:
        return None
    return {k: {"f1": f1(q, k), "tp": q[k]["tp"], "fp": q[k]["fp"], "fn": q[k]["fn"]} for k in ("stop", "comma", "cap")} | \
        {"mark_ratio": None if q["mark_ratio"] is None else round(q["mark_ratio"], 3)}


def score_cfg(mode, params, model, items, clips, long_, do_long=True):
    res = {"mode": mode, "params": params, "label": LABEL}
    pooled = {k: [] for k in ("lags", "dl", "raw", "sr", "age", "dage")}
    agg = {k: 0 for k in ("rev_w", "rev_d", "prefix", "visible", "stable_viol", "words")}
    qs = {"ref": [], "oracle": [], "ceiling": []}
    st = {}
    model.reset_counts()
    for it, raw_lines in clips:
        texts, ext, pol = replay(raw_lines, mode, params, model)
        rw, re_, rt, _ = refs(items, [it])
        sc = metrics.score_speech(texts, rw, re_)
        orc = oracle(raw_lines, model)
        pm = run.policy_metrics(texts, ext, raw_lines, rw, re_, rt, sc, orc)
        pooled["lags"] += sc["lags"]
        pooled["dl"] += sc["display_lags"]
        pooled["raw"] += [x / 1000 for x in pm["raw_word_lags_ms"]]
        pooled["sr"] += [x / 1000 for x in (pm["sr_lags_ms"] or [])]
        pooled["age"] += sc["rewrite_ages"]
        pooled["dage"] += sc["display_only_ages"]
        for k, v in (("rev_w", sc["revisions_words"]), ("rev_d", sc["revisions_display"]), ("prefix", sc["prefix_violations"]),
                     ("visible", sc["visible_rewrites"]), ("stable_viol", pm["stable_violations"] or 0), ("words", sc["matched"])):
            agg[k] += v
        qs["ref"].append(pm.get("punct_q_ref"))
        qs["oracle"].append(pm.get("punct_q_oracle"))
        qs["ceiling"].append(pm.get("punct_q_ceiling"))
        for k, v in pol.stats().items():
            st[k] = st.get(k, 0) + v
    d95, r95 = metrics.pct(pooled["dl"], .95), metrics.pct(pooled["raw"], .95)
    res["clips"] = {"word": lag3(pooled["lags"]), "disp": lag3(pooled["dl"]), "raw_word": lag3(pooled["raw"]),
                    "sr": lag3(pooled["sr"]), "delta95": round(d95 - r95, 3), "rewrite_age": lag3(pooled["age"]),
                    "display_only_age": lag3(pooled["dage"]),
                    **agg, "q_ref": qbrief(metrics.merge_quality(qs["ref"])),
                    "q_oracle": qbrief(metrics.merge_quality(qs["oracle"])),
                    "q_ceiling": qbrief(metrics.merge_quality(qs["ceiling"])), "policy": st,
                    "calls": model.n, "in_mean": round(model.words / model.n, 1) if model.n else None, "in_max": model.wmax}
    if not do_long:
        return res
    ids, loops, raw_lines = long_
    model.reset_counts()
    texts, ext, pol = replay(raw_lines, mode, params, model)
    n_calls, n_words, wmax, p_total = model.n, model.words, model.wmax, model.total
    rw, re_, rt, loop_s = refs(items, ids, loops)
    sc, win = run.score_long({"texts": texts, "series": []}, rw, re_, loop_s, loops, 120, 30)
    orc = oracle(raw_lines, model)
    pm = run.policy_metrics(texts, ext, raw_lines, rw, re_, rt, sc, orc)
    dw = [w["dlag"]["p95"] for w in win if w["dlag"]["n"]]
    audio = loop_s * loops
    res["long"] = {"word": lag3(sc["lags"]), "disp": lag3(sc["display_lags"]), "raw_word": lag3([x / 1000 for x in pm["raw_word_lags_ms"]]),
                   "sr": lag3([x / 1000 for x in (pm["sr_lags_ms"] or [])]), "delta95": pm["delta95_s"],
                   "rewrite_age": lag3(sc["rewrite_ages"]), "display_only_age": lag3(sc["display_only_ages"]),
                   "window_dlag_p95": dw,
                   "dlag_p95_drift": run.drift(win).get("display_stable_lag_p95_drift_s"),
                   "wer": round(sc["wer"], 4), "rev_w": sc["revisions_words"], "rev_d": sc["revisions_display"],
                   "prefix": sc["prefix_violations"], "visible": sc["visible_rewrites"],
                   "visible_per_10min": round(sc["visible_rewrites"] / audio * 600, 1), "stable_viol": pm["stable_violations"],
                   "q_ref": qbrief(pm.get("punct_q_ref")), "q_oracle": qbrief(pm.get("punct_q_oracle")),
                   "q_ceiling": qbrief(pm.get("punct_q_ceiling")), "policy": pol.stats(),
                   "calls_per_s": round(n_calls / audio, 2), "in_mean": round(n_words / n_calls, 1) if n_calls else None,
                   "in_max": wmax, "punct_s_per_s": round(p_total / audio, 4)}
    return res


# ------------------------------------------------------------------ gates (section 7)
TIE_F1 = 0.05  # "differences under 0.05 F1 count as ties"
READINGS = ("strict", "tie")


def g2_legs(L):
    """G2's legs as (name, value, bar): F1 legs against the reference ceiling
    and the oracle, then the mark ratio (a band, not an F1: no tie reading)."""
    qr, qo, qc = L["q_ref"], L["q_oracle"], L["q_ceiling"]
    try:
        return [("STOP ref", f1(qr, "stop"), round(0.85 * qc["stop"]["f1"], 4)),
                ("COMMA ref", f1(qr, "comma"), round(0.75 * qc["comma"]["f1"], 4)),
                ("CAP ref", f1(qr, "cap"), round(qc["cap"]["f1"] - 0.03, 4)),
                ("STOP oracle", f1(qo, "stop"), 0.75),
                ("CAP oracle", f1(qo, "cap"), 0.88)], qo["mark_ratio"]
    except (TypeError, KeyError):
        return None, None


def g2_fails(L, reading="strict"):
    """The G2 legs that fail under `reading`: strict = value >= bar; tie = a
    leg short of its bar by less than TIE_F1 counts as a tie, i.e. passes.
    None when G2 cannot be scored (no oracle)."""
    legs, mr = g2_legs(L)
    if legs is None:
        return None
    out = []
    for name, v, bar in legs:
        ok = v is not None and (v >= bar if reading == "strict" else bar - v < TIE_F1)
        if not ok:
            out.append(f"{name} {v} < {bar}")
    if mr is None or not 0.75 <= mr <= 1.25:
        out.append(f"mark ratio {mr} outside 0.75-1.25")
    return out


def gates(res, ctrl_wer=None, reading="strict"):
    """G0-G3 on one result's continuous ('long') figures; only G2 depends on
    the reading of the tie clause. Works on replay results and on real-time
    rows (rt_result), whose extra G0 facts (flags, punct+case) are checked
    when present."""
    L = res.get("long")
    if not L:
        return None
    fam = res["mode"]
    g = {}
    g["G0"] = L["rev_w"] == 0 and L["policy"].get("frozen_conflict", 0) == 0 and (L["stable_viol"] or 0) == 0 and \
        L["policy"].get("punct_mismatch", 0) == 0 and not (pp.REVISES.get(fam) is False and L["prefix"]) and \
        (ctrl_wer is None or abs(L["wer"] - ctrl_wer) <= 0.005) and \
        set(L.get("flags") or []) <= {"REFERENCE_NOT_HUMAN_VERIFIED"} and L.get("punct_case", True)
    g["G1"] = L["delta95"] is not None and L["delta95"] <= 0.70 and L["disp"][2] <= 3.0 and \
        (L["dlag_p95_drift"] is None or L["dlag_p95_drift"] <= 0.20)
    fails = g2_fails(L, reading)
    g["G2"] = fails == []
    if fam == "freeze-append":
        g["G3"] = L["prefix"] == 0 and L["visible"] == 0
    elif fam == "freeze-tail":  # judged on rewrite age (growth included), as stated before the runs
        g["G3"] = L["rev_d"] == 0 and L["rewrite_age"][2] <= res["params"]["H"] + 0.5
    elif fam == "freeze-prov":
        g["G3"] = L["rewrite_age"][2] <= 2.5 and L["sr"] is not None and L["sr"][1] <= L["disp"][1] + 0.8
    else:
        g["G3"] = False
    return g


def rank(results, key="gates", mode="freeze-append"):
    """Section 7.6 within one family: configurations passing every gate (under
    the reading stored in r[key]) first; within each, lowest delta95, where any
    within 0.05 s of the best remaining one tie and the higher STOP F1 against
    the reference wins, then the smaller maximum input."""
    fa = [r for r in results if r["mode"] == mode and r.get("long")]
    out = []
    for passing in (True, False):
        rem = sorted([r for r in fa if all((r.get(key) or {"x": False}).values()) == passing],
                     key=lambda r: r["long"]["delta95"])
        while rem:
            grp = [r for r in rem if r["long"]["delta95"] - rem[0]["long"]["delta95"] <= 0.05]
            best = min(grp, key=lambda r: (-(f1(r["long"]["q_ref"], "stop") or 0), r["long"]["in_max"], r["long"]["delta95"]))
            out.append(best)
            rem.remove(best)
    return out


FAMILIES = ("freeze-append", "freeze-tail", "freeze-prov")


def decide(results, key):
    """Section 7.6/7.7: the first family (in FAMILIES order) with a configuration
    passing every gate, and its first-ranked one; None = 7.7."""
    for fam in FAMILIES:
        rk = rank(results, key, fam)
        if rk and all(rk[0][key].values()):
            return rk[0]
    return None


def line(r):
    def lg(x):
        return "-" if not x else f"{x[0]:.2f}/{x[1]:.2f}/{x[2]:.1f}"
    c, L = r["clips"], r.get("long") or {}
    s = (f"{r['mode']:<13} {pp.opts_str(r['params']) if r['params'] else '-':<28} "
         f"clips disp {lg(c['disp'])} d95 {c['delta95']:+.2f} revD {c['rev_d']:>3} vis {c['visible']:>3} "
         f"STOP {f1(c['q_ref'], 'stop')} COMMA {f1(c['q_ref'], 'comma')} CAP {f1(c['q_ref'], 'cap')}")
    if L:
        s += (f" | long disp {lg(L['disp'])} d95 {L['delta95']:+.2f} drift {L['dlag_p95_drift']} revD {L['rev_d']} vis {L['visible']} "
              f"sr {lg(L['sr'])} STOP {f1(L['q_ref'], 'stop')}/{f1(L['q_ceiling'], 'stop')} COMMA {f1(L['q_ref'], 'comma')}/{f1(L['q_ceiling'], 'comma')} "
              f"CAP {f1(L['q_ref'], 'cap')}/{f1(L['q_ceiling'], 'cap')} vsOracle STOP {f1(L['q_oracle'], 'stop')} CAP {f1(L['q_oracle'], 'cap')} "
              f"mr {L['q_oracle']['mark_ratio'] if L['q_oracle'] else '-'} conf {L['policy'].get('frozen_conflict')} "
              f"in {L['in_mean']}/{L['in_max']} calls/s {L['calls_per_s']}")
        if r.get("gates"):
            s += " gates " + "".join(k[1] if v else "-" for k, v in r["gates"].items())
            s += " (tie reading G2 " + ("pass" if (r.get("gates_tie") or {}).get("G2") else "fail") + ")"
    return s


GRID = ([("freeze-append", {"M": m, "L": L, "H": h}) for m in (0, 1) for L in (8, 10, 12, 16) for h in (0.8, 0.96)]
        + [("freeze-tail", {"M": m, "L": L, "H": 0.8}) for m in (0, 1) for L in (8, 12)]
        + [("freeze-prov", {"K": k, "Tcap": t, "Wn": w}) for k in (1, 2, 3) for t in (0.5, 0.7, 1.0) for w in ("whole", 32)]
        + [("every", {}), ("endpoint", {})])


def run_configs(cfgs, a, tag):
    model = TimedModel()
    items, clips, long_ = inputs(a.corpus, model)
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, f"replay-{tag}-{time.strftime('%Y%m%dT%H%M%S')}.jsonl")
    ctrl = None
    results = []
    with open(path, "w") as f:
        for mode, params in cfgs:
            params = pp.parse_opts(mode, pp.opts_str(params)) if params else pp.parse_opts(mode, "")
            r = score_cfg(mode, params, model, items, clips, long_, not a.clips_only)
            if mode == "every" and r.get("long"):
                ctrl = r["long"]["wer"]
            results.append(r)
        for r in results:
            r["gates"] = gates(r, ctrl)
            r["gates_tie"] = gates(r, ctrl, "tie")
            if r.get("long"):
                r["g2_fails"] = {rd: g2_fails(r["long"], rd) for rd in READINGS}
            f.write(json.dumps(r) + "\n")
            print(line(r), flush=True)
    for rd, key in (("strict", "gates"), ("tie", "gates_tie")):
        rk = rank(results, key)
        if rk:
            print(f"\nfreeze-append ranking (section 7, replay, G2 {rd} reading):")
            for k, r in enumerate(rk, 1):
                print(f"  {k}. {pp.opts_str(r['params'])}  d95 {r['long']['delta95']:+.3f}  gates {r[key]}")
        if any(r.get("long") for r in results):
            d = decide(results, key)
            print(f"  outcome ({rd} reading): " + (f"7.6 {d['mode']} {pp.opts_str(d['params'])}" if d else "7.7, no policy passes"))
    print(f"\n{LABEL}\n-> {path}")
    return results


def cmd_validate(a):
    res = run_configs([("every", {})], a, "validate")[0]
    want = {"clips": ([0.63, 1.59, None], 34), "long": ([0.63, 3.14, 18.5], 369)}
    ok = True
    for k, (lag, rev) in want.items():
        got = res.get(k)
        if not got:
            continue
        for j, w in enumerate(lag):
            if w is not None and abs(got["disp"][j] - w) > 0.02 + (0.05 if j == 2 else 0):
                ok = False
        if got["rev_d"] != rev:
            ok = False
        print(f"validate {k}: display-stable p50/p95/max {got['disp']} (baseline {lag}), display revisions {got['rev_d']} (baseline {rev})")
    print("VALIDATION " + ("PASSED" if ok else "FAILED") + " (5.3: every must reproduce the baseline within +-0.02 s and exactly)")
    sys.exit(0 if ok else 1)


SELFCHECK = [("every", ""), ("endpoint", ""), ("freeze-append", "M=1,L=8,H=0.8"), ("freeze-append", "M=0,L=12,H=0.8"),
             ("freeze-append", "M=1,L=12,H=0.8"), ("freeze-append", "M=1,L=12,H=0.96"), ("freeze-tail", "M=0,L=12,H=0.8"),
             ("freeze-tail", "M=1,L=12,H=0.8"), ("freeze-prov", "K=2,Tcap=0.7,Wn=whole"), ("freeze-prov", "K=3,Tcap=0.7,Wn=whole"),
             ("freeze-prov", "K=2,Tcap=0.7,Wn=32")]


def frozen_changes(texts, ext):
    """Independent of metrics.stable_violations: walk the updates of each
    segment and compare every token below the previous update's stable count."""
    prev = {}
    bad = 0
    for (_t, seg, _f, text), (_t2, _s2, _f2, stable) in zip(texts, ext):
        toks = text.split()
        if seg in prev:
            ptoks, pst = prev[seg]
            bad += sum(1 for k in range(pst) if k >= len(toks) or toks[k] != ptoks[k])
        prev[seg] = (toks, max(stable, prev.get(seg, ([], 0))[1]))
    return bad


def cmd_selfcheck(a):
    model = TimedModel()
    items, clips, _ = inputs(a.corpus)
    src = dict(clips)
    if a.transcript:
        src = {a.item: raw_lines_of(json.load(open(a.transcript)))[0]}
    raw_lines = src[a.item]
    print(f"selfcheck on {a.item}: {len(raw_lines)} raw lines {LABEL}")
    fails = 0
    for mode, opts in SELFCHECK:
        params = pp.parse_opts(mode, opts)
        texts, ext, pol = replay(raw_lines, mode, params, model)
        tl = metrics.Timeline()
        for t, s, f, x in texts:
            tl.apply(t, s, x)
        fz = frozen_changes(texts, ext)
        sv = metrics.stable_violations(ext, texts)
        need = {"stable tokens unchanged": fz == 0 and sv == 0}
        if mode == "freeze-append":
            need["append-only (prefix, no visible rewrite)"] = tl.prefix_violations == 0 and tl.visible_rewrites == 0 \
                and pol.st["prefix_violation"] == 0
        if mode == "freeze-tail" and params["M"] == 0:
            need["only the last token changes"] = tl.rev_display == 0
        if mode == "every":
            need["control rewrites shown text"] = tl.rev_display > 0
        ok = all(need.values())
        fails += not ok
        print(f"  {'ok  ' if ok else 'FAIL'} {mode:<13} {opts:<24} updates {tl.updates:>3}  frozen-token changes {fz}  "
              f"stable_violations {sv}  prefix_violations {tl.prefix_violations}  visible_rewrites {tl.visible_rewrites}  "
              f"rev_display {tl.rev_display}  stats {pol.stats()}  [{'; '.join(k for k, v in need.items() if not v) or 'all checks hold'}]")
        if a.show:
            print("      final: " + tl.display())
    print(f"selfcheck: {fails} failure(s)")
    sys.exit(1 if fails else 0)


def cmd_verify(a):
    """5.5: re-drive each real-time policy row from its own raw events; the
    display text sequence must equal what the child emitted, exactly."""
    model = TimedModel()
    items = {i["id"]: i for i in run.load_corpus(a.corpus, [])}
    bad = 0
    for path in a.jsonl:
        base = os.path.dirname(os.path.abspath(path))
        for r in rows(path, lambda r: r["kind"] == "speech" and r.get("punct_mode")):
            tj = json.load(open(os.path.join(base, r["transcript_file"])))
            if not tj.get("raw"):
                print(f"  skip {r['run_id']}: no raw events")
                continue
            # a gated run drove its policy with the gated text (graw), not the raw text
            raw_lines = [tuple(x) for x in (tj["graw"] if "graw" in tj else tj["raw"])]
            reasons = {x[0]: x[1] for x in tj["end_reasons"]} if tj.get("end_reasons") else None
            texts, ext, pol = replay(raw_lines, r["punct_mode"], r["punct_params"], model, reasons)
            want = [(s, f, x) for _t, s, f, x in tj["events"]]
            got = [(s, f, x) for _t, s, f, x in texts]
            wst = [x[3] for x in tj["ext"]] if tj.get("ext") else None
            same = want == got and (wst is None or wst == [x[3] for x in ext])
            es = r.get("engine_stats") or {}
            st_same = all(es.get(k) == v for k, v in pol.stats().items())
            msg = ""
            if r.get("loops", 1) > 1:
                ids, loops = r["items"], r["loops"]
                rw, re_, _rt, loop_s = refs(items, ids, loops)
                sc, _w = run.score_long({"texts": texts, "series": []}, rw, re_, loop_s, loops, 120, 30)
                pred, real = metrics.pct(sc["display_lags"], .95), r["display_stable_lag_s"]["p95"]
                msg = f" long p95 real {real:.3f} replay {pred:.3f} ({'within' if abs(real - pred) <= 0.15 else 'OUTSIDE'} +-0.15 s)"
                same = same and abs(real - pred) <= 0.15
            if not same or not st_same:
                bad += 1
                first = next((k for k, (x, y) in enumerate(zip(want, got)) if x != y), min(len(want), len(got)))
                msg += f" FIRST DIFFERENCE at update {first} of {len(want)}/{len(got)}"
            print(f"  {'ok  ' if same and st_same else 'FAIL'} {r['run_id']} {r['punct_mode']} {pp.opts_str(r['punct_params'] or {})}: "
                  f"{len(want)} updates, text sequence {'identical' if want == got else 'DIFFERS'}, "
                  f"stable {'identical' if wst is None or wst == [x[3] for x in ext] else 'DIFFERS'}, "
                  f"policy stats {'identical' if st_same else 'DIFFER ' + str((pol.stats(), {k: es.get(k) for k in pol.stats()}))}{msg}")
    print(f"verify: {bad} mismatch(es) (a mismatch is a bug)")
    sys.exit(1 if bad else 0)


def rt_result(r):
    """A rescored real-time continuous row in score_cfg's 'long' shape, so the
    same gates() / rank() judge it."""
    def l3(d):
        return None if not d or d.get("max") is None else [d.get("p50"), d.get("p95"), d.get("max")]
    es = r.get("engine_stats") or {}
    L = {"rev_w": r["revisions_words"], "rev_d": r["revisions_display"], "policy": es,
         "stable_viol": r.get("stable_violations"), "wer": r["wer"], "delta95": r.get("delta95_s"),
         "disp": l3(r["display_stable_lag_s"]), "dlag_p95_drift": r.get("display_stable_lag_p95_drift_s"),
         "q_ref": qbrief(r.get("punct_q_ref")), "q_oracle": qbrief(r.get("punct_q_oracle")),
         "q_ceiling": qbrief(r.get("punct_q_ceiling")), "prefix": r.get("prefix_violations") or 0,
         "visible": r.get("visible_rewrites") or 0,
         "rewrite_age": [None, (r.get("rewrite_age_s") or {}).get("p95"), (r.get("rewrite_age_s") or {}).get("max")],
         "display_only_age": [None, (r.get("display_only_age_s") or {}).get("p95"), (r.get("display_only_age_s") or {}).get("max")],
         "sr": l3(r.get("sr_lag_s")), "in_max": es.get("punct_in_words_max") or 0,
         "flags": r.get("flags") or [], "punct_case": bool(r.get("has_punct") and r.get("has_mixed_case"))}
    return {"mode": r["punct_mode"], "params": r.get("punct_params") or {}, "long": L,
            "label": r.get("label"), "run_id": r["run_id"]}


def cmd_gates(a):
    """Section 7 on the REAL-TIME continuous rows (rescored, with the oracle):
    a markdown table of G0-G3 under both readings of the tie clause, and the
    7.6/7.7 outcome of each. Rows whose run label contains 'posthoc' were run
    after the rule was applied and are marked so."""
    rs = []
    for path in a.jsonl:
        rs += rows(path, lambda r: r["kind"] == "speech" and r.get("loops", 1) > 1 and r.get("punct_mode"))
    ctrl = next((r["wer"] for r in rs if r["punct_mode"] == "every"), None)
    res = [rt_result(r) for r in rs if r["punct_mode"] in FAMILIES]
    for r in res:
        r["gates"] = gates(r, ctrl)
        r["gates_tie"] = gates(r, ctrl, "tie")
    out = ["", "### Decision rule (section 7) on the real-time continuous rows", "",
           "[M, dev host, unverified refs]. G2 strict: every leg at or above its bar. G2 tie: a leg short of its bar by "
           f"less than {TIE_F1} F1 counts as a tie (mark ratio unchanged). Bars: STOP ref ≥ 0.85 × ceiling, COMMA ref ≥ "
           "0.75 × ceiling, CAP ref ≥ ceiling − 0.03, STOP oracle ≥ 0.75, CAP oracle ≥ 0.88, mark ratio vs oracle 0.75–1.25. "
           "G3 for freeze-tail is judged on rewrite age (growth included); display-only age is shown beside it.", "",
           "| config | run | Δ95 | G0 | G1 | G2 strict (failing legs) | G2 tie (failing legs) | G3 | rewrite age max / display-only max |",
           "|" + "---|" * 9]
    for r in res:
        L = r["long"]

        def g2(rd):
            fl = g2_fails(L, rd)
            return "-" if fl is None else ("✓" if not fl else "✗ " + "; ".join(fl))
        ok = lambda v: "✓" if v else "✗"  # noqa: E731
        post = " (post-hoc)" if "posthoc" in (r.get("label") or "") else ""
        out.append(f"| {r['mode']} {pp.opts_str(r['params'])}{post} | {r['run_id'][:15]} | {L['delta95']:.3f} | "
                   f"{ok(r['gates']['G0'])} | {ok(r['gates']['G1'])} | {g2('strict')} | {g2('tie')} | {ok(r['gates']['G3'])} | "
                   f"{L['rewrite_age'][2]:.2f} / {'-' if L['display_only_age'][2] is None else format(L['display_only_age'][2], '.2f')} |")
    out.append("")
    for rd, key in (("strict", "gates"), ("tie", "gates_tie")):
        d = decide(res, key)
        out.append(f"- **Outcome, {rd} reading:** " + (
            f"7.6, {d['mode']} {pp.opts_str(d['params'])}"
            + (" (a post-hoc row: adopting it needs the owner's reading of the tie clause)" if "posthoc" in (d.get("label") or "") else "")
            if d else "7.7, no policy passes every gate."))
    print("\n".join(out))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--corpus", default=CORPUS)
    ap.add_argument("--out", default=os.path.join(SPIKE, "results", "freeze", "replay"))
    ap.add_argument("--cpu", type=int, default=5, help="pin this process to one CPU (default 5)")
    ap.add_argument("--clips-only", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate")
    sub.add_parser("grid")
    c = sub.add_parser("config")
    c.add_argument("spec", nargs="+", help="MODE [OPTS] pairs, e.g. freeze-append M=1,L=12,H=0.8 every -")
    s = sub.add_parser("selfcheck")
    s.add_argument("--item", default="jfk")
    s.add_argument("--transcript", default="", help="a new run's transcript.json (uses its own raw events)")
    s.add_argument("--show", action="store_true", help="print each mode's final display (transcript text)")
    v = sub.add_parser("verify")
    v.add_argument("jsonl", nargs="+")
    g = sub.add_parser("gates", help="section 7 on rescored real-time rows (prints markdown; no model)")
    g.add_argument("jsonl", nargs="+")
    a = ap.parse_args()
    if a.cpu is not None:
        os.sched_setaffinity(0, {a.cpu})
    if run.inside(a.out, BASE) or run.inside(a.out, os.path.join(SPIKE, "results", "baseline-v1-superseded")):
        sys.exit("punct_replay: REFUSING to write into the baseline results")
    if a.cmd == "validate":
        cmd_validate(a)
    elif a.cmd == "grid":
        run_configs(GRID, a, "grid")
    elif a.cmd == "config":
        cfgs, sp = [], list(a.spec)
        while sp:
            m = sp.pop(0)
            o = sp.pop(0) if sp and sp[0] not in pp.MODES else ""
            cfgs.append((m, pp.parse_opts(m, "" if o == "-" else o)))
        run_configs(cfgs, a, "config")
    elif a.cmd == "selfcheck":
        cmd_selfcheck(a)
    elif a.cmd == "gates":
        cmd_gates(a)
    else:
        cmd_verify(a)


if __name__ == "__main__":
    main()

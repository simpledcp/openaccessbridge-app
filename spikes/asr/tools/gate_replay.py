"""OFFLINE REPLAY of the gate (engines/event_gate.py) - a PRE-SCREEN, never a measurement.

The replay re-drives the IDENTICAL gate code the engine child runs. It reads a
real-time run's saved raw transducer lines, with their token spans (`--raw-ts`
or gated runs), plus tools/gate_scores.py's per-window evidence for the same
audio, and repeats this over a fixed grid of gate configurations. It then
reports what each configuration would have held and shown, and how much delay
it would have added. The figures choose at most 3 configurations to run in
real time (README.md "Music gate"); they never replace a real-time row. Every
figure is labelled [M, dev host, OFFLINE REPLAY, unverified refs], and speech
items are synthetic mixes.

  $PY -I tools/gate_replay.py selfcheck [--scores DIR]
  $PY -I tools/gate_replay.py grid   --control results/gate/control/results-*.jsonl --scores DIR
  $PY -I tools/gate_replay.py config --control ... --scores DIR gate-vad:SV=0.3 gate-vad-zsat ...
  $PY -I tools/gate_replay.py verify results/gate/gated/results-*.jsonl
  $PY -I tools/gate_replay.py regress NEW.jsonl --against OLD.jsonl
  $PY -I tools/gate_replay.py gates  CONTROL.jsonl... --gated GATED.jsonl... [--verify FILE]
  $PY -I tools/gate_replay.py tslag  CONTROL.jsonl...   (token-timestamp lags, from --raw-ts rows)

A configuration is a run.py gate preset (zipformer-en-int8+punct-phase1+gate-*,
short form gate-*) with optional --gate-opts overrides: "gate-vad:SV=0.3,D=0.8".

How it drives the gate. Each saved raw line (audio position a, raw text, token
spans, end) is applied at its own 10 ms block. Units of evidence are added at
the block in which their last sample was fed. The gate ticks at every block,
in the order the child uses (event_gate.drive). tools/gate_scores.py scores
only the item's audio, not the child's 2 s of trailing silence. A word whose
window reaches into that tail therefore never completes its evidence in the
replay; it is shown at its deadline (fail open), and its count is reported as
tail_words. `verify` recomputes evidence over audio plus tail with the child's
own scorer (engines/gate_scorer.py), so it has no such gap.

Estimates:
- "Shown WER" is the WER of the engine's words with the held ones removed,
  before punctuation.
- "Added display-stable p95" comes from re-driving the run's own punctuation
  policy, with the real punctuation model at 1 thread, over the gated and over
  the ungated raw stream. The gated stream's changes are stamped at the
  previous raw line's stamp plus the audio time since then. The figure is the
  gated p95 minus the ungated p95 [E].
- Cost is the scorer's offline core-s per audio-s from tools/gate_scores.py's
  run.json (model calls only, process CPU). The child's own figure is
  gate_cpu_s (its main thread's CPU in the gate, thread_time), measured in
  real time; gate_s beside it is wall time and is not compared with the bar.

SPLIT. The selection is tuned on split A and reported on split B: corpus-gate
has no held-out part, and a threshold tuned on items and scored on the same
items looks better than it is. Split A holds the speech clips jfk and
two_cities (every level: a mix goes by its speech_clip, not its id),
music-strings, music-piano, music-saxlead, fx-thunder, fx-traffic,
crowd-murmur and lyrics-greensleeves. Split B holds gb1_60 (every level, most
of the words) and the other non-speech and lyrics items. Split B is held out
from the pre-screen RANKING only: the gate's defaults and this grid were
informed by dev-host scores on the same three speech clips (gb1_60
included), so its figures are optimistic too.

  $PY -I tools/gate_replay.py tslag results/gate/control/results-*.jsonl
re-measures the token-timestamp lags behind PRE, POST and FALLBACK_LAG (and
the time tolerances of harness/run.py held_attribution) from --raw-ts rows.
"""
import argparse
import datetime as dt
import glob
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SPIKE = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(SPIKE, "harness"))
sys.path.insert(0, os.path.join(SPIKE, "engines"))
sys.path.insert(0, HERE)
import event_gate as eg  # noqa: E402
import gate_scorer  # noqa: E402
import metrics  # noqa: E402
import run  # noqa: E402

CACHE = run.CACHE
SR = eg.SR
LABEL = "[M, dev host, OFFLINE REPLAY pre-screen, unverified refs; speech items are SYNTHETIC mixes]"
CORPUS = os.path.join(CACHE, "corpus-gate", "corpus.json")
DEFAULT_OUT = os.path.join(SPIKE, "results", "gate", "replay")
PRIMARY = "zipformer-en-int8+punct-phase1"
# Split A by CLIP: a speech mix belongs to the split of its speech_clip (corpus-gate ids are
# "jfk-clean", "jfk-smr10", ...), any other item by its own id. split_ids() turns this into item ids.
SPLIT_A = {"jfk", "two_cities", "music-strings", "music-piano", "music-saxlead", "fx-thunder", "fx-traffic",
           "crowd-murmur", "lyrics-greensleeves"}


def split_of(item):
    """'A' or 'B' for a corpus item (dict with id and, for a speech mix, speech_clip)."""
    return "A" if (item.get("speech_clip") or item["id"]) in SPLIT_A else "B"


def split_ids(items):
    """(split A item ids, split B item ids) from corpus items."""
    items = list(items)
    return ({i["id"] for i in items if split_of(i) == "A"}, {i["id"] for i in items if split_of(i) == "B"})


SPEECH_LEVELS = ("clean", "+20 dB", "+10 dB", "+5 dB", "0 dB")


def split_problems(items):
    """What is wrong with the split on these corpus items ([] = fine): each split
    needs a speech item at every music level G1 reads (and 0 dB), and split B's
    speech must be gb1_60 (the review found split A empty of speech when the
    split was tested by item id)."""
    out = []
    for sp in ("A", "B"):
        lv = {level_of(i.get("category")) for i in items if i["kind"] == "speech" and split_of(i) == sp}
        miss = [x for x in SPEECH_LEVELS if x not in lv]
        if miss:
            out.append(f"split {sp} has no speech item at {', '.join(miss)}")
    clips_b = {i.get("speech_clip") or i["id"] for i in items if i["kind"] == "speech" and split_of(i) == "B"}
    if clips_b and clips_b != {"gb1_60"}:
        out.append(f"split B speech clips are {sorted(clips_b)}, expected gb1_60 only")
    return out

# The pre-registered pre-screen grid (README.md "Music gate", written before any corpus-gate data was seen;
# amended 2026-12-13 after review, still before any: the gate-cedt rows take the preset's D=2 and the
# tagger rows' short deadline is D=0.8, not 0.6, because at W=1.92/D=1 and W=0.96/D=0.6 the deadline
# could come before a tagger hold was possible; harness/test_gate.py reach_tests checks every row)
GRID = [("gate-vad", "SV=0.3"), ("gate-vad", "SV=0.5"), ("gate-vad", "SV=0.7"),
        ("gate-vad", "SV=0.5,PRE=0.3"), ("gate-vad", "SV=0.5,PRE=0.9"), ("gate-vad", "SV=0.5,POST=0.3"),
        ("gate-vad", "SV=0.5,D=0.6"),
        ("gate-zsat", "ST=0.1"), ("gate-zsat", "ST=0.2"), ("gate-zsat", "ST=0.3"), ("gate-zsat", "ST=0.2,SING=1"),
        ("gate-zsat", "ST=0.2,N=0.3"), ("gate-zsat", "ST=0.2,D=0.8"),
        ("gate-cedt", "ST=0.1"), ("gate-cedt", "ST=0.2"), ("gate-cedt", "ST=0.2,SING=1"),
        ("gate-vad-zsat", "SV=0.5,ST=0.2"), ("gate-vad-zsat", "SV=0.7,ST=0.3"), ("gate-vad-zsat", "SV=0.3,ST=0.1"),
        ("gate-vad-zsat", "SV=0.5,ST=0.2,SING=1"), ("gate-vad-zsat", "SV=0.5,ST=0.2,D=0.8")]
# Each grid row is parsed on top of its preset's defaults. The gate-vad preset's defaults were SV=0.5 over
# event_gate's DEFAULTS (PRE=0.6, POST=0, D=1) when the grid was fixed; after the real-time run the preset
# became SV=0.5,PRE=0.6,POST=0.3,D=1.6 (post hoc, 2026-12-13). GRID_BASE restores the old defaults under
# the gate-vad rows, so every row keeps the parameters it was pre-registered with (without it the rows
# 'SV=0.5' and 'SV=0.5,POST=0.3' would collapse into one; harness/test_gate.py grid_tests pins them).
GRID_BASE = {"gate-vad": "SV=0.5,PRE=0.6,POST=0,D=1"}


def grid_cfgs():
    return [parse_cfg(f"{p}:{GRID_BASE[p]},{o}" if p in GRID_BASE else f"{p}:{o}") for p, o in GRID]


# The decision rule's bars (README.md "Music gate: procedure"; proposed by engineering, the owner may change them)
G1_BARS = {"clean": 0.0, "+20 dB": 0.005, "+10 dB": 0.005, "+5 dB": 0.02}   # reference words lost to a hold / reference words
F10_BAR = 1.0          # criterion 5: false words per 10 min on non-speech (lyrics apart)
ADDED_P95_BAR = 0.3    # s, added display-stable p95 on speech
CPU_BAR = 0.1          # gate core-s per audio-s
G0_BLOCKING = {"HOST_CONTENDED", "PACING_LATE", "BACKLOG_AT_EOF", "ENGINE_EXIT_NONZERO", "PREFIX_VIOLATION",
               "UNDECLARED_REVISIONS", "STABLE_VIOLATION", "GATE_ORDER_VIOLATION", "GATE_PREFIX_VIOLATION",
               "MODEL_NOT_IN_FETCH_LIST", "GPU_BUILD_IN_VENV", "NOT_RESCORED"}


# ------------------------------------------------------------------ configurations
def preset_name(p):
    return p if p.startswith(PRIMARY) else f"{PRIMARY}+{p}"


def parse_cfg(spec):
    """'gate-vad:SV=0.3' -> (preset, opts override, kind, params, models)."""
    pre, _, opts = spec.partition(":")
    name = preset_name(pre)
    if name not in run.GATE_PRESETS:
        sys.exit(f"gate_replay: unknown gate preset {pre} (known: {', '.join(run.GATE_PRESETS)})")
    kind, models, popts = run.GATE_PRESETS[name]
    try:
        params = eg.parse_opts(kind, popts + "," + opts)
    except ValueError as e:
        sys.exit(f"gate_replay: {spec}: {e}")
    return {"preset": name, "opts": opts, "kind": kind, "params": params, "models": dict(models),
            "label": f"{name.split('+')[-1]}:{eg.opts_str(params)}"}


def family(cfg):
    return cfg["kind"]


# ------------------------------------------------------------------ inputs
def rows_of(paths, pred=lambda r: True):
    out = []
    for p in paths:
        base = os.path.dirname(os.path.abspath(p))
        for line in open(p):
            if line.strip():
                r = json.loads(line)
                if pred(r):
                    r["_base"] = base
                    out.append(r)
    return out


def transcript(r):
    return json.load(open(os.path.join(r["_base"], r["transcript_file"])))


def total_samples(item, tail_s):
    return len(run.read_wav16(item["audio_path"])) // 2 + int(tail_s * SR)


def raw_lines(tj):
    """[(a_samples, words, spans, end, seg)] from a transcript's raw lines and raw_ts."""
    raw = tj.get("raw") or []
    ts = tj.get("raw_ts") or [None] * len(raw)
    return [(eg.samples(a), txt.split(), sp, bool(end), seg) for (_t, seg, a, txt, end), sp in zip(raw, ts)]


class Scores:
    """tools/gate_scores.py output: units per (model, item, window config)."""

    def __init__(self, d):
        self.dir = d
        self.meta = json.load(open(os.path.join(d, "run.json")))
        self.recs = {}
        self.sha = {i["id"]: i["audio_sha256"] for i in self.meta["items"]}

    def rec(self, m):
        if m not in self.recs:
            p = os.path.join(self.dir, f"{m}.json")
            if not os.path.exists(p):
                sys.exit(f"gate_replay: {self.dir} has no scores for {m} (./gate.sh scores with MODELS including it)")
            self.recs[m] = json.load(open(p))
        return self.recs[m]

    def units(self, cfg, iid):
        out = []
        for src, m in cfg["models"].items():
            rec = self.rec(m)
            if iid not in rec["items"]:
                sys.exit(f"gate_replay: {m} scores lack item {iid}")
            if src == "vad":
                c = rec["items"][iid]
                bit = eg.BANK.index(cfg["params"]["SV"])
                win = rec["window"]
                for t, b in zip(c["t"], c["bank"]):
                    e = eg.samples(t)
                    out.append(("vad", e - win, e, (b >> bit) & 1, None))
            else:
                p = cfg["params"]
                key = f"w{p['W']:g}-h{p['HOP']:g}"
                c = rec["items"][iid].get(key)
                if c is None:
                    sys.exit(f"gate_replay: {m} scores lack window config {key} (./gate.sh scores with WINS including {p['W']:g})")
                w = eg.samples(p["W"])
                for k, t in enumerate(c["t"]):
                    e = eg.samples(t)
                    sp, ns = gate_scorer.from_scores({f: c[f][k] for f in ("speech_family", "voice_other", "singing_family",
                                                                           "music_family", "other")}, p["SING"])
                    out.append(("tag", e - w, e, sp, ns))
        return out

    def cost(self, cfg):
        """Offline core-s per audio-s of the configuration's scorer (model calls only)."""
        tot, parts = 0.0, {}
        for src, m in cfg["models"].items():
            mm = self.meta["models"].get(m)
            if not mm:
                return None, {}
            if src == "vad":
                c = mm["cost"].get("frame")
            else:
                c = mm["cost"].get(f"w{cfg['params']['W']:g}-h{cfg['params']['HOP']:g}")
            if not c:
                return None, {}
            parts[m] = c["core_s_per_audio_s"]
            tot += c["core_s_per_audio_s"]
        return round(tot, 4), parts


# ------------------------------------------------------------------ replay one row
def stamp_fn(tj):
    """audio samples -> harness-time estimate: the last raw line at or before a,
    plus the audio time since (as tools/punct_replay.py stamps ticks)."""
    pts = [(eg.samples(a), t) for t, _s, a, _x, _e in tj.get("raw") or []]

    def f(a):
        best = None
        for s, t in pts:
            if s <= a:
                best = (s, t)
            else:
                break
        if best is None:
            return a / SR + (pts[0][1] - pts[0][0] / SR if pts else 0.0)
        return best[1] + (a - best[0]) / SR
    return f


def drive_row(cfg, lines, units, total, stamp=None):
    """The gate over one row: (records [dict with seg], graw [(t, seg, a_s, text, end)], gate)."""
    g = eg.Gate(cfg["kind"], cfg["params"])
    recs, graw, prev = [], [], []
    for ev, a, x, gl, seg in eg.drive(g, lines, units, total):
        if ev == "tick":
            if gl != prev:
                graw.append((stamp(a) if stamp else None, seg, a / SR, " ".join(gl), False))
                prev = gl
        else:
            recs.append(dict(x, seg=seg))
            if gl:
                graw.append((stamp(a) if stamp else None, seg, a / SR, " ".join(gl), True))
            prev = []
    return recs, graw, g


def tail_words(recs, lines, item_samples, cfg):
    """Words whose evidence could not complete inside the item's audio (replay-only fail-open)."""
    reach = max([eg.samples(cfg["params"]["W"]) if "W" in cfg["params"] else 0, 576])
    n = 0
    spans = {}
    for a, words, sp, end, seg in lines:
        if end:
            spans[seg] = (words, sp)
    for r in recs:
        words, sp = spans.get(r["seg"], ([], None))
        for j, c in enumerate(r["dec"]):
            if c == "F" and sp and j < len(sp) and eg.samples(sp[j][1] + cfg["params"]["POST"]) + reach > item_samples:
                n += 1
    return n


def pseudo_row(r, cfg, recs, graw, g, refw, tj, model=None, reasons=None, items=None, refsp=None):
    """A row-like dict with the keys aggregate() reads, from one replayed control row."""
    raw = [tuple(x) for x in tj.get("raw") or []]
    stats = {"gate_kind": cfg["kind"], "gate_s": None}
    gm = run.gate_metrics(raw, recs, refw, stats, r["audio_s"] + r["tail_s"], tj.get("raw_ts"), refsp)
    words = run.gate_words(raw, recs)
    shown = [w for w, h in words if not h]
    out = {"id": r["items"][0], "kind": r["kind"], "category": r.get("category"), "audio_s": r["audio_s"],
           "tail_s": r["tail_s"], "gate_codes": gm.get("gate_codes"), "gate_release_delay_s": gm.get("gate_release_delay_s"),
           "gate_release_delays_ms": gm.get("gate_release_delays_ms"), "gate_engine_words": gm["gate_engine_words"],
           "gate_held_words": gm["gate_held_words"], "order_violation": g.stats()["order_violation"]}
    if r["kind"] == "speech":
        S, D, I, _p = metrics.align(refw, shown)
        out.update(ref_words=len(refw), wer=(S + D + I) / len(refw), raw_wer=gm.get("raw_wer"),
                   **{k: gm.get(k) for k in ("gate_held_ref_words", "gate_held_sub_words", "gate_held_lost_words",
                                             "gate_held_ins_words", "gate_held_ins_speech_words",
                                             "gate_held_ins_pad_words", "gate_held_reattributed")})
        if model is not None:
            import punct_replay
            texts, _ext, pol = punct_replay.replay(graw, r["punct_mode"], r["punct_params"], model, reasons)
            ends = refs_ends(items, r)
            sc = metrics.score_speech(texts, refw, ends)
            out["display_stable_lags_ms"] = [round(x * 1000) for x in sc["display_lags"]]
            out["prefix_violation"] = pol.stats()["prefix_violation"] + sc["prefix_violations"]
    else:
        out["false_words"] = len(shown)
    return out


def refs_ends(items, r):
    return run.load_ref(items[r["items"][0]])[2]


def ungated_disp(r, tj, model, reasons, items, refw):
    import punct_replay
    texts, _e, _p = punct_replay.replay([tuple(x) for x in tj["raw"]], r["punct_mode"], r["punct_params"], model, reasons)
    sc = metrics.score_speech(texts, refw, refs_ends(items, r))
    return [round(x * 1000) for x in sc["display_lags"]]


# ------------------------------------------------------------------ aggregation and the decision rule
def level_of(cat):
    import summarize
    return summarize.music_level(cat)


def aggregate(rows, ids=None):
    """Figures the rule reads, from real-time rows or replay pseudo-rows (ids: restrict to these items)."""
    def its(r):
        return r["items"][0] if "items" in r else r["id"]
    rows = [r for r in rows if ids is None or its(r) in ids]
    sp = [r for r in rows if r["kind"] == "speech"]
    ns = [r for r in rows if r["kind"] == "nonspeech"]
    ly = [r for r in rows if r["kind"] == "lyrics"]
    lv = {}
    for r in sp:
        lv.setdefault(level_of(r.get("category")) or "?", []).append(r)

    def sp_fig(rr):
        # G1 reads held_lost: reference words lost to a hold (held equal + held substitution
        # partners, time-checked; harness/run.py held_attribution). Rows from before
        # gate_held_lost_words fall back to equal + substitution.
        refw = sum(r["ref_words"] for r in rr)
        hr = [r.get("gate_held_ref_words") for r in rr]
        hl = [r.get("gate_held_lost_words") if r.get("gate_held_lost_words") is not None else
              (None if r.get("gate_held_ref_words") is None else r["gate_held_ref_words"] + (r.get("gate_held_sub_words") or 0))
              for r in rr]
        return {"items": len(rr), "ref_words": refw,
                "held_ref": None if any(x is None for x in hr) else sum(hr),
                "held_lost": None if any(x is None for x in hl) else sum(hl),
                "held_lost_share": None if any(x is None for x in hl) or not refw else round(sum(hl) / refw, 5),
                "held_sub": sum(r.get("gate_held_sub_words") or 0 for r in rr),
                "held_ins": sum(r.get("gate_held_ins_words") or 0 for r in rr),
                "held_ins_speech": sum(r.get("gate_held_ins_speech_words") or 0 for r in rr),
                "held_ins_pad": sum(r.get("gate_held_ins_pad_words") or 0 for r in rr),
                "held_reattributed": sum(r.get("gate_held_reattributed") or 0 for r in rr),
                "wer": round(sum(r["wer"] * r["ref_words"] for r in rr) / refw, 4) if refw else None,
                "raw_wer": round(sum((r.get("raw_wer") or 0) * r["ref_words"] for r in rr) / refw, 4) if refw else None}

    def ns_fig(rr):
        sec = sum(r["audio_s"] for r in rr)
        ew = [r.get("gate_engine_words") for r in rr]
        cats = {}
        for r in rr:
            c = cats.setdefault(r.get("category") or "-", [0, 0, 0.0])
            c[0] += r["false_words"]
            c[1] += r.get("gate_engine_words") or 0
            c[2] += r["audio_s"]
        return {"items": len(rr), "audio_s": round(sec, 1), "shown": sum(r["false_words"] for r in rr),
                "engine_words": None if any(x is None for x in ew) else sum(ew),
                "f10": round(sum(r["false_words"] for r in rr) / sec * 600, 2) if sec else None,
                "f10_engine": round(sum(ew) / sec * 600, 2) if sec and all(x is not None for x in ew) else None,
                "by_category": cats}
    dl = [x / 1000 for r in sp for x in (r.get("display_stable_lags_ms") or [])]
    rd = [x / 1000 for r in sp for x in (r.get("gate_release_delays_ms") or [])]
    nrd = sum((r.get("gate_release_delay_s") or {}).get("n") or 0 for r in sp)
    rd += [0.0] * max(0, nrd - len(rd))
    fed_sp = sum(r["audio_s"] + r["tail_s"] for r in sp)
    gs = [r.get("gate_cpu_s") for r in sp]    # the child's gate CPU (thread_time), not gate_s (wall)
    codes = {}
    for r in rows:
        for c, n in (r.get("gate_codes") or {}).items():
            codes[c] = codes.get(c, 0) + n
    return {"speech_levels": {k: sp_fig(v) for k, v in lv.items()}, "speech_all": sp_fig(sp) if sp else None,
            "nonspeech": ns_fig(ns) if ns else None, "lyrics": ns_fig(ly) if ly else None,
            "disp_p50_p95": [metrics.pct(dl, .5), metrics.pct(dl, .95)] if dl else None,
            "release_delay_p50_p95_max": [metrics.pct(rd, .5), metrics.pct(rd, .95), max(rd)] if rd else None,
            "gate_cpu": round(sum(gs) / fed_sp, 4) if sp and fed_sp and all(x is not None for x in gs) else None,
            "codes": codes, "items": sorted({its(r) for r in rows})}


def g1(fig):
    """(pass, details): reference words lost to a hold (held_lost: equal + substitution
    partners) clean 0, +20/+10 dB <= 0.5%, +5 dB <= 2%, 0 dB reported; held insertions
    inside the speech span are reported beside it."""
    det, ok = [], True
    for lvn, bar in G1_BARS.items():
        f = fig["speech_levels"].get(lvn)
        if f is None or f["held_lost"] is None:
            det.append(f"{lvn}: missing")
            ok = False
            continue
        good = f["held_lost"] == 0 if bar == 0 else f["held_lost_share"] <= bar
        ok &= good
        det.append(f"{lvn} {f['held_lost']}/{f['ref_words']} (+{f['held_ins_speech']} ins){'' if good else ' ✗'}")
    z = fig["speech_levels"].get("0 dB")
    if z:
        det.append(f"0 dB {z['held_lost']}/{z['ref_words']} (+{z['held_ins_speech']} ins, reported)")
    return ok, "; ".join(det)


def g2(fig, ctrl):
    """('pass'|'fail'|'unmeasured', details, criterion 5 pass)."""
    if not fig.get("nonspeech") or not ctrl.get("nonspeech"):
        return "fail", "no non-speech rows", False
    fc, fg = ctrl["nonspeech"]["f10"], fig["nonspeech"]["f10"]
    c5 = fg <= F10_BAR
    det = f"{fc:.2f} -> {fg:.2f} false words / 10 min (criterion 5 {'pass' if c5 else 'FAIL'})"
    if fc <= F10_BAR:
        return "unmeasured", det + "; the ungated control already meets criterion 5 here", c5
    return ("pass" if fg < fc else "fail"), det, c5


def g3(fig, ctrl, cpu):
    added = None
    if fig.get("disp_p50_p95") and ctrl.get("disp_p50_p95"):
        added = round(fig["disp_p50_p95"][1] - ctrl["disp_p50_p95"][1], 3)
    ok = added is not None and added <= ADDED_P95_BAR and cpu is not None and cpu <= CPU_BAR
    return ok, added


def held_total(fig):
    """The tie-break: reference words lost to a hold, all levels (G1's numerator)."""
    return (fig.get("speech_all") or {}).get("held_lost")


# ------------------------------------------------------------------ subcommands
def load_control(paths, corpus):
    rows = rows_of(paths, lambda r: not r.get("gate_kind") and r["engine"] == PRIMARY and r.get("loops", 1) == 1)
    if not rows:
        sys.exit("gate_replay: no ungated zipformer-en-int8+punct-phase1 clip rows in --control")
    items = {i["id"]: i for i in run.load_corpus(corpus, [])}
    out = []
    for r in rows:
        tj = transcript(r)
        tj["raw"] = tj.get("raw") or []          # no raw lines: the engine wrote nothing
        if tj["raw"] and not tj.get("raw_ts"):
            print(f"  note: {r['run_id']} has no token spans (not run with --raw-ts): fallback placement", file=sys.stderr)
        out.append((r, tj))
    return out, items


def replay_configs(cfgs, a, tag):
    ctrl_rows, items = load_control(a.control, a.corpus)
    sc = Scores(a.scores)
    for r, _tj in ctrl_rows:
        iid = r["items"][0]
        if sc.sha.get(iid) != run.sha256(items[iid]["audio_path"]):
            sys.exit(f"gate_replay: scores in {a.scores} were not computed on this {iid} audio (sha256 differs)")
    model = None
    if not a.no_punct:
        import punct_replay
        model = punct_replay.TimedModel()
    refw, refsp = {}, {}
    reasons = {}
    for r, tj in ctrl_rows:
        if r["kind"] == "speech":
            ref, refw[r["run_id"]], _e = run.load_ref(items[r["items"][0]])
            refsp[r["run_id"]] = run.ref_word_spans(ref)
        reasons[r["run_id"]] = {x[0]: x[1] for x in tj["end_reasons"]} if tj.get("end_reasons") else None
    # the ungated reference figures, same replay path
    base = []
    for r, tj in ctrl_rows:
        pr = {"id": r["items"][0], "kind": r["kind"], "category": r.get("category"), "audio_s": r["audio_s"],
              "tail_s": r["tail_s"], "gate_engine_words": None}
        raw = [tuple(x) for x in tj["raw"]]
        gm = run.gate_metrics(raw, None, refw.get(r["run_id"]), {}, r["audio_s"] + r["tail_s"], tj.get("raw_ts"),
                              refsp.get(r["run_id"]))
        pr["gate_engine_words"] = gm["gate_engine_words"]
        if r["kind"] == "speech":
            pr.update(ref_words=len(refw[r["run_id"]]), wer=gm["raw_wer"], raw_wer=gm["raw_wer"])
            if model is not None:
                pr["display_stable_lags_ms"] = ungated_disp(r, tj, model, reasons[r["run_id"]], items, refw[r["run_id"]])
        else:
            pr["false_words"] = gm["gate_engine_words"]
        base.append(pr)
    ids_a, ids_b = split_ids(items.values())
    bad = split_problems(list(items.values()))
    if bad:
        sys.exit("gate_replay: REFUSING: " + "; ".join(bad))
    ctrl = {k: aggregate(base, ids) for k, ids in (("A", ids_a), ("B", ids_b), ("all", None))}
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, f"replay-{tag}-{time.strftime('%Y%m%dT%H%M%S')}.jsonl")
    results = []
    with open(path, "w") as f:
        f.write(json.dumps({"control": ctrl, "label": LABEL, "control_runs": sorted({r['run_id'][:15] for r, _ in ctrl_rows}),
                            "scores": a.scores}) + "\n")
        for cfg in cfgs:
            prs, tails = [], 0
            for r, tj in ctrl_rows:
                iid = r["items"][0]
                lines = raw_lines(tj)
                total = total_samples(items[iid], r["tail_s"])
                recs, graw, g = drive_row(cfg, lines, sc.units(cfg, iid), total, stamp_fn(tj))
                tails += tail_words(recs, lines, total - int(r["tail_s"] * SR), cfg)
                prs.append(pseudo_row(r, cfg, recs, graw, g, refw.get(r["run_id"]), tj, model,
                                      reasons[r["run_id"]], items, refsp.get(r["run_id"])))
            cpu, parts = sc.cost(cfg)
            res = dict(cfg, label=cfg["label"], tail_words=tails, offline_cpu=cpu, offline_cpu_parts=parts,
                       order_violation=sum(p["order_violation"] for p in prs),
                       prefix_violation=sum(p.get("prefix_violation") or 0 for p in prs))
            res["figs"] = {k: aggregate(prs, ids) for k, ids in (("A", ids_a), ("B", ids_b), ("all", None))}
            for k in ("A", "B", "all"):
                fg = res["figs"][k]
                fg["cpu"] = cpu
                ok1, d1 = g1(fg)
                v2, d2, c5 = g2(fg, ctrl[k])
                ok3, added = g3(fg, ctrl[k], cpu)
                fg["gates"] = {"G0": res["order_violation"] == 0 and res["prefix_violation"] == 0, "G1": ok1, "G1_detail": d1,
                               "G2": v2, "G2_detail": d2, "criterion5": c5, "G3": ok3, "added_p95": added}
            results.append(res)
            f.write(json.dumps(res) + "\n")
            print(line(res), flush=True)
    chosen = choose(results)
    print("\n" + LABEL)
    print("pre-screen choice (split A; README.md 'Music gate: procedure'):")
    for why, r in chosen:
        print(f"  {why}: {r['preset']} --gate-opts {eg.opts_str(r['params'])}")
    print(f"-> {path}")
    return results


def passes(fg):
    g = fg["gates"]
    return g["G0"] and g["G1"] and g["G3"] and g["G2"] in ("pass", "unmeasured")


def rank_key(r, split="A"):
    fg = r["figs"][split]
    return (held_total(fg) if held_total(fg) is not None else 10 ** 9, r.get("offline_cpu") or 9.0, r["label"])


def choose(results):
    """At most 3 configurations for real time: (1) the first-ranked passing on split A
    (fewest reference words lost to a hold, then CPU); (2) the first-ranked passing of another kind;
    (3) the cheapest passing not yet chosen. None passing: the fewest reference words
    lost to a hold among those passing G0 and G3, labelled as having failed the pre-screen."""
    ok = sorted([r for r in results if passes(r["figs"]["A"])], key=rank_key)
    out = []
    if ok:
        out.append(("1 first-ranked", ok[0]))
        other = [r for r in ok if family(r) != family(ok[0])]
        if other:
            out.append(("2 first-ranked of another kind", other[0]))
        rest = sorted([r for r in ok if r not in [x for _w, x in out]], key=lambda r: (r.get("offline_cpu") or 9.0, rank_key(r)))
        if rest:
            out.append(("3 cheapest passing", rest[0]))
        return out
    alt = sorted([r for r in results if r["figs"]["A"]["gates"]["G0"] and r["figs"]["A"]["gates"]["G3"]], key=rank_key)
    if alt:
        out.append(("FAILED PRE-SCREEN, run to measure integrity and cost only", alt[0]))
    return out


def line(r):
    out = []
    for k in ("A", "B"):
        fg = r["figs"][k]
        g = fg["gates"]
        sa = fg.get("speech_all") or {}
        out.append(f"{k}: lost ref {sa.get('held_lost')}/{sa.get('ref_words')} ins speech {sa.get('held_ins_speech')} "
                   f"pad {sa.get('held_ins_pad')} "
                   f"WER {sa.get('wer')} (raw {sa.get('raw_wer')}) | {g['G2_detail']} | added p95 {g['added_p95']} | "
                   f"G0{'✓' if g['G0'] else '✗'} G1{'✓' if g['G1'] else '✗'} G2 {g['G2']} G3{'✓' if g['G3'] else '✗'}")
    return f"{r['label']:<60} cpu {r['offline_cpu']} tail {r['tail_words']}  " + "  ||  ".join(out)


def cmd_grid(a):
    replay_configs(grid_cfgs(), a, "grid")


def cmd_config(a):
    replay_configs([parse_cfg(s) for s in a.spec], a, "config")


# ------------------------------------------------------------------ verify
def recompute_units(r, items):
    """The child's evidence for a gated row, recomputed with its own scorer over audio + tail."""
    import numpy as np
    kind, params = r["gate_kind"], r["gate_params"]
    md = os.path.join(CACHE, "models")
    vad = tag = labels = None
    for src, m in (r.get("gate_models") or {}).items():
        paths = gate_scorer.model_paths(m, md)
        if src == "vad":
            vad = paths[0]
        else:
            tag, labels = f"{gate_scorer.MODELS[m]['arch']}:{paths[0]}", paths[1]
    sc = gate_scorer.Scorer(kind, params, vad, tag, labels, 1)
    pcm = b"".join(run.read_wav16(items[i]["audio_path"]) for i in r["items"]) + b"\0" * (int(r["tail_s"] * SR) * 2)
    units = []
    for k in range(0, len(pcm), 320):
        x = np.frombuffer(pcm[k:k + 320], dtype=np.int16).astype(np.float32) / 32768.0
        units += sc.feed(x)
    return units, len(pcm) // 2


def cmd_verify(a):
    """Re-drive every gated real-time row from its own raw lines and recomputed
    evidence: the decisions (code, decision and release sample of every word), the
    gated text sequence (graw: seg, audio position, text, end) and the gate's
    counters must equal the child's EXACTLY; then the punctuation policy re-driven
    over the child's graw lines must reproduce its display text and stable counts
    exactly (as tools/punct_replay.py verify). Tolerance: none (deterministic at
    1 thread; evidence is compared as the child rounds it, 1e-4)."""
    items = {i["id"]: i for i in run.load_corpus(a.corpus, [])}
    model = None
    if not a.no_punct:
        import punct_replay
        model = punct_replay.TimedModel()
    report, bad = [], 0
    for r in rows_of(a.jsonl, lambda r: bool(r.get("gate_kind"))):
        tj = transcript(r)
        if r.get("loops", 1) != 1:
            print(f"  skip {r['run_id']}: long runs are not verified by this tool")
            continue
        units, total = recompute_units(r, items)
        cfg = {"kind": r["gate_kind"], "params": r["gate_params"]}
        recs, graw, g = drive_row(cfg, raw_lines(tj), units, total)
        want_recs = [{k: x[k] for k in ("seg", "n", "dec", "first", "at", "rel", "held")} for x in tj.get("gate") or []]
        got_recs = [{k: x[k] for k in ("seg", "n", "dec", "first", "at", "rel", "held")} for x in recs]
        want_g = [(s, round(a_, 6), t, e) for _t, s, a_, t, e in tj.get("graw") or []]
        got_g = [(s, round(a_, 6), t, e) for _t, s, a_, t, e in graw]
        es = r.get("engine_stats") or {}
        st_same = all(es.get("gate_" + k) == v for k, v in g.stats().items())
        ok = want_recs == got_recs and want_g == got_g and st_same
        msg = []
        if want_recs != got_recs:
            k = next((i for i, (x, y) in enumerate(zip(want_recs, got_recs)) if x != y), min(len(want_recs), len(got_recs)))
            msg.append(f"decisions differ at segment record {k} of {len(want_recs)}/{len(got_recs)}")
        if want_g != got_g:
            k = next((i for i, (x, y) in enumerate(zip(want_g, got_g)) if x != y), min(len(want_g), len(got_g)))
            msg.append(f"gated text differs at line {k} of {len(want_g)}/{len(got_g)}")
        if not st_same:
            msg.append(f"counters differ {g.stats()} vs {({k: es.get('gate_' + k) for k in g.stats()})}")
        p_ok = None
        if model is not None and r["kind"] == "speech" and tj.get("graw"):
            import punct_replay
            reasons = {x[0]: x[1] for x in tj["end_reasons"]} if tj.get("end_reasons") else None
            texts, ext, pol = punct_replay.replay([tuple(x) for x in tj["graw"]], r["punct_mode"], r["punct_params"],
                                                   model, reasons)
            p_ok = [(s, f, x) for _t, s, f, x in tj["events"]] == [(s, f, x) for _t, s, f, x in texts] and \
                (not tj.get("ext") or [x[3] for x in tj["ext"]] == [x[3] for x in ext]) and \
                pol.stats()["prefix_violation"] == es.get("prefix_violation")
            if not p_ok:
                msg.append("punctuation re-drive over graw differs from the child's display")
            ok = ok and p_ok
        bad += not ok
        report.append({"run_id": r["run_id"], "ok": ok, "decisions": want_recs == got_recs, "gated_text": want_g == got_g,
                       "counters": st_same, "punct": p_ok, "words": sum(x["n"] for x in got_recs),
                       "held": sum(x["dec"].count("H") for x in got_recs), "msg": msg})
        print(f"  {'ok  ' if ok else 'FAIL'} {r['run_id']}: {sum(x['n'] for x in got_recs)} words, "
              f"{sum(x['dec'].count('H') for x in got_recs)} held; decisions {'identical' if want_recs == got_recs else 'DIFFER'}, "
              f"gated text {'identical' if want_g == got_g else 'DIFFERS'}, counters {'identical' if st_same else 'DIFFER'}, "
              f"punctuation {'-' if p_ok is None else 'identical' if p_ok else 'DIFFERS'} {'; '.join(msg)}")
    os.makedirs(a.out, exist_ok=True)
    vp = os.path.join(a.out, f"verify-{time.strftime('%Y%m%dT%H%M%S')}.json")
    json.dump({"utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "inputs": a.jsonl,
               "tolerance": "exact", "runs": report}, open(vp, "w"), indent=1)
    print(f"verify: {bad} mismatch(es) of {len(report)} (a mismatch is a bug) -> {vp}")
    sys.exit(1 if bad or not report else 0)


# ------------------------------------------------------------------ regress
def cmd_regress(a):
    """Gate off must be unchanged: for every (engine, item) row in NEW also in
    --against, the transcript's display text sequence (seg, final, text), stable
    counts, raw lines (seg, audio position, raw text, end) and end reasons must be
    identical (stamps and p_ms are wall time and are not compared). A --raw-ts
    row compares the same (its token spans are extra)."""
    old = {(r["engine"], tuple(r["items"])): r for r in rows_of(a.against)}
    bad = n = 0
    for r in rows_of(a.jsonl):
        if r.get("gate_kind"):
            continue
        o = old.get((r["engine"], tuple(r["items"])))
        if o is None:
            print(f"  skip {r['run_id']}: no row for {r['engine']} {r['items']} in --against")
            continue
        tn, to = transcript(r), transcript(o)
        cmp = {"text": [(s, f, x) for _t, s, f, x in tn["events"]] == [(s, f, x) for _t, s, f, x in to["events"]],
               "stable": [x[3] for x in tn.get("ext") or []] == [x[3] for x in to.get("ext") or []],
               "raw": [tuple(x[1:]) for x in tn.get("raw") or []] == [tuple(x[1:]) for x in to.get("raw") or []],
               "end_reasons": [x[:2] for x in tn.get("end_reasons") or []] == [x[:2] for x in to.get("end_reasons") or []],
               "punct_params": r.get("punct_params") == o.get("punct_params")}
        ok = all(cmp.values())
        n += 1
        bad += not ok
        print(f"  {'ok  ' if ok else 'FAIL'} {r['engine']} {'+'.join(r['items'])}{' (--raw-ts)' if r.get('raw_ts') else ''}: "
              + ", ".join(f"{k} {'identical' if v else 'DIFFERS'}" for k, v in cmp.items())
              + f"  (new {r['run_id'][:15]}, old {o['run_id'][:15]}, {len(tn['events'])} updates)")
    print(f"regress: {bad} difference(s) in {n} row pair(s)")
    sys.exit(1 if bad or not n else 0)


# ------------------------------------------------------------------ tslag
def ts_lags(raw, raw_ts, ref_words, ref_spans):
    """Token-timestamp lags of one row (README.md "Music gate": where a word's
    evidence window sits). raw: [(t, seg, a_s, text, end)], raw_ts parallel
    (per word [t0, t1] or None). Returns lists (s):
      first  first-token time minus the reference word's start (EQUAL pairs)
      last   last-token time minus the reference word's end (EQUAL pairs)
      appear the word's first appearance (first raw line of its segment holding
             it) minus its first-token time, per raw word with a span
    plus counts of words with and without spans."""
    first_a = {}
    hyp, spans = [], []
    out = {"first": [], "last": [], "appear": [], "words": 0, "no_span": 0}
    for k, (_t, seg, a_s, txt, end) in enumerate(raw):
        ws = txt.split()
        for j in range(len(ws)):
            first_a.setdefault((seg, j), a_s)
        if not end:
            continue
        ts = raw_ts[k] if raw_ts and k < len(raw_ts) else None
        for j, tok in enumerate(ws):
            sp = ts[j] if ts and j < len(ts) else None
            out["words"] += 1
            if sp:
                out["appear"].append(round(first_a[(seg, j)] - sp[0], 3))
            else:
                out["no_span"] += 1
            for w in metrics.norm_words(tok):
                hyp.append(w)
                spans.append(sp)
    _S, _D, _I, ops = metrics.align_ops(ref_words, hyp)
    for op, r, h in ops:
        if op == "=" and spans[h]:
            out["first"].append(round(spans[h][0] - ref_spans[r][0], 3))
            out["last"].append(round(spans[h][1] - ref_spans[r][1], 3))
    return out


def lag_summary(xs):
    return {"n": len(xs), "p50": metrics.pct(xs, .5), "p95": metrics.pct(xs, .95)} if xs else {"n": 0}


def cmd_tslag(a):
    """The token-timestamp lags behind PRE, POST and FALLBACK_LAG, measured from
    real-time speech rows with token spans (--raw-ts control, or gated rows)."""
    items = {i["id"]: i for i in run.load_corpus(a.corpus, [])}
    per, pool = [], {"first": [], "last": [], "appear": []}
    for r in rows_of(a.jsonl, lambda r: r["kind"] == "speech" and r.get("loops", 1) == 1):
        tj = transcript(r)
        if not tj.get("raw_ts"):
            print(f"  skip {r['run_id']}: no token spans (not run with --raw-ts)")
            continue
        if r["items"][0] not in items:
            sys.exit(f"gate_replay: {r['items'][0]} is not in {a.corpus} (pass --corpus)")
        ref, words, _e = run.load_ref(items[r["items"][0]])
        x = ts_lags([tuple(e) for e in tj["raw"]], tj["raw_ts"], words, run.ref_word_spans(ref))
        for k in pool:
            pool[k] += x[k]
        per.append({"run_id": r["run_id"], "item": r["items"][0], "words": x["words"], "no_span": x["no_span"],
                    **{k: lag_summary(x[k]) for k in pool}})
    if not per:
        sys.exit("gate_replay: tslag found no speech rows with token spans")
    lab = "[M, dev host, OFFLINE from real-time rows, unverified refs; corpus-gate speech items are SYNTHETIC mixes]"
    print(f"Token-timestamp lags {lab} (s; first/last = token time minus reference word start/end on EQUAL pairs, "
          f"appear = first appearance minus first-token time)\n")
    print("| run | item | words | no span | first p50 / p95 | last p50 / p95 | appear p50 / p95 |\n|---|---|---|---|---|---|---|")
    for p in per + [{"run_id": "POOLED", "item": "-", "words": sum(q["words"] for q in per),
                     "no_span": sum(q["no_span"] for q in per), **{k: lag_summary(v) for k, v in pool.items()}}]:
        print(f"| {p['run_id'][:15]} | {p['item']} | {p['words']} | {p['no_span']} | " +
              " | ".join(f"{p[k].get('p50')} / {p[k].get('p95')}" for k in ("first", "last", "appear")) + " |")
    print(f"\nIn use: PRE {eg.DEFAULTS['vad']['PRE']} s, POST {eg.DEFAULTS['vad']['POST']} s, FALLBACK_LAG "
          f"{eg.FALLBACK_LAG} s, attribution window [ref start - {run.ATTR_PRE_S}, ref end + {run.ATTR_POST_S}] s.")
    os.makedirs(a.out, exist_ok=True)
    op = os.path.join(a.out, f"tslag-{time.strftime('%Y%m%dT%H%M%S')}.json")
    json.dump({"label": lab, "inputs": a.jsonl, "runs": per, "pooled": {k: lag_summary(v) for k, v in pool.items()}},
              open(op, "w"), indent=1)
    print(f"-> {op}")


# ------------------------------------------------------------------ gates on real-time rows
def cmd_gates(a):
    """The decision rule (README.md 'Music gate: procedure') on rescored real-time rows."""
    corpus_items = run.load_corpus(a.corpus, [])
    corpus_ids = {i["id"] for i in corpus_items}
    _ids_a, ids_b = split_ids(corpus_items)
    ctrl_rows = rows_of(a.control, lambda r: not r.get("gate_kind") and r["engine"] == PRIMARY)
    gated = rows_of(a.gated, lambda r: bool(r.get("gate_kind")))
    verified = {}
    for vp in a.verify or []:
        for x in json.load(open(vp))["runs"]:
            verified[x["run_id"]] = x["ok"]
    groups = {}
    for r in gated:
        groups.setdefault((r["engine"], eg.opts_str(r["gate_params"])), []).append(r)
    ctrl = {k: aggregate(ctrl_rows, ids) for k, ids in (("all", None), ("B", ids_b))}
    ctrl_flags = sorted({f for r in ctrl_rows for f in r["flags"]} & G0_BLOCKING)
    ctrl_missing = sorted(corpus_ids - {r["items"][0] for r in ctrl_rows})
    out = ["", "### Gate decision rule on the real-time rows", "",
           "[M, dev host, unverified refs; speech items are SYNTHETIC mixes]. Bars proposed by engineering; the owner may "
           "change them (README.md 'Music gate: procedure'). G1 counts reference words lost to a hold (held equal and "
           "substitution partners, time-checked); held insertions inside the speech span are shown beside it. G1 is judged "
           "on all items and on split B. Split B is held out from the pre-screen RANKING only, not from the gate's design: "
           "the defaults and the grid (ST, the tagger windows, PRE) were informed by dev-host scores on the same three "
           "speech clips, gb1_60 included, so split-B figures are optimistic too, and all-item figures more so (the "
           "configurations were chosen on split A of this same corpus). G3's gate CPU is the child's main-thread CPU in "
           "the gate (gate_cpu_s, thread_time) per audio-second; the pre-screen applied the same bar to the offline "
           "scorer's process CPU.", "",
           f"Control (ungated, {PRIMARY}): {len(ctrl_rows)} rows; false words / 10 min on non-speech "
           f"{(ctrl['all']['nonspeech'] or {}).get('f10')} (lyrics apart: {(ctrl['all']['lyrics'] or {}).get('shown')} words); "
           f"display-stable p95 {ctrl['all']['disp_p50_p95'][1] if ctrl['all']['disp_p50_p95'] else '-'} s; "
           f"blocking flags {ctrl_flags or 'none'}; missing items {ctrl_missing or 'none'}.", "",
           "| configuration | G0 integrity | G1 safety (all) | G1 (split B) | G2 benefit | criterion 5 | lyrics words (ctrl → gate) | "
           "G3 added display-stable p95 s | G3 gate core-s/audio-s | ref words lost to a hold (all levels) | "
           "held insertions speech / pad | decisions |",
           "|" + "---|" * 12]
    cands = []
    for (eng, opts), rs in groups.items():
        fig = aggregate(rs)
        figb = aggregate(rs, ids_b)
        missing = sorted(corpus_ids - {r["items"][0] for r in rs})
        flags = sorted({f for r in rs for f in r["flags"]} & G0_BLOCKING)
        unver = [r["run_id"] for r in rs if not verified.get(r["run_id"])]
        g0 = not missing and not flags and not ctrl_flags and not ctrl_missing and not unver and \
            all(r.get("declared_revises") is False and not (r.get("engine_stats") or {}).get("prefix_violation")
                and not r.get("gate_order_violation") for r in rs)
        g0d = "✓" if g0 else "✗ " + "; ".join(x for x in (f"missing {missing}" if missing else "",
                                                           f"flags {flags}" if flags else "",
                                                           f"not verified {len(unver)}" if unver else "",
                                                           "control flagged/incomplete" if ctrl_flags or ctrl_missing else "") if x)
        ok1, d1 = g1(fig)
        ok1b, d1b = g1(figb)
        v2, d2, c5 = g2(fig, ctrl["all"])
        ok3, added = g3(fig, ctrl["all"], fig["gate_cpu"])
        ly_c = (ctrl["all"].get("lyrics") or {}).get("shown")
        ly_g = (fig.get("lyrics") or {}).get("shown")
        out.append(f"| {eng.split('+')[-1]} {opts} | {g0d} | {'✓' if ok1 else '✗'} {d1} | {'✓' if ok1b else '✗'} {d1b} | "
                   f"{v2}: {d2} | {'pass' if c5 else 'FAIL'} | {ly_c} → {ly_g} | {added} | {fig['gate_cpu']} | "
                   f"{held_total(fig)} | {(fig.get('speech_all') or {}).get('held_ins_speech')} / "
                   f"{(fig.get('speech_all') or {}).get('held_ins_pad')} | "
                   f"{' '.join(f'{c}:{n}' for c, n in sorted(fig['codes'].items()))} |")
        if g0 and ok1 and ok1b and ok3 and v2 in ("pass", "unmeasured"):
            cands.append((held_total(fig) or 0, fig["gate_cpu"] or 9.0, f"{eng} --gate-opts {opts}", v2, added))
    out.append("")
    cands.sort()
    g2_unmeasured = (ctrl["all"].get("nonspeech") or {}).get("f10") is not None and ctrl["all"]["nonspeech"]["f10"] <= F10_BAR
    if cands:
        held, cpu, name, v2, added = cands[0]
        if v2 == "unmeasured":
            out.append(f"- **Outcome (b):** the ungated transducer already meets criterion 5 on this material "
                       f"({ctrl['all']['nonspeech']['f10']} false words / 10 min), so the gate's benefit is UNMEASURED here. "
                       f"{name} passes G0, G1 and G3 (reference words lost to a hold {held}, added display-stable p95 {added} s, gate "
                       f"{cpu} core-s per audio-s): it is the configuration a gate would use. Whether to keep a gate rests on "
                       f"material this corpus lacks (film score at film levels, songs, effects beds) and is the owner's call.")
        else:
            out.append(f"- **Outcome (a):** recommend {name}: passes G0–G3, reference words lost to a hold {held}, added "
                       f"display-stable p95 {added} s, gate {cpu} core-s per audio-s.")
    else:
        out.append("- **Outcome (c):** no gate configuration passed G0, G1, G2 and G3"
                   + (" (G2 unmeasured: the ungated control already meets criterion 5 here)" if g2_unmeasured else "")
                   + ". Run ungated; criterion 5 is judged on the ungated transducer; the failing gates are in the table.")
    print("\n".join(out))


# ------------------------------------------------------------------ selfcheck
def cmd_selfcheck(a):
    fails = []

    def check(cond, msg):
        print(("ok   " if cond else "FAIL ") + msg)
        if not cond:
            fails.append(msg)
    # 1. the grid parses, every configuration is a runnable run.py preset + opts
    cfgs = grid_cfgs()
    check(len(cfgs) == len(GRID) and len({c["label"] for c in cfgs}) == len(cfgs), f"grid: {len(cfgs)} distinct configurations")
    check(all(c["params"].get("SV", 0.5) in eg.BANK for c in cfgs), "grid: every SV is on the scores' VAD bank")
    # 1b. the split on corpus-gate's real item ids (speech mixes go by their clip)
    if os.path.exists(CORPUS):
        gi = run.load_corpus(CORPUS, [])
        ia, ib = split_ids(gi)
        sa = sum(1 for i in gi if i["id"] in ia and i["kind"] == "speech")
        sb = sum(1 for i in gi if i["id"] in ib and i["kind"] == "speech")
        bad = split_problems(gi)
        check(not bad and (sa, len(ia) - sa, sb, len(ib) - sb) == (10, 7, 5, 9),
              f"corpus-gate split: A {sa} speech + {len(ia) - sa} other, B {sb} speech + {len(ib) - sb} other "
              f"(want 10+7, 5+9){'; ' + '; '.join(bad) if bad else ''}")
    else:
        print(f"skip: no {CORPUS} for the split check")
    # 2. live scorer (engines/gate_scorer.py, fed in 10 ms blocks) == tools/gate_scores.py on the same audio
    import gate_scores
    it = run.load_corpus(a.corpus, [a.item])[0]
    x = gate_scores.load_audio(it)[: int(a.seconds * SR)]
    md = os.path.join(CACHE, "models")
    vadp = gate_scorer.model_paths("silero-v6.2", md)[0]
    for m, arch, w in (("zipformer-small-at", "zipformer", 0.96), ("ced-tiny", "ced", 1.92)):
        tp, lp = gate_scorer.model_paths(m, md)
        p = eg.parse_opts("vad+tag", f"W={w},HOP=0.32,SV=0.5")
        sc = gate_scorer.Scorer("vad+tag", p, vadp, f"{arch}:{tp}", lp, 1)
        live = []
        for k in range(0, len(x), 160):
            live += sc.feed(x[k:k + 160])
        off_t, _ = gate_scores.score_tagger(gate_scores.Tagger(m), x, w, 0.32)
        off_tag = [("tag", eg.samples(t) - eg.samples(w), eg.samples(t)) +
                   gate_scorer.from_scores({f: off_t[f][i] for f in ("speech_family", "voice_other", "singing_family",
                                                                     "music_family", "other")}, 0)
                   for i, t in enumerate(off_t["t"])]
        check([u for u in live if u[0] == "tag"] == off_tag, f"{m} W={w}: live tagger units == gate_scores' "
              f"({len(off_tag)} windows, sp and ns to 1e-4)")
        if m == "zipformer-small-at":
            off_v, _ = gate_scores.score_vad(gate_scores.Vad("silero-v6.2"), x)
            bit = eg.BANK.index(0.5)
            off_vad = [("vad", eg.samples(t) - 576, eg.samples(t), (b >> bit) & 1, None) for t, b in zip(off_v["t"], off_v["bank"])]
            check([u for u in live if u[0] == "vad"] == off_vad, f"silero-v6.2 SV=0.5: live VAD bits == gate_scores' bank "
                  f"bit ({len(off_vad)} frames, {sum(u[3] for u in off_vad)} speech)")
    # 3. a gate replay over a saved transcript (raw lines only): deterministic, append-only, every word decided
    tps = sorted(glob.glob(os.path.join(SPIKE, "results", "freeze", "rt-adopted", "private", "*phase1-t2-jfk-*.transcript.json")))
    if tps:
        tj = json.load(open(tps[0]))
        lines = raw_lines(tj)
        total = lines[-1][0] + 160
        cfg = parse_cfg("gate-vad-zsat")
        p = cfg["params"]
        sc = gate_scorer.Scorer("vad+tag", p, vadp, "zipformer:" + gate_scorer.model_paths("zipformer-small-at", md)[0],
                                gate_scorer.model_paths("zipformer-small-at", md)[1], 1)
        pcm = run.read_wav16(run.load_corpus(os.path.join(CACHE, "corpus-devhost", "corpus.json"), ["jfk"])[0]["audio_path"])
        import numpy as np
        xs = np.frombuffer(pcm + b"\0" * 64000, dtype=np.int16).astype(np.float32) / 32768.0
        units = []
        for k in range(0, len(xs), 160):
            units += sc.feed(xs[k:k + 160])
        total = len(xs)
        r1 = drive_row(cfg, lines, units, total)
        r2 = drive_row(cfg, lines, list(units), total)
        check(r1[0] == r2[0] and r1[1] == r2[1], "replay over a saved jfk transcript is deterministic")
        check(all("?" not in rec["dec"] for rec in r1[0]) and r1[2].stats()["order_violation"] == 0,
              f"every word decided, gated text append-only ({sum(rec['n'] for rec in r1[0])} words, codes "
              f"{''.join(rec['dec'] for rec in r1[0])}; no token spans in that old run, so fallback placement)")
    else:
        print("skip: no saved adopted jfk transcript for the replay check")
    print(f"\nselfcheck: {len(fails)} failure(s)")
    sys.exit(1 if fails else 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--corpus", default=CORPUS)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--cpu", type=int, default=7, help="pin this process to one CPU outside 2-5 (default 7)")
    ap.add_argument("--force", action="store_true", help="run even while a harness/run.py stage is running")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("grid", "config"):
        s = sub.add_parser(name)
        s.add_argument("--control", nargs="+", required=True, help="the ungated control's results-*.jsonl (with --raw-ts)")
        s.add_argument("--scores", required=True, help="tools/gate_scores.py output dir (gate-<stamp>) on the same corpus")
        s.add_argument("--no-punct", action="store_true", help="skip the punctuation re-drive (no added-p95 estimate)")
        if name == "config":
            s.add_argument("spec", nargs="+", help="PRESET[:OPTS], e.g. gate-vad:SV=0.3")
    v = sub.add_parser("verify")
    v.add_argument("jsonl", nargs="+")
    v.add_argument("--no-punct", action="store_true")
    g = sub.add_parser("regress")
    g.add_argument("jsonl", nargs="+")
    g.add_argument("--against", nargs="+", required=True)
    tl = sub.add_parser("tslag")
    tl.add_argument("jsonl", nargs="+")
    gt = sub.add_parser("gates")
    gt.add_argument("control", nargs="+")
    gt.add_argument("--gated", nargs="+", required=True)
    gt.add_argument("--verify", nargs="*", default=[])
    c = sub.add_parser("selfcheck")
    c.add_argument("--item", default="jfk")
    c.add_argument("--seconds", type=float, default=6.0)
    a = ap.parse_args()
    if a.cmd == "selfcheck" and a.corpus == CORPUS:
        a.corpus = os.path.join(CACHE, "corpus-devhost", "corpus.json")
    if a.cmd not in ("regress", "gates", "tslag"):
        if a.cpu in run.cpuset("2-5"):
            sys.exit("gate_replay: --cpu must be outside 2-5 (the real-time stages' CPUs)")
        import gate_scores
        rt = gate_scores.realtime_running()
        if rt and not a.force:
            sys.exit(f"gate_replay: REFUSING: a real-time harness stage is running (pid {rt[0]})")
        os.sched_setaffinity(0, {a.cpu})
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
    if run.inside(a.out, run.REPO) and not run.inside(a.out, os.path.join(SPIKE, "results")):
        sys.exit(f"gate_replay: REFUSING --out {a.out}: inside the repository but not under results/")
    {"grid": cmd_grid, "config": cmd_config, "verify": cmd_verify, "regress": cmd_regress, "gates": cmd_gates,
     "selfcheck": cmd_selfcheck, "tslag": cmd_tslag}[a.cmd](a)


if __name__ == "__main__":
    main()

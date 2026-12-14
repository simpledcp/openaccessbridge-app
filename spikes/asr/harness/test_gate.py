"""Spike-local checks for the gate core (engines/event_gate.py), its harness
metrics (run.gate_metrics, metrics.align_ops) and the two evidence paths
(engines/gate_scorer.py live, tools/gate_scores.py offline).

  $PY -I harness/test_gate.py

Run by hand (and by ./gate.sh checks); NOT part of make check. Pure: no model,
no audio (the label CSV is read when present, to cross-check the label
families; skipped otherwise). Random streams are seeded.
"""
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SPIKE = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(SPIKE, "engines"))
sys.path.insert(0, os.path.join(SPIKE, "tools"))
import event_gate as eg  # noqa: E402
import gate_scorer  # noqa: E402
import metrics  # noqa: E402
import punct_policy as pp  # noqa: E402
import run  # noqa: E402

FAILS = []
SR = eg.SR


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({detail})" if detail else ""))
    if not cond:
        FAILS.append(name)


def S(t):
    return int(round(t * SR))


def vad_unit(k, bit):
    """VAD frame k as gate_scorer frames it (576 samples every 512)."""
    return ("vad", k * 512, k * 512 + 576, bit, None)


def opts_tests():
    p = eg.parse_opts("vad", "")
    check("vad defaults", p == {"SV": 0.5, "PRE": 0.6, "POST": 0.0, "D": 1.0}, str(p))
    p = eg.parse_opts("vad+tag", "ST=0.3,D=0.8,SING=1")
    check("vad+tag override", p["ST"] == 0.3 and p["D"] == 0.8 and p["SING"] == 1 and p["SV"] == 0.5)
    check("later key wins (preset then command line)", eg.parse_opts("vad", "SV=0.5,SV=0.3")["SV"] == 0.3)
    for kind, bad in (("vad", "ST=0.2"), ("vad", "N=0.3"), ("vad", "SV=0.33"), ("tag", "SING=2"), ("tag", "W=0.1"),
                      ("tag", "HOP=2,W=1"), ("vad", "D=0"), ("nope", "")):
        try:
            eg.parse_opts(kind, bad)
            ok = False
        except ValueError:
            ok = True
        check(f"refused: {kind} {bad}", ok)
    s = eg.opts_str(eg.parse_opts("vad+tag", ""))
    check("opts_str round-trips", eg.parse_opts("vad+tag", s) == eg.parse_opts("vad+tag", ""), s)


def tokens_tests():
    w, sp = eg.group_tokens([" AND", " FE", "LL", "OW", " A", "M"], [0.72, 1.64, 1.8, 1.92, 2.04, 2.24], 5.76)
    check("group_tokens: words and absolute spans", w == ["AND", "FELLOW", "AM"] and sp == [[6.48, 6.48], [7.4, 7.68], [7.8, 8.0]],
          f"{w} {sp}")
    w, _ = eg.group_tokens(["▁", "HI", " THERE"], [0.0, 0.04, 0.3], 0.0)
    check("group_tokens: a bare word-start token", w == ["HI", "THERE"], str(w))


def gate(kind="vad", opts="", **kw):
    return eg.Gate(kind, eg.parse_opts(kind, opts), **kw)


def decision_tests():
    # a word in music: VAD says no speech over its window -> held as soon as the window is complete
    # (and the word is closed: here a later word exists; see tail_tests for the open tail word)
    g = gate("vad", "PRE=0.6,POST=0,D=1")
    g.update(["THE", "END"], [[2.0, 2.0], [2.3, 2.3]], S(2.4))
    for k in range(int(S(2.0) / 512) + 2):
        g.add_unit(*vad_unit(k, 0))
    g.tick(S(2.4))
    check("vad: complete low speech evidence -> H", g.w[0][4] == "H" and g.gated() == [], str(g.w[0]))
    # the same word, one frame in its window says speech -> S, whatever else
    g = gate("vad", "PRE=0.6,POST=0,D=1")
    g.update(["THE"], [[2.0, 2.0]], S(2.4))
    for k in range(int(S(2.0) / 512) + 2):
        g.add_unit(*vad_unit(k, 1 if k == int(S(1.7) / 512) else 0))
    g.tick(S(2.4))
    check("vad: one speech frame in the window -> S", g.w[0][4] == "S" and g.gated() == ["THE"])
    # speech outside the window (before t0 - PRE) does not count
    g = gate("vad", "PRE=0.2,POST=0,D=1")
    g.update(["THE", "END"], [[2.0, 2.0], [2.3, 2.3]], S(2.4))
    for k in range(int(S(2.0) / 512) + 2):
        g.add_unit(*vad_unit(k, 1 if k * 512 + 576 <= S(1.7) else 0))
    g.tick(S(2.4))
    check("vad: speech before the window does not show the word", g.w[0][4] == "H")

    # fail open at the deadline, not before: no evidence arrives at all
    g = gate("vad", "D=0.5")
    g.update(["HM"], [[1.0, 1.0]], S(1.4))
    g.tick(S(1.4) + S(0.5) - 160)
    early = g.w[0][4]
    g.tick(S(1.4) + S(0.5))
    check("deadline: undecided until a_first + D, then F (shown)", early is None and g.w[0][4] == "F" and g.gated() == ["HM"],
          f"{early} {g.w[0][4]}")

    # order: a pending word blocks a later decided one
    g = gate("vad", "D=1")
    g.update(["A", "B"], [[3.0, 3.0], [1.0, 1.0]], S(3.4))
    for k in range(int(S(1.2) / 512)):
        g.add_unit(*vad_unit(k, 1))                 # covers B's window only; A's not complete
    g.tick(S(3.4))
    blocked = (g.w[0][4], g.w[1][4], g.gated())
    g.tick(S(4.4))                                  # A fails open at its deadline
    check("order: B decided S but blocked behind undecided A; released together",
          blocked == (None, "S", []) and g.gated() == ["A", "B"] and g.w[1][6] == S(4.4), f"{blocked} {g.gated()}")

    # finality: a held word stays held when speech evidence arrives later
    g = gate("vad", "PRE=0,POST=0,D=1")
    g.update(["X", "Y"], [[1.0, 1.0], [1.3, 1.3]], S(1.4))
    for k in range(int(S(1.0) / 512) + 2):
        g.add_unit(*vad_unit(k, 0))
    g.tick(S(1.4))
    first = g.w[0][4]
    k0 = int(S(1.0) / 512) + 2
    for k in range(k0, k0 + 50):
        g.add_unit(*vad_unit(k, 1))
    g.tick(S(3.0))
    check("finality: H stays H", first == "H" and g.w[0][4] == "H" and "X" not in g.gated())

    # vad+tag: held only if BOTH missed it
    def vt(vbit, tsp, tns=0.9):
        g = gate("vad+tag", "ST=0.2,N=0,W=0.96,HOP=0.32,D=2")
        g.update(["W", "Z"], [[3.0, 3.0], [3.3, 3.3]], S(3.4))
        for k in range(int(S(5.0) / 512)):
            g.add_unit(*vad_unit(k, vbit))
        for k in range(3, 16):
            g.add_unit("tag", k * 5120 - 15360, k * 5120, tsp, tns)
        g.tick(S(5.0))
        return g.w[0][4]
    check("vad+tag: both low -> H; either high -> S", (vt(0, 0.05), vt(1, 0.05), vt(0, 0.6), vt(1, 0.6)) == ("H", "S", "S", "S"),
          str((vt(0, 0.05), vt(1, 0.05), vt(0, 0.6), vt(1, 0.6))))
    # a source with no covering unit abstains -> N (shown): the tagger's first W seconds
    # (W=1.0, HOP=0.32: the first window is [0.28, 1.28) s, so a word ending at 0.2 s is never covered)
    g = gate("vad+tag", "ST=0.2,W=1.0,HOP=0.32,PRE=0,POST=0,D=2")
    g.update(["EARLY"], [[0.2, 0.2]], S(0.6))
    for k in range(int(S(1.5) / 512)):
        g.add_unit(*vad_unit(k, 0))
    g.tick(S(0.6))
    check("a word before the tagger's first window: N (shown, no evidence)", g.w[0][4] == "N", str(g.w[0]))
    # N > 0: low speech but no non-speech evidence -> U (shown)
    g = gate("tag", "ST=0.2,N=0.5,W=0.96,HOP=0.32,D=2")
    g.update(["W", "Z"], [[3.0, 3.0], [3.3, 3.3]], S(3.4))
    for k in range(3, 16):
        g.add_unit("tag", k * 5120 - 15360, k * 5120, 0.05, 0.3)
    g.tick(S(5.0))
    u = g.w[0][4]
    g = gate("tag", "ST=0.2,N=0.5,W=0.96,HOP=0.32,D=2")
    g.update(["W", "Z"], [[3.0, 3.0], [3.3, 3.3]], S(3.4))
    for k in range(3, 16):
        g.add_unit("tag", k * 5120 - 15360, k * 5120, 0.05, 0.8)
    g.tick(S(5.0))
    check("N>0: hold needs non-speech evidence too (U without it, H with it)", (u, g.w[0][4]) == ("U", "H"), f"{u} {g.w[0][4]}")
    # segment end: undecided words shown (E), the record returned, the gate cleared
    g = gate("vad", "D=5")
    g.update(["A", "B"], [[9.0, 9.0], [9.3, 9.3]], S(9.5))
    rec = g.end(S(9.5))
    check("end: undecided -> E (shown), record, reset", rec["dec"] == "EE" and rec["held"] == [] and g.w == [] and
          rec["rel"] == [S(9.5)] * 2, str(rec))
    # tail growth of a shown word passes through; no order violation
    g = gate("vad", "D=1")
    g.update(["AM"], [[1.0, 1.0]], S(1.4))
    for k in range(int(S(1.4) / 512)):
        g.add_unit(*vad_unit(k, 1))
    g.tick(S(1.4))
    a1 = g.gated()
    g.update(["AMERICAN"], [[1.0, 1.2]], S(1.6))
    g.tick(S(1.6))
    check("a shown tail word may still grow (AM -> AMERICAN)", a1 == ["AM"] and g.gated() == ["AMERICAN"] and
          g.stats()["order_violation"] == 0)
    # fallback placement without spans
    g = gate("vad", "PRE=0,POST=0")
    g.update(["Q"], None, S(2.0))
    check("no token spans: placed at a_first - FALLBACK_LAG", g.w[0][2] == S(2.0) - S(eg.FALLBACK_LAG) == g.w[0][3])


def tail_tests():
    """The open tail word may still grow, so it is never held before it is
    closed (a later word exists, or the segment ends); showing it is always allowed."""
    def vad_drive(g, lines, speech_from, until):
        us = [vad_unit(k, 1 if k * 512 >= S(speech_from) else 0) for k in range(S(until) // 512)]
        return list(eg.drive(g, lines, us, S(until)))
    # the review's case: 'A' (5.0) appears at 5.3 s over no-speech evidence for [4.4, 5.0], then grows to
    # AMERICAN (5.0-5.5) at 5.8 s; the VAD says speech from 5.1 s, so the grown word's own audio is speech
    g = gate("vad", "SV=0.5")
    vad_drive(g, [(S(5.3), ["A"], [[5.0, 5.0]], False), (S(5.8), ["AMERICAN"], [[5.0, 5.5]], False)], 5.1, 7.0)
    check("open tail word grows over speech: not held on its first token's window (S)",
          g.w[0][0] == "AMERICAN" and g.w[0][4] == "S" and g.w[0][3] == S(5.5), str(g.w[0]))
    # open tail word, no speech anywhere: undecided while open, held at the segment end (before its deadline)
    g = gate("vad", "SV=0.5,D=1")
    ev = vad_drive(g, [(S(5.3), ["UH"], [[5.0, 5.0]], False), (S(6.0), ["UH"], [[5.0, 5.0]], True)], 99.0, 6.2)
    pend = [x for e, a, x, _gl, _s in ev if e == "tick" and a == S(5.9)]
    rec = [x for e, _a, x, _gl, _s in ev if e == "end"][0]
    check("open tail word: undecided while open, H once its segment ends", pend == [[]] and rec["dec"] == "H" and
          rec["at"] == [S(6.0)], f"{pend} {rec}")
    # ... and shown at its deadline when the segment does not end in time (fail open)
    g = gate("vad", "SV=0.5,D=1")
    ev = vad_drive(g, [(S(5.3), ["UH"], [[5.0, 5.0]], False), (S(6.5), ["UH"], [[5.0, 5.0]], True)], 99.0, 6.7)
    rec = [x for e, _a, x, _gl, _s in ev if e == "end"][0]
    check("open tail word not closed by its deadline: F (shown)", rec["dec"] == "F" and rec["at"] == [S(6.3)], str(rec))
    # closed by a later word: held at once
    g = gate("vad", "SV=0.5,D=1")
    vad_drive(g, [(S(5.3), ["UH"], [[5.0, 5.0]], False), (S(5.5), ["UH", "OH"], [[5.0, 5.0], [5.3, 5.3]], False)],
              99.0, 6.2)
    check("closed by a later word: H when that word appears", g.w[0][4] == "H" and g.w[0][5] == S(5.5), str(g.w[0]))


def preset_tests():
    """The +gate-vad preset is exactly the configuration measured in real time
    (BASELINE.md "Music gate", "Deadline 1.6 s"), with no --gate-opts; the
    module DEFAULTS and the pre-registered grid keep their own values."""
    import argparse
    import gate_replay
    name = "zipformer-en-int8+punct-phase1+gate-vad"
    kind, p = run.gate_config(name, argparse.Namespace(gate_opts=None))
    check("+gate-vad preset default == the measured configuration SV=0.5,PRE=0.6,POST=0.3,D=1.6",
          kind == "vad" and p == {"SV": 0.5, "PRE": 0.6, "POST": 0.3, "D": 1.6}, f"{kind} {p}")
    check("event_gate vad DEFAULTS unchanged (POST=0, D=1)", eg.DEFAULTS["vad"] == {"SV": 0.5, "PRE": 0.6, "POST": 0.0, "D": 1.0},
          str(eg.DEFAULTS["vad"]))
    # the 7 gate-vad grid rows keep the parameters they were pre-registered with (README.md "Music gate: procedure")
    want = [{"SV": 0.3, "PRE": 0.6, "POST": 0.0, "D": 1.0}, {"SV": 0.5, "PRE": 0.6, "POST": 0.0, "D": 1.0},
            {"SV": 0.7, "PRE": 0.6, "POST": 0.0, "D": 1.0}, {"SV": 0.5, "PRE": 0.3, "POST": 0.0, "D": 1.0},
            {"SV": 0.5, "PRE": 0.9, "POST": 0.0, "D": 1.0}, {"SV": 0.5, "PRE": 0.6, "POST": 0.3, "D": 1.0},
            {"SV": 0.5, "PRE": 0.6, "POST": 0.0, "D": 0.6}]
    got = [c["params"] for c in gate_replay.grid_cfgs() if c["kind"] == "vad"]
    check("grid: the gate-vad rows keep their pre-registered parameters (not the preset's new defaults)", got == want, str(got))
    cfgs = gate_replay.grid_cfgs()
    check("grid: 21 distinct configurations", len(cfgs) == 21 and len({c["label"] for c in cfgs}) == 21)


def deadline_tests():
    """Why D=1.6 (post hoc): an isolated word in music can be held only once
    closed, and with nothing after it only the endpoint closes it (rule 2:
    >= 1.2 s of trailing silence after decoded text, as the recogniser counts
    it). corpus-gate's one false word ('HERE', music-saxlead): tokens 1.28-1.40
    s, first appearance 1.75 s, segment end 3.03 s (1.63 s after its last
    token). At D=1 its deadline (2.75 s) comes first: F. At D=1.6 (3.35 s) the
    endpoint comes first: H."""
    def run_word(opts, end_after):
        g = gate("vad", opts)
        last = 1.40
        a_end = 160 * -(-S(last + end_after) // 160)
        us = [vad_unit(k, 0) for k in range((a_end + S(0.5)) // 512)]
        lines = [(S(1.75), ["HERE"], [[1.28, last]], False), (a_end, ["HERE"], [[1.28, last]], True)]
        ev = list(eg.drive(g, lines, us, a_end + S(0.5)))
        return [x for e, _a, x, _gl, _s in ev if e == "end"][0]
    d16 = run.GATE_PRESETS["zipformer-en-int8+punct-phase1+gate-vad"][2]
    r16, r10 = run_word(d16, 1.63), run_word("SV=0.5,PRE=0.6,POST=0.3,D=1", 1.63)
    check("isolated word in no-speech, endpoint 1.63 s after its last token: H at D=1.6 (preset), F at D=1",
          r16["dec"] == "H" and r16["held"] == [[0, "HERE"]] and r10["dec"] == "F" and r10["at"] == [S(2.75)], f"{r16} {r10}")
    # the endpoint at exactly rule 2's 1.2 s: held at both deadlines; and D=1.6 still fails open when the
    # endpoint comes after it (the deadline is a bound, not removed)
    r12a, r12b = run_word(d16, 1.2), run_word("SV=0.5,PRE=0.6,POST=0.3,D=1", 1.2)
    late = run_word(d16, 2.0)
    check("endpoint at 1.2 s: H at D=1 and D=1.6; endpoint after D=1.6's deadline: F at 3.35 s",
          r12a["dec"] == r12b["dec"] == "H" and late["dec"] == "F" and late["at"] == [S(3.35)], f"{r12a} {r12b} {late}")


def reach_tests():
    """Every run.py gate preset and every pre-screen grid row can hold a
    one-token word in music at a realistic appearance lag (0.19-0.47 s after
    its token, README "Music gate"), at every phase of the tagger hop and VAD
    frame grid: a configuration whose deadline comes before its evidence can
    complete would measure a gate that never holds (the review's W=1.92 case)."""
    import gate_replay
    cfgs = [gate_replay.parse_cfg(n) for n in run.GATE_PRESETS] + gate_replay.grid_cfgs()
    bad = []
    for cfg in cfgs:
        miss = 0
        for k in range(32):
            t0 = 5.0 + 0.01 * k
            for lag in (0.19, 0.3, 0.47):
                g = eg.Gate(cfg["kind"], cfg["params"])
                a1 = 160 * -(-S(t0 + lag) // 160)
                total = a1 + S(3.0)
                us = []
                for name, src in g.src.items():
                    e = src.first_end
                    while e <= total:
                        us.append((name, e - src.win, e, 0, None) if name == "vad" else (name, e - src.win, e, 0.0, 0.9))
                        e += src.hop
                # closed at once by a following word (the gate's own geometry, not the endpoint, is under test)
                for _x in eg.drive(g, [(a1, ["UM", "AH"], [[t0, t0], [t0 + 0.3, t0 + 0.3]], False)], us, total):
                    pass
                miss += g.w[0][4] != "H"
        if miss:
            bad.append(f"{cfg['label']}: {miss}/96 not H")
    check("every preset and grid row can hold a one-token word at lag 0.19-0.47 s, every grid phase", not bad,
          "; ".join(bad))


def rand_stream(rng, n_seg=5):
    """Raw lines [(a, words, spans, end)] like a greedy transducer's on the block
    grid, plus the total samples."""
    lines, a, t_audio = [], 160 * rng.randint(20, 60), 0.5
    for _ in range(n_seg):
        words, spans = [], []
        for _ in range(rng.randint(1, 12)):
            t_audio += rng.choice([0.1, 0.3, 0.6, 1.5, 3.0])
            full = rng.choice(["THE", "A", "FELLOW", "AMERICANS", "ASK", "OH"])
            for cut in sorted({rng.randint(1, len(full)), len(full)}):
                a = max(a + 160 * rng.randint(1, 40), 160 * ((S(t_audio) + 6400) // 160))
                cur = [list(s) for s in spans] + [[round(t_audio, 3), round(t_audio + 0.04 * cut, 3)]]
                lines.append((a, words + [full[:cut]], cur, False))
            words.append(full)
            spans.append([round(t_audio, 3), round(t_audio + 0.04 * len(full), 3)])
        a += 160 * rng.randint(100, 200)
        lines.append((a, list(words), [list(s) for s in spans], True))
        a += 160 * rng.randint(1, 50)
    return lines, a + 160 * 200 + 37


def rand_units(rng, total, kind, speechy):
    """Random evidence; speechy(t_s) -> True forces sp high, else random. ns random (music anywhere)."""
    us = []
    if "vad" in eg.SOURCES[kind]:
        k = 0
        while k * 512 + 576 <= total:
            t = (k * 512 + 576) / SR
            us.append(("vad", k * 512, k * 512 + 576, 1 if speechy(t) else rng.choice([0, 0, 0, 1]), None))
            k += 1
    if "tag" in eg.SOURCES[kind]:
        k = 3
        while k * 5120 <= total:
            t = k * 5120 / SR
            sp = rng.uniform(0.5, 1.0) if speechy(t) else rng.choice([0.0, 0.05, 0.1, 0.5, 0.9])
            us.append(("tag", k * 5120 - 15360, k * 5120, round(sp, 4), round(rng.uniform(0.6, 1.0), 4)))
            k += 1
    return us


def property_tests():
    rng = random.Random(4713)
    viol = never_held_bad = undecided = nonfinal = order_bad = 0
    n_held = n_words = 0
    for trial in range(120):
        kind = rng.choice(eg.KINDS)
        opts = rng.choice(["", "D=0.4", "PRE=0,POST=0.3", "N=0.5" if kind != "vad" else "SV=0.3"])
        p = eg.parse_opts(kind, opts)
        lines, total = rand_stream(rng)
        # (1) random evidence: append-only, every word decided once, decisions final
        g = eg.Gate(kind, p)
        hist = {}
        prev = []
        for ev, a, x, gl, _sg in eg.drive(g, lines, rand_units(rng, total, kind, lambda t: False), total):
            if ev == "tick":
                for j in x:
                    if j in hist:
                        nonfinal += 1
                    hist[j] = g.w[j][4]
                if len(gl) < len(prev) or any(gl[i] != prev[i] for i in range(len(prev) - 1)):
                    order_bad += 1
                prev = gl
            else:
                undecided += x["dec"].count("?")
                n_held += x["dec"].count("H")
                n_words += x["n"]
                hist, prev = {}, []
        viol += g.stats()["order_violation"]
        # (2) speech everywhere (high speech evidence in every unit), music everywhere (ns high): nothing held
        g = eg.Gate(kind, p)
        for ev, _a, x, _gl, _sg in eg.drive(g, lines, rand_units(rng, total, kind, lambda t: True), total):
            if ev == "end":
                never_held_bad += x["dec"].count("H")
    check("random streams: gated text append-only (and the core's own self-check)", order_bad == 0 and viol == 0,
          f"order_bad={order_bad} self={viol}")
    check("random streams: every word decided exactly once, decisions final", undecided == 0 and nonfinal == 0,
          f"undecided={undecided} redecided={nonfinal}")
    check("random streams exercised holds", 0 < n_held < n_words, f"{n_held} held of {n_words}")
    check("speech-conditioned: high speech evidence everywhere + high music evidence -> nothing ever held",
          never_held_bad == 0, f"held={never_held_bad}")
    # determinism
    lines, total = rand_stream(random.Random(9))
    us = rand_units(random.Random(10), total, "vad+tag", lambda t: False)
    r1 = [x for ev, _a, x, _g, _sg in eg.drive(eg.Gate("vad+tag", eg.parse_opts("vad+tag", "")), lines, us, total) if ev == "end"]
    r2 = [x for ev, _a, x, _g, _sg in eg.drive(eg.Gate("vad+tag", eg.parse_opts("vad+tag", "")), lines, list(reversed(us)), total)
          if ev == "end"]
    check("drive is deterministic (unit order in the input does not matter)", r1 == r2)


def policy_chain_tests():
    """The gated text through the real freeze-append policy (fake model):
    append-only display, prefix_violation 0, and held words never reach it."""
    rng = random.Random(77)
    pv = tl_pv = 0

    def model(words):
        return [w + ("." if i == len(words) - 1 else "") for i, w in enumerate(words)]
    for _ in range(60):
        kind = rng.choice(eg.KINDS)
        lines, total = rand_stream(rng)
        g = eg.Gate(kind, eg.parse_opts(kind, ""))
        graw = []
        prev = []
        for ev, a, x, gl, _sg in eg.drive(g, lines, rand_units(rng, total, kind, lambda t: False), total):
            if ev == "tick" and gl != prev:
                graw.append((a / SR, " ".join(gl), False))
                prev = gl
            elif ev == "end":
                if gl:
                    graw.append((a / SR, " ".join(gl), True, "silence"))
                prev = []
        pol = pp.make("freeze-append", model, pp.parse_opts("freeze-append", "M=1,L=8,H=0.8,SEGCAP=1"))
        tl = metrics.Timeline()
        seg = 0
        for kd, a, ems, _i in pp.drive(pol, graw):
            for e in ems:
                tl.apply(a, seg, e["text"])
            if kd == "end":
                seg += 1
        pv += pol.stats()["prefix_violation"]
        tl_pv += tl.prefix_violations + tl.visible_rewrites
    check("gated text into freeze-append: prefix_violation 0, no visible rewrite", pv == 0 and tl_pv == 0,
          f"policy {pv} timeline {tl_pv}")
    # a held word never reaches the policy: an explicit case
    g = gate("vad", "PRE=0,POST=0,D=1")
    # (UM is the open tail word until the segment ends at 2.5 s, before its deadline at 3.0 s)
    lines = [(S(1.0), ["HELLO"], [[0.6, 0.6]], False), (S(2.0), ["HELLO", "UM"], [[0.6, 0.6], [1.6, 1.6]], False),
             (S(2.5), ["HELLO", "UM"], [[0.6, 0.6], [1.6, 1.6]], True)]
    us = [vad_unit(k, 1 if (k * 512 + 576) < S(1.0) else 0) for k in range(S(2.5) // 512)]
    outs = [(ev, x if ev == "end" else gl) for ev, _a, x, gl, _sg in eg.drive(g, lines, us, S(2.5) + 160)]
    ends = [x for ev, x in outs if ev == "end"]
    texts = {" ".join(gl) for ev, gl in outs if ev == "tick"}
    check("explicit: speech word shown, the non-speech word after it held and never in the gated text",
          ends and ends[0]["dec"] == "SH" and "HELLO UM" not in texts and "HELLO" in texts, f"{ends} {texts}")


def alignment_tests():
    rng = random.Random(5)
    ok = True
    for _ in range(300):
        ref = [rng.choice("abcde") for _ in range(rng.randint(0, 12))]
        hyp = [rng.choice("abcdef") for _ in range(rng.randint(0, 12))]
        s1, d1, i1, pairs = metrics.align(ref, hyp)
        s2, d2, i2, ops = metrics.align_ops(ref, hyp)
        ok &= (s1, d1, i1) == (s2, d2, i2) and [(r, h) for op, r, h in ops if op == "="] == pairs
        ok &= sum(1 for op, _r, _h in ops if op in "=sd") == len(ref) and sum(1 for op, _r, _h in ops if op in "=si") == len(hyp)
    check("align_ops: same path as align (counts, equal pairs), covers every word", ok)
    # held reference words
    raw = [(0.0, 0, 1.0, "THE CAT", False), (0.0, 0, 2.0, "THE CAT UH SAT", True), (0.0, 1, 5.0, "DOG", True)]
    gate_recs = [{"seg": 0, "dec": "SHHS"}, {"seg": 1, "dec": "H"}]
    m = run.gate_metrics(raw, gate_recs, ["the", "cat", "sat"], {"gate_kind": "vad", "gate_s": 1.0}, 10.0)
    check("held ref words: EQUAL partner held (cat); held insertions (uh, dog)",
          (m["gate_held_ref_words"], m["gate_held_sub_words"], m["gate_held_ins_words"], m["gate_held_words"]) == (1, 0, 2, 3)
          and abs(m["gate_held_ref_share"] - 1 / 3) < 1e-4 and m["raw_wer"] == round(2 / 3, 4), str(m))
    m = run.gate_metrics([(0.0, 0, 1.0, "THE HAT", True)], [{"seg": 0, "dec": "SH"}], ["the", "cat"],
                         {"gate_kind": "vad"}, 10.0)
    check("held word on a substitution counts as held_sub, not held_ref",
          (m["gate_held_ref_words"], m["gate_held_sub_words"]) == (0, 1), str(m))
    m = run.gate_metrics([(0.0, 0, 1.0, "IT'S 2", True)], [{"seg": 0, "dec": "HS"}], ["it's", "two"], {"gate_kind": "vad"}, 1.0)
    check("normalised like WER (a held token's every word is held)", m["gate_held_ref_words"] == 1 and m["raw_wer"] == 0.0, str(m))
    m = run.gate_metrics(raw, None, ["the", "cat", "sat"], {}, 10.0)
    check("ungated row: raw WER and engine words, no held figures", m["gate_held_words"] is None and
          "gate_held_ref_words" not in m and m["gate_engine_words"] == 5)
    # G1's numerator counts held substitutions too (reference words the patron lost)
    m = run.gate_metrics([(0.0, 0, 1.0, "THE HATS SAT", True)], [{"seg": 0, "dec": "SHH"}], ["the", "hat", "sat"],
                         {"gate_kind": "vad"}, 10.0, [[[0.4, 0.4], [0.8, 0.9], [1.2, 1.2]]],
                         [(0.0, 0.2), (0.4, 0.6), (0.8, 1.0)])
    check("lost reference words = held equal + held substitution partners",
          (m["gate_held_ref_words"], m["gate_held_sub_words"], m["gate_held_lost_words"]) == (1, 1, 2)
          and abs(m["gate_held_lost_share"] - 2 / 3) < 1e-4, str(m))
    # attribution by time: a pad copy of the last spoken word (align pairs the PAD copy with the reference word)
    ref, refsp = ["the", "end"], [(1.0, 1.2), (1.3, 1.6)]
    raw3 = [(0.0, 0, 6.0, "THE END END", True)]
    ts3 = [[[1.4, 1.4], [1.8, 1.8], [5.0, 5.0]]]
    st = {"gate_kind": "vad"}
    m = run.gate_metrics(raw3, [{"seg": 0, "dec": "SSH"}], ref, st, 10.0, ts3, refsp)
    check("time attribution: the held PAD copy is a pad insertion, not a lost reference word",
          (m["gate_held_lost_words"], m["gate_held_ins_pad_words"], m["gate_held_ins_speech_words"],
           m["gate_held_reattributed"]) == (0, 1, 0, 1), str(m))
    m = run.gate_metrics(raw3, [{"seg": 0, "dec": "SHS"}], ref, st, 10.0, ts3, refsp)
    check("time attribution: the held SPOKEN copy (pad copy shown) is a lost reference word, not an insertion",
          (m["gate_held_lost_words"], m["gate_held_ins_words"], m["gate_held_reattributed"]) == (1, 0, 1), str(m))
    m = run.gate_metrics([(0.0, 0, 6.0, "THE UH END", True)], [{"seg": 0, "dec": "SHS"}], ref, st, 10.0,
                         [[[1.4, 1.4], [1.6, 1.6], [1.8, 1.8]]], refsp)
    check("a held insertion inside the speech span is a speech-time insertion (cost), not a pad hold",
          (m["gate_held_ins_speech_words"], m["gate_held_ins_pad_words"]) == (1, 0), str(m))
    m = run.gate_metrics(raw3, [{"seg": 0, "dec": "SSH", "first": [24000, 30000, 88000]}], ref, st, 10.0, None, refsp)
    check("no token spans: a gate record's first appearance - FALLBACK_LAG places the word",
          (m["gate_held_lost_words"], m["gate_held_ins_pad_words"]) == (0, 1), str(m))
    # gate CPU is thread CPU (gate_cpu_s), wall time apart
    m = run.gate_metrics(raw, gate_recs, ["the", "cat", "sat"], {"gate_kind": "vad", "gate_s": 2.0, "gate_cpu_s": 1.0}, 10.0)
    check("gate core-s per audio-s from gate_cpu_s; wall s per audio-s from gate_s",
          (m["gate_core_s_per_audio_s"], m["gate_wall_s_per_audio_s"]) == (0.1, 0.2), str(m))
    m = run.gate_metrics(raw, gate_recs, ["the", "cat", "sat"], {"gate_kind": "vad", "gate_s": 2.0}, 10.0)
    check("a row without gate_cpu_s has no core-s figure (wall time is never passed off as CPU)",
          m["gate_core_s_per_audio_s"] is None and m["gate_wall_s_per_audio_s"] == 0.2, str(m))


def split_tests():
    """The pre-screen split on corpus-gate's real id scheme (speech mixes are
    '<clip>-clean', '<clip>-smrNN'; the review found split A empty of speech)."""
    import gate_replay
    lv = {"clean": "SMR clean, no music bed", "smr20": "SMR +20 dB", "smr10": "SMR +10 dB", "smr05": "SMR +5 dB",
          "smr00": "SMR 0 dB"}
    items = [{"id": f"{c}-{k}", "kind": "speech", "speech_clip": c, "category": f"speech over music, {v} (synthetic mix)"}
             for c in ("gb1_60", "jfk", "two_cities") for k, v in lv.items()]
    items += [{"id": i, "kind": "lyrics" if i.startswith("lyrics") else "nonspeech", "category": "x"} for i in
              ("crowd-applause", "crowd-applause-hall", "crowd-murmur", "fx-fireworks", "fx-helicopter", "fx-thunder",
               "fx-traffic", "music-action", "music-ambient", "music-orchestral", "music-piano", "music-saxlead",
               "music-strings", "lyrics-greensleeves", "lyrics-leash", "lyrics-rain1923")]
    a, b = gate_replay.split_ids(items)
    kinds = {i["id"]: i["kind"] for i in items}
    na = sum(kinds[i] == "speech" for i in a)
    nb = sum(kinds[i] == "speech" for i in b)
    check("split by clip: A = jfk + two_cities at every level + 7 others, B = gb1_60 at every level + 9 others",
          (na, len(a) - na, nb, len(b) - nb) == (10, 7, 5, 9) and not gate_replay.split_problems(items),
          f"{na}+{len(a) - na} / {nb}+{len(b) - nb} {gate_replay.split_problems(items)}")
    bare = [dict(i, speech_clip=None) for i in items]   # the old by-id test
    check("split_problems catches a split A without speech", bool(gate_replay.split_problems(bare)),
          str(gate_replay.split_problems(bare)))


def tslag_tests():
    import gate_replay
    raw = [(0.0, 0, 1.5, "HELLO", False), (0.0, 0, 2.0, "HELLO THERE", False), (0.0, 0, 3.5, "HELLO THERE", True)]
    ts = [[[1.1, 1.2]], [[1.1, 1.2], [1.6, 1.7]], [[1.1, 1.2], [1.6, 1.7]]]
    x = gate_replay.ts_lags(raw, ts, ["hello", "there"], [(0.7, 1.0), (1.2, 1.5)])
    check("tslag: first/last token minus reference start/end, appearance minus first token",
          x["first"] == [0.4, 0.4] and x["last"] == [0.2, 0.2] and x["appear"] == [0.4, 0.4] and x["words"] == 2, str(x))


def evidence_path_tests():
    """gate_scorer (live) and tools/gate_scores.py (offline) must give the gate the same numbers."""
    import gate_scores
    csv_path = os.path.join(gate_scores.MD, gate_scores.TAGGERS["zipformer-small-at"][1], "class_labels_indices.csv")
    if not os.path.exists(csv_path):
        print("skip label checks: no label CSV (./fetch.sh --gate)")
        return
    names = gate_scorer.read_labels(csv_path)
    a, b = gate_scorer.families(names), gate_scores.families(names)
    check("label families: gate_scorer == tools/gate_scores.py", all(a[k] == b[k] for k in a), str(sorted(a)))
    fam = dict(a, _excl=set().union(*(set(v) for v in a.values())))
    rng = random.Random(3)
    same = True
    for _ in range(200):
        p = [rng.random() ** 4 for _ in range(len(names))]
        rec = gate_scores.reduce_probs(p, b)
        cols = {k: gate_scores.r4(rec[k]) for k in gate_scores.FIELDS}
        cols["other"] = [[i, gate_scores.r4(v)] for i, v in rec["other"]]
        for sing in (0, 1):
            same &= gate_scorer.from_scores(cols, sing) == gate_scorer.reduce_tag(p, fam, sing)
    check("(sp, ns) from a gate_scores record == computed live, SING 0 and 1", same)
    check("gate_scores' VAD bank == event_gate.BANK (SV must be on it)", gate_scores.BANK == eg.BANK)


if __name__ == "__main__":
    opts_tests()
    tokens_tests()
    decision_tests()
    tail_tests()
    preset_tests()
    deadline_tests()
    reach_tests()
    property_tests()
    policy_chain_tests()
    alignment_tests()
    split_tests()
    tslag_tests()
    evidence_path_tests()
    print(f"\n{len(FAILS)} failure(s)" + (": " + ", ".join(FAILS) if FAILS else ""))
    sys.exit(1 if FAILS else 0)

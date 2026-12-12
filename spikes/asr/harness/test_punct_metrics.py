"""Spike-local checks for the punctuation-policy metrics and policies.

  $PY -I harness/test_punct_metrics.py

Run by hand; NOT part of make check (this directory is outside the Go module).
Pure: no model, no audio. The policies are driven with a deterministic fake
punctuation model, over random raw sequences shaped like a greedy transducer
(words appended, the tail word growing).
"""
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "engines"))
import metrics  # noqa: E402
import punct_policy as pp  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({detail})" if detail else ""))
    if not cond:
        FAILS.append(name)


REF = "And so, my fellow Americans, ask not what your country can do for you. Ask what you can do for your country.".split()


def q_tests():
    low = [metrics.norm_words(t)[0] for t in REF]
    q = metrics.punct_quality(low, REF)
    check("all-lower unpunctuated: STOP/COMMA/CAP F1 = 0", q["stop"]["f1"] == 0 and q["comma"]["f1"] == 0 and q["cap"]["f1"] == 0,
          f"{q['stop']['f1']} {q['comma']['f1']} {q['cap']['f1']}")
    caps = [w.upper() for w in low]
    q = metrics.punct_quality(caps, REF)
    share = sum(1 for t in REF if metrics._cap(t)) / sum(1 for t in REF if metrics._cap(t) is not None)
    check("ALL CAPS: CAP precision = reference capital share", abs(q["cap"]["p"] - share) < 1e-9,
          f"P {q['cap']['p']:.3f} share {share:.3f} F1 {q['cap']['f1']:.3f}")
    every = [w + "." for w in low]
    q = metrics.punct_quality(every, REF)
    check("mark on every word: STOP precision low, mark_ratio high", q["stop"]["p"] < 0.2 and q["mark_ratio"] > 3,
          f"P {q['stop']['p']:.2f} mark_ratio {q['mark_ratio']:.2f}")
    q = metrics.punct_quality(REF, REF)
    check("identity (every vs its own oracle): 1.0 everywhere",
          all(q[k]["f1"] == 1.0 for k in ("stop", "comma", "cap")) and q["mark_ratio"] == 1.0
          and q["case_accuracy"] == 1.0 and q["token_agreement"] == 1.0)
    sw = list(REF)
    sw[1] = "so."  # comma -> stop swap
    q = metrics.punct_quality(sw, REF)
    check("STOP/COMMA swap = FN of one class and FP of the other",
          q["comma"]["fn"] == 1 and q["stop"]["fp"] == 1 and q["stop"]["tp"] == 2)
    check("F1 None only when nothing to score", metrics.punct_quality(["a", "b"], ["a", "b"])["stop"]["f1"] is None)
    check("Mr. is not a STOP", metrics.boundary_class("Mr.") == "NONE" and metrics.boundary_class('end."') == "STOP")
    q = metrics.punct_quality(["so", "we", "go"], ["So", "we", "go"], ref_cap_skip={0})
    check("ref_cap_skip leaves a segment-first word out of CAP", q["cap"]["f1"] is None and q["cap_pairs"] == 2)
    m = metrics.merge_quality([metrics.punct_quality(REF[:14], REF[:14]), metrics.punct_quality(low[14:], REF[14:])])
    check("merge_quality sums counts", m["stop"]["tp"] == 1 and m["stop"]["fn"] == 1)


def timeline_tests():
    tl = metrics.Timeline()
    for t, x in enumerate(["and", "And so", "And so,", "and so, my"]):
        tl.apply(t, 0, x)
    check("prefix violations counted (as displayed)", tl.prefix_violations == 2, str(tl.prefix_violations))
    check("visible rewrites include the tail (and->And, And->and)", tl.visible_rewrites == 2 and tl.rev_display == 1,
          f"{tl.visible_rewrites} rev_display {tl.rev_display}")
    tl = metrics.Timeline()
    for t, x in enumerate(["AM", "AMERICAN", "AMERICANS", "AMERICANS word", "AMERICANS word,"]):
        tl.apply(t, 0, x)
    check("growth and appended marks are not rewrites", tl.visible_rewrites == 0 and tl.prefix_violations == 0)
    texts = [(0, 0, False, "a b c"), (1, 0, False, "a B c d"), (2, 0, False, "A b c d e")]
    ext = [(0, 0, False, 1), (1, 0, False, 2), (2, 0, False, 2)]
    check("stable_violations: token below an earlier stable count changed",
          metrics.stable_violations(ext, texts) == 2, str(metrics.stable_violations(ext, texts)))
    se = metrics.stable_events(ext, texts)
    check("stable_events cut to stable", [x[3] for x in se] == ["a", "a B", "A b"])


# ------------------------------------------------------------------ fake model
def fake_model(words):
    """Deterministic, context-sensitive: a stop after a word whose hash says so
    (unless it is the input's last word, which gets a stop), a comma
    sometimes; capitalise after a stop and at input start."""
    out, cap = [], True
    for i, w in enumerate(words):
        h = sum(map(ord, w)) + len(words) % 3 + (sum(map(ord, words[i + 1])) % 2 if i + 1 < len(words) else 0)
        mark = "." if (i == len(words) - 1 or h % 7 == 0) else ("," if h % 5 == 0 else "")
        out.append((w[:1].upper() + w[1:] if cap else w) + mark)
        cap = mark == "."
    return out


VOCAB = "the a fellow americans ask not what your country can do for you i'm we shall".split()


def fake_stream(rng, nseg=4):
    """[(a_s, raw, end)] shaped like the child's raw lines: a word appears as
    a prefix, then grows to the full word; segments end at an endpoint."""
    ev, a = [], 0.0
    for _ in range(nseg):
        words = []
        for _ in range(rng.randint(1, 25)):
            full = rng.choice(VOCAB).upper()
            for cut in sorted({rng.randint(1, len(full)), len(full)}):
                a += rng.choice([0.01, 0.05, 0.12, 0.3, 0.5, 0.9, 1.3])
                a = round(a * 100) / 100
                ev.append((a, " ".join(words + [full[:cut]]), False))
            words.append(full)
        a = round((a + 1.2) * 100) / 100
        ev.append((a, " ".join(words), True))
        a = round((a + 0.5) * 100) / 100
    return ev


def run_policy(mode, params, ev):
    pol = pp.make(mode, fake_model, params)
    texts, ext, seg = [], [], 0
    for kind, a, ems, _i in pp.drive(pol, ev):
        for e in ems:
            texts.append((a, seg, e["final"], e["text"]))
            ext.append((a, seg, e["final"], e["stable"]))
        if kind == "end":
            seg += 1
    return pol, texts, ext


def policy_tests():
    rng = random.Random(47)
    streams = [fake_stream(rng) for _ in range(60)]
    # end reasons from a separate generator, so the streams above are unchanged
    rr = random.Random(4747)
    streams = [[e + (rr.choice(["silence", "silence", "forced"]),) if e[2] else e for e in st] for st in streams]
    cfgs = [("freeze-append", {"M": m, "L": L, "H": h}) for m in (0, 1) for L in (0, 8) for h in (0.8, 0.96)] + \
           [("freeze-tail", {"M": m, "L": 12, "H": 0.8}) for m in (0, 1)] + \
           [("freeze-prov", {"K": k, "Tcap": 0.7, "Wn": wn}) for k in (1, 2, 3) for wn in ("whole", 4)] + \
           [("every", {}), ("endpoint", {})] + \
           [("freeze-append", {"M": m, "L": 8, "H": 0.8, "SEGCAP": 1, "CAPSLC": 1}) for m in (0, 1)] + \
           [("freeze-tail", {"M": 0, "L": 12, "H": 0.8, "SEGCAP": 1, "CAPSLC": 1}),
            ("freeze-prov", {"K": 2, "Tcap": 0.7, "Wn": "whole", "SEGCAP": 1, "CAPSLC": 1})]
    for mode, params in cfgs:
        pv = sv = vr = rd = conf = nonlast = 0
        words_lost = 0
        for ev in streams:
            pol, texts, ext = run_policy(mode, params, ev)
            tl = metrics.Timeline()
            for t, s, f, x in texts:
                tl.apply(t, s, x)
            pv += tl.prefix_violations
            vr += tl.visible_rewrites
            rd += tl.rev_display
            sv += metrics.stable_violations(ext, texts)
            last = {}
            for _t, s, _f, x in texts:  # non-prefix change of any token but the display's last
                o, nt = last.get(s, []), x.split()
                nonlast += sum(1 for k in range(len(o) - 1) if k >= len(nt) or not nt[k].startswith(o[k]))
                last[s] = nt
            conf += pol.st["frozen_conflict"]
            # every segment's final display has one token per final raw word
            finals = [x for _t, _s, f, x in texts if f]
            raws = [x[1] for x in ev if x[2]]
            words_lost += sum(abs(len(x.split()) - len(r.split())) for x, r in zip(finals, raws))
        tag = f"{mode} {pp.opts_str(params) if params else ''}"
        check(f"{tag}: stable tokens never change", sv == 0, f"stable_violations={sv}")
        check(f"{tag}: one display token per raw word at segment end", words_lost == 0, str(words_lost))
        if mode == "freeze-append":
            check(f"{tag}: append-only (prefix, no visible rewrite)", pv == 0 and vr == 0,
                  f"prefix={pv} rewrites={vr} conflicts={conf}")
        if mode == "freeze-tail" and params["M"] == 0:
            check(f"{tag}: only the last token ever changes", rd == 0, f"rev_display={rd} visible={vr}")
        if mode == "freeze-tail" and params["M"] == 1:
            # by construction the pending mark lands on the SECOND-to-last token (the
            # provisional tail follows it): an append, but rev_display counts it (fails G3)
            check(f"{tag}: non-last tokens change only by appending a mark", nonlast == 0,
                  f"rev_display={rd} (appends) visible={vr} non-last non-prefix={nonlast}")
        if mode == "every":
            check(f"{tag}: control does rewrite shown text", rd > 0 and sv == 0, f"rev_display={rd}")
    # MAXNEW bound: freeze-append input never exceeds L + MAXNEW + 2 words
    seen = []

    def m(words):
        seen.append(len(words))
        return fake_model(words)
    pol = pp.make("freeze-append", m, {"M": 1, "L": 8, "H": 0.8, "MAXNEW": 8})
    long_ev = [(0.01 * (k + 1), " ".join(["WORD"] * (k + 1)), False) for k in range(200)] + [(3.0, " ".join(["WORD"] * 200), True)]
    for _ in pp.drive(pol, long_ev):
        pass
    check("freeze-append input bounded by L+MAXNEW+2 (200-word segment)", max(seen) <= 8 + 8 + 2, f"max {max(seen)}")
    # casing: '. The' arrives in one update with M=1
    pol = pp.make("freeze-append", lambda w: ["X." if x == "x" else x for x in w], {"M": 1, "L": 8, "H": 5})
    outs = [e["text"] for _k, _a, ems, _i in pp.drive(pol, [(0.1, "A", False), (0.2, "A X", False), (0.3, "A X THE", False),
                                                             (0.4, "A X THE CAT", False), (0.5, "A X THE CAT SAT", False)]) for e in ems]
    check("M=1: a full stop and the capitalised next word arrive together",
          outs == ["A", "A X", "A X. The", "A X. The cat"], str(outs))
    # stall shows the tail with its mark pending; frozen conflict counted, never corrected
    pol = pp.make("freeze-append", fake_model, {"M": 0, "L": 8, "H": 0.8})
    outs = [e["text"] for _k, _a, ems, _i in pp.drive(pol, [(0.1, "WE", False), (0.2, "WE SHA", False), (1.5, "WE SHALL", False),
                                                             (3.0, "WE SHALL", True)]) for e in ems]
    check("stall after H shows the partial tail; growth after it is a frozen conflict, not a rewrite",
          pol.st["stall_fired"] == 1 and pol.st["frozen_conflict"] == 1 and all(o.startswith("We") for o in outs)
          and "shall" not in outs[-1].lower().split()[-1:][0].rstrip(".,"), str(outs))

    # display-only age leaves the word's own growth out
    sc = metrics.score_speech([(0.0, 0, False, "CONTA"), (1.0, 0, False, "contact"), (1.5, 0, False, "contact,")],
                              ["contact"], [0.0])
    check("display-only age = display-stable - word-stable (growth left out)",
          abs(sc["rewrite_ages"][0] - 1.5) < 1e-9 and abs(sc["display_only_ages"][0] - 0.5) < 1e-9,
          f"{sc['rewrite_ages']} {sc['display_only_ages']}")
    ns = metrics.score_nonspeech([(0, 0, False, "la"), (1, 0, False, "La")])
    check("score_nonspeech counts prefix violations and visible rewrites", ns["prefix_violations"] == 1 and ns["visible_rewrites"] == 1)


def optin_tests():
    check("opt-in parameters stay out of a default configuration",
          pp.opts_str(pp.parse_opts("freeze-append", "M=0,L=8,H=0.8")) == "H=0.8,L=8,M=0,MAXNEW=8")
    check("opt-in parameters parse when given", pp.parse_opts("freeze-prov", "SEGCAP=1,CAPSLC=1")["SEGCAP"] == 1)
    check("end_reason: length limit with short trailing silence is forced, else silence",
          pp.end_reason(19.8, 0.3, 1.2, 20.0) == "forced" and pp.end_reason(19.8, 1.3, 1.2, 20.0) == "silence"
          and pp.end_reason(8.0, 0.4, 1.2, 20.0) == "silence")
    lower = lambda w: list(w)  # noqa: E731  a model that adds nothing
    ev = [(0.1, "WE", False), (0.2, "WE GO", False), (1.5, "WE GO", True, "silence"),
          (2.0, "THEN", False), (2.1, "THEN STOP", False), (3.5, "THEN STOP", True, "forced"),
          (4.0, "AND", False), (4.1, "AND SO", False), (5.5, "AND SO", True, "silence")]
    for mode, opts in (("freeze-append", "M=0,L=8,H=0.8"), ("freeze-prov", "K=2,Tcap=0.7,Wn=whole")):
        for segcap, want in ((0, ["We go", "then stop", "and so"]), (1, ["We go", "Then stop", "and so"])):
            pol = pp.make(mode, lower, pp.parse_opts(mode, opts + f",SEGCAP={segcap}"))
            finals = [e["text"] for _k, _a, ems, _i in pp.drive(pol, ev) for e in ems if e["final"]]
            check(f"{mode} SEGCAP={segcap}: capitalise after a silence endpoint only", finals == want, str(finals))
    up = lambda w: [x.upper() if x == "oclock" else x for x in w]  # noqa: E731
    for capslc, want in ((0, "At nine OCLOCK today"), (1, "At nine oclock today")):
        pol = pp.make("freeze-append", up, pp.parse_opts("freeze-append", f"M=0,L=8,H=0.8,CAPSLC={capslc}"))
        finals = [e["text"] for _k, _a, ems, _i in pp.drive(pol, [(0.1, "AT NINE OCLOCK TODAY", False),
                                                                  (1.5, "AT NINE OCLOCK TODAY", True, "silence")]) for e in ems if e["final"]]
        check(f"CAPSLC={capslc}: an all-caps model token of 3+ letters is lower-cased only when asked", finals == [want], str(finals))
    pol = pp.make("freeze-append", lambda w: [x.upper() if x == "i'll" else x for x in w], pp.parse_opts("freeze-append", "M=0,CAPSLC=1"))
    finals = [e["text"] for _k, _a, ems, _i in pp.drive(pol, [(0.1, "SO I'LL GO", False), (1.5, "SO I'LL GO", True)]) for e in ems if e["final"]]
    check("CAPSLC keeps I-forms", finals == ["So I'LL go"], str(finals))


if __name__ == "__main__":
    q_tests()
    timeline_tests()
    policy_tests()
    optin_tests()
    print(f"\n{len(FAILS)} failure(s)" + (": " + ", ".join(FAILS) if FAILS else ""))
    sys.exit(1 if FAILS else 0)

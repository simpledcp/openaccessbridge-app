"""Spike-local checks of the Phase 1 accuracy judge (harness/judge.py).

  $PY -I harness/test_judge.py

Run by hand; NOT part of make check (this directory is outside the Go module).
Pure except the last checks: synthetic rule files, corpora and rescored rows,
judged by judge.evaluate(); the end-to-end checks write synthetic corpora, a
rule and a DECISIONS.md stand-in to a temporary directory outside the repo and
run the command.
"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import judge  # noqa: E402
import rescore  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({detail})" if detail else ""))
    if not cond:
        FAILS.append(name)


LEVELS = ("quiet", "mid", "loud")
HASHES = {rel: format(i + 1, "x") * 64 for i, rel in enumerate(rescore.SCORING_CODE)}
DEPS = {"num2words": "0.5.14"}
JUDGE_SHA = "c" * 64
DISK = {"judge_sha256": JUDGE_SHA, "scoring_code_sha256": HASHES, "scoring_deps": DEPS}
VERIFIED = {"human_verified": True, "verified_by": "a person", "draft_sha256": "d" * 64, "edits": {"words_changed": 1}}
PRIMARY = {"id": "primary", "engine": "eng-a", "threads": 2, "gate_params": None, "punct_params": {"M": 1},
           "endpoint_rules_s": [2.4, 1.2, 20.0]}
GATED = dict(PRIMARY, id="gated", engine="eng-a+gate", gate_params={"SV": 0.5})
# per-source error totals (90 reference words per source), repeated over the sources
PASS_PAT = (0, 1, 1, 2, 2, 3)          # ~98.3%: PASS at k = 1 and k = 5
FAIL_PAT = (8, 9, 10, 11, 12, 14)      # ~88%: FAIL
UNDEC_PAT = (0, 1, 2, 3, 4, 8, 12)     # ~95.6% with a wide spread: UNDECIDED
BONF_PAT = (0, 1, 2, 3, 5, 10)         # ~96.3%: PASS at 95% and 97.5% one-sided, UNDECIDED at 99%
RULE_SHA = "f" * 64                    # the rule sha256 ev() passes as D47's record
FROZEN = "2026-12-14T12:00:00+00:00"
TAG = "20261219T100000"                # run.py's run_tag of the judged run (step 6)
SWEEP_TAG = "20261218T100000"          # ... and of the sweep (step 5)
HELD = {"status": "HELD", "problems": [], "required": {"audio": 100, "captions": 100},
        "asked": {"audio": 100, "captions": 100}, "margin_after_s": 60.0}


def corpus(nsrc=40, words=(30, 30, 30), levels=LEVELS, verified=True, **over):
    """nsrc sources, each with one 'scene' per level; returns judge.corpus_view."""
    items, refs = [], {}
    for s in range(nsrc):
        for lv, w in zip(levels, words):
            iid = f"s{s:02d}-{lv}"
            items.append({"id": iid, "kind": "speech", "source": f"film{s:02d}", "music_level": lv, "ref": iid + ".ref.json"})
            refs[iid + ".ref.json"] = dict(VERIFIED if verified else {}, words=[["word", 0, 1]] * w)
    items.append({"id": "reel", "kind": "nonspeech", "category": "score"})
    c = {"schema": "oab-asr-corpus/1", "items": items, "music_levels": list(levels)}
    for iid, kv in over.items():
        for it in items:
            if it["id"] == iid:
                it.update(kv)
    return judge.corpus_view(c, "e" * 64, lambda rel: (refs[rel], judge.hashlib.sha256(rel.encode()).hexdigest()))


def rule(cfgs=(PRIMARY,), **kw):
    r = {"schema": judge.SCHEMA, "purpose": "phase1", "frozen_by": "a person", "frozen_utc": FROZEN,
         "mode": "clips", "judged_run": "step 6", "threshold_accuracy": 0.95, "alpha": 0.05, "confidence_floor": 0.99,
         "configurations": [dict(c) for c in cfgs],
         "bootstrap": {"unit": "source", "resamples": 10000, "seed": 7},
         "corpus": {"sha256": "e" * 64, "min_sources": 40, "min_sources_per_level": 12, "max_ref_words_per_source": 300,
                    "music_levels": [{"label": x, "band": f"{x} band"} for x in LEVELS],
                    "level_assignment": "a person listens to each scene"},
         "guards": {"level_floor_gap": 0.05, "held_lost_share_max": 0.01},
         "criterion_2": {"cpu_core_s_per_audio_s_max": 2.0, "rtf_max": 0.5},
         "load": {"audio": 100, "captions": 100, "margin_after_s": 60.0},
         "host": {"cpu_model_contains": "N100", "no_nvidia_gpu": True},
         "scoring_code_sha256": dict(HASHES), "scoring_deps": dict(DEPS), "judge_sha256": JUDGE_SHA}
    for k, v in kw.items():
        r[k] = v
    return r


def ref_sha(item):
    """The reference sha256 corpus() gives an item (its read_ref hashes the file name)."""
    return judge.hashlib.sha256((item + ".ref.json").encode()).hexdigest()


def row(cfg, item, errors, words, threads=2, tag=TAG, **kw):
    src, _, lv = item.partition("-")
    r = {"kind": "speech", "run_id": f"{tag}-{cfg['engine']}-t{threads}-{item}-0a1b2c", "utc": "2026-12-19T10:30:00+00:00",
         "engine": cfg["engine"], "gate_params": cfg["gate_params"], "punct_params": cfg["punct_params"],
         "endpoint_rules_s": cfg["endpoint_rules_s"], "threads": threads, "items": [item], "loops": 1,
         "sub": errors, "del": 0, "ins": 0, "ref_words": words, "flags": ["HOST_CONTENDED"],
         "reference": {"human_verified": True}, "host": {"cpu": "Intel(R) N100", "nvidia_gpus_loaded": 0},
         "load": copy.deepcopy(HELD), "rescored_utc": "2026-12-20T00:00:00+00:00",
         "scoring_code_sha256": dict(HASHES), "scoring_deps": dict(DEPS), "rescore_corpus_sha256": "e" * 64,
         "reference_sha256": {item: ref_sha(item)},
         "corpus_sha256": "e" * 64, "source": "film" + src[1:], "music_level": lv,
         "cpu_core_s_per_audio_s": 0.7, "rtf": 0.2, "audio_s": 10.0, "tail_s": 2.0}
    if cfg["gate_params"] is not None:
        r["gate_held_lost_words"] = 0
    r.update(kw)
    return r


def rows_for(cfg, pat, nsrc=40, words=(30, 30, 30), threads=2, level_errors=None, **kw):
    """One row per item; source s gets pat[s % len(pat)] errors, spread over its
    scenes (or level_errors: errors per level, the same for every source)."""
    out = []
    for s in range(nsrc):
        e = pat[s % len(pat)]
        split = list(level_errors) if level_errors else [e // 3 + (1 if i < e % 3 else 0) for i in range(3)]
        for (lv, w), le in zip(zip(LEVELS, words), split):
            out.append((f"r.jsonl:{len(out) + 1}", row(cfg, f"s{s:02d}-{lv}", le, w, threads, **kw)))
    return out


def sweep_for(cfg, perf, nsrc=40, tag=SWEEP_TAG):
    """Step 5 sweep rows: every speech item at each thread count of perf
    ({threads: (cpu_core_s_per_audio_s, rtf)}), idle (no load), never re-scored."""
    out = []
    for t, (cpu, rtf) in sorted(perf.items()):
        for s in range(nsrc):
            for lv in LEVELS:
                r = row(cfg, f"s{s:02d}-{lv}", 0, 30, t, tag=tag, utc="2026-12-18T10:30:00+00:00",
                        cpu_core_s_per_audio_s=cpu, rtf=rtf)
                for k in ("load", "rescored_utc", "scoring_code_sha256", "scoring_deps", "rescore_corpus_sha256",
                          "reference_sha256"):
                    r.pop(k)
                out.append((f"s.jsonl:{len(out) + 1}", r))
    return out


def ev(r=None, cv=None, rows=None, sweep=None, rehearsal=False, disk=None, recorded=RULE_SHA):
    return judge.evaluate(r or rule(), RULE_SHA, cv or corpus(), rows if rows is not None else rows_for(PRIMARY, PASS_PAT),
                          sweep, rehearsal, disk or DISK, recorded=recorded)


def refused(name, fn, want):
    try:
        fn()
    except judge.Refuse as e:
        hit = any(want in p for p in e.problems)
        check(name, hit, "; ".join(e.problems)[:300])
        return
    except Exception as e:  # a traceback is not a refusal
        check(name, False, f"crashed: {type(e).__name__}: {e}")
        return
    check(name, False, "not refused")


def cfg_of(res, cid="primary"):
    return [c for c in res["configurations"] if c["id"] == cid][0]


def verdict_tests():
    res = ev()
    c = cfg_of(res)
    check("clean PASS: 40 sources at ~98% -> PASS, criterion 4 MET",
          c["verdict"] == "PASS" and c["bound_verdict"] == "PASS" and res["criterion_4"] == "MET" and c["reasons"] == [],
          f"{c['verdict']} {c['accuracy']} [{c['lower']}, {c['upper']}] {c['reasons']}")
    check("PASS reports pooled figures and every level", c["sources"] == 40 and c["ref_words"] == 3600 and
          [x["sources"] for x in c["levels"]] == [40, 40, 40] and c["held"] == {"gate": False, "note": "no gate", "cap": 0.01, "ok": True})
    check("the noted flag HOST_CONTENDED does not stop a PASS, and is listed",
          any(n.startswith("HOST_CONTENDED") for n in c["notes"]), str(c["notes"]))
    c = cfg_of(ev(rows=rows_for(PRIMARY, FAIL_PAT)))
    check("~88% -> FAIL (upper bound below T)", c["verdict"] == "FAIL" and c["bound_verdict"] == "FAIL", f"{c['upper']}")
    res = ev(rows=rows_for(PRIMARY, UNDEC_PAT))
    c = cfg_of(res)
    check("~95.6% with a wide spread -> UNDECIDED, criterion 4 NOT MET",
          c["verdict"] == "UNDECIDED" and c["lower"] < 0.95 <= c["upper"] and res["criterion_4"] == "NOT MET",
          f"{c['accuracy']} [{c['lower']}, {c['upper']}]")


def bonferroni_tests():
    rows = rows_for(PRIMARY, BONF_PAT)
    others = [dict(PRIMARY, id=f"other{i}", engine=f"eng-{i}") for i in range(5)]
    loose = rule(purpose="rehearsal", confidence_floor=0.95)
    c95 = cfg_of(ev(r=loose, rows=rows, rehearsal=True))
    check("without the floor (a rehearsal rule at 0.95), k = 1 is a one-sided 95% bound -> PASS",
          c95["verdict"] == "PASS" and (c95["lower_rank"], c95["upper_rank"]) == (500, 9500), f"{c95['lower']}")
    res1 = ev(rows=rows)
    c1 = cfg_of(res1)
    check("k = 1: the D47 floor makes it a one-sided 99% bound -> the same rows UNDECIDED",
          c1["verdict"] == "UNDECIDED" and res1["rule"]["confidence"] == "99/100"
          and (c1["lower_rank"], c1["upper_rank"]) == (100, 9900) and c1["lower"] < c95["lower"], f"{c1['lower']}")
    # regression (review): 1 - 0.05/k alone gave 97.5% at k = 2, and these rows PASSed
    res2 = ev(r=rule([PRIMARY] + others[:1]), rows=rows)
    c2 = cfg_of(res2)
    check("k = 2: 99% (the floor), not 97.5% -> UNDECIDED",
          res2["rule"]["confidence"] == "99/100" and c2["verdict"] == "UNDECIDED" and c2["lower_rank"] == 100, f"{c2['lower']}")
    res5 = ev(r=rule([PRIMARY] + others[:4]), rows=rows)
    c5 = cfg_of(res5)
    check("k = 5 (four declared, never run): one-sided 99% bound -> UNDECIDED",
          c5["verdict"] == "UNDECIDED" and res5["rule"]["k"] == 5 and res5["rule"]["confidence"] == "99/100"
          and (c5["lower_rank"], c5["upper_rank"]) == (100, 9900), f"{c5['lower']}")
    res6 = ev(r=rule([PRIMARY] + others), rows=rows)
    check("k = 6: above the floor, 1 - 0.05/6", res6["rule"]["confidence"] == "119/120"
          and cfg_of(res6)["lower_rank"] == 84, f"{res6['rule']['confidence']} {cfg_of(res6)['lower_rank']}")
    check("a declared configuration with no rows is NOT RUN and still counts in k",
          [c["verdict"] for c in res5["configurations"]].count("NOT RUN") == 4)
    refused("a Phase 1 rule with a confidence floor below 99%", lambda: ev(r=rule(confidence_floor=0.95)),
            "confidence_floor 0.95 is below D47's 0.99")


def guard_tests():
    # loud scenes short and bad, the rest perfect: ~97.8% pooled, loud at 80%
    rows = rows_for(PRIMARY, (0,), words=(40, 40, 10), level_errors=(0, 0, 2))
    cv = corpus(words=(40, 40, 10))
    c = cfg_of(ev(cv=cv, rows=rows))
    lv = {x["label"]: x for x in c["levels"]}
    check("level floor failing alone -> FAIL, with the bound PASS",
          c["bound_verdict"] == "PASS" and c["verdict"] == "FAIL" and not lv["loud"]["ok"] and lv["quiet"]["ok"]
          and any("level floor" in x and "'loud'" in x for x in c["reasons"]) and len(c["reasons"]) == 1, str(c["reasons"]))
    rows = rows_for(GATED, PASS_PAT)
    for _w, r in rows[:72]:
        r["gate_held_lost_words"] = 1  # 72 of 3600 = 2%
    c = cfg_of(ev(r=rule([GATED]), rows=rows), "gated")
    check("held cap failing alone -> FAIL (2% > 1%), bound PASS",
          c["bound_verdict"] == "PASS" and c["verdict"] == "FAIL" and c["held"]["share"] == 0.02 and not c["held"]["ok"]
          and len(c["reasons"]) == 1 and "held cap" in c["reasons"][0], str(c["reasons"]))
    rows = rows_for(PRIMARY, PASS_PAT, gate_held_lost_words=5)
    c = cfg_of(ev(rows=rows))
    check("no gate: the held cap does not apply", c["verdict"] == "PASS" and c["held"]["note"] == "no gate")
    rows = rows_for(GATED, PASS_PAT)
    rows[0][1]["gate_held_lost_words"] = None
    c = cfg_of(ev(r=rule([GATED]), rows=rows), "gated")
    check("a gated row without held words cannot count -> UNDECIDED", c["verdict"] == "UNDECIDED"
          and any("gate_held_lost_words" in x for x in c["reasons"]), str(c["reasons"]))


def cannot_count_tests():
    def one(name, mut, want, rows=None):
        rows = rows or rows_for(PRIMARY, PASS_PAT)
        mut(rows[0][1])
        c = cfg_of(ev(rows=rows))
        check(name, c["bound_verdict"] == "PASS" and c["verdict"] == "UNDECIDED" and any(want in x for x in c["reasons"]),
              str(c["reasons"]))
    one("dev host -> PASS becomes UNDECIDED", lambda r: r["host"].update(cpu="Intel(R) Core(TM) i7-5820K"), "not the required host")
    one("NVIDIA GPU loaded -> UNDECIDED", lambda r: r["host"].update(nvidia_gpus_loaded=1), "GTX 1080")
    one("REFERENCE_NOT_HUMAN_VERIFIED -> UNDECIDED", lambda r: r["flags"].append("REFERENCE_NOT_HUMAN_VERIFIED"),
        "REFERENCE_NOT_HUMAN_VERIFIED")
    one("reference block not verified -> UNDECIDED", lambda r: r["reference"].update(human_verified=False), "reference block")
    one("no load check -> UNDECIDED", lambda r: r.pop("load"), "no patron-load check")
    one("load NOT VERIFIED -> UNDECIDED", lambda r: (r.update(load={"status": "NOT VERIFIED", "problems": ["LOAD_NOT_COVERED"]}),
                                                     r["flags"].append("LOAD_NOT_COVERED")), "LOAD_NOT_COVERED")
    for f in sorted(judge.INVALIDATING):
        one(f"{f} -> UNDECIDED", lambda r, f=f: r["flags"].append(f), f)
    one("an unknown flag -> UNDECIDED (fail closed)", lambda r: r["flags"].append("SOMETHING_NEW"), "does not know")
    rows = rows_for(PRIMARY, PASS_PAT)
    for _w, r in rows:
        r["flags"] = sorted(judge.NOTED)
    c = cfg_of(ev(rows=rows))
    check("every NOTED flag together still PASSes", c["verdict"] == "PASS" and len(c["notes"]) == len(judge.NOTED))
    c = cfg_of(ev(cv=corpus(verified=False)))
    check("a corpus reference refs.py does not verify -> UNDECIDED", c["verdict"] == "UNDECIDED"
          and any("corpus reference" in x for x in c["reasons"]))
    rows = rows_for(PRIMARY, FAIL_PAT)
    rows[0][1]["flags"].append("REFERENCE_NOT_HUMAN_VERIFIED")
    check("a FAIL with a row that cannot count stays FAIL", cfg_of(ev(rows=rows))["verdict"] == "FAIL")


def refusal_tests():
    bad = rule()
    bad["bootstrap"]["seed"] = "FILL IN: an integer"
    refused("a FILL IN left in the rule", lambda: ev(r=bad), "FILL IN")
    refused("a rule looser than D47 (T 90%)", lambda: ev(r=rule(threshold_accuracy=0.9)), "below D47's 0.95")
    refused("a rule with a dev-host requirement", lambda: ev(r=rule(host={"cpu_model_contains": "i7-5820K", "no_nvidia_gpu": True})),
            "N100")
    refused("a rule with two levels", lambda: ev(r=rule(corpus=dict(rule()["corpus"], music_levels=[{"label": "a", "band": "b"},
                                                                                                    {"label": "c", "band": "d"}]))),
            "D47 has 3")
    refused("a rehearsal rule outside --rehearsal", lambda: ev(r=rule(purpose="rehearsal")), "rehearsal rule")
    refused("two configurations with one engine and parameters", lambda: ev(r=rule([PRIMARY, dict(PRIMARY, id="again")])),
            "same engine and parameters")
    refused("judge.py differs from the rule's hash", lambda: ev(disk=dict(DISK, judge_sha256="0" * 64)), "harness/judge.py on disk")
    refused("metrics.py on disk differs from the rule",
            lambda: ev(disk=dict(DISK, scoring_code_sha256=dict(HASHES, **{"harness/metrics.py": "0" * 64}))), "harness/metrics.py")
    refused("num2words differs", lambda: ev(disk=dict(DISK, scoring_deps={"num2words": "0.5.13"})), "num2words")
    refused("corpus file differs", lambda: ev(r=rule(corpus=dict(rule()["corpus"], sha256="0" * 64))), "corpus file is")
    refused("corpus: fewer sources than the minimum", lambda: ev(cv=corpus(nsrc=39), rows=rows_for(PRIMARY, PASS_PAT, nsrc=39)),
            "39 sources")
    cv = corpus(**{f"s{s:02d}-loud": {"music_level": "mid"} for s in range(30)})
    refused("corpus: a level with fewer sources than the minimum", lambda: ev(cv=cv), "'loud' has 10 sources")
    refused("corpus: a source over the word cap", lambda: ev(cv=corpus(words=(100, 100, 101))), "over the rule's cap")
    refused("corpus: a speech item without a source", lambda: ev(cv=corpus(**{"s00-quiet": {"source": None}})), "has no source")
    refused("corpus: a speech item without a level", lambda: ev(cv=corpus(**{"s00-quiet": {"music_level": None}})), "has no music_level")
    refused("corpus: an undeclared level", lambda: ev(cv=corpus(**{"s00-quiet": {"music_level": "silent"}})), "not a level the rule")

    def rowmut(mut, cfg=PRIMARY):
        rows = rows_for(cfg, PASS_PAT)
        mut(rows[5][1])
        return rows
    for name, mut, want in (
            ("a row not re-scored (no stamp)", lambda r: r.pop("scoring_code_sha256"), "not re-scored"),
            ("a row without rescored_utc", lambda r: r.pop("rescored_utc"), "not re-scored"),
            ("a NOT_RESCORED row", lambda r: r["flags"].append("NOT_RESCORED"), "NOT_RESCORED"),
            ("a row scored by other code", lambda r: r["scoring_code_sha256"].update({"harness/rescore.py": "0" * 64}),
             "other scoring code"),
            ("a row scored with another num2words", lambda r: r.update(scoring_deps={"num2words": "0.5.10"}), "num2words"),
            ("a row re-scored against another corpus", lambda r: r.update(rescore_corpus_sha256="0" * 64), "another corpus file"),
            ("a row run from another corpus", lambda r: r.update(corpus_sha256="0" * 64), "corpus_sha256"),
            ("a row without corpus_sha256 (old run.py)", lambda r: r.pop("corpus_sha256"), "older than the Phase 1"),
            ("a row whose source disagrees with the corpus", lambda r: r.update(source="other"), "source 'other'"),
            ("a row whose level disagrees with the corpus", lambda r: r.update(music_level="quiet"), "music_level 'quiet'"),
            ("a row with other ref_words than the corpus", lambda r: r.update(ref_words=31), "another reference"),
            ("a continuous row (loops 2)", lambda r: r.update(loops=2), "continuous row"),
            ("a continuous row (several items)", lambda r: r.update(items=r["items"] + ["s00-mid"]), "continuous row"),
            ("a row for an item not in the corpus", lambda r: r.update(items=["nope"]), "not a speech item"),
            ("a row for a non-speech corpus item", lambda r: r.update(items=["reel"]), "not a speech item")):
        refused(name, lambda mut=mut: ev(rows=rowmut(mut)), want)
    rows = rows_for(PRIMARY, PASS_PAT)
    refused("a missing speech item", lambda: ev(rows=rows[1:]), "have no row")
    dup = rows_for(PRIMARY, PASS_PAT)
    dup.append(("r2.jsonl:1", copy.deepcopy(dup[3][1])))
    refused("an item twice for one configuration and thread count (every attempt reported, none picked)",
            lambda: ev(rows=dup), "appears 2 times")
    dup4 = rows_for(PRIMARY, PASS_PAT) + [("r2.jsonl:1", row(PRIMARY, "s00-quiet", 0, 30, threads=4)),
                                          ("r2.jsonl:2", row(PRIMARY, "s00-quiet", 0, 30, threads=4))]
    refused("duplicates at a thread count that is not judged are refused too", lambda: ev(rows=dup4), "4 threads: item s00-quiet")
    refused("a rule with the old 'supplied' thread count", lambda: ev(r=rule([dict(PRIMARY, threads="supplied")])),
            "'sweep'")


def scope_tests():
    rows = rows_for(PRIMARY, PASS_PAT)
    other = row(dict(PRIMARY, engine="eng-z"), "s00-quiet", 30, 30, flags=["NOT_RESCORED"], loops=3)
    params = row(dict(PRIMARY, punct_params={"M": 0}), "s00-quiet", 30, 30)
    res = ev(rows=rows + [("x.jsonl:1", other), ("x.jsonl:2", params), ("x.jsonl:3", dict(other, kind="nonspeech"))])
    c = cfg_of(res)
    check("an undeclared configuration (other engine, or declared engine with other parameters) is never judged or refused",
          c["verdict"] == "PASS" and c["rows"] == 120 and len(res["ignored_rows"]) == 3, str(res["ignored_rows"]))
    res = ev(rows=rows + [("x.jsonl:4", row(dict(PRIMARY, endpoint_rules_s=[2.4, 1.2, 15.0]), "s00-quiet", 0, 30))])
    check("an undeclared configuration names the parameter that differs (a run with --rule3 15)",
          any("other endpoint_rules_s: [2.4, 1.2, 15.0]" in k for k in res["ignored_rows"]), str(list(res["ignored_rows"])))
    c = cfg_of(ev(rows=rows_for(PRIMARY, PASS_PAT) + rows_for(PRIMARY, FAIL_PAT, threads=1)))
    check("a fixed thread count: that count is judged, every count is listed",
          c["verdict"] == "PASS" and c["threads"] == 2 and [t["threads"] for t in c["thread_counts"]] == [1, 2]
          and c["thread_counts"][0]["accuracy"] < 0.9 and c["threads_from"] == "rule")


def sweep_tests():
    """Review: a thread count typed in at judge time, after the results, decided the verdict."""
    sw = dict(PRIMARY, threads="sweep")
    rows = rows_for(PRIMARY, FAIL_PAT, threads=2) + rows_for(PRIMARY, PASS_PAT, threads=4)
    sweep = sweep_for(PRIMARY, {2: (0.7, 0.2), 4: (3.0, 1.4)})
    res = ev(r=rule([sw]), rows=rows, sweep=sweep)
    c = cfg_of(res)
    check("sweep: the judge takes the lowest count meeting criterion 2 (2), not the count that passes (4)",
          c["threads"] == 2 and c["verdict"] == "FAIL" and res["criterion_4"] == "NOT MET"
          and c["sweep"]["chosen"] == 2 and [t["meets_criterion_2"] for t in c["sweep"]["counts"]] == [True, False],
          f"{c['threads']} {c['verdict']}")
    sweep = sweep_for(PRIMARY, {1: (2.4, 0.3), 2: (1.1, 0.2), 4: (0.9, 0.1)})
    c = cfg_of(ev(r=rule([sw]), rows=rows_for(PRIMARY, PASS_PAT, threads=2), sweep=sweep))
    check("sweep: 1 thread over the CPU cap, so 2 (the lowest within both caps) is judged",
          c["threads"] == 2 and c["verdict"] == "PASS" and "sweep" in c["threads_from"], f"{c['threads']}")
    sweep = sweep_for(PRIMARY, {1: (0.4, 0.6), 2: (2.1, 0.3)})
    res = ev(r=rule([sw]), rows=rows_for(PRIMARY, PASS_PAT, threads=2), sweep=sweep)
    c = cfg_of(res)
    check("sweep: no count within both caps -> NOT JUDGED, never PASS", c["verdict"] == "NOT JUDGED"
          and c["threads"] is None and res["criterion_4"] == "NOT MET" and "criterion 2" in c["reasons"][0], str(c["reasons"]))
    check("sweep: NOT JUDGED renders", any("NOT JUDGED" in x for x in judge.render(res)))
    sweep = sweep_for(PRIMARY, {2: (0.7, 0.2)})
    refused("sweep: a 'sweep' configuration without --sweep", lambda: ev(r=rule([sw]), rows=rows_for(PRIMARY, PASS_PAT)),
            "give that sweep's results with --sweep")
    refused("sweep: --sweep files without a row of the configuration",
            lambda: ev(r=rule([sw]), sweep=sweep_for(dict(PRIMARY, engine="eng-z"), {2: (0.7, 0.2)})), "have no row of it")
    refused("sweep: rows at the judged count absent while rows at another count are given (no 'NOT RUN' escape)",
            lambda: ev(r=rule([sw]), rows=rows_for(PRIMARY, FAIL_PAT, threads=4), sweep=sweep), "none at its judged 2")
    refused("fixed count: rows only at another count are refused too",
            lambda: ev(rows=rows_for(PRIMARY, PASS_PAT, threads=4)), "none at its judged 2")
    refused("sweep: an incomplete count", lambda: ev(r=rule([sw]), sweep=sweep[1:]), "an incomplete sweep cannot choose")
    refused("sweep: an item twice at one count", lambda: ev(r=rule([sw]), sweep=sweep + sweep[:1]), "appear more than once")
    two = sweep_for(PRIMARY, {2: (0.7, 0.2)}, tag="20261218T110000")
    refused("sweep: rows from two run.py invocations", lambda: ev(r=rule([sw]), sweep=sweep[:60] + two[60:]),
            "2 run.py invocations")

    def mut(f):
        s2 = copy.deepcopy(sweep)
        f(s2[0][1])
        return s2
    refused("sweep: a row under a declared patron load (step 6, not 5)",
            lambda: ev(r=rule([sw]), sweep=mut(lambda r: r.update(load_report_declared="step6-load.json"))), "patron load")
    refused("sweep: a NaN CPU figure", lambda: ev(r=rule([sw]), sweep=mut(lambda r: r.update(cpu_core_s_per_audio_s=float("nan")))),
            "cpu_core_s_per_audio_s is missing or not a number")
    refused("sweep: a row run before the rule was frozen",
            lambda: ev(r=rule([sw]), sweep=mut(lambda r: r.update(utc="2026-12-13T10:00:00+00:00"))), "before the rule was frozen")
    refused("sweep: a row from another corpus", lambda: ev(r=rule([sw]), sweep=mut(lambda r: r.update(corpus_sha256="0" * 64))),
            "another corpus file")
    s2 = copy.deepcopy(sweep)
    for _w, r in s2:
        r["host"] = {"cpu": "Intel(R) Core(TM) i7-5820K", "nvidia_gpus_loaded": 0}
    c = cfg_of(ev(r=rule([sw]), sweep=s2))
    check("sweep: a thread count chosen on the dev host cannot count -> UNDECIDED", c["verdict"] == "UNDECIDED"
          and any("sweep rows that cannot count" in x for x in c["reasons"]), str(c["reasons"]))


def attempt_tests():
    """Review: the best row per item from two attempts made a PASS neither earned."""
    a1 = rows_for(PRIMARY, UNDEC_PAT, tag="20261219T100000")
    a2 = rows_for(PRIMARY, PASS_PAT, tag="20261219T130000")
    check("each attempt alone is judged", cfg_of(ev(rows=a1))["verdict"] == "UNDECIDED" and cfg_of(ev(rows=a2))["verdict"] == "PASS")
    mixed = a1[:60] + a2[60:]
    refused("rows of one configuration from two run.py invocations are refused (attempts never mixed)",
            lambda: ev(rows=mixed), "2 run.py invocations")
    res = ev(r=rule(purpose="rehearsal"), rows=mixed, rehearsal=True)
    check("rehearsal: two invocations are waived, and the waiver is listed",
          any("run.py invocations" in w for w in res["rehearsal_waivers"]))
    rows = rows_for(PRIMARY, PASS_PAT)
    rows[3][1]["run_id"] = "x-" + rows[3][1]["run_id"]
    refused("a run_id that does not start with run.py's run_tag", lambda: ev(rows=rows), "does not name a run.py invocation")
    rows = rows_for(PRIMARY, PASS_PAT)
    rows[3][1]["run_id"] = rows[3][1]["run_id"].replace("-t2-", "-t4-")
    refused("a run_id naming another thread count", lambda: ev(rows=rows), "does not name a run.py invocation")
    c = cfg_of(ev())
    check("the judged run's run_tag is reported", c["run_tags"] == [TAG], str(c["run_tags"]))


def record_tests():
    """Review: a rule edited after the results (k 5 -> 1) was judged with no check against D47."""
    refused("no rule sha256 recorded in D47 (e)", lambda: ev(recorded=None), "records no rule yet")
    refused("a rule file other than the one D47 (e) records", lambda: ev(recorded="0" * 64), "D47 item (e) records")
    check("rehearsal: D47's record is not needed", cfg_of(ev(r=rule(purpose="rehearsal"), recorded=None, rehearsal=True))["verdict"] == "PASS")
    rows = rows_for(PRIMARY, PASS_PAT)
    rows[7][1]["utc"] = "2026-12-14T11:59:59+00:00"
    refused("a row run before the rule's frozen_utc", lambda: ev(rows=rows), "before the rule was frozen")
    refused("a frozen_utc that is not a time", lambda: ev(r=rule(frozen_utc="last Tuesday")), "ISO 8601")
    tmp = tempfile.mkdtemp(prefix="oab-judge-test-")
    try:
        p = os.path.join(tmp, "DECISIONS.md")
        row_ = judge.D47_ROW + " the rule ... | basis |"
        for body, want in ((row_, None), (row_.replace("...", f"{judge.MARK} `{'a' * 64}`"), "a" * 64)):
            open(p, "w").write("# D\n\n" + body + "\n")
            check(f"recorded_rule_sha reads {want and want[:4]}", judge.recorded_rule_sha(p) == want)
        open(p, "w").write(row_.replace("...", f"{judge.MARK} `{'a' * 64}`, {judge.MARK} `{'b' * 64}`") + "\n")
        refused("D47 (e) recording two rules", lambda: judge.recorded_rule_sha(p), "exactly one rule")
        open(p, "w").write("no row\n")
        refused("a DECISIONS.md without the D47 (e) row", lambda: judge.recorded_rule_sha(p), "0 D47 item (e) rows")
    finally:
        shutil.rmtree(tmp)
    got = judge.recorded_rule_sha(os.path.join(judge.REPO, "DECISIONS.md"))
    check("the repository's DECISIONS.md has one D47 (e) row, recording at most one rule",
          got is None or judge._HEX64.match(got) is not None, str(got))


def load_tests():
    """Review: HELD against rescore.py's command-line requirement (1 client) counted as step 6's load."""
    def one(name, mut, want):
        rows = rows_for(PRIMARY, PASS_PAT)
        mut(rows[0][1]["load"])
        c = cfg_of(ev(rows=rows))
        check(name, c["verdict"] == "UNDECIDED" and any(want in x for x in c["reasons"]), str(c["reasons"]))
    one("HELD, but required only 1 audio client -> UNDECIDED", lambda ld: ld["required"].update(audio=1), "--load-require-audio")
    one("HELD, asked for 1 caption client -> UNDECIDED", lambda ld: ld.update(asked={"audio": 100, "captions": 1},
                                                                             required={"audio": 100, "captions": 1}),
        "--load-require-captions")
    one("HELD with no required block -> UNDECIDED", lambda ld: ld.pop("required"), "below the rule's 100")
    one("HELD with a 0 s margin -> UNDECIDED", lambda ld: ld.update(margin_after_s=0.0), "--load-margin-s")
    refused("a Phase 1 rule asking for less than step 6's load",
            lambda: ev(r=rule(load={"audio": 10, "captions": 100, "margin_after_s": 60.0})), "load.audio 10 is below step 6's 100")


def gpu_rule_tests():
    """Review: a phase1 rule with no_nvidia_gpu false was accepted, and GPU rows then PASSed."""
    refused("a Phase 1 rule with no_nvidia_gpu false",
            lambda: ev(r=rule(host={"cpu_model_contains": "N100", "no_nvidia_gpu": False})), "no_nvidia_gpu is not true")
    rows = rows_for(PRIMARY, PASS_PAT)
    rows[0][1]["host"].pop("nvidia_gpus_loaded")
    c = cfg_of(ev(rows=rows))
    check("a row that does not record its NVIDIA GPUs cannot count", c["verdict"] == "UNDECIDED", str(c["reasons"]))
    check("D47_RULE requires no NVIDIA GPU", judge.D47_RULE["no_nvidia_gpu"] is True)


def reference_tests():
    """Review: rows scored against an older reference with the same word count were judged."""
    rows = rows_for(PRIMARY, PASS_PAT)
    rows[4][1]["reference_sha256"] = {rows[4][1]["items"][0]: "0" * 64}
    refused("a row scored against another version of its reference", lambda: ev(rows=rows), "another version of its reference")
    rows = rows_for(PRIMARY, PASS_PAT)
    rows[4][1].pop("reference_sha256")
    refused("a row without reference_sha256", lambda: ev(rows=rows), "no reference_sha256")
    check("rescore strips and re-stamps reference_sha256 with the rest of the stamp", "reference_sha256" in rescore.STAMP_FIELDS)


def field_type_tests():
    """Review: ill-typed fields crashed the judge or lowered the held share."""
    rows = rows_for(GATED, PASS_PAT)
    rows[0][1]["gate_held_lost_words"] = -15
    refused("a negative gate_held_lost_words", lambda: ev(r=rule([GATED]), rows=rows), "not a count from 0")
    for name, v in (("a string", "5"), ("NaN", float("nan")), ("a float", 1.5), ("more than ref_words", 31)):
        rows = rows_for(GATED, PASS_PAT)
        rows[0][1]["gate_held_lost_words"] = v
        refused(f"gate_held_lost_words {name}: REFUSING, no traceback", lambda rows=rows: ev(r=rule([GATED]), rows=rows),
                "not a count from 0")
    for name, mut in (("threads missing", lambda r: r.pop("threads")), ("threads a string", lambda r: r.update(threads="2")),
                      ("items holding a list", lambda r: r.update(items=[["s00-quiet"]])),
                      ("sub NaN", lambda r: r.update(sub=float("nan")))):
        rows = rows_for(PRIMARY, PASS_PAT)
        mut(rows[0][1])
        refused(f"{name}: REFUSING, no traceback", lambda rows=rows: ev(rows=rows), "")


def corpus_level_tests():
    """Review: a corpus without a music_levels list was accepted with any level."""
    cv = corpus()
    cv["music_levels"] = None
    refused("a Phase 1 corpus without a music_levels list", lambda: ev(cv=cv), "no top-level music_levels")
    check("rehearsal: a corpus without one is judged", cfg_of(ev(r=rule(purpose="rehearsal"), cv=cv, rehearsal=True))["verdict"] == "PASS")


def rehearsal_tests():
    rows = rows_for(PRIMARY, PASS_PAT)
    for _w, r in rows:
        for k in ("corpus_sha256", "source", "music_level"):
            r.pop(k)
    res = ev(r=rule(purpose="rehearsal", threshold_accuracy=0.5), rows=rows, rehearsal=True)
    c = cfg_of(res)
    md = judge.render(res)
    check("rehearsal: a PASS is never 'met'", c["verdict"] == "PASS" and res["criterion_4"].startswith("NOT ASSESSED")
          and "MET" not in res["criterion_4"].replace("NOT ASSESSED", ""), res["criterion_4"])
    check("rehearsal: every markdown line and every configuration is stamped",
          all(x.startswith(judge.STAMP) for x in md) and all(c.get("stamp") == judge.STAMP for c in res["configurations"])
          and res["stamp"] == judge.STAMP)
    check("rehearsal: rows that predate the corpus fields are waived, and the waiver is listed", len(res["rehearsal_waivers"]) == 3)
    check("rehearsal: the D47 minimums are not applied (T 50% accepted)", res["rule"]["threshold_accuracy"] == 0.5)
    md = judge.render(ev())
    check("Phase 1 output is not stamped", not any(judge.STAMP in x for x in md))


def determinism_tests():
    a = json.dumps(ev(rows=rows_for(PRIMARY, UNDEC_PAT)), sort_keys=True)
    b = json.dumps(ev(rows=list(reversed(rows_for(PRIMARY, UNDEC_PAT)))), sort_keys=True)
    check("same inputs and seed: identical judgement, whatever the row order", a == b)
    r2 = rule()
    r2["bootstrap"]["seed"] = 8
    c1, c2 = cfg_of(ev(rows=rows_for(PRIMARY, UNDEC_PAT))), cfg_of(ev(r=r2, rows=rows_for(PRIMARY, UNDEC_PAT)))
    check("another seed: the same point, bounds within half a point", c1["accuracy"] == c2["accuracy"]
          and abs(c1["lower"] - c2["lower"]) < 0.005 and abs(c1["upper"] - c2["upper"]) < 0.005, f"{c1['lower']} {c2['lower']}")


def cluster_tests():
    # 20 sources x 50 words; all 50 errors in 2 sources: pooled WER 5%
    units = [(25, 50) if s < 2 else (0, 50) for s in range(20)]
    words = [(1, 1) if i < 50 else (0, 1) for i in range(1000)]
    conf = 1 - Fraction(5, 100)
    ls, hs, _a, _b = judge.bootstrap_bounds(units, conf, 2000, 1)
    lw, hw, _a, _b = judge.bootstrap_bounds(words, conf, 2000, 1)
    check("clustered errors: the source bound is wider than a word-level one",
          (hs - ls) > 3 * (hw - lw) and ls < lw, f"source [{float(ls):.4f}, {float(hs):.4f}] word [{float(lw):.4f}, {float(hw):.4f}]")
    check("quantile rule: exact ranks for c = 99/100 and B = 10000",
          judge.bootstrap_bounds([(0, 1)], 1 - Fraction(1, 100), 10000, 1)[2:] == (100, 9900))


def harness_field_tests():
    """run.py's Phase 1 corpus fields and rescore.py's stamp."""
    import run
    tmp = tempfile.mkdtemp(prefix="oab-judge-test-")
    try:
        def load(c):
            p = os.path.join(tmp, "c.json")
            json.dump(c, open(p, "w"))
            try:
                return run.load_corpus(p, [])
            except SystemExit as e:
                return str(e)
        it = {"id": "a", "kind": "speech", "audio": "a.wav", "ref": "a.ref.json"}
        got = load({"items": [dict(it, source="film01", music_level="loud")], "music_levels": ["quiet", "loud"]})
        check("run.load_corpus keeps source and music_level", isinstance(got, list) and got[0]["source"] == "film01")
        check("run.load_corpus still loads an item without them", isinstance(load({"items": [it]}), list))
        got = load({"items": [dict(it, music_level="silent")], "music_levels": ["quiet", "loud"]})
        check("run.load_corpus refuses a level the corpus does not declare", isinstance(got, str) and "silent" in got, str(got))
        got = load({"items": [dict(it, music_level="anything")]})
        check("run.load_corpus refuses a music_level when the corpus lists no music_levels (review)",
              isinstance(got, str) and "no music_levels list" in got, str(got))
        got = load({"items": [dict(it, source="")]})
        check("run.load_corpus refuses an empty source", isinstance(got, str) and "source" in got, str(got))
        for name in ("corpus-devhost", "corpus-gate"):
            p = os.path.join(run.CACHE, name, "corpus.json")
            if os.path.exists(p):
                check(f"existing {name} still loads", len(run.load_corpus(p, [])) > 0)
    finally:
        shutil.rmtree(tmp)
    check("run._one: one value, or None for none or several",
          (run._one({"x"}), run._one(set()), run._one({"x", "y"}), run._one({None})) == ("x", None, None, None))
    sc = rescore.scoring_code_sha256()
    check("rescore stamps the full sha256 of every scoring module",
          sorted(sc) == sorted(rescore.SCORING_CODE) and "harness/metrics.py" in sc and "harness/rescore.py" in sc and
          sc["harness/metrics.py"] == judge.sha256_file(os.path.join(HERE, "metrics.py")))
    check("rescore stamps the num2words version", rescore.scoring_deps().get("num2words") is not None)


def end_to_end_tests():
    """The command, on files: template --rehearsal, then judge twice, byte-identical."""
    py = sys.executable
    tmp = tempfile.mkdtemp(prefix="oab-judge-test-")
    try:
        items = []
        for s in range(3):
            for lv in ("a", "b"):
                iid = f"s{s}-{lv}"
                items.append({"id": iid, "kind": "speech", "category": lv, "clip": f"c{s}", "ref": iid + ".ref.json",
                              "audio": iid + ".wav"})
                json.dump({"schema": "oab-asr-ref/1", "words": [["word", 0, 1]] * 20}, open(os.path.join(tmp, iid + ".ref.json"), "w"))
        cp = os.path.join(tmp, "corpus.json")
        json.dump({"schema": "oab-asr-corpus/1", "items": items}, open(cp, "w"))
        rp = os.path.join(tmp, "rule.json")
        args = ["--source-field", "clip", "--level-field", "category"]
        t = subprocess.run([py, "-I", os.path.join(HERE, "judge.py"), "template", "--rehearsal", "--corpus", cp, "--out", rp,
                            "--config", "p=zipformer-en-int8+punct-phase1:2"] + args, capture_output=True, text=True)
        rule_ = json.load(open(rp))
        cfg = rule_["configurations"][0]
        stamp = {"scoring_code_sha256": rescore.scoring_code_sha256(), "scoring_deps": rescore.scoring_deps(),
                 "rescore_corpus_sha256": rule_["corpus"]["sha256"], "rescored_utc": "x"}
        jl = os.path.join(tmp, "rescored.jsonl")
        with open(jl, "w") as f:
            for n, it in enumerate(items):
                r = row(cfg, it["id"], n % 3, 20)
                r.update(stamp, reference_sha256={it["id"]: judge.sha256_file(os.path.join(tmp, it["ref"]))})
                for k in ("corpus_sha256", "source", "music_level"):
                    r.pop(k)
                f.write(json.dumps(r) + "\n")
        outs = []
        for i in (1, 2):
            od = os.path.join(tmp, f"out{i}")
            p = subprocess.run([py, "-I", os.path.join(HERE, "judge.py"), "judge", "--rehearsal", "--rule", rp, "--corpus", cp,
                                "--out-dir", od, jl] + args, capture_output=True, text=True)
            outs.append((p.returncode, p.stdout, {n: open(os.path.join(od, n), "rb").read() for n in sorted(os.listdir(od))}
                         if os.path.isdir(od) else p.stderr))
        check("template --rehearsal: the judged run and decision say rehearsal, not step 6 or D47",
              rule_.get("judged_run", "").startswith("rehearsal") and rule_.get("decision", "").startswith("none")
              and "step 6" not in rule_["judged_run"], rule_.get("judged_run"))
        import run
        check("template: endpoint rules are run.py's defaults (run.ENDPOINT_RULES_S)",
              cfg["endpoint_rules_s"] == list(run.ENDPOINT_RULES_S) and cfg["threads"] == 2)
        ok = t.returncode == 0 and outs[0][0] == 0
        check("end to end: template, then judge exits 0", ok, "" if ok else t.stderr + outs[0][1][:200])
        check("end to end: two runs give byte-identical files and output",
              outs[0][1:] == outs[1][1:] and len(outs[0][2]) == 2 and all(n.startswith("REHEARSAL-") for n in outs[0][2]))
        h = subprocess.run([py, "-I", os.path.join(HERE, "judge.py"), "sha256", rp], capture_output=True, text=True)
        check("sha256 prints the rule file's hash", h.stdout.split()[0] == judge.sha256_file(rp))
        p = subprocess.run([py, "-I", os.path.join(HERE, "judge.py"), "judge", "--rule", rp, "--corpus", cp, "--out-dir",
                            os.path.join(tmp, "out3"), jl], capture_output=True, text=True)
        check("end to end: the rehearsal rule outside --rehearsal exits 2 with REFUSING, and writes nothing",
              p.returncode == 2 and "REFUSING" in p.stderr and not os.path.exists(os.path.join(tmp, "out3")))
        t2 = subprocess.run([py, "-I", os.path.join(HERE, "judge.py"), "template", "--corpus", cp, "--out", rp],
                            capture_output=True, text=True)
        check("template refuses to overwrite a rule file", t2.returncode == 2 and "REFUSING" in t2.stderr)
        p1 = os.path.join(tmp, "p1.json")
        subprocess.run([py, "-I", os.path.join(HERE, "judge.py"), "template", "--corpus", cp, "--out", p1], capture_output=True)
        p = subprocess.run([py, "-I", os.path.join(HERE, "judge.py"), "judge", "--rule", p1, "--corpus", cp, "--out-dir",
                            os.path.join(tmp, "out4"), jl], capture_output=True, text=True)
        check("a Phase 1 template is refused until its FILL IN fields are filled", p.returncode == 2 and "FILL IN" in p.stderr)
    finally:
        shutil.rmtree(tmp)


def phase1_end_to_end_tests():
    """The command on a Phase 1 rule: frozen in a DECISIONS.md stand-in, judged; then
    the rule edited after the results, and a reference corrected, are refused."""
    py = sys.executable
    J = [py, "-I", os.path.join(HERE, "judge.py")]
    tmp = tempfile.mkdtemp(prefix="oab-judge-test-")
    try:
        items = []
        for s in range(40):
            for lv in LEVELS:
                iid = f"s{s:02d}-{lv}"
                items.append({"id": iid, "kind": "speech", "source": f"film{s:02d}", "music_level": lv,
                              "ref": iid + ".ref.json", "audio": iid + ".wav"})
                json.dump(dict(VERIFIED, schema="oab-asr-ref/1", words=[["hello", 0, 1]] * 30),
                          open(os.path.join(tmp, iid + ".ref.json"), "w"))
        cp = os.path.join(tmp, "corpus.json")
        json.dump({"schema": "oab-asr-corpus/1", "items": items, "music_levels": list(LEVELS)}, open(cp, "w"))
        rp = os.path.join(tmp, "rule.json")
        cfgs = sum((["--config", f"c{i}=zipformer-en-int8+punct-phase1{'' if i == 0 else '-fast'}:{2 + i}"] for i in range(2)), [])
        t = subprocess.run(J + ["template", "--corpus", cp, "--out", rp] + cfgs, capture_output=True, text=True)
        rule_ = json.load(open(rp))
        rule_.update(frozen_by="a person", frozen_utc=FROZEN)
        rule_["bootstrap"]["seed"] = 7
        rule_["corpus"].update(max_ref_words_per_source=300, level_assignment="a person listens to each scene")
        for x in rule_["corpus"]["music_levels"]:
            x["band"] = f"{x['label']} band"
        json.dump(rule_, open(rp, "w"), indent=1)
        sha = judge.sha256_file(rp)
        dp = os.path.join(tmp, "DECISIONS.md")
        open(dp, "w").write(f"{judge.D47_ROW} T = 95% ... {judge.MARK} `{sha}`. | basis |\n")
        stamp = {"scoring_code_sha256": rescore.scoring_code_sha256(), "scoring_deps": rescore.scoring_deps(),
                 "rescore_corpus_sha256": rule_["corpus"]["sha256"], "corpus_sha256": rule_["corpus"]["sha256"]}
        jl = os.path.join(tmp, "rescored.jsonl")
        with open(jl, "w") as f:
            for n, (_w, r) in enumerate(rows_for(rule_["configurations"][0], BONF_PAT)):
                r.update(stamp, reference_sha256={r["items"][0]: judge.sha256_file(os.path.join(tmp, r["items"][0] + ".ref.json"))})
                f.write(json.dumps(r) + "\n")

        def judge_(rule_path, out):
            return subprocess.run(J + ["judge", "--rule", rule_path, "--corpus", cp, "--decisions", dp,
                                       "--out-dir", os.path.join(tmp, out), jl], capture_output=True, text=True)
        p = judge_(rp, "o1")
        check("phase 1 end to end: the rule D47 records is judged (exit 0); k = 2 at 99%, the other configuration NOT RUN",
              t.returncode == 0 and p.returncode == 0 and "Criterion 4: **NOT MET**" in p.stdout and "99/100" in p.stdout
              and "the one D47 item (e) records" in p.stdout, (t.stderr + p.stderr)[-400:].replace("\n", " "))
        r2 = dict(rule_, configurations=rule_["configurations"][:1])
        rp2 = os.path.join(tmp, "rule-k1.json")
        json.dump(r2, open(rp2, "w"), indent=1)
        p = judge_(rp2, "o2")
        check("phase 1 end to end: the rule edited after the results (k 2 -> 1) is REFUSED, not judged",
              p.returncode == 2 and "REFUSING" in p.stderr and "D47 item (e) records" in p.stderr
              and not os.path.exists(os.path.join(tmp, "o2")), p.stderr[-300:].replace("\n", " "))
        ref = json.load(open(os.path.join(tmp, "s00-quiet.ref.json")))
        ref["words"] = [["goodbye", 0, 1]] * 30
        json.dump(ref, open(os.path.join(tmp, "s00-quiet.ref.json"), "w"))
        p = judge_(rp, "o3")
        check("phase 1 end to end: a reference corrected after scoring (same word count) is REFUSED until re-scored",
              p.returncode == 2 and "another version of its reference" in p.stderr, p.stderr[-300:].replace("\n", " "))
    finally:
        shutil.rmtree(tmp)


if __name__ == "__main__":
    verdict_tests()
    bonferroni_tests()
    guard_tests()
    cannot_count_tests()
    refusal_tests()
    scope_tests()
    sweep_tests()
    attempt_tests()
    record_tests()
    load_tests()
    gpu_rule_tests()
    reference_tests()
    field_type_tests()
    corpus_level_tests()
    rehearsal_tests()
    determinism_tests()
    cluster_tests()
    harness_field_tests()
    end_to_end_tests()
    phase1_end_to_end_tests()
    print(f"\n{len(FAILS)} failure(s)" + (": " + ", ".join(FAILS) if FAILS else ""))
    sys.exit(1 if FAILS else 0)

"""Spike-local checks of the Phase 1 accuracy judge (harness/judge.py).

  $PY -I harness/test_judge.py

Run by hand; NOT part of make check (this directory is outside the Go module).
Pure except the last check: synthetic rule files, corpora and rescored rows,
judged by judge.evaluate(); the end-to-end check writes a synthetic corpus to
a temporary directory outside the repo and runs the command twice.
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
BONF_PAT = (0, 1, 2, 3, 5, 10)         # ~96.3%: PASS at 95% one-sided, UNDECIDED at 99%


def corpus(nsrc=40, words=(30, 30, 30), levels=LEVELS, verified=True, **over):
    """nsrc sources, each with one 'scene' per level; returns judge.corpus_view."""
    items, refs = [], {}
    for s in range(nsrc):
        for lv, w in zip(levels, words):
            iid = f"s{s:02d}-{lv}"
            items.append({"id": iid, "kind": "speech", "source": f"film{s:02d}", "music_level": lv, "ref": iid + ".ref.json"})
            refs[iid + ".ref.json"] = dict(VERIFIED if verified else {}, words=[["word", 0, 1]] * w)
    items.append({"id": "reel", "kind": "nonspeech", "category": "score"})
    c = {"schema": "oab-asr-corpus/1", "items": items}
    for iid, kv in over.items():
        for it in items:
            if it["id"] == iid:
                it.update(kv)
    return judge.corpus_view(c, "e" * 64, lambda rel: (refs[rel], judge.hashlib.sha256(rel.encode()).hexdigest()))


def rule(cfgs=(PRIMARY,), **kw):
    r = {"schema": judge.SCHEMA, "purpose": "phase1", "frozen_by": "a person", "frozen_utc": "2026-12-14T12:00:00+00:00",
         "mode": "clips", "judged_run": "step 6", "threshold_accuracy": 0.95, "alpha": 0.05, "configurations": [dict(c) for c in cfgs],
         "bootstrap": {"unit": "source", "resamples": 10000, "seed": 7},
         "corpus": {"sha256": "e" * 64, "min_sources": 40, "min_sources_per_level": 12, "max_ref_words_per_source": 300,
                    "music_levels": [{"label": x, "band": f"{x} band"} for x in LEVELS],
                    "level_assignment": "a person listens to each scene"},
         "guards": {"level_floor_gap": 0.05, "held_lost_share_max": 0.01},
         "host": {"cpu_model_contains": "N100", "no_nvidia_gpu": True},
         "scoring_code_sha256": dict(HASHES), "scoring_deps": dict(DEPS), "judge_sha256": JUDGE_SHA}
    for k, v in kw.items():
        r[k] = v
    return r


def row(cfg, item, errors, words, threads=2, **kw):
    src, _, lv = item.partition("-")
    r = {"kind": "speech", "engine": cfg["engine"], "gate_params": cfg["gate_params"], "punct_params": cfg["punct_params"],
         "endpoint_rules_s": cfg["endpoint_rules_s"], "threads": threads, "items": [item], "loops": 1,
         "sub": errors, "del": 0, "ins": 0, "ref_words": words, "flags": ["HOST_CONTENDED"],
         "reference": {"human_verified": True}, "host": {"cpu": "Intel(R) N100", "nvidia_gpus_loaded": 0},
         "load": {"status": "HELD", "problems": []}, "rescored_utc": "2026-12-20T00:00:00+00:00",
         "scoring_code_sha256": dict(HASHES), "scoring_deps": dict(DEPS), "rescore_corpus_sha256": "e" * 64,
         "corpus_sha256": "e" * 64, "source": "film" + src[1:], "music_level": lv,
         "cpu_core_s_per_audio_s": 0.7, "rtf": 0.2}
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


def ev(r=None, cv=None, rows=None, threads=None, rehearsal=False, disk=None):
    return judge.evaluate(r or rule(), "f" * 64, cv or corpus(), rows if rows is not None else rows_for(PRIMARY, PASS_PAT),
                          threads, rehearsal, disk or DISK)


def refused(name, fn, want):
    try:
        fn()
    except judge.Refuse as e:
        hit = any(want in p for p in e.problems)
        check(name, hit, "; ".join(e.problems)[:300])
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
    c1 = cfg_of(ev(rows=rows))
    others = [dict(PRIMARY, id=f"other{i}", engine=f"eng-{i}") for i in range(4)]
    res5 = ev(r=rule([PRIMARY] + others), rows=rows)
    c5 = cfg_of(res5)
    check("k = 1: one-sided 95% bound -> PASS", c1["verdict"] == "PASS" and (c1["lower_rank"], c1["upper_rank"]) == (500, 9500),
          f"{c1['lower']} ranks {c1['lower_rank']}/{c1['upper_rank']}")
    check("k = 5 (four declared, never run): one-sided 99% bound -> the same rows UNDECIDED",
          c5["verdict"] == "UNDECIDED" and res5["rule"]["k"] == 5 and res5["rule"]["confidence"] == "99/100"
          and (c5["lower_rank"], c5["upper_rank"]) == (100, 9900) and c5["lower"] < c1["lower"], f"{c5['lower']}")
    check("a declared configuration with no rows is NOT RUN and still counts in k",
          [c["verdict"] for c in res5["configurations"]].count("NOT RUN") == 4)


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
    sup = dict(PRIMARY, threads="supplied")
    refused("supplied threads not given", lambda: ev(r=rule([sup])), "give --threads primary=N")
    refused("--threads for an unknown configuration", lambda: ev(r=rule([sup]), threads={"primary": 2, "x": 2}), "'x'")
    refused("--threads for a configuration the rule fixed", lambda: ev(threads={"primary": 4}), "fixed its thread count")


def scope_tests():
    rows = rows_for(PRIMARY, PASS_PAT)
    other = row(dict(PRIMARY, engine="eng-z"), "s00-quiet", 30, 30, flags=["NOT_RESCORED"], loops=3)
    params = row(dict(PRIMARY, punct_params={"M": 0}), "s00-quiet", 30, 30)
    res = ev(rows=rows + [("x.jsonl:1", other), ("x.jsonl:2", params), ("x.jsonl:3", dict(other, kind="nonspeech"))])
    c = cfg_of(res)
    check("an undeclared configuration (other engine, or declared engine with other parameters) is never judged or refused",
          c["verdict"] == "PASS" and c["rows"] == 120 and len(res["ignored_rows"]) == 3, str(res["ignored_rows"]))
    sup = dict(PRIMARY, threads="supplied")
    rows = rows_for(PRIMARY, PASS_PAT) + rows_for(PRIMARY, FAIL_PAT, threads=1)
    res = ev(r=rule([sup]), rows=rows, threads={"primary": 2})
    c = cfg_of(res)
    check("supplied threads: the given count is judged, every count is listed",
          c["verdict"] == "PASS" and c["threads"] == 2 and [t["threads"] for t in c["thread_counts"]] == [1, 2]
          and c["thread_counts"][0]["accuracy"] < 0.9 and "supplied" in c["threads_from"])
    res = ev(r=rule([sup]), rows=rows, threads={"primary": 4})
    check("supplied threads with no rows at that count -> NOT RUN", cfg_of(res)["verdict"] == "NOT RUN")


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
                r.update(stamp)
                for k in ("corpus_sha256", "source", "music_level"):
                    r.pop(k)
                f.write(json.dumps(r) + "\n")
        outs = []
        for i in (1, 2):
            od = os.path.join(tmp, f"out{i}")
            p = subprocess.run([py, "-I", os.path.join(HERE, "judge.py"), "judge", "--rehearsal", "--rule", rp, "--corpus", cp,
                                "--out-dir", od, jl] + args, capture_output=True, text=True)
            outs.append((p.returncode, p.stdout, {n: open(os.path.join(od, n), "rb").read() for n in sorted(os.listdir(od))}))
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


if __name__ == "__main__":
    verdict_tests()
    bonferroni_tests()
    guard_tests()
    cannot_count_tests()
    refusal_tests()
    scope_tests()
    rehearsal_tests()
    determinism_tests()
    cluster_tests()
    harness_field_tests()
    end_to_end_tests()
    print(f"\n{len(FAILS)} failure(s)" + (": " + ", ".join(FAILS) if FAILS else ""))
    sys.exit(1 if FAILS else 0)

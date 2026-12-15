"""Re-score saved runs against the CURRENT references and scoring code,
without re-running the engines.

  python harness/rescore.py --corpus C.json results/results-*.jsonl --out results/rescored.jsonl

Every emission an engine made is kept, with its harness timestamp, in
results/private/<run>.transcript.json. So when a reference is corrected and
marked human-verified, or the scoring code changes, a run can be scored again
without being repeated. CPU, RTF, RSS and media-load figures are copied
unchanged, because they do not depend on the reference. Lag, WER, revisions
and the reference block are recomputed, and the row gets `rescored_utc`.
Speech rows whose transcript is missing are copied as they are, with the flag
NOT_RESCORED.

Punctuation-policy metrics (run.policy_metrics) are recomputed too. When
tools/punct_oracle.py has written <run_id>.oracle.json (in --oracle-dir, or
next to the transcript), the row also gets punct_q_oracle (final display
against the same model with full segment context on the run's own
segmentation) and punct_q_ceiling (that oracle against the reference). The
oracle is computed after the run, so its cost is in no measured figure.

Gate figures (run.gate_metrics: held reference words, raw WER, release delay)
are recomputed for every sherpa row with raw events, gated or not.

Patron load (README.md "Running Phase 1 on the N100" step 6): with
--load-report FILE (repeatable; cmd/patron-loadgen's report, written only when
the generator stops, so after the rows) every row whose engine run overlaps a
report, every other row of the same harness invocation, and every row run.py
--load-report declared gets a `load` block and, when the load is not shown to
have held over the row, LOAD_NOT_HELD / LOAD_NOT_COVERED / LOAD_REPORT_MISMATCH
/ LOAD_TARGET_UNVERIFIED / LOAD_REPORT_MISSING (harness/load_report.py has
the rules and the clock basis). A row with none of these is left as it is. A declared report that
exists at the declared path (absolute, or relative to the row file) is read
without --load-report.

Scoring stamp (D47 (e), docs/research/asr-accuracy-threshold.md Appendix E
rule 4): every row this run re-scores or re-derives gets the full sha256 of
the scoring code it ran (scoring_code_sha256: SCORING_CODE, each module whose
code can change a figure harness/judge.py reads), the version of the one
library the normalisation calls (scoring_deps: num2words), and the sha256 of
the --corpus file it scored against (rescore_corpus_sha256), and, on a speech
row, the sha256 of each reference file it scored against (reference_sha256:
item id -> sha256), so a reference corrected afterwards shows even when its
word count is unchanged (Appendix E rule 10). A row copied
without re-scoring (NOT_RESCORED, or a non-speech row with no transcript)
has any earlier stamp removed, so no stamp ever names code that did not
compute the row.
"""
import argparse
import datetime as dt
import importlib.metadata
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import load_report  # noqa: E402
import metrics  # noqa: E402
import run  # noqa: E402

# Every module whose code can change a figure the judge reads: normalisation and WER
# (metrics), reference loading, long-run and gate scoring (run, refs, event_gate), the
# rescoring itself, and the load verdict (load_report).
SCORING_CODE = ("harness/metrics.py", "harness/rescore.py", "harness/run.py", "harness/load_report.py",
                "tools/refs.py", "engines/event_gate.py")
STAMP_FIELDS = ("scoring_code_sha256", "scoring_deps", "rescore_corpus_sha256", "reference_sha256")


def scoring_code_sha256():
    """Full sha256 of each SCORING_CODE file as it is on disk now."""
    return {rel: run.sha256(os.path.join(run.SPIKE, rel)) for rel in SCORING_CODE}


def scoring_deps():
    try:
        n2w = importlib.metadata.version("num2words")
    except importlib.metadata.PackageNotFoundError:
        n2w = None  # metrics.py then leaves digits as they are: a different normalisation
    return {"num2words": n2w}


def scoring_stamp(corpus_path):
    return {"scoring_code_sha256": scoring_code_sha256(), "scoring_deps": scoring_deps(),
            "rescore_corpus_sha256": run.sha256(corpus_path)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--long-lag-window-s", type=float, default=30.0)
    ap.add_argument("--force-per-loop", action="store_true",
                    help="score long runs with the per-loop alignment even when a full one is affordable (to check it)")
    ap.add_argument("--oracle-dir", action="append", default=[],
                    help="directory holding <run_id>.oracle.json from tools/punct_oracle.py (repeatable; "
                         "the transcript's own directory is always searched)")
    ap.add_argument("--load-report", action="append", default=[],
                    help="cmd/patron-loadgen JSON report the rows ran under (repeatable; step 6); see harness/load_report.py")
    ap.add_argument("--load-clock-skew-s", type=float, default=1.0,
                    help="largest offset assumed between the generator's and the harness host's wall clocks when they are "
                         "two hosts (check both are NTP-synchronised); unused on one host")
    ap.add_argument("--load-margin-s", type=float, default=None,
                    help="load the report must show past each row's end (default: the report's window, 60 s, step 6's wait)")
    ap.add_argument("--load-require-audio", type=int, default=load_report.REQUIRE["audio"],
                    help="least audio clients the generator must have been asked for (step 6: %(default)s)")
    ap.add_argument("--load-require-captions", type=int, default=load_report.REQUIRE["captions"],
                    help="least caption clients the generator must have been asked for (step 6: %(default)s)")
    ap.add_argument("jsonl", nargs="+")
    a = ap.parse_args()
    items = {i["id"]: i for i in run.load_corpus(a.corpus, [])}
    stamp = scoring_stamp(a.corpus)  # hashed once, before any row: the code this process imported
    attached = iter(load_attachments(a))
    out = open(a.out, "w")
    n = 0

    def emit(r, att, scored, ref_sha=None):
        for k in STAMP_FIELDS:
            r.pop(k, None)
        if scored:
            r.update(stamp)
            if ref_sha is not None:
                r["reference_sha256"] = ref_sha
        v, how = att
        if how == "missing":
            load_report.apply(r, load_report.missing(r))
        elif v is not None:
            load_report.apply(r, load_report.check(r, v, how, a.load_clock_skew_s, a.load_margin_s,
                                                       {"audio": a.load_require_audio, "captions": a.load_require_captions}))
        if how:
            ld = r["load"]
            print(f"load {r['run_id']}: {ld['status']} {' '.join(ld['problems'])} (report {ld['report']}, {how}; "
                  f"audio min {ld.get('audio_connected_min')}, captions min {ld.get('captions_subscribed_min')})",
                  file=sys.stderr)
        out.write(json.dumps(r) + "\n")

    for path in a.jsonl:
        base = os.path.dirname(os.path.abspath(path))
        for line in open(path):
            if not line.strip():
                continue
            r = json.loads(line)
            att = next(attached)
            tp = os.path.join(base, r.get("transcript_file", ""))
            if r["kind"] != "speech":
                # no reference to score against; re-derive the rewrite counts and the policy flags
                if os.path.exists(tp):
                    tj = json.load(open(tp))
                    ns = metrics.score_nonspeech([tuple(e) for e in tj["events"]])
                    if r.get("engine_type") == "sherpa":
                        r.update(run.gate_metrics([tuple(e) for e in tj.get("raw") or []], tj.get("gate"), None,
                                                  r.get("engine_stats") or {}, r["audio_s"] + r["tail_s"],
                                                  tj.get("raw_ts")))
                    r.update({k: ns[k] for k in ("revisions_display", "prefix_violations", "visible_rewrites")})
                    flags = set(r["flags"]) - {"PREFIX_VIOLATION", "FROZEN_CONFLICT", "PUNCT_MISMATCH", "UNDECLARED_REVISIONS",
                                              "GATE_ORDER_VIOLATION", "GATE_PREFIX_VIOLATION"}
                    if r.get("declared_revises") is False and ns["revisions_display"]:
                        flags.add("UNDECLARED_REVISIONS")
                    r["flags"] = sorted(flags | set(run.policy_flags(r)) | set(run.gate_flags(r)))
                emit(r, att, os.path.exists(tp))
                continue
            if not os.path.exists(tp):
                r["flags"] = sorted(set(r["flags"]) | {"NOT_RESCORED"})
                emit(r, att, False)
                continue
            tj = json.load(open(tp))
            ev = [tuple(e) for e in tj["events"]]
            ext = [tuple(e) for e in tj["ext"]] if tj.get("ext") else None
            raw = [tuple(e) for e in tj["raw"]] if tj.get("raw") else None
            oracle = None
            for d in a.oracle_dir + [os.path.dirname(tp)]:
                op = os.path.join(d, r["run_id"] + ".oracle.json")
                if os.path.exists(op):
                    oracle = json.load(open(op))
                    break
            its = [items[i] for i in r["items"]]
            ref_sha = {it["id"]: run.sha256(it["ref_path"]) for it in its}  # the files load_ref reads below
            loops = r.get("loops", 1)
            words, ends, refs, off, rtoks, rspans = [], [], [], 0.0, [], []
            for _ in range(loops):
                for it in its:
                    ref, w, en = run.load_ref(it)
                    refs.append(ref)
                    rtoks += [x for x, _s, _e in ref["words"]]
                    words += w
                    ends += [x + off for x in en]
                    rspans += run.ref_word_spans(ref, off)
                    off += len(run.read_wav16(it["audio_path"])) / 32000.0
            if loops == 1:
                sc = metrics.score_speech(ev, words, ends)
            else:
                loop_s = off / loops
                old = r.get("windows") or []
                sc, win = run.score_long({"texts": ev, "series": []}, words, ends, loop_s, loops,
                                         (old[1]["from_s"] - old[0]["from_s"]) if len(old) > 1 else 600,
                                         a.long_lag_window_s, a.force_per_loop)
                for w, o in zip(win, old):
                    w["rss_mb_last"], w["cpu_cores"] = o.get("rss_mb_last"), o.get("cpu_cores")
                r["windows"] = win
                r["long_alignment"] = sc.get("alignment")
                r.update(run.drift(win))
            verified = all(run.refs_tool.verified(x) for x in refs)
            r["reference"] = run.reference_block(its, refs)
            flags = set(r["flags"]) - {"REFERENCE_NOT_HUMAN_VERIFIED", "PREFIX_VIOLATION", "STABLE_VIOLATION",
                                       "FROZEN_CONFLICT", "PUNCT_MISMATCH", "UNDECLARED_REVISIONS",
                                       "GATE_ORDER_VIOLATION", "GATE_PREFIX_VIOLATION",
                                       "NOT_RESCORED"}  # an earlier rescore without the transcript
            if not verified:
                flags.add("REFERENCE_NOT_HUMAN_VERIFIED")
            if r.get("declared_revises") is False and sc["revisions_display"]:
                flags.add("UNDECLARED_REVISIONS")
            r.update(run.policy_metrics(ev, ext, raw, words, ends, rtoks, sc, oracle))
            r["oracle"] = "yes" if oracle is not None else None
            flags |= set(run.policy_flags(r))
            if r.get("engine_type") == "sherpa":
                r.update(run.gate_metrics(raw or [], tj.get("gate"), words, r.get("engine_stats") or {}, r["audio_s"] + r["tail_s"],
                                          tj.get("raw_ts"), rspans))
                flags |= set(run.gate_flags(r))
            r["flags"] = sorted(flags)
            r.update({
                "word_lag_s": run.summarise_lags(sc["lags"]),
                "first_appearance_lag_s_p50": metrics.pct(sc["first_lags"], .5),
                "word_lags_ms": [round(x * 1000) for x in sc["lags"]],
                "display_stable_lag_s": run.summarise_lags(sc["display_lags"]),
                "display_stable_lags_ms": [round(x * 1000) for x in sc["display_lags"]],
                "wer": round(sc["wer"], 4) if sc["wer"] is not None else None, "ref_words": sc["ref_words"],
                "sub": sc["sub"], "del": sc["del"], "ins": sc["ins"], "matched_words": sc["matched"],
                "revisions_words": sc["revisions_words"], "revisions_display": sc["revisions_display"],
                "text_updates": sc["updates"], "has_punct": sc["has_punct"], "has_mixed_case": sc["has_mixed_case"],
                "rescored_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            })
            emit(r, att, True, ref_sha)
            n += 1
    out.close()
    print(f"rescored {n} speech rows -> {a.out}", file=sys.stderr)


def load_attachments(a):
    """Read every input row once (the attachment needs them all: a row is also
    attached through another row of its harness invocation) and the reports;
    return, in input order, the (report view, how) each row is checked against."""
    todo = []
    for path in a.jsonl:
        base = os.path.dirname(os.path.abspath(path))
        todo += [(base, json.loads(line)) for line in open(path) if line.strip()]
    declared = [os.path.join(b, r["load_report_declared"]) for b, r in todo if r.get("load_report_declared")]
    views, seen = [], set()
    for p in a.load_report + [d for d in declared if os.path.exists(d)]:
        if os.path.realpath(p) in seen:
            continue
        seen.add(os.path.realpath(p))
        try:
            views.append(load_report.load(p))
        except (OSError, ValueError, KeyError) as e:
            sys.exit(f"rescore.py: load report {p}: {e}")
    return load_report.attach([r for _b, r in todo], views, a.load_clock_skew_s)


if __name__ == "__main__":
    main()

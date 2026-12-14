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
"""
import argparse
import datetime as dt
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import metrics  # noqa: E402
import run  # noqa: E402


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
    ap.add_argument("jsonl", nargs="+")
    a = ap.parse_args()
    items = {i["id"]: i for i in run.load_corpus(a.corpus, [])}
    out = open(a.out, "w")
    n = 0
    for path in a.jsonl:
        base = os.path.dirname(os.path.abspath(path))
        for line in open(path):
            if not line.strip():
                continue
            r = json.loads(line)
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
                out.write(json.dumps(r) + "\n")
                continue
            if not os.path.exists(tp):
                r["flags"] = sorted(set(r["flags"]) | {"NOT_RESCORED"})
                out.write(json.dumps(r) + "\n")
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
                                       "GATE_ORDER_VIOLATION", "GATE_PREFIX_VIOLATION"}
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
            out.write(json.dumps(r) + "\n")
            n += 1
    out.close()
    print(f"rescored {n} speech rows -> {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()

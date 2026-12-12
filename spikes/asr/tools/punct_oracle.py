"""Full-context punctuation oracle for saved runs (post-hoc; NOT a measurement).

  $PY -I tools/punct_oracle.py --out-dir results/freeze/rt/private results/freeze/rt/results-*.jsonl

For each speech row, takes the run's own FINAL raw segments - the child's
"raw" lines with end=true, or, for runs that predate them, each segment's final
text lower-cased with [.,?!;:] stripped - and runs the punctuation model ONCE
per segment (num_threads=1). The result is what the same model says with the
whole segment as context, on that run's own segmentation: the ceiling a commit
policy can approach. It is written as <run_id>.oracle.json (private: it holds
transcript text) for rescore.py, which scores the run's final display against
it (punct_q_oracle) and it against the reference (punct_q_ceiling).

It runs after the measurement, in its own process, so its cost is in no
measured row. It never writes into results/baseline*/ (pass --out-dir).
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SPIKE = os.path.dirname(HERE)
CACHE = os.environ.get("ASR_SPIKE_CACHE", os.path.expanduser("~/.cache/oab-asr-spike"))
PUNCT = "sherpa-onnx-online-punct-en-2024-08-06"
_STRIP = re.compile(r"[.,?!;:]")


def load_model(threads=1):
    import sherpa_onnx
    d = os.path.join(CACHE, "models", PUNCT)
    p = sherpa_onnx.OnlinePunctuation(sherpa_onnx.OnlinePunctuationConfig(
        model_config=sherpa_onnx.OnlinePunctuationModelConfig(
            cnn_bilstm=f"{d}/model.int8.onnx", bpe_vocab=f"{d}/bpe.vocab", num_threads=threads, provider="cpu")))
    p.add_punctuation_with_case("warm up")
    return p


def final_segments(tj):
    """[(seg, raw_text)] in display order, from a transcript JSON."""
    if tj.get("raw"):
        segs = [(seg, raw) for _t, seg, _a, raw, end in tj["raw"] if end]
        if segs:
            return segs, "raw end events"
    last, order = {}, []
    for _t, seg, final, text in tj["events"]:
        if seg not in last:
            order.append(seg)
        last[seg] = text
    return [(s, " ".join(_STRIP.sub("", last[s]).lower().split())) for s in order if last[s].strip()], \
        "final text, marks stripped (run predates raw events)"


def oracle_tokens(model, segs):
    """(tokens, seg_first): the concatenated model output and the index of
    each segment's first token."""
    toks, first = [], []
    for _seg, raw in segs:
        words = raw.lower().split()
        if words:
            first.append(len(toks))
            toks += model.add_punctuation_with_case(" ".join(words)).split()
    return toks, first


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out-dir", default="", help="where <run_id>.oracle.json goes (default: next to the transcript)")
    ap.add_argument("--cpu", type=int, default=None, help="pin this process to one CPU")
    ap.add_argument("jsonl", nargs="+")
    a = ap.parse_args()
    if a.cpu is not None:
        os.sched_setaffinity(0, {a.cpu})
    model = load_model(1)
    protected = [os.path.realpath(os.path.join(SPIKE, "results", d)) for d in ("baseline", "baseline-v1-superseded")]
    n = 0
    for path in a.jsonl:
        base = os.path.dirname(os.path.abspath(path))
        for line in open(path):
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("kind") != "speech" or not r.get("transcript_file"):
                continue
            tp = os.path.join(base, r["transcript_file"])
            if not os.path.exists(tp):
                print(f"punct_oracle: {r['run_id']}: transcript missing, skipped", file=sys.stderr)
                continue
            od = a.out_dir or os.path.dirname(tp)
            rod = os.path.realpath(od)
            if any(rod == p or rod.startswith(p + os.sep) for p in protected):
                sys.exit(f"punct_oracle: REFUSING to write into {od} (baseline results are read-only); pass --out-dir")
            os.makedirs(od, exist_ok=True)
            tj = json.load(open(tp))
            segs, src = final_segments(tj)
            toks, first = oracle_tokens(model, segs)
            out = {"run_id": r["run_id"], "model": PUNCT, "num_threads": 1, "source": src,
                   "segments": [[s, len(raw.split())] for s, raw in segs], "tokens": toks, "seg_first": first}
            json.dump(out, open(os.path.join(od, r["run_id"] + ".oracle.json"), "w"))
            n += 1
    print(f"punct_oracle: wrote {n} oracle file(s)", file=sys.stderr)


if __name__ == "__main__":
    main()

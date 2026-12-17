"""sherpa-onnx online-transducer engine child for the ASR spike harness.

Protocol (the same for every engine, see README.md "Engine protocol"):
  stdin : raw S16LE mono 16 kHz PCM, written by the harness in 10 ms blocks
          paced in real time; EOF ends the stream.
  stdout: one JSON object per line, flushed immediately:
          {"ev":"ready","load_s":...,"revises":B}          once, after model load;
                                                           revises = whether text
                                                           already shown can change
          {"ev":"text","seg":N,"final":false,"text":"..."} whenever segment N's
                                                           displayed text changes
          {"ev":"text","seg":N,"final":true,"text":"..."}  when segment N ends
          {"ev":"stats", ...}                              once, after EOF
The harness timestamps each line on arrival; this process never reports times
that the harness uses for lag.

Decoding is greedy_search (append-only for transducers). Endpoint detection is
ON; at an endpoint the segment is finalised and the stream state is reset, which
is what a multi-hour show needs.

Punctuation: with --punct-dir the sherpa-onnx online punctuation+casing model
(CNN-BiLSTM, run at --punct-threads, default 1) is driven by a commit policy
from engines/punct_policy.py (--punct-mode, parameters in --punct-opts):
every (the whole open segment re-punctuated on every change; the baseline),
endpoint (punctuated once at segment end), freeze-append, freeze-tail and
freeze-prov (see punct_policy.py and README.md "Punctuation modes"). Its
compute time is inside this process, so it is inside the measured lag.
"revises" in the ready line is the mode's own declaration (punct_policy.REVISES):
false only for freeze-append (and for no punctuation model), whose every update
is a string-prefix extension of the segment's previous text as displayed; the
child counts any update that is not (prefix_violation in stats).

Spike diagnostics beyond the protocol above (NOT D47's contract):
  * every text line also carries "stable": the number of leading display tokens
    the policy promises never to change (the screen-reader region's feed);
  * after the text line(s) of each raw change, and of each segment end:
    {"ev":"raw","seg":N,"a":S,"raw":"...","end":B,"p_ms":X}
    a = audio seconds fed (samples/16000) when the raw text changed, raw = the
    transducer's own text, p_ms = punctuation time spent in that step. The
    harness uses these for raw word lag and tools/punct_replay.py --verify to
    re-drive the policy. An end line also carries "reason" ("silence": rule 1
    or 2; "forced": rule 3, the segment-length limit; "eof") and "seg_s" (audio
    seconds since the recogniser was last reset), and the final text line
    carries the same "reason": a client should start a new line only after a
    silence endpoint (punct_policy.end_reason says how it is told apart).

Gate (D47 "The gate holds back words only when nobody is speaking"; README.md
"Music gate"), OFF unless --gate-kind is given. With it off, every line is what
this child printed before the gate existed. With --gate-kind vad|tag|vad+tag
(--gate-vad PATH, --gate-tagger ARCH:PATH, --gate-labels CSV, --gate-opts,
--gate-threads, default 1), engines/gate_scorer.py scores the audio as it is
fed and engines/event_gate.py decides, per raw word, shown or held, from the
word's token-timestamp span; the punctuation policy is driven with the SHOWN
words only (a held word never reaches it), so revises:false still holds. The
engine decodes all audio either way. Its compute (scorer + decisions + token
spans) is gate_s in stats (wall time) and is INCLUDED in engine_compute_s (so
in RTF); gate_cpu_s beside it is the same work's CPU time on this thread
(time.thread_time; the scorer runs inline at --gate-threads 1), the figure
the gate's CPU bar reads;
gate on, a block's order is: decode, raw line (if the raw text changed, now
with p_ms 0 and "ts"), evidence, decisions, then the policy step/tick on the
gated text with a {"ev":"graw",...} line (the policy's input, same shape as
raw) when the gated text changed; at a segment end: raw end line,
{"ev":"gate","seg":N,"a":S,"n":..,"dec":"SSH..","first":[...],"at":[...],
"rel":[...],"held":[[j,"WORD"],...]} (one code per raw word, times in
samples; event_gate.py has the codes), then the policy's final text and the
graw end line (none when every word was held). --raw-ts alone adds "ts"
([[t0, t1] per word, absolute audio s, or null]) to the raw lines and changes
nothing else, so an ungated control can be replayed with gate placement.

This is a SPIKE child, not D47's engine-child contract: it is Python, so its
CPU includes a Python loop waking every 10 ms that a C product child would not
pay, and its stdout lines (ev/seg/final/text) are not D47's shape (t, revises,
a0/a1, conf). It emits no confidence. Mapping: seg+text ~ one D47 segment
update; revises is declared once in "ready" instead of per line.
"""
import argparse
import json
import sys
import time

import os

import numpy as np
import sherpa_onnx

# python -I does not put the script's directory on sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import event_gate  # noqa: E402
import punct_policy  # noqa: E402


def out(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--encoder", required=True)
    ap.add_argument("--decoder", required=True)
    ap.add_argument("--joiner", required=True)
    ap.add_argument("--tokens", required=True)
    ap.add_argument("--threads", type=int, default=2)
    ap.add_argument("--punct-dir", default="")
    ap.add_argument("--punct-mode", choices=list(punct_policy.MODES), default="every")
    ap.add_argument("--punct-opts", default="", help="policy parameters, e.g. M=1,L=8,H=0.8,MAXNEW=8 (punct_policy.DEFAULTS)")
    ap.add_argument("--punct-threads", type=int, default=1)
    ap.add_argument("--rule1", type=float, default=2.4, help="endpoint: trailing silence (s) with nothing decoded")
    ap.add_argument("--rule2", type=float, default=1.2, help="endpoint: trailing silence (s) after some text")
    ap.add_argument("--rule3", type=float, default=20.0, help="endpoint: max segment length (s)")
    ap.add_argument("--soft-endpoint", type=float, default=0, metavar="SECONDS",
                    help="end a segment at an endpoint WITHOUT resetting the recogniser (a fresh NeMo state loses "
                         "the next words), and reset only at the first endpoint after this many seconds; 0 = always reset")
    ap.add_argument("--block-ms", type=int, default=10)
    ap.add_argument("--raw-ts", action="store_true", help="add per-word token-timestamp spans to the raw lines")
    ap.add_argument("--gate-kind", choices=list(event_gate.KINDS), default="", help="turn the gate on (default off)")
    ap.add_argument("--gate-opts", default="", help="gate parameters, e.g. SV=0.5,PRE=0.6,D=1 (event_gate.DEFAULTS)")
    ap.add_argument("--gate-vad", default="", help="Silero VAD .onnx (kinds vad, vad+tag)")
    ap.add_argument("--gate-tagger", default="", help="ARCH:PATH, ARCH ced|zipformer (kinds tag, vad+tag)")
    ap.add_argument("--gate-labels", default="", help="the tagger's class_labels_indices.csv")
    ap.add_argument("--gate-threads", type=int, default=1, help="tagger num_threads (the VAD runs at 1)")
    a = ap.parse_args()
    mode = a.punct_mode if a.punct_dir else "none"
    try:
        params = punct_policy.parse_opts(mode, a.punct_opts if a.punct_dir else "")
    except ValueError as e:
        ap.error(str(e))
    gparams = None
    if a.soft_endpoint and (a.gate_kind or a.punct_dir):
        ap.error("--soft-endpoint is for a model that punctuates its own text, ungated")
    if a.soft_endpoint:
        a.rule3 = 1e6       # it counts from the last reset, so it would hold forever after 20 s
    if a.gate_kind:
        if a.block_ms != 10:
            ap.error("the gate needs --block-ms 10 (its replay assumes the 10 ms block grid)")
        try:
            gparams = event_gate.parse_opts(a.gate_kind, a.gate_opts)
        except ValueError as e:
            ap.error(str(e))
    elif a.gate_opts or a.gate_vad or a.gate_tagger:
        ap.error("--gate-opts/--gate-vad/--gate-tagger need --gate-kind")

    t0 = time.perf_counter()
    rec = sherpa_onnx.OnlineRecognizer.from_transducer(
        tokens=a.tokens, encoder=a.encoder, decoder=a.decoder, joiner=a.joiner,
        num_threads=a.threads, sample_rate=16000, feature_dim=80,
        decoding_method="greedy_search", provider="cpu",
        enable_endpoint_detection=True, rule1_min_trailing_silence=a.rule1,
        rule2_min_trailing_silence=a.rule2, rule3_min_utterance_length=a.rule3)
    punct = None
    if a.punct_dir:
        cfg = sherpa_onnx.OnlinePunctuationConfig(
            model_config=sherpa_onnx.OnlinePunctuationModelConfig(
                cnn_bilstm=f"{a.punct_dir}/model.int8.onnx", bpe_vocab=f"{a.punct_dir}/bpe.vocab",
                num_threads=a.punct_threads, provider="cpu"))
        punct = sherpa_onnx.OnlinePunctuation(cfg)
    s = rec.create_stream()
    # one warm-up decode on silence so first-call allocation is not charged to the first word
    w = rec.create_stream()
    w.accept_waveform(16000, np.zeros(16000, dtype=np.float32))
    while rec.is_ready(w):
        rec.decode_stream(w)
    if punct:
        punct.add_punctuation_with_case("warm up")
    pc = {"n": 0, "s": 0.0, "max": 0.0, "words": 0, "wmax": 0}

    def model(words):
        p0 = time.perf_counter()
        o = punct.add_punctuation_with_case(" ".join(words))
        dt = time.perf_counter() - p0
        pc["n"] += 1
        pc["s"] += dt
        pc["max"] = max(pc["max"], dt)
        pc["words"] += len(words)
        pc["wmax"] = max(pc["wmax"], len(words))
        return o.split()

    policy = punct_policy.make(mode, model if punct else None, params)
    scorer = None
    if gparams is not None:
        import gate_scorer
        scorer = gate_scorer.Scorer(a.gate_kind, gparams, a.gate_vad, a.gate_tagger, a.gate_labels, a.gate_threads)
        if hasattr(scorer, "tag"):
            scorer.tag.probs(np.zeros(scorer.tag.win, dtype=np.float32))  # warm-up; each window uses a fresh stream
        gate = event_gate.Gate(a.gate_kind, gparams, scorer.sources_for_gate(a.gate_kind, gparams))
        out({"ev": "ready", "load_s": round(time.perf_counter() - t0, 3), "revises": policy.revises,
             "punct_mode": mode, "punct_params": params, "gate_kind": a.gate_kind, "gate_params": gparams})
        return run_gated(a, rec, s, policy, mode, params, pc, scorer, gate, gparams)
    out({"ev": "ready", "load_s": round(time.perf_counter() - t0, 3), "revises": policy.revises,
         "punct_mode": mode, "punct_params": params})

    decode_s = 0.0
    n_decode = 0
    seg = 0
    prev = ""
    samples = 0
    seg_start = 0       # samples at the last recogniser reset (rule-1 resets of empty segments included)
    last_change = 0     # samples at the last raw text change
    blk = 16000 * a.block_ms // 1000 * 2
    done = 0            # --soft-endpoint: characters and words of the recogniser's text in ended segments
    done_words = 0

    def emit(ems, reason=None):
        for e in ems:
            o = {"ev": "text", "seg": seg, "final": e["final"], "text": e["text"], "stable": e["stable"]}
            if e["final"] and reason:
                o["reason"] = reason
            out(o)

    def raw_line(txt, end, p_s0, reason=None):
        o = {"ev": "raw", "seg": seg, "a": samples / 16000, "raw": txt, "end": end,
             "p_ms": round((pc["s"] - p_s0) * 1000, 3)}
        if end:
            o.update(reason=reason, seg_s=round((samples - seg_start) / 16000, 3))
        if a.raw_ts:
            sp = spans_of(rec, s, full())
            o["ts"] = sp and sp[done_words:]
        out(o)

    def full():
        r = rec.get_result(s)
        return (r if isinstance(r, str) else r.text).strip()

    def result():
        return full()[done:].strip()

    rd = sys.stdin.buffer
    while True:
        b = rd.read(blk)
        if not b:
            break
        x = np.frombuffer(b[: len(b) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
        samples += len(x)
        s.accept_waveform(16000, x)
        d0 = time.perf_counter()
        while rec.is_ready(s):
            rec.decode_stream(s)
            n_decode += 1
        decode_s += time.perf_counter() - d0
        txt = result()
        if txt != prev:
            p_s0 = pc["s"]
            emit(policy.step(txt, samples / 16000))
            raw_line(txt, False, p_s0)
            prev = txt
            last_change = samples
        else:
            emit(policy.tick(samples / 16000))
        if rec.is_endpoint(s):
            if txt:
                reason = punct_policy.end_reason((samples - seg_start) / 16000, (samples - last_change) / 16000,
                                                 a.rule2, a.rule3)   # never "forced" with --soft-endpoint
                p_s0 = pc["s"]
                emit(policy.end(txt, samples / 16000, reason), reason)
                raw_line(txt, True, p_s0, reason)
                seg += 1
            if (samples - seg_start) / 16000 >= a.soft_endpoint:
                rec.reset(s)
                seg_start = samples
                done = done_words = 0
            elif txt:
                f = full()
                done, done_words = len(f), len(f.split())
            prev = ""
    # EOF: flush what is buffered (the harness already appended real-time-paced
    # trailing silence, so this only matters for the last few frames)
    s.input_finished()
    d0 = time.perf_counter()
    while rec.is_ready(s):
        rec.decode_stream(s)
        n_decode += 1
    decode_s += time.perf_counter() - d0
    txt = result()
    if txt:
        p_s0 = pc["s"]
        emit(policy.end(txt, samples / 16000, "eof"), "eof")
        raw_line(txt, True, p_s0, "eof")
    st = {"ev": "stats", "audio_s": round(samples / 16000, 3), "decode_s": round(decode_s, 4),
          "n_decode": n_decode, "punct_s": round(pc["s"], 4), "n_punct": pc["n"],
          "punct_ms_max": round(pc["max"] * 1000, 3),
          "punct_in_words_mean": round(pc["words"] / pc["n"], 2) if pc["n"] else None,
          "punct_in_words_max": pc["wmax"],
          "engine_compute_s": round(decode_s + pc["s"], 4), "punct_mode": mode, "punct_params": params}
    st.update(policy.stats())
    out(st)


def spans_of(rec, s, txt):
    """Per-word [t0, t1] (absolute audio s of the word's first and last token,
    1 ms) for the recogniser's current result, or None when the token grouping
    does not reproduce txt's words (the gate then places those words at
    first appearance - event_gate.FALLBACK_LAG)."""
    words, spans = event_gate.group_tokens(rec.tokens(s), rec.timestamps(s), rec.start_time(s))
    return spans if words == txt.split() else None


def run_gated(a, rec, s, policy, mode, params, pc, scorer, gate, gparams):
    """The main loop with the gate on (module docstring: the order of a block)."""
    decode_s = gate_s = gate_cpu_s = 0.0   # gate_s wall (engine_compute_s basis); gate_cpu_s this thread's CPU
    n_decode = 0
    seg = 0
    prev = ""
    gprev = []
    samples = 0
    seg_start = 0
    last_change = 0
    spans = None
    span_miss = 0
    blk = 16000 * a.block_ms // 1000 * 2

    def emit(ems, reason=None):
        for e in ems:
            o = {"ev": "text", "seg": seg, "final": e["final"], "text": e["text"], "stable": e["stable"]}
            if e["final"] and reason:
                o["reason"] = reason
            out(o)

    def raw_line(txt, end, sp, reason=None):
        o = {"ev": "raw", "seg": seg, "a": samples / 16000, "raw": txt, "end": end, "p_ms": 0.0}
        if end:
            o.update(reason=reason, seg_s=round((samples - seg_start) / 16000, 3))
        o["ts"] = sp
        out(o)

    def graw_line(words, end, p_s0, reason=None):
        o = {"ev": "graw", "seg": seg, "a": samples / 16000, "raw": " ".join(words), "end": end,
             "p_ms": round((pc["s"] - p_s0) * 1000, 3)}
        if end:
            o["reason"] = reason
        out(o)

    def new_spans(txt):
        nonlocal span_miss
        g0, c0 = time.perf_counter(), time.thread_time()
        sp = spans_of(rec, s, txt) if txt else []
        if sp is None:
            span_miss += 1
        return sp, time.perf_counter() - g0, time.thread_time() - c0

    def finish(txt, sp, reason):
        """A non-empty segment ended at `samples`: the gate's last decisions, then the policy's."""
        nonlocal seg, gate_s, gate_cpu_s
        raw_line(txt, True, sp, reason)
        g0, c0 = time.perf_counter(), time.thread_time()
        gate.update(txt.split(), sp, samples)
        r = gate.end(samples)
        gate_s += time.perf_counter() - g0
        gate_cpu_s += time.thread_time() - c0
        out(dict({"ev": "gate", "seg": seg, "a": samples / 16000}, **r))
        shown = [w for w, c in zip(txt.split(), r["dec"]) if c in event_gate.SHOWN]
        if shown:
            p_s0 = pc["s"]
            emit(policy.end(" ".join(shown), samples / 16000, reason), reason)
            graw_line(shown, True, p_s0, reason)
        seg += 1

    rd = sys.stdin.buffer
    while True:
        b = rd.read(blk)
        if not b:
            break
        x = np.frombuffer(b[: len(b) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
        samples += len(x)
        s.accept_waveform(16000, x)
        d0 = time.perf_counter()
        while rec.is_ready(s):
            rec.decode_stream(s)
            n_decode += 1
        decode_s += time.perf_counter() - d0
        r = rec.get_result(s)
        txt = (r if isinstance(r, str) else r.text).strip()
        if txt != prev:
            spans, dt_, dc_ = new_spans(txt)
            gate_s += dt_
            gate_cpu_s += dc_
            raw_line(txt, False, spans)
            g0, c0 = time.perf_counter(), time.thread_time()
            gate.update(txt.split(), spans, samples)
            gate_s += time.perf_counter() - g0
            gate_cpu_s += time.thread_time() - c0
            prev = txt
            last_change = samples
        g0, c0 = time.perf_counter(), time.thread_time()
        for u in scorer.feed(x):
            gate.add_unit(*u)
        gate.tick(samples)
        g = gate.gated()
        gate_s += time.perf_counter() - g0
        gate_cpu_s += time.thread_time() - c0
        if g != gprev:
            p_s0 = pc["s"]
            emit(policy.step(" ".join(g), samples / 16000))
            graw_line(g, False, p_s0)
            gprev = g
        else:
            emit(policy.tick(samples / 16000))
        if rec.is_endpoint(s):
            if txt:
                reason = punct_policy.end_reason((samples - seg_start) / 16000, (samples - last_change) / 16000,
                                                 a.rule2, a.rule3)
                finish(txt, spans, reason)
            rec.reset(s)
            seg_start = samples
            prev = ""
            gprev = []
            spans = None
    s.input_finished()
    d0 = time.perf_counter()
    while rec.is_ready(s):
        rec.decode_stream(s)
        n_decode += 1
    decode_s += time.perf_counter() - d0
    r = rec.get_result(s)
    txt = (r if isinstance(r, str) else r.text).strip()
    if txt:
        if txt != prev:
            spans, dt_, dc_ = new_spans(txt)
            gate_s += dt_
            gate_cpu_s += dc_
        finish(txt, spans, "eof")
    gs = gate.stats()
    st = {"ev": "stats", "audio_s": round(samples / 16000, 3), "decode_s": round(decode_s, 4),
          "n_decode": n_decode, "punct_s": round(pc["s"], 4), "n_punct": pc["n"],
          "punct_ms_max": round(pc["max"] * 1000, 3),
          "punct_in_words_mean": round(pc["words"] / pc["n"], 2) if pc["n"] else None,
          "punct_in_words_max": pc["wmax"],
          "engine_compute_s": round(decode_s + pc["s"] + gate_s, 4),
          "engine_compute_basis": "decode + punctuation + gate",
          "punct_mode": mode, "punct_params": params,
          "gate_kind": a.gate_kind, "gate_params": gparams, "gate_s": round(gate_s, 4),
          "gate_cpu_s": round(gate_cpu_s, 4), "gate_cpu_basis": "thread_time of the child's main thread "
          "(the scorer runs inline at --gate-threads 1)" if a.gate_threads == 1 else
          "thread_time of the main thread only: UNDERCOUNTS onnxruntime worker threads at --gate-threads > 1",
          "gate_model_s": round(scorer.s, 4), "gate_model_cpu_s": round(scorer.cpu_s, 4), "gate_span_miss": span_miss}
    st.update({"gate_" + k: v for k, v in scorer.counts().items()})
    st.update({"gate_" + k: v for k, v in gs.items()})
    st.update(policy.stats())
    out(st)


if __name__ == "__main__":
    main()

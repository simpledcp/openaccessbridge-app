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
    ap.add_argument("--block-ms", type=int, default=10)
    a = ap.parse_args()
    mode = a.punct_mode if a.punct_dir else "none"
    try:
        params = punct_policy.parse_opts(mode, a.punct_opts if a.punct_dir else "")
    except ValueError as e:
        ap.error(str(e))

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
        out(o)

    def result():
        r = rec.get_result(s)
        return (r if isinstance(r, str) else r.text).strip()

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
                                                 a.rule2, a.rule3)
                p_s0 = pc["s"]
                emit(policy.end(txt, samples / 16000, reason), reason)
                raw_line(txt, True, p_s0, reason)
                seg += 1
            rec.reset(s)
            seg_start = samples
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

if __name__ == "__main__":
    main()

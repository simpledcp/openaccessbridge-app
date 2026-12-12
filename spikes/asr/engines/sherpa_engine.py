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
(CNN-BiLSTM) rewrites the WHOLE current segment on every change (--punct-mode
every) or only when it ends (--punct-mode endpoint). Its compute time is inside
this process, so it is inside the measured lag. Either way it changes casing
and punctuation of words already shown, so with --punct-dir this child
declares revises=true; without it, greedy transducer output only grows.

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

import numpy as np
import sherpa_onnx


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
    ap.add_argument("--punct-mode", choices=["every", "endpoint"], default="every")
    ap.add_argument("--punct-threads", type=int, default=1)
    ap.add_argument("--rule1", type=float, default=2.4, help="endpoint: trailing silence (s) with nothing decoded")
    ap.add_argument("--rule2", type=float, default=1.2, help="endpoint: trailing silence (s) after some text")
    ap.add_argument("--rule3", type=float, default=20.0, help="endpoint: max segment length (s)")
    ap.add_argument("--block-ms", type=int, default=10)
    a = ap.parse_args()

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
    out({"ev": "ready", "load_s": round(time.perf_counter() - t0, 3), "revises": bool(punct)})

    decode_s = punct_s = 0.0
    n_decode = n_punct = 0
    seg = 0
    prev = ""
    samples = 0
    blk = 16000 * a.block_ms // 1000 * 2

    def show(raw, final):
        nonlocal punct_s, n_punct
        if punct and raw and (a.punct_mode == "every" or final):
            p0 = time.perf_counter()
            disp = punct.add_punctuation_with_case(raw.lower())
            punct_s += time.perf_counter() - p0
            n_punct += 1
            return disp
        return raw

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
            out({"ev": "text", "seg": seg, "final": False, "text": show(txt, False)})
            prev = txt
        if rec.is_endpoint(s):
            if txt:
                out({"ev": "text", "seg": seg, "final": True, "text": show(txt, True)})
                seg += 1
            rec.reset(s)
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
        out({"ev": "text", "seg": seg, "final": True, "text": show(txt, True)})
    out({"ev": "stats", "audio_s": round(samples / 16000, 3), "decode_s": round(decode_s, 4),
         "n_decode": n_decode, "punct_s": round(punct_s, 4), "n_punct": n_punct,
         "engine_compute_s": round(decode_s + punct_s, 4)})


if __name__ == "__main__":
    main()

"""Turn harness JSONL into a markdown summary (no transcript text, ever).

  python harness/summarize.py results/results-*.jsonl [--title T] > summary.md

One row per (engine, threads, media load, mode). Word lag percentiles POOL
every matched word across the speech items of that row; WER pools errors over
reference words. CPU and RTF are SPEECH items only (criterion 2 is about
transcribing dialogue; a VAD-gated engine idles through silence, so pooling
synthetic non-speech would make it look cheap); non-speech CPU is shown apart.
False words pool the non-speech items EXCLUDING lyrics; songs with lyrics
(kind "lyrics") get their own column, and every category is broken out below.
The criterion-1 budget mark is on DISPLAY-STABLE lag (when the word and the
casing/punctuation shown with it stopped changing) and only for rows that
produced punctuation and mixed case; a row without them is not eligible.
Budget marks are INDICATIVE ONLY unless the row ran on target hardware
against human-verified references.
"""
import argparse
import json
import math
import sys
from collections import OrderedDict

BUDGET = {"p50": 1.5, "p95": 2.5, "cpu": 2.0, "rtf": 0.5, "false10": 1.0}


def pct(xs, q):
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s), max(1, math.ceil(q * len(s)))) - 1]


def f(x, nd=2):
    return "-" if x is None else f"{x:.{nd}f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("jsonl", nargs="+")
    ap.add_argument("--title", default="ASR spike results")
    a = ap.parse_args()
    rows = []
    for p in a.jsonl:
        rows += [json.loads(line) for line in open(p) if line.strip()]
    if not rows:
        sys.exit("no rows")
    groups = OrderedDict()
    for r in rows:
        ml = "2x opusenc" if r.get("media_load") else "none"
        mode = f"long {r['audio_s'] / 60:.0f} min, 1 process" if r.get("loops", 1) > 1 else "clips"
        ep = r.get("endpoint_rules_s")
        if ep and ep != [2.4, 1.2, 20.0]:
            mode += f", endpoint rules {ep[0]}/{ep[1]}/{ep[2]} s"
        if r.get("punct_mode") not in (None, "every"):
            mode += f", punct at {r['punct_mode']}"
        groups.setdefault((r["engine"], r["threads"], ml, mode), []).append(r)

    unverified = any("REFERENCE_NOT_HUMAN_VERIFIED" in r["flags"] for r in rows)
    hosts = sorted({r["host"]["cpu"] for r in rows})
    out = [f"## {a.title}", ""]
    revs = sorted({str(r.get("spike_rev")) for r in rows})
    codes = sorted({json.dumps(r.get("code_sha256"), sort_keys=True) for r in rows if r.get("code_sha256")})
    out.append(f"Host CPU: {', '.join(hosts)}; AVX-VNNI: {sorted({r['host']['avx_vnni'] for r in rows})}. "
               f"Runs: {len(rows)}. Spike revision: {revs}; distinct harness/engine source hash sets: {len(codes)}"
               f"{'' if all(r.get('code_sha256') for r in rows) else ' (some rows predate source hashing)'}.")
    if unverified:
        out.append("")
        out.append("**REFERENCES NOT HUMAN-VERIFIED.** Every lag and WER figure below is scored against machine-drafted "
                   "word timings. They show the harness works; they are not evidence for or against the budget.")
    out += ["", "| engine | thr | media load | mode | word lag p50 | p90 | p95 | max | criterion-1 lag (display-stable) p50 / p95 | words | WER | "
            "rev (words/display) | punct+case | RTF (speech) | core-s / audio-s (speech) | core-s / audio-s (non-speech) | peak RSS MB | "
            "RSS drift MB | false words / 10 min (non-speech excl. lyrics) | words on lyrics | other host load (cores) | flags |",
            "|" + "---|" * 22]
    cats = OrderedDict()
    for (eng, thr, ml, mode), rs in groups.items():
        sp = [r for r in rs if r["kind"] == "speech"]
        ns = [r for r in rs if r["kind"] == "nonspeech"]
        ly = [r for r in rs if r["kind"] == "lyrics"]
        lags = [x / 1000.0 for r in sp for x in r.get("word_lags_ms", [])]
        dl = [x / 1000.0 for r in sp for x in r.get("display_stable_lags_ms", r.get("word_lags_ms", []))]
        refw = sum(r["ref_words"] for r in sp)
        err = sum(r["sub"] + r["del"] + r["ins"] for r in sp)
        wer = err / refw if refw else None

        def wavg(rr, key):
            sec = sum(r["audio_s"] + r["tail_s"] for r in rr if r.get(key) is not None)
            return sum(r[key] * (r["audio_s"] + r["tail_s"]) for r in rr if r.get(key) is not None) / sec if sec else None
        cpu, rtf, cpu_ns = wavg(sp, "cpu_core_s_per_audio_s"), wavg(sp, "rtf"), wavg(ns + ly, "cpu_core_s_per_audio_s")
        ns_s = sum(r["audio_s"] for r in ns)
        fw = sum(r["false_words"] for r in ns)
        f10 = fw / ns_s * 600 if ns_s else None
        for r in ns + ly:
            c = cats.setdefault((eng, thr, ml, mode, r["kind"], r.get("category") or "-"), [0, 0.0, 0])
            c[0] += r["false_words"]; c[1] += r["audio_s"]; c[2] += 1  # noqa: E702
        rev = f"{sum(r['revisions_words'] for r in sp)}/{sum(r['revisions_display'] for r in sp)}" if sp else "-"
        pc = "yes" if sp and all(r["has_punct"] and r["has_mixed_case"] for r in sp) else ("partial" if any(r.get("has_punct") for r in sp) else "no")
        other = [r["host_other_load_cores"] for r in rs if r.get("host_other_load_cores") is not None]
        flags = sorted({fl for r in rs for fl in r["flags"]} - {"REFERENCE_NOT_HUMAN_VERIFIED", "MEDIA_ON_SEPARATE_CORES"})
        if any(r.get("cpu_basis") is None for r in rs):
            flags.append("CPU TO END OF INPUT ONLY (old rows)")
        if ml != "none":
            kept = all((r.get("media_load") or {}).get("kept_realtime") for r in rs)
            flags.append("media kept real time" if kept else "MEDIA MISSED REAL TIME")
            if all("MEDIA_ON_SEPARATE_CORES" in r["flags"] for r in rs):
                flags.append("media on separate cores: no contention possible")
        lyc = f"{sum(r['false_words'] for r in ly)} words / {sum(r['audio_s'] for r in ly):.0f} s" if ly else "-"
        dp50, dp95 = pct(dl, .5), pct(dl, .95)
        eligible = pc == "yes"

        def mark(v, lim, ok=True):
            return "" if v is None or not ok else ("" if v <= lim else " ✗")
        crit1 = (f"{f(dp50)}{mark(dp50, BUDGET['p50'])} / {f(dp95)}{mark(dp95, BUDGET['p95'])}" if eligible
                 else f"{f(dp50)} / {f(dp95)} (not eligible: punct+case {pc})") if sp else "-"
        out.append(
            f"| {eng} | {thr} | {ml} | {mode} | {f(pct(lags, .5))} | {f(pct(lags, .9))} | {f(pct(lags, .95))} | "
            f"{f(max(lags) if lags else None)} | {crit1} | {len(lags)}/{refw} | {f(wer * 100 if wer is not None else None, 1)}% | {rev} | {pc} | "
            f"{f(rtf)}{mark(rtf, BUDGET['rtf'])} | {f(cpu)}{mark(cpu, BUDGET['cpu'])} | {f(cpu_ns)} | {f(max(r['peak_rss_mb'] for r in rs), 0)} | "
            f"{f(max(r['rss_drift_mb'] for r in rs), 1)} | {(f(f10, 1) + mark(f10, BUDGET['false10']) + f' ({fw} words / {ns_s:.0f} s)') if ns else '-'} | "
            f"{lyc} | "
            f"{f(sum(other) / len(other) if other else None)} | {', '.join(flags) or '-'} |")
    out += ["", "✗ = outside the D47 proposal (criterion-1 lag p50 ≤ 1.5 s, p95 ≤ 2.5 s; ≤ 2.0 core-s per audio-s; RTF ≤ 0.5; "
            "≤ 1 false word per 10 min). Word lag = harness-clock time the word reached its final form minus the "
            "reference word end, compute included, measured to the engine's stdout (not to a phone); nearest-rank "
            "percentiles over the MATCHED words of the row only (a word an engine got wrong or dropped has no lag, "
            "which flatters an engine with more errors: compare the 'words' column). Criterion-1 lag is display-stable: "
            "the clock stops only when the displayed token (casing, punctuation) also stopped changing; it is the "
            "budget figure, and only rows with punctuation and mixed case are eligible. 'words' = matched / reference "
            "words. WER is normalised (case, punctuation, numerals). RTF = engine compute time / audio time fed. "
            "core-s / audio-s = engine process CPU (all threads, user+sys) from ready to process exit, per second of "
            "audio fed; it INCLUDES onnxruntime/ggml worker threads spinning while they wait for work (sherpa-onnx 2.0.4 "
            "exposes no spin control), so it grows with the thread count even where the work does not."]
    if cats:
        out += ["", "False words by non-speech category (lyrics = songs with lyrics, reported apart from criterion 5's count):", "",
                "| engine | thr | media | mode | kind | category | items | audio s | words shown | per 10 min |", "|" + "---|" * 10]
        zero = 0
        for (eng, thr, ml, mode, kind, cat), (w, sec, n) in cats.items():
            if w == 0 and kind != "lyrics":
                zero += 1
                continue
            out.append(f"| {eng} | {thr} | {ml} | {mode} | {kind} | {cat} | {n} | {sec:.0f} | {w} | {f(w / sec * 600 if sec else None, 1)} |")
        out += ["", f"Every other (row, non-speech category) pair - {zero} of them - showed 0 words."]
    # per-item detail
    out += ["", "<details><summary>Per item</summary>", "",
            "| engine | thr | media | item | audio s | lag p50 | p95 | WER | false words | core-s/audio-s | RTF | EOF to last text s | load s | pacing late max ms | flags |",
            "|" + "---|" * 15]
    for r in rows:
        lag = r.get("word_lag_s") or {}
        out.append(f"| {r['engine']} | {r['threads']} | {'yes' if r.get('media_load') else 'no'} | {'+'.join(r['items'])} | "
                   f"{r['audio_s']:.0f} | {f(lag.get('p50'))} | {f(lag.get('p95'))} | "
                   f"{f(r['wer'] * 100, 1) + '%' if r.get('wer') is not None else '-'} | {r.get('false_words', '-')} | "
                   f"{f(r['cpu_core_s_per_audio_s'])} | {f(r['rtf'])} | {f(r.get('eof_to_last_text_s'))} | {f(r['load_s'], 1)} | {f(r['pacing_late_ms_max'], 1)} | "
                   f"{', '.join(r['flags']) or '-'} |")
    out += ["", "</details>", ""]
    print("\n".join(out))


if __name__ == "__main__":
    main()

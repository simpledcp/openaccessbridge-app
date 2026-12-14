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

One row per (engine, threads, media load, mode, punctuation mode, punctuation
parameters). When any row ran a punctuation policy, a second table "freeze
policies" shows the commit-policy figures (README.md "Metrics"): display-stable
lag, raw word lag and delta95, per-window p95 range, rewrites, rewrite age,
screen-reader (stable-prefix) lag, STOP/COMMA/CAP F1 with counts against the
reference, against the full-context oracle and the oracle's own ceiling, mark
ratio, and the punctuation model's cost.

Gate (README.md "Music gate"): rows are also grouped by gate configuration;
"Speech by music level" gives one row per level taken from the SMR in the
category (clean, +20, +10, +5, 0 dB), with the reference words lost to a hold
(held equal + substitution partners, time-checked) and the held insertions in
speech and in the pads beside the shown WER and the ungated WER; the
non-speech category table adds the engine's own words and the words held; and
"Gate cost and integrity" gives gate core-s per audio-s (CPU, thread_time),
gate wall s per audio-s, release delay, decision counts and violations.

Patron load (step 6): when any row carries a `load` block (rescore.py
--load-report, harness/load_report.py), the mode of EVERY row says its patron
load — held at what was asked, NOT VERIFIED with the reason flags, or no
report — so loaded, partly loaded and idle rows never pool into one table row;
a "Patron load" table gives each row's figures, and rows not shown to be under
the load are named at the top. A row run.py --load-report declared under a
report that no rescore has checked is "NOT CHECKED", its own group, and named
at the top too (summarising raw results of a step 6 run).
"""
import argparse
import json
import math
import os
import re
import sys
from collections import OrderedDict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import load_report  # noqa: E402
import metrics  # noqa: E402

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
    # a row run.py declared under a patron-loadgen report but no rescore.py
    # --load-report has checked counts too: it must not pool with idle rows
    any_load = any(r.get("load") or r.get("load_report_declared") for r in rows)
    groups = OrderedDict()
    for r in rows:
        ml = "2x opusenc" if r.get("media_load") else "none"
        mode = f"long {r['audio_s'] / 60:.1f} min, 1 process" if r.get("loops", 1) > 1 else "clips"
        ep = r.get("endpoint_rules_s")
        if ep and ep != [2.4, 1.2, 20.0]:
            mode += f", endpoint rules {ep[0]}/{ep[1]}/{ep[2]} s"
        if r.get("punct_mode") not in (None, "every"):
            mode += f", punct {r['punct_mode']}"
            if r.get("punct_params"):
                mode += " " + ",".join(f"{k}={v}" for k, v in sorted(r["punct_params"].items()))
        if r.get("gate_kind"):
            gp = r.get("gate_params") or {}
            mode += f", gate {r['gate_kind']} " + ",".join(f"{k}={gp[k]}" for k in sorted(gp))
        if "posthoc" in (r.get("label") or ""):
            mode += ", POST-HOC run"
        if any_load:
            mode += ", " + load_report.mode_label(r)
        groups.setdefault((r["engine"], r["threads"], ml, mode), []).append(r)

    unverified = any("REFERENCE_NOT_HUMAN_VERIFIED" in r["flags"] for r in rows)
    hosts = sorted({r["host"]["cpu"] for r in rows})
    out = [f"## {a.title}", ""]
    revs = sorted({str(r.get("spike_rev")) for r in rows})
    codes = sorted({json.dumps(r.get("code_sha256"), sort_keys=True) for r in rows if r.get("code_sha256")})
    out.append(f"Host CPU: {', '.join(hosts)}; AVX-VNNI: {sorted({r['host']['avx_vnni'] for r in rows})}. "
               f"Runs: {len(rows)}. Spike revision: {revs}; distinct harness/engine source hash sets: {len(codes)}"
               f"{'' if all(r.get('code_sha256') for r in rows) else ' (some rows predate source hashing)'}.")
    unloaded = [r for r in rows if r.get("load") and r["load"]["status"] != "HELD"]
    if unloaded:
        out.append("")
        out.append(f"**PATRON LOAD NOT VERIFIED for {len(unloaded)} of {sum(1 for r in rows if r.get('load'))} row(s) checked "
                   f"against a patron-loadgen report** ({', '.join(sorted({p for r in unloaded for p in r['load']['problems']}))}): "
                   "they are neither under-load nor idle evidence; see \"Patron load\".")
    unchecked = [r for r in rows if load_report.unchecked(r)]
    if unchecked:
        out.append("")
        out.append(f"**PATRON LOAD NOT CHECKED for {len(unchecked)} row(s)** that run.py --load-report declared under a "
                   f"patron-loadgen report ({', '.join(sorted({os.path.basename(r['load_report_declared']) for r in unchecked}))}): "
                   "summarise the output of rescore.py --load-report instead; until then they are neither under-load nor idle evidence.")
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
            c = cats.setdefault((eng, thr, ml, mode, r["kind"], r.get("category") or "-"), [0, 0.0, 0, None, None])
            c[0] += r["false_words"]; c[1] += r["audio_s"]; c[2] += 1  # noqa: E702
            if r.get("gate_engine_words") is not None:
                c[3] = (c[3] or 0) + r["gate_engine_words"]
            if r.get("gate_held_words") is not None:
                c[4] = (c[4] or 0) + r["gate_held_words"]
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
    out += freeze_table(groups)
    if cats:
        out += ["", "False words by non-speech category (lyrics = songs with lyrics, reported apart from criterion 5's count):", "",
                "| engine | thr | media | mode | kind | category | items | audio s | words shown | per 10 min | "
                "engine words (before the gate) | held by the gate |", "|" + "---|" * 12]
        zero = 0
        for (eng, thr, ml, mode, kind, cat), (w, sec, n, ew, hw) in cats.items():
            if w == 0 and not ew and kind != "lyrics":
                zero += 1
                continue
            out.append(f"| {eng} | {thr} | {ml} | {mode} | {kind} | {cat} | {n} | {sec:.0f} | {w} | {f(w / sec * 600 if sec else None, 1)} | "
                       f"{'-' if ew is None else ew} | {'-' if hw is None else hw} |")
        out += ["", f"Every other (row, non-speech category) pair - {zero} of them - showed 0 words, and its engine wrote none "
                "(or the row predates that count). 'engine words' = the transducer's own final words (normalised), before any gate."]
    out += gate_tables(groups)
    out += load_table(rows) if any_load else []
    # per-item detail
    out += ["", "<details><summary>Per item</summary>", "",
            "| engine | thr | media | item | audio s | lag p50 | p95 | WER | false words | core-s/audio-s | RTF | EOF to last text s | load s | pacing late max ms | flags |"
            + (" patron load |" if any_load else ""),
            "|" + "---|" * (16 if any_load else 15)]
    for r in rows:
        lag = r.get("word_lag_s") or {}
        out.append(f"| {r['engine']} | {r['threads']} | {'yes' if r.get('media_load') else 'no'} | {'+'.join(r['items'])} | "
                   f"{r['audio_s']:.0f} | {f(lag.get('p50'))} | {f(lag.get('p95'))} | "
                   f"{f(r['wer'] * 100, 1) + '%' if r.get('wer') is not None else '-'} | {r.get('false_words', '-')} | "
                   f"{f(r['cpu_core_s_per_audio_s'])} | {f(r['rtf'])} | {f(r.get('eof_to_last_text_s'))} | {f(r['load_s'], 1)} | {f(r['pacing_late_ms_max'], 1)} | "
                   f"{', '.join(r['flags']) or '-'} |"
                   + (f" {(r.get('load') or {}).get('status', 'NOT CHECKED' if load_report.unchecked(r) else 'no report')} |"
                      if any_load else ""))
    out += ["", "</details>", ""]
    print("\n".join(out))


_LEVEL = re.compile(r"SMR (clean|[+-]?\d+(?:\.\d+)? dB)")


def load_table(rows):
    """One line per row checked against a patron-loadgen report (load_report.py)."""
    out = ["", "### Patron load", "",
           "| engine | thr | item | run | report | asked: audio (feeds) / captions, srtp, mdns | generator | clock | row interval | "
           "windows (phases) | audio min | captions min | window flags | s after steady / past row end (margin) | status |",
           "|" + "---|" * 15]
    for r in rows:
        ld = r.get("load")
        if not ld:
            continue
        k = ld.get("asked") or {}
        feeds = ",".join(f"{x}:{n}" for x, n in sorted((k.get("feeds") or {}).items()))
        gen = ("-" if ld.get("generator_on_row_host") is None else "row's host" if ld["generator_on_row_host"] else "another host")
        if ld.get("same_host_as_target"):
            gen += ", on the appliance's host"
        tg = ld.get("target_on_row_host")
        gen += ("" if "target_on_row_host" not in ld else
                "; target is the row's host" if tg else "; target NOT the row's host" if tg is False else "; target unverified")
        sk = ld.get("clock_skew_allowed_s")
        clock = "-" if sk is None else "one" if sk == 0 else f"two, ±{sk:g} s"
        st = ld["status"] + (": " + "; ".join(ld.get("reasons") or []) if ld["status"] != "HELD" else "")
        out.append(
            f"| {r['engine']} | {r['threads']} | {'+'.join(r['items'])} | {run_tag_of(r)} | {ld.get('report') or '-'} ({ld.get('attached_by')}) | "
            + (f"{k.get('audio')} ({feeds}) / {k.get('captions')}, {k.get('srtp')}, {k.get('mdns')} | " if k else "- | ")
            + f"{gen} | {clock} | "
            f"{ld.get('row_interval_basis') or '-'} | {ld.get('windows_overlapping', '-')} ({','.join(ld.get('phases') or []) or '-'}) | "
            f"{ld.get('audio_connected_min', '-')} | {ld.get('captions_subscribed_min', '-')} | {', '.join(ld.get('window_flags') or []) or '-'} | "
            f"{f(ld.get('slack_before_s'), 1)} / {f(ld.get('slack_after_s'), 1)} ({f(ld.get('margin_after_s'), 0)}) | {st} |")
    out += ["", "A row counts as under load (HELD) only if every report window its engine run overlaps (launch to exit, "
            "widened by the clock offset allowed between two hosts) shows audio_connected_min and captions_subscribed_min "
            "at what the generator was asked for (itself at least step 6's 100 and 100) and no GENERATOR_* flag, the appliance "
            "the generator loaded is shown to be the row's host, the row starts after the generator's steady_utc, "
            "and the generator's hold windows run on without a gap to at least the margin (one report window, step 6's "
            "wait) past the row's end. 'row interval' measured = engine_utc (wall clock read at launch and exit); inferred = "
            "old rows, from their utc and durations, widened. 'clock' one = generator and harness on one host's wall clock; "
            "± = two hosts, offset assumed, not measured. A generator on the appliance's host shared its CPU and network "
            "stack (the dev-host rehearsal); that is not the N100 configuration."]
    return out


def run_tag_of(r):
    return str(r.get("run_id") or "").split("-", 1)[0]


def music_level(cat):
    """'speech over music, SMR +10 dB (synthetic mix)' -> '+10 dB'; 'clean'; None when no SMR."""
    m = _LEVEL.search(cat or "")
    return m.group(1) if m else None


def _level_key(lv):
    if lv == "clean":
        return (0, 0.0)
    try:
        return (1, -float(lv.split()[0]))
    except ValueError:
        return (2, 0.0)


def gate_tables(groups):
    """README.md "Music gate": speech by music level (one row per level, from the
    SMR in the category) with the gate's cost beside its benefit, for every group
    with SMR-categorised speech or a gate; and the gate's own cost per group."""
    out = []
    lv_rows = []
    cost_rows = []
    for (eng, thr, ml, mode), rs in groups.items():
        sp = [r for r in rs if r["kind"] == "speech"]
        gated = any(r.get("gate_kind") for r in rs)
        levels = OrderedDict()
        for r in sp:
            lv = music_level(r.get("category"))
            if lv is not None:
                levels.setdefault(lv, []).append(r)
        if levels:
            levels["all speech"] = sp
        for lv in sorted(levels, key=lambda x: (9, 0) if x == "all speech" else _level_key(x)):
            rr = levels[lv]
            refw = sum(r["ref_words"] for r in rr)
            err = sum(r["sub"] + r["del"] + r["ins"] for r in rr)
            raw = [r for r in rr if r.get("raw_wer") is not None]
            rawerr = sum(r["raw_wer"] * r["ref_words"] for r in raw)
            rawref = sum(r["ref_words"] for r in raw)
            dl = [x / 1000.0 for r in rr for x in r.get("display_stable_lags_ms", r.get("word_lags_ms", []))]
            hr = [r.get("gate_held_ref_words") for r in rr]
            hrs = sum(x or 0 for x in hr) if gated and all(x is not None for x in hr) else None
            hs = sum(r.get("gate_held_sub_words") or 0 for r in rr) if gated else None
            lost = None if hrs is None else hrs + hs
            his = sum(r.get("gate_held_ins_speech_words") or 0 for r in rr) if gated else None
            hip = sum(r.get("gate_held_ins_pad_words") or 0 for r in rr) if gated else None
            lv_rows.append(
                f"| {eng} | {mode} | {lv} | {len(rr)} | {refw} | {sum(r['matched_words'] for r in rr)} | "
                f"{f(err / refw * 100 if refw else None, 1)}% | {f(rawerr / rawref * 100 if rawref else None, 1)}% | "
                f"{'-' if lost is None else f'{lost} ({lost / refw * 100:.2f}%)' if refw else '-'} | "
                f"{'-' if hrs is None else hrs} / {'-' if hs is None else hs} | "
                f"{'-' if his is None else his} / {'-' if hip is None else hip} | {f(pct(dl, .5))} / {f(pct(dl, .95))} |")
        if gated:
            fed = sum(r["audio_s"] + r["tail_s"] for r in rs)
            fed_sp = sum(r["audio_s"] + r["tail_s"] for r in sp)
            # CPU: gate_cpu_s (thread_time), None when any row lacks it; wall: gate_s
            gc = None if any(r.get("gate_cpu_s") is None for r in rs) else sum(r["gate_cpu_s"] for r in rs)
            gc_sp = None if any(r.get("gate_cpu_s") is None for r in sp) else sum(r["gate_cpu_s"] for r in sp)
            gs_sp = sum(r.get("gate_s") or 0 for r in sp)
            rd = [x / 1000.0 for r in sp for x in (r.get("gate_release_delays_ms") or [])]
            nrd = sum((r.get("gate_release_delay_s") or {}).get("n") or 0 for r in sp)
            rd_all = rd + [0.0] * max(0, nrd - len(rd))
            codes = {}
            for r in rs:
                for c, n in (r.get("gate_codes") or {}).items():
                    codes[c] = codes.get(c, 0) + n
            viol = sum((r.get("gate_order_violation") or 0) + ((r.get("engine_stats") or {}).get("prefix_violation") or 0)
                       for r in rs)
            cost_rows.append(
                f"| {eng} | {mode} | {f(gc_sp / fed_sp if fed_sp and gc_sp is not None else None, 4)} | "
                f"{f(gc / fed if fed and gc is not None else None, 4)} | {f(gs_sp / fed_sp if fed_sp else None, 4)} | "
                f"{f(pct(rd_all, .5))} / {f(pct(rd_all, .95))} / {f(max(rd_all) if rd_all else None)} | "
                f"{' '.join(f'{c}:{codes[c]}' for c in 'SHNUFEP' if c in codes) or '-'} | {viol} | "
                f"{sum(r.get('gate_span_miss') or 0 for r in rs)} |")
    if lv_rows:
        out += ["", "### Speech by music level (gate cost beside its benefit)", "",
                "| engine | mode | music level | items | ref words | matched | WER (shown) | WER of the engine's words, nothing held | "
                "reference words lost to a hold (share) | of which equal / substitution | held insertions in speech / in pads | "
                "display-stable p50 / p95 |",
                "|" + "---|" * 12] + lv_rows
        out += ["", "Music level = the SMR in the item's category (corpus-gate's mixes are SYNTHETIC: speech at −23 dBFS over a "
                "real instrumental bed, 4 s of bed alone before and after the speech; 'clean' = no bed, digital-silence pads). "
                "Reference words lost to a hold: the engine's final words aligned with the reference on the WER path "
                "(harness/run.py gate_metrics), each held word attributed by time (held_attribution): a reference word whose "
                "equal OR substitution partner was held and whose first token lies within [ref start - 0.5 s, ref end + 1 s]; "
                "this is G1's numerator. Held insertions are held words with no time-consistent reference partner: inside the "
                "reference speech span they are a cost reported beside it (e.g. a split word), in the pads (e.g. a mix's "
                "music-only 4 s) they are the holds the gate is for. 'WER of the engine's "
                "words, nothing held' is the same alignment with no gate (punctuation aside); compare it with 'WER (shown)'. "
                "References are machine drafts unless the row says otherwise."]
    if cost_rows:
        out += ["", "### Gate cost and integrity", "",
                "| engine | mode | gate core-s / audio-s (speech) | (all rows) | gate wall s / audio-s (speech) | "
                "release delay p50 / p95 / max s (speech) | decisions | prefix + order violations | words without token spans |",
                "|" + "---|" * 9] + cost_rows
        out += ["", "Gate core-s / audio-s = the child's own gate compute (scorer, decisions, token spans) as CPU time on its "
                "main thread (gate_cpu_s, time.thread_time; the scorer runs inline at 1 thread) per second of audio fed: the "
                "G3 bar's quantity; it is INSIDE the row's process CPU. Gate wall s = the same work's wall time (gate_s), "
                "inside engine_compute_s (RTF); it includes preemption on the shared CPUs and is not compared with the bar. "
                "Release delay = audio time a shown word entered the gated text minus its first appearance (0 for most "
                "words). Decisions (engines/event_gate.py): S speech evidence, H held, N no evidence (shown), U low speech but "
                "no non-speech evidence (shown), F deadline (shown), E segment end (shown), P evidence pruned (shown)."]
    return out


def _q(q, k):
    if not q or q[k]["f1"] is None:
        return "-"
    return f"{q[k]['f1']:.2f} ({q[k]['tp']}/{q[k]['fp']}/{q[k]['fn']})"


def freeze_table(groups):
    """Commit-policy figures for every group whose rows ran the punctuation model."""
    pg = [(k, [r for r in rs if r["kind"] == "speech"]) for k, rs in groups.items()
          if any(r.get("punct_mode") for r in rs)]
    pg = [(k, sp) for k, sp in pg if sp]
    if not pg:
        return []
    out = ["", "### Freeze policies", "",
           "| engine | thr | mode | display-stable p50 / p95 / max | raw word lag p95 | Δ95 | per-window display p95 | "
           "rev display | visible rewrites (/10 min) | rewrite age p95 / max | display-only age p95 / max | screen-reader lag p95 | "
           "STOP F1 ref (tp/fp/fn) | COMMA F1 ref | CAP F1 ref | ceiling STOP / COMMA / CAP | "
           "vs oracle STOP / COMMA / CAP | mark ratio (vs ref / vs oracle) | calls/s | input words mean / max | punct core-s/s | "
           "prefix / stable violations | frozen conflicts | revises |", "|" + "---|" * 24]
    for (eng, thr, _ml, mode), sp in pg:
        dl = [x / 1000 for r in sp for x in r.get("display_stable_lags_ms", [])]
        rl = [x / 1000 for r in sp for x in (r.get("raw_word_lags_ms") or r.get("word_lags_ms", []))]
        sr = [x / 1000 for r in sp for x in (r.get("sr_lags_ms") or [])]
        ages = [x / 1000 for r in sp for x in (r.get("rewrite_ages_ms") or [])]
        n_age = sum(r.get("rewrite_age_words") or 0 for r in sp)
        ages_all = ages + [0.0] * max(0, n_age - len(ages))
        dages = [x / 1000 for r in sp for x in (r.get("display_only_ages_ms") or [])]
        dages_all = dages + [0.0] * max(0, n_age - len(dages))
        donly = f"{f(pct(dages_all, .95))} / {f(max(dages_all))}" if dages_all and all("display_only_ages_ms" in r for r in sp) else "-"
        d95, r95 = pct(dl, .95), pct(rl, .95)
        win = [w["dlag"]["p95"] for r in sp for w in (r.get("windows") or []) if w.get("dlag", {}).get("n")]
        audio = sum(r["audio_s"] for r in sp)
        fed = sum(r["audio_s"] + r["tail_s"] for r in sp)
        es = [r.get("engine_stats") or {} for r in sp]
        npc = sum(e.get("n_punct") or 0 for e in es)
        nin = sum((e.get("punct_in_words_mean") or 0) * (e.get("n_punct") or 0) for e in es)
        qr = metrics.merge_quality([r.get("punct_q_ref") for r in sp])
        qo = metrics.merge_quality([r.get("punct_q_oracle") for r in sp])
        qc = metrics.merge_quality([r.get("punct_q_ceiling") for r in sp])
        vis = sum(r.get("visible_rewrites") or 0 for r in sp)
        sv = [r.get("stable_violations") for r in sp]
        out.append(
            f"| {eng} | {thr} | {mode} | {f(pct(dl, .5))} / {f(d95)} / {f(max(dl) if dl else None)} | {f(r95)} | "
            f"{f(d95 - r95 if d95 is not None and r95 is not None else None)} | "
            f"{(f(min(win)) + '–' + f(max(win))) if win else '-'} | {sum(r.get('revisions_display') or 0 for r in sp)} | "
            f"{vis} ({f(vis / audio * 600 if audio else None, 1)}) | {f(pct(ages_all, .95))} / {f(max(ages_all) if ages_all else None)} | {donly} | "
            f"{f(pct(sr, .95)) if sr else '-'} | {_q(qr, 'stop')} | {_q(qr, 'comma')} | {_q(qr, 'cap')} | "
            f"{_q(qc, 'stop')} / {_q(qc, 'comma')} / {_q(qc, 'cap')} | {_q(qo, 'stop')} / {_q(qo, 'comma')} / {_q(qo, 'cap')} | "
            f"{f(qr['mark_ratio'] if qr else None)} / {f(qo['mark_ratio'] if qo else None)} | "
            f"{f(npc / audio if audio else None)} | "
            f"{(f(nin / npc if npc else None, 1) + ' / ' + str(max(e.get('punct_in_words_max') or 0 for e in es))) if any(e.get('punct_in_words_max') for e in es) else '-'} | "
            f"{f(sum(e.get('punct_s') or 0 for e in es) / fed if fed else None, 4)} | "
            f"{sum(r.get('prefix_violations') or 0 for r in sp)} / {'-' if all(x is None for x in sv) else sum(x or 0 for x in sv)} | "
            f"{sum(e.get('frozen_conflict') or 0 for e in es)} | {sorted({str(r.get('declared_revises')) for r in sp})} |")
    out += ["", "Δ95 = display-stable p95 − raw word-lag p95 of the same rows (the transducer's own text, stamped before "
            "punctuation), so host variance cancels; the raw lag of rows without raw events is their word lag. Visible "
            "rewrites count (update, token) pairs, the last token INCLUDED, where the old token is not a prefix of the new "
            "one; 'rev display' excludes the last token. Rewrite age = display-stable time − first appearance, per word "
            "(includes a growing tail word's own growth; freeze-tail's G3 is judged on it). Display-only age = display-stable "
            "time − the time the word itself stopped changing, per word (casing and punctuation only; not a gate). "
            "Screen-reader lag = display-stable lag of the text cut to the engine's declared stable prefix. F1 counts are "
            "(tp/fp/fn) over aligned words; 'ref' = against the reference's own punctuation and casing, 'oracle' = the same "
            "model run once per final segment with full context (tools/punct_oracle.py, post-hoc), 'ceiling' = that oracle "
            "against the reference. Long rows' references are repeated per loop."]
    return out


if __name__ == "__main__":
    main()

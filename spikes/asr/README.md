# ASR Phase 1 measurement spike (D47)

This directory holds the reproducible harness for D47 Phase 1. Phase 1 decides,
on target hardware, whether any offline streaming ASR engine can transcribe the
HI feed for patrons fast enough, accurately enough, and cheaply enough to sit
beside the media path. It replaces the session-local scripts used in the
2026-12-11 research. The reviews found that those scripts measured latency in
three incompatible ways, against a reference nobody had validated.

**This is a spike, not product code.** It is Python and bash, it lives outside
the Go module (there are no `.go` files here), and `make check` and CI do not
run it. Nothing here ships. Models, audio, venvs and transcripts stay in a cache
outside the repo. `.gitignore` is an allow-list: only the source files and docs
named in it can be committed, so film audio, transcripts, corpus files and run
output are ignored whatever they are called. `run.py` also refuses a corpus
inside the repo, and an `--out` inside the repo other than `results/`.

`BASELINE.md` holds the current baseline run. It was taken on the dev host
(i7-5820K), not target hardware, against references that are **not**
human-verified. It shows the harness works end to end. It is not evidence for
or against the budget.

## Layout

| Path | What it is |
|---|---|
| `manifest.tsv` | Every engine, model and source archive, with the pinned URL, sha256, size and licence. |
| `fetch.sh` | Downloads, or seeds from a local mirror, everything in the manifest into `$ASR_SPIKE_CACHE` and verifies each sha256. Creates the venv and builds whisper.cpp v1.9.6 and `engines/whisper_engine.cpp`. |
| `requirements.txt` | Pinned Python packages for the venv. |
| `engines/sherpa_engine.py` | Engine child for sherpa-onnx online transducers, plus the in-line punctuation/casing model driven by a commit policy. |
| `engines/punct_policy.py` | The punctuation commit policies (`--punct-mode`), pure: no clock, no I/O. Imported by the engine child and by the replay tools, so both run identical code. |
| `engines/whisper_engine.cpp` | Engine child for whisper.cpp with Silero VAD: fixed 2 s chunks, VAD-gated, append-only. |
| `harness/run.py` | The harness. It paces audio in real time into an engine child, stamps every emission, and measures CPU and RSS. |
| `harness/metrics.py` | Normalisation, WER, word lag and revision counting. Pure functions. |
| `harness/media_load.py` | Two gst-launch opusenc pipelines built exactly like D25's encoder, with real-time-kept checks. |
| `harness/summarize.py` | Turns result JSONL into a markdown table. It never includes transcript text. |
| `harness/rescore.py` | Re-scores saved runs against the current references and scoring code, from the stamped emissions kept in `results/private/`, so a run need not be repeated after a reference is human-verified. |
| `harness/test_punct_metrics.py` | Spike-local checks of the punctuation metrics and policies (fake model, no audio). Run by hand; not in `make check`. |
| `tools/refs.py` | Reference word-timing files: draft from a model, export to Audacity, import a human-corrected version, check. |
| `tools/seed_devhost_corpus.sh` | Builds the dev-host smoke corpus from the research clips. This is not the Phase 1 corpus. |
| `tools/punct_oracle.py` | Post-hoc full-context punctuation oracle for saved runs (the model once per final segment). |
| `tools/punct_replay.py` | **Offline replay pre-screen** of the commit policies over saved raw events; also the self-check and the re-drive check of real-time runs. Never a measurement. |
| `baseline.sh` | The exact runs behind `BASELINE.md`. |
| `freeze.sh` | The exact commands of the freeze-policy measurement, stage by stage. |

## Protocol: one method for every engine

1. **Fresh engine process per run.** Each (engine, threads, item) runs in a new
   child process. The child loads its model, does one warm-up decode on
   silence, and prints `ready`. Load time is reported, and is not counted in
   lag or CPU.
2. **Real-time pacing on the wall clock, not a virtual clock.** The harness
   writes 16 kHz mono S16LE to the child's stdin in 10 ms blocks. That is the
   cadence D25's encoder is fed at, so it is the cadence a PCM tap would see.
   Each block is written at the moment its last sample would have been
   captured. The schedule is absolute (`t0 + (k+1)·10 ms`), so pacing never
   drifts.
   - *Why wall clock:* a virtual clock (`virt += compute`) assumes the engine
     always has a CPU when it needs one. Phase 1's question is exactly what
     happens when it does not: opusenc, Pion and the core all compete for four
     N100 cores. Only real time shows thread contention and backlog.
   - *The cost:* a run lasts as long as its audio. A 3 h run takes 3 h.
   - *Pacing errors are reported:* every result records the latest block
     write (`pacing_late_ms_max`) and the count of writes more than 20 ms late.
     A non-zero count sets the `PACING_LATE` flag.
   - The stdin pipe is enlarged to 1 MiB. A slow engine therefore builds a
     backlog, which shows up as lag, instead of blocking the feeder.
3. **Trailing silence.** After each item, the harness feeds `--tail-s`
   (default 2 s) of real-time-paced silence, because a live feed does not stop
   when the dialogue does. Then it closes stdin, and the engine flushes.
4. **Stamping.** Every JSON line the child prints is stamped with the
   harness's monotonic clock on arrival. The child never reports times that
   are used for lag.
5. **Word lag** = the stamp at which a word reached its **final displayed
   form** − that word's **end time** in the reference. Compute, queueing and
   pipe backlog are inside it, and nothing is added afterwards.
   - A transducer that shows "AM", then "AMERICAN", then "AMERICANS" is
     charged at "AMERICANS".
   - First-appearance lag is also recorded (`first_appearance_lag_s_p50`),
     for information.
   - **Display-stable lag** is recorded beside it. Its clock stops only when
     the displayed token carrying the word, with its casing and punctuation,
     has also stopped changing. It equals word lag for engines that never
     re-case or re-punctuate. It is larger when a punctuation model rewrites
     words already shown, which is the case D47 says must be reported "at the
     point a word stops changing".
   - Only words that the alignment pairs with an *identical* reference word
     get a lag. Substitutions, deletions and insertions go into WER instead.
     So lag is a statistic of the words an engine got right: an engine that
     drops or garbles more words has fewer, and possibly easier, words in its
     lag sample. Compare the matched-word counts before comparing lags.
   - Percentiles are nearest-rank, pooled over every matched word.
   - **Criterion 1 is judged on display-stable lag**, and only for
     configurations that produce punctuation and mixed case (D47 does not
     count a bare stream). `summarize.py` puts its budget marks there; word
     lag is shown beside it, unmarked.
   - **Scope:** the harness measures up to the engine's output (its stdout). It
     does **not** include formatting, IPC to core, the WebSocket hop to the
     phone, or rendering. D47's metric ends at "visible on the patron's
     phone". Phase 1 must either add that hop by measuring the product end to
     end, or report it separately. It is unmeasured here.
6. **CPU** = the engine process's user+sys time (all threads, plus any
   children), from `ready` to **process exit**, divided by the audio seconds
   fed: the `wait4()` rusage minus the `/proc` reading at `ready`. Work an
   engine does on a backlog after end of input is therefore counted. The time
   from end of input to the last text (`eof_to_last_text_s`) and to exit
   (`eof_to_exit_s`) are recorded; either above `--eof-backlog-s` (default
   1 s) sets `BACKLOG_AT_EOF`, which means the engine was behind real time.
   **RTF** = the engine's own decode time (plus punctuation and VAD time),
   divided by audio fed, at its thread count. Criterion (2) needs both.
   - CPU is not bounded by RTF × threads. It includes worker threads
     spinning while they wait for work (onnxruntime and ggml both spin;
     sherpa-onnx 2.0.4 exposes no switch to turn it off) and, for sherpa, the
     Python child's own loop waking every 10 ms, which a C product child would
     not pay. Core-seconds therefore grow with the thread count even where the
     work does not. Read them as "what this child cost the box at this thread
     count", not as the model's arithmetic.
   - `summarize.py` reports CPU and RTF over **speech items only**. A
     VAD-gated engine idles through silence, so averaging in non-speech clips
     makes it look cheaper than it is while transcribing dialogue.
     Non-speech CPU is shown in its own column.
7. **Memory.** Peak RSS comes from `wait4()`. RSS is sampled every second,
   and `rss_drift_mb` = RSS at end of input − RSS at ready. In long runs,
   `rss_slope_mb_per_h` is the slope after the first minute.
8. **Host contention.** `host_other_load_cores` = whole-host busy cores during
   the run, minus the engine, the harness and the media load. A value above
   `--contended-cores` (default 0.5) sets `HOST_CONTENDED`. The 1-minute load
   average before and after each run is also recorded.
9. **Revisions.** A revision is an update that changes or removes a word that
   was not the last word on display before that update. Growth of the tail
   word does not count. Revisions are counted twice:
   - on normalised words: did the *words* change?
   - on raw display tokens: did anything the patron saw change? This is where
     a punctuation model that re-cases or re-punctuates earlier words shows up.

   Both exclude the display's last token, so neither sees the newest word
   re-cased or re-marked. For that, speech rows also carry (all in
   `harness/metrics.py`):
   - `prefix_violations`: updates whose segment text, as displayed, does not
     start with the previous text (D47's revises:false check);
   - `visible_rewrites`: (update, token) pairs, the last token included, where
     the old token is not a prefix of the new one; `summarize.py` also gives
     them per 10 minutes;
   - `rewrite_age_s`: per word, display-stable time − first appearance
     (p95, max). It includes the transducer's own growth of a word shown
     while still growing (freeze-tail's provisional tail: `Conta` →
     `contact`). The freeze-tail G3 bound is judged on this figure, as it was
     stated before the runs;
   - `display_only_age_s`: per word, display-stable time − the time the
     word itself stopped changing (p95, max): the part of the rewrite age
     that is casing and punctuation only. Reported beside `rewrite_age_s`,
     never used for a gate;
   - `stable_violations`: tokens below a `stable` count declared earlier in
     the segment that later changed (the sherpa child only);
   - `sr_lag_s`: **screen-reader lag**, the display-stable lag of the text cut
     to its declared `stable` prefix, i.e. of D47's append-only live region;
   - `raw_word_lag_s`: word lag of the transducer's own raw text (the `raw`
     lines, stamped before punctuation), and `delta95_s` = display-stable p95 −
     raw word-lag p95 of the same run: the punctuation policy's own cost, with
     host variance cancelled. Rows without raw lines use their word lag;
   - `punct_q_ref`: **punctuation quality** of the final display against the
     reference's own punctuation and casing (`metrics.punct_quality`): tokens
     are expanded to normalised words and aligned; a pair that ends a token on
     both sides is scored STOP (`.?!`) / COMMA (`,;:—`) / none (closing quotes
     stripped, Dr./Mr./Mrs./St./Vs. are none); a pair that starts a token on
     both sides is scored CAP (first letter upper case; `I` forms and tokens
     without a letter left out). Precision, recall and F1 with TP/FP/FN for
     each, plus `mark_ratio` (hyp marks / ref marks over boundary pairs),
     `case_accuracy` and `token_agreement`. Long runs repeat the reference per
     loop. With machine-drafted references this measures agreement with the
     drafter's punctuation, not correctness;
   - `punct_q_oracle` and `punct_q_ceiling` (after `tools/punct_oracle.py` and
     `rescore.py`): the final display against the same model run once per
     final segment with full context, on the run's own segmentation, and that
     oracle against the reference (the ceiling for `punct_q_ref`). Against the
     oracle each segment's first word is left out of CAP: the oracle always
     capitalises it, and a policy that carries casing across segments must
     not. The oracle runs after the measurement, so its cost is in no row.
10. **WER** is computed on normalised words: lower-case, numerals spelled out,
    hyphens split, punctuation dropped, and Dr/Mr/Mrs/St expanded. It is
    Levenshtein over the whole item. **Punctuation and casing present** is
    recorded per run. D47 does not count an all-caps, unpunctuated stream as
    meeting the budget.
11. **False words**: every word displayed on a `nonspeech` item. The rate is
    given per 10 minutes. Non-speech rows also carry `revisions_display`,
    `prefix_violations` and `visible_rewrites` and get the same policy flags
    as speech rows (`UNDECLARED_REVISIONS`, `PREFIX_VIOLATION`,
    `FROZEN_CONFLICT`, `PUNCT_MISMATCH`).
12. **Long-run mode** (`--long-hours H`) loops the listed items in **one**
    engine process with endpoint detection on, then reports word lag,
    display-stable lag, RSS and CPU per `--window-s` window, and also
    `lag_p50_drift_s`, `lag_p95_drift_s`, `display_stable_lag_p50_drift_s`,
    `display_stable_lag_p95_drift_s` (first window to last) and
    `rss_slope_mb_per_h`. Alignment is one full alignment while it costs less
    than about 20 M cells (minutes of audio). Beyond that, a 3 h run is aligned
    loop by loop, in order: loop k's reference is aligned against the
    hypothesis words not yet used that first appeared before the loop's end
    plus `--long-lag-window-s` (default 30 s), and the hypothesis words after
    the best end are left for loop k+1. A word that becomes final up to 30 s
    after its loop ends keeps its lag, so lag drift does not push the largest
    lags out of the sample. A word later than that is lost to the error count.
    Checked on the 10 min baseline runs with `rescore.py --force-per-loop`:
    WER, matched words and every lag percentile identical to the full
    alignment. `long_alignment` in the row says which method was used. The
    looped items are joined with no gap, so a loop's joins are mid-sentence
    for the engine. Put silence between items in the corpus if that matters.
13. **Media load** (`--media-load`) starts two `gst-launch-1.0` pipelines before
    the engine and stops them after it. The pipelines match
    `internal/audio/encode/stream.go` `rtpPipelineArgs` with `DefaultOpusParams`
    at 48 kHz mono:
    - `fdsrc blocksize=960 ! rawaudioparse … ! audioconvert ! opusenc bitrate=48000 frame-size=10 audio-type=restricted-lowdelay dtx=false inband-fec=true perfect-timestamp=true ! rtpopuspay ! udpsink host=127.0.0.1`
    - Each pipeline is fed 10 ms blocks in real time, and its RTP comes back on
      a loopback socket that the harness bound first.

    Per stream, it reports: blocks written, packets received, encoder-path
    delay p50/p99/max, delay growth from the first minute to the last, and
    CPU. Each packet is paired with its block by its RTP timestamp, so a lost
    packet does not shift later delays. Growth is measured only when the run
    lasts at least 3 minutes, so the two minutes do not overlap; a shorter run
    reports it as not measured. A stream "kept real time" when:
    - at most 2 blocks never came back as packets,
    - p99 delay was under 50 ms,
    - the delay grew by less than 10 ms (when measured), and
    - no block was written more than 1 s after it was due
      (`would_drop_blocks` = 0).

    **This load cannot drop a frame.** Its writer blocks on the encoder's
    stdin. The appliance does not: `internal/audio/encode/stream.go` queues
    100 blocks (1 s) and drops beyond that, counting the drops in
    `StreamStats.FramesDropped`. `would_drop_blocks` applies that rule to this
    writer's lateness. It is an emulation, not the appliance's counter. The
    real counter is read with `--appliance-log` (below).

    The load does **not** include Pion SRTP fan-out to clients or the core's
    WebSocket fan-out. Those need the product running; see "Running Phase 1".
14. **Appliance frame drops** (`--appliance-log FILE`). When the appliance is
    running, its media process logs `audio.encoder.frames_dropped` (field
    `dropped_blocks`, the stream's cumulative `FramesDropped`) and
    `audio.encoder.stopped` as JSON lines. Point `--appliance-log` at a file
    that log is being appended to, for example
    `journalctl -fu openaccessbridge-media -o cat > media.log`. Each row then
    records new drops per stream and encoder stops during the run, and sets
    `APPLIANCE_FRAMES_DROPPED` or `APPLIANCE_ENCODER_STOPPED`. Drops are
    logged only when they happen, so a zero means "none logged".
    `lines_in_window` shows whether the log was live.

### Engines

Everything is pinned in `manifest.tsv`. The engine names below are what
`--engines` takes.

| `--engines` name | Model | Licence | Role | Policy |
|---|---|---|---|---|
| `zipformer-en-int8+punct` | sherpa-onnx streaming Zipformer-en 2023-06-26 (int8 encoder and joiner, fp32 decoder) + online punctuation/casing en 2024-08-06 (int8) | Apache-2.0 per model cards; not reviewed (punctuation training data not reviewed) | shortlist | Greedy transducer. The punctuation model runs under the commit policy given by `--punct-mode`/`--punct-opts` (default `every`: the whole open segment re-punctuated on every change, which **revises shown text**; see "Punctuation modes"). Its time is inside the engine process, so it is inside the lag. |
| `zipformer-en-int8+punct-fa-m1l8`, `-fa-m0l12`, `-fa-m1l12`, `-fa-m1l12h096`, `-ft-m0l12`, `-fp-k2`, `-fp-k3` | the same, each with a FIXED policy: `freeze-append` M=1 L=8 / M=0 L=12 / M=1 L=12 (H=0.8) / M=1 L=12 H=0.96, `freeze-tail` M=0 L=12 H=0.8, `freeze-prov` K=2 / K=3 (Tcap=0.7, whole segment) | as above | freeze-policy candidates | As above. They refuse `--punct-mode`/`--punct-opts`; use `zipformer-en-int8+punct` with those flags for any other setting. |
| `zipformer-en-int8+punct-phase1`, `-phase1-fast` | the same, FIXED `freeze-append` M=1 L=8 H=0.8 `SEGCAP=1` / M=0 L=8 H=0.8 `SEGCAP=1` | as above | D47 Phase 1 primary / fallback (adopted 2026-12-11) | As above. They refuse `--punct-mode`/`--punct-opts`. |
| `nemotron-en-560` | Nemotron Speech Streaming EN 0.6B, 560 ms, int8 (2026-04-25 export) | NVIDIA Open Model License | shortlist (likely N305-only) | Greedy transducer; built-in punctuation and casing. |
| `nemotron-3.5-160` | Nemotron 3.5 ASR Streaming 0.6B, 160 ms, int8 | OpenMDW-1.1 | shortlist; failed criterion 2 on the dev host [M] | Greedy transducer. |
| `nemotron-3.5-560` | same, 560 ms export | OpenMDW-1.1 | shortlist (licence fallback; `fetch.sh --all`) | Greedy transducer. |
| `whisper-tiny.en-vad`, `whisper-base.en-vad` | whisper.cpp v1.9.6 + Silero v6.2.0 (ggml) | MIT (model-card licence tags disagree, [U]) | baseline | **Fixed non-overlapping 2 s chunks, VAD-gated, append-only. Not LocalAgreement-2.** Greedy decoding, no context carry-over, temperature fallback off, full encoder window (`audio_ctx=0`). Words cut at chunk boundaries cost accuracy. |
| `zipformer-en-int8` | Zipformer without punctuation | Apache-2.0 | comparison only | Fails the punctuation/casing requirement; kept to price the punctuation model. |
| `kroko-en` | Kroko 2025-08-06 | CC-BY-SA community licence | measure only | Greedy transducer. |
| `nemo-fc-480` | NeMo fast-conformer 480 ms int8 export | NGC Terms of Use (NOT CC-BY) | measure only, licence-blocked | Greedy transducer. |

All sherpa runs use `greedy_search`, with endpoint detection ON at the
sherpa-onnx defaults:

- rule 1: 2.4 s of trailing silence with nothing decoded;
- rule 2: 1.2 s of trailing silence after text;
- rule 3: 20 s maximum segment length.

At an endpoint the segment is finalised and the stream is reset, as a
multi-hour show requires. A reset discards encoder context, so the words just
after it can suffer. Whatever the long run measures includes that.

**Moonshine v2 streaming is not implemented.** It is optional in D47. It needs
Moonshine's own C API or the `moonshine-voice` package, not sherpa-onnx, and it
revises text. Any engine that speaks the protocol below can be added to
`ENGINES` in `harness/run.py` without changing how it is measured.

### Engine protocol

| Channel | Content |
|---|---|
| stdin | Raw S16LE mono 16 kHz, in 10 ms blocks paced in real time; EOF ends the stream. |
| stdout | One JSON object per line, flushed immediately. |

The stdout lines are:

- `{"ev":"ready","load_s":…,"revises":true|false}`, once, after load and
  warm-up. `revises` declares whether text already shown can change. A child
  that declares `false` and then rewrites shown text gets
  `UNDECLARED_REVISIONS`;
- `{"ev":"text","seg":N,"final":false|true,"text":"…"}`, with the full
  current text of segment N, whenever it changes. Segments are displayed in
  order of first appearance.
- `{"ev":"stats","engine_compute_s":…, …}`, once, after EOF.

The sherpa child adds spike diagnostics (not D47's contract):

- `ready` also carries `punct_mode` and `punct_params`;
- every `text` line carries `"stable": N`, the number of leading display
  tokens the policy promises never to change (the feed for D47's
  append-only screen-reader region). It is checked: see `STABLE_VIOLATION`;
- after the text line(s) of each raw change and of each segment end,
  `{"ev":"raw","seg":N,"a":S,"raw":"…","end":B,"p_ms":X}`: the transducer's own
  text, the audio seconds fed when it changed, and the punctuation time spent
  in that step. The harness keeps them in the transcript (`raw`, and `ext` for
  the stable counts) and stamps each at arrival − `p_ms`, the moment the raw
  text was available;
- `stats` adds `n_punct`, `punct_s`, `punct_ms_max`, `punct_in_words_mean`,
  `punct_in_words_max` and the policy's own counters `frozen_conflict`,
  `prefix_violation` (self-checked, revises:false modes), `case_override`,
  `deferred_mark`, `punct_mismatch` and `stall_fired`.

This is the spike's protocol, not D47's engine-child contract (`t`,
`revises`, `a0`/`a1`, `conf`). The mapping is: `seg` + `text` correspond to one
D47 segment update; `revises` is declared once, in `ready`. Nothing here emits
a confidence, so whether any candidate's confidence separates bad text from
good is **not measured** by this harness. The low-confidence state D47 relies
on needs that measurement before Phase 1 can say anything about it.

### Punctuation modes

`--punct-mode` (with `--punct-opts K=V,…`) chooses how the sherpa child drives
the punctuation/casing model. The code is `engines/punct_policy.py`; a policy is
a pure function of the raw text events, their audio-sample positions, the
end reasons (below) and the model's output (no wall clock), and the model runs
at `--punct-threads 1`, so `tools/punct_replay.py verify` can re-drive a
real-time run and must reproduce its text exactly.

**What `revises` means.** D47's contract: a child that declares
`revises:false` promises that every update of a segment is a string-prefix
extension of the segment's previous text **as displayed**, casing and
punctuation included. Growth of the newest word (`AM` → `AMERICAN`) and a mark
appended to it (`word` → `word,`) keep that promise; re-casing or
re-punctuating anything already shown, the newest word included, breaks it. A
mode declares `false` only if it guarantees the promise by construction; a mode
that freezes most tokens but may still change the last one declares `true`,
and its `stable` count says which prefix is final. The harness checks both
ways: `UNDECLARED_REVISIONS` (the older count, which ignores the last token)
and `PREFIX_VIOLATION` (D47's exact check).

| Mode | `revises` | Parameters (default) | Behaviour |
|---|---|---|---|
| `every` | true | – | The baseline control: the whole open segment through the model on every raw change. `stable` = 0 until the segment ends. |
| `endpoint` | true | – | Raw (ALL CAPS) text while the segment is open, punctuated once at its end. Not a freeze policy. |
| `freeze-append` | **false** | M (0), L (8), H (0.8 s), MAXNEW (8) | Append-only. A word is shown once the next raw word starts; its mark is decided M words later (M=1: appended to it when the following word is shown, so ". The" arrives in one update). Model input = the last L committed words (across segments) + at most MAXNEW+1+M new words, so ≤ L+MAXNEW+2 whatever the segment length. Stall: H audio-seconds without a raw change shows the tail word too, its mark left pending. A frozen word whose raw word later changes (a stalled partial word) keeps its token and counts a `frozen_conflict`; nothing is corrected. Segment end: every pending mark decided, no synthetic full stop. `stable` = words whose mark is decided. |
| `freeze-tail` | true | M (0), L (12), H (0.8 s), MAXNEW (8) | `freeze-append` plus the uncommitted tail word shown provisionally (cased, no mark, partial words included). With M=0 only the display's last token can change. With M=1 the pending mark lands on the second-to-last token (an append, but the revision count sees it). |
| `freeze-prov` | true | K (2), Tcap (0.7 s), Wn (`whole`) | The model's current output for the whole open segment (or the Wn words before the first unfrozen one plus the rest) shown provisionally; word i freezes once K calls saw it as non-tail, or Tcap audio-seconds after it first became non-tail. Model input grows with the segment (up to rule 3's 20 s). `stable` = frozen words. |

The casing rule for a committed word (all freeze modes): capitalise after a
committed `.?!` (or at stream start); otherwise, if the model's token for the
previous word ends a sentence (or the previous word is not in this call), and
the model capitalised this word, lower-case it (`case_override`; `I` forms are
kept); otherwise keep the model's casing. So "word The" (stop not shown, capital
shown) never appears, across segments too. When the model returns a different
token count from its input, tokens are matched to words by body and an
unmatched word is shown in lower case without a mark (`punct_mismatch`).

**Opt-in casing variants (added after the decision rule was applied; off
unless given, so no pre-registered configuration changes):** `SEGCAP=1`
capitalises a segment's first word when the previous segment ended at a
*silence* endpoint, as rule (a) does after a stop (no synthetic stop is
added); `CAPSLC=1` lower-cases a model token whose body is 3 or more letters,
all upper case (`O'CLOCK`), before the rule, keeping `I` forms (it also
lower-cases real acronyms). Any freeze mode takes them, e.g.
`--punct-opts M=1,L=8,H=0.8,SEGCAP=1,CAPSLC=1`.

**End reasons.** The child's end `raw` line and final `text` line carry
`reason`: `silence` (endpoint rule 1 or 2), `forced` (rule 3, the 20 s
segment-length limit, which often falls mid-sentence and sometimes mid-word)
or `eof`; sherpa-onnx does not say which rule fired, so
`punct_policy.end_reason` calls an end forced when the segment ran at least
rule3 − 0.5 s and the raw text last changed less than rule2 s before it. The
harness keeps them in the transcript (`end_reasons`) and counts them in the
row. A client should start a new line only after a silence endpoint.
`punct_replay.py` re-drives with the recorded reasons, and infers them from
the raw positions for runs that predate them.

## References: the ruler, and who checked it

Word lag is measured against a reference's word **end** times. The research
showed that the choice of reference alone changed the answer by 2×. So the
harness **refuses** to score speech against a reference that is not marked
`human_verified: true`. With `--allow-unverified-refs` it runs, but every
result carries `REFERENCE_NOT_HUMAN_VERIFIED`, and the summary leads with a
warning.

A reference file (`oab-asr-ref/1`, JSON) is bound to one exact audio file by
its sha256. `run.py` validates every reference before it runs anything
(`tools/refs.py` `validate`): a reference with **no** `audio_sha256`, one made
for different audio, or one with times out of order or past the end of the
audio is refused, with or without `--allow-unverified-refs`. It holds:

- `words`: `[word, start_s, end_s]` for each word;
- `human_verified`, `verified_by`, `verified_on`;
- `drafted_by`: what machine made the first draft (kept through `import`);
- after `import`: `draft_sha256` (the draft the labels came from),
  `labels_sha256`, and `edits` (words changed, added and removed, and end
  times moved by more than 10 ms, against the draft).

A reference counts as human-verified only if it came through `import` with
that provenance and either at least one edit or a stated
`--no-edits-needed` reason. `import` **refuses** a label file identical to the
draft: an export imported straight back is far more likely to mean nobody
opened it than that a machine draft was perfect.

The workflow:

```sh
PY=$ASR_SPIKE_CACHE/venv/bin/python
$PY -I tools/refs.py draft  reel1.wav --out reel1.ref.json          # Parakeet-TDT 0.6B v3 draft
$PY -I tools/refs.py labels reel1.ref.json --out reel1.labels.txt   # Audacity label track
#  Audacity: import reel1.wav, then File > Import > Labels; listen through ALL of it;
#  fix words, and their punctuation and casing; drag each label's END to where
#  the word audibly ends; Export Labels.
$PY -I tools/refs.py import reel1.labels.txt reel1.wav --draft reel1.ref.json --out reel1.ref.json --verified-by "Full Name"
$PY -I tools/refs.py check  reel1.ref.json reel1.wav
```

The tool still cannot tell whether a person really listened. The edit count
makes an untouched draft visible, and `--verified-by` puts a name on the
claim. Treat it as a signature.

The Parakeet drafter has a known fault: the research recorded phrase loss
that was not root-caused (`docs/research/live-transcription.md`, risks table,
"Parakeet phrase loss"). A phrase missing from a draft reference shows up as
engine insertions and unmatched words, so a person correcting a draft should
listen for whole missing phrases, not only for wrong words.

The draft backend is offline Parakeet-TDT 0.6B v3 (CC-BY-4.0, via sherpa-onnx).
It uses token timestamps plus durations, which are quantised to 80 ms frames.
`--backend whisper` uses whisper.cpp `-ml 1` word segments, which the research
found run early (one word ended 1.2 s before Parakeet's estimate). Either is a
draft, never a reference.

### GPU on the dev host (reference tooling only)

A dev-host GPU (B9: a GTX 1080 was offered) may be used to draft references
with larger fp32 models, and for a second forced alignment of the
human-corrected text from a different model family than Parakeet (wav2vec2/MMS
CTC). Where the two references disagree is where the person checking listens
first; neither replaces `tools/refs.py import`. GPU tools live in their own venv
and whisper.cpp build directory: never install a `+cuda` sherpa-onnx or
`onnxruntime-gpu` into `$ASR_SPIKE_CACHE/venv`, because `==2.0.4` also accepts
`2.0.4+cuda…` (the row is then flagged `GPU_BUILD_IN_VENV`). Measured runs are
CPU only, with the engine child started under `CUDA_VISIBLE_DEVICES=""` and no
GPU job running alongside, and no GPU figure is evidence for D47. Pascal needs
the 580 driver branch, CUDA ≤ 12.9, PyTorch ≤ 2.14 cu126 and fp32 (no bf16;
GP104 fp16 is too slow to use).

## Corpus

A corpus is a JSON file (`oab-asr-corpus/1`). Each item has:

- `id`, `kind` (`speech` | `nonspeech` | `lyrics`), `category`, `audio`,
  `synthetic`;
- `ref`, for speech items.

`lyrics` is for songs with lyrics. Every word shown on a `nonspeech` or
`lyrics` item is counted, but `summarize.py` keeps lyrics out of criterion 5's
false-word figure and reports them in their own column, because a correctly
transcribed lyric is not a hallucination. Every category is also broken out
in its own table.

The corpus file and everything it points to must live **outside** the repo
(`run.py` refuses otherwise). Paths are relative to the corpus file. Audio
must be 16 kHz mono S16 WAV:

```sh
ffmpeg -i in -ac 1 -ar 16000 -sample_fmt s16 out.wav
```

**The Phase 1 corpus** (BLOCKERS B9), which does not exist yet:

- licensed film-like dialogue over music and effects, with human transcripts,
  human-verified word end times, and human-verified punctuation and casing;
- a non-speech reel, with each part as its own item and a `category` that names
  it:
  - score
  - songs with lyrics (`kind: lyrics`, reported separately)
  - effects
  - crowd
- a foreign-language clip;
- an analog-input and level set: hum, low level, clipping;
- overlapping speakers, and character names.

Content must be licensed for this use. Never commit any of it.

The dev-host smoke corpus (`tools/seed_devhost_corpus.sh`) has:

- three clean speech clips: a 60 s presidential address, JFK's 11 s inaugural
  line, and a 44 s audiobook reading that may overlap LibriSpeech training
  data;
- four **synthetic** non-speech clips: silence, near-silent room tone,
  synthesised tones and test tones.

None of it is film audio.

## Phase 1 go criteria (D47)

Go only if **all six** hold for at least one model, on an idle N100 running
alongside 2× opusenc at 10 ms (D25) plus WebRTC/WebSocket fan-out load:

1. **Word lag** within budget: p50 ≤ 1.5 s, p95 ≤ 2.5 s. The configuration
   must include punctuation and casing.
2. **ASR steady-state CPU** ≤ 2.0 core-seconds per audio-second, **and RTF ≤
   0.5** at its thread count, with **no lag drift over a 3 h run**.
3. **The HI path stays within D10** (HI ≤ 150 ms), with **zero added frame
   drops**.
4. **Word accuracy** on a licensed, film-like dialogue-over-music corpus with
   human references, reported next to the 98–99% live-caption norms (FCC
   example 99%, Ofcom NER 98%). **The pass threshold is OPEN. The product
   owner must set it BEFORE the run** (D47 OPEN item (e)). A threshold chosen
   after seeing the results is not a threshold.
5. **False words** on a non-speech reel ≤ 1 per 10 minutes after gating. The
   reel covers score, songs with lyrics (reported separately), effects and
   crowd.
6. **Model licence** cleared for commercial redistribution.

What the harness measures toward each criterion:

| # | What `run.py` gives | What it does not give |
|---|---|---|
| 1 | Word lag and display-stable lag to engine output, p50/p90/p95/max; punctuation/casing presence. The budget mark is on display-stable lag, for configurations with punctuation and casing only. | The core → WebSocket → phone → render hop: the harness stops at the engine's stdout, and the product path to a phone is not built until Phase 2. Phase 1 must report this hop separately (estimated) or measure it end to end once it exists. Lag of words the engine got wrong. |
| 2 | core-s / audio-s (ready to process exit, speech items) and RTF, per thread count; `BACKLOG_AT_EOF`; long-run windows with lag, display-stable lag and RSS drift. | A spin-free figure: core-seconds include idle worker threads spinning. A C child's cost (this child is Python). |
| 3 | With `--appliance-log`: the appliance's own `FramesDropped` and encoder stops during each run. With `--media-load` (no appliance): whether two stand-in opusenc pipelines kept real time, and `would_drop_blocks`, an emulation of the appliance's drop rule. | Glass-to-ear HI latency (D10 is glass-to-ear; that needs the loopback rig, B3 hardware and the appliance's latency harness). A stand-in pipeline cannot drop a frame itself. |
| 4 | Normalised WER per item, pooled. | The threshold; the licensed corpus. |
| 5 | Words shown per 10 minutes on non-speech, excluding lyrics; lyrics in their own column; every category in its own table. | "After gating": no music/event gate exists yet beyond Whisper's VAD, and transducers run ungated. A gate, once chosen, must run inside the engine child so its CPU and lag land in criteria 1 and 2, and criterion 4 must be measured with it on. |
| 6 | The licence of each engine, recorded in every row. | The legal review (B9). |

## Running Phase 1 on the N100

1. **Prepare the box.** It should run nothing but the appliance. Record:
   - `grep -o avx_vnni /proc/cpuinfo | head -1` (the harness records this too);
   - `sudo dmidecode -t memory` (channels and speed);
   - ambient temperature;
   - power and thermal settings.
2. **Fetch, on the box itself, so GGML_NATIVE builds for that CPU:**
   ```sh
   export ASR_SPIKE_CACHE=/var/tmp/oab-asr-spike
   ./fetch.sh --all
   ```
   Offline: copy the archives listed in `manifest.tsv` to a stick and run
   `./fetch.sh --all --seed /media/stick`. Every file is still sha256-checked.
3. **Corpus.** Build the Phase 1 corpus file with human-verified references.
   Check every reference with `tools/refs.py check`.
4. **Set the accuracy threshold** (OPEN item (e)) and write it down before
   step 5.
5. **Thread sweep, idle:**
   ```sh
   PY=$ASR_SPIKE_CACHE/venv/bin/python
   $PY -I harness/run.py --corpus /path/outside/repo/phase1.json --threads 1,2,4 \
     --engines zipformer-en-int8+punct-phase1,zipformer-en-int8+punct-phase1-fast,zipformer-en-int8+punct,nemotron-en-560,nemotron-3.5-160,nemotron-3.5-560,whisper-tiny.en-vad,whisper-base.en-vad
   ```
   The Zipformer runs with the punctuation freeze policy the owner adopted
   on 2026-12-11 (D47 budget section): `zipformer-en-int8+punct-phase1`
   (`freeze-append` M=1 L=8 H=0.8 s, `SEGCAP=1`) is the primary, and
   `zipformer-en-int8+punct-phase1-fast` (M=0, otherwise the same) is the
   fallback, the faster configuration (the owner's term), run beside it;
   which one Phase 1 carries forward is decided on the N100 results (the
   owner did not state a trigger). Both presets fix
   their policy, so `--punct-mode`/`--punct-opts` are refused with them.
   Plain `zipformer-en-int8+punct` (`every`) is kept as the control the
   freeze gates compare with (WER, rewrites); it is not a Phase 1 candidate.
   Punctuation quality is re-judged here against the human-verified
   punctuation and casing, and reported against the full-context ceiling of
   the same audio: run `tools/punct_oracle.py` on the result files, then
   `rescore.py` (step 8), so each row gets its oracle and ceiling legs.
6. **Under load.** Start the appliance with WebRTC clients at the D11 cap
   (100, the largest profile cap and the worst case) and WebSocket fan-out.
   That load generator does not exist yet: it is Phase 1 work, or run real
   clients. Capture the media process's log to a file
   (`journalctl -fu openaccessbridge-media -o cat > media.log`) and repeat
   step 5 with `--appliance-log media.log`. **Do not add `--media-load` while
   the appliance runs:** that would add two more encoders, four in all, not
   D25's two. Use `--media-load` only when the appliance is not running.
7. **Long run**, for each surviving model at its chosen thread count, with the
   appliance under the same load as step 6:
   ```sh
   $PY -I harness/run.py --corpus /path/outside/repo/phase1.json --engines E --threads N \
     --items <speech ids> --long-hours 3 --appliance-log media.log
   ```
   For the Zipformer, E is `zipformer-en-int8+punct-phase1` (or
   `zipformer-en-int8+punct-phase1-fast` if that is the one carried forward).
8. **Summarise:**
   ```sh
   $PY -I harness/summarize.py results/results-*.jsonl --title "Phase 1 - N100" > results/summary.md
   ```
   If a reference is corrected afterwards, re-score instead of re-running:
   ```sh
   $PY -I harness/rescore.py --corpus /path/outside/repo/phase1.json --out results/rescored.jsonl results/results-*.jsonl
   ```
   Then summarise `rescored.jsonl`.
   Copy the table, never the `private/` transcripts, into the Phase 1 record.

Do not pin the engine with `--cpus` on the N100. The point is to see it share
4 cores with media. The dev-host baseline pins only because that host is
shared with other work.

## Freeze policies: procedure

D47 required a punctuation commit (freeze) policy before Zipformer+punct
could be judged; the owner adopted `freeze-append` on 2026-12-11 (the presets
below). `freeze.sh` holds the exact commands; run one stage at a time.

1. **Checks:** `harness/test_punct_metrics.py`; `tools/punct_replay.py
   validate` (replaying `every` must reproduce the baseline: clips 0.63 /
   1.59 s and continuous 0.63 / 3.14 s, max 18.5 s, within ±0.02 s, and
   exactly 34 and 369 display revisions); `tools/punct_replay.py selfcheck`
   (each mode over a saved clip: frozen tokens never change, freeze-append
   is append-only, freeze-tail M=0 changes only its last token).
2. **Pre-screen (offline replay, not a measurement):** `tools/punct_replay.py
   grid` re-drives the policies over the baseline's saved raw events
   (no-punctuation clip runs 20261211T165429; the 10-minute `every` run
   20261211T172054 with its own punctuation call re-timed and subtracted),
   with the real model at 1 thread on one core, and ranks the freeze-append
   configurations. Every replay figure is labelled
   `[M, dev host, OFFLINE REPLAY, unverified refs]`.
3. **Real time** (`--cpus 2-5`, 2 threads): the clip runs C0–C7 and the
   10-minute continuous runs L1–L3 (optional L4). The continuous `every`
   control is the baseline run 20261211T172054, read-only, re-scored with an
   oracle into `results/freeze/rt-control/`.
4. **Post:** `tools/punct_oracle.py`, `tools/punct_replay.py verify` (each
   policy re-driven from its run's own raw events must reproduce the child's
   text sequence exactly; continuous p95 within ±0.15 s of the replay), then
   `rescore.py` and `summarize.py` (the "Freeze policies" table).

The decision rule (gates G0 integrity, G1 latency on Δ95, G2 punctuation
quality against the reference ceiling and the oracle, G3 family constraints;
families taken in the order freeze-append, freeze-tail, freeze-prov) was fixed
before the real-time runs and is recorded with the D47 work; it selects on the
dev host only and is never evidence for the N100 budget.

The rule's clause "differences under 0.05 F1 count as ties" has two readings
for G2, and the outcome depends on which one is meant, so both are reported
(on 2026-12-11 the owner resolved the question for Phase 1 by adopting
`freeze-append`, accepting its reduced punctuation, D47 budget section; the
clause's general reading is still unfixed): **strict** (every G2 leg at or above its bar)
and **tie** (a leg short of its bar by less than 0.05 F1 passes; the mark
ratio band is unchanged). `punct_replay.py grid` ranks under both, and
`punct_replay.py gates` (run by `freeze.sh post`) judges the real-time
continuous rows under both and appends the table and each reading's 7.6/7.7
outcome to `summary.md`. G2 does not depend on host speed: it is a function
of the transducer's raw text and segmentation, which were byte-identical
across the dev host's continuous runs. On another CPU it changes only if the
transducer's raw text does.

`./freeze.sh posthoc` holds runs made after the rule was applied, into
`results/freeze/rt-posthoc/` (labelled `posthoc`): the continuous real-time
run of freeze-append M=1 L=8 H=0.8 (C1), which the tie reading would select
but the procedure never ran continuously.

`./freeze.sh adopted` and `./freeze.sh adopted-post` hold the confirmation
run made after the owner adopted `freeze-append` for Phase 1 (2026-12-11,
"adopt freeze append"): the presets `zipformer-en-int8+punct-phase1`
(M=1 L=8 H=0.8, `SEGCAP=1`, primary) and `zipformer-en-int8+punct-phase1-fast`
(M=0 L=8 H=0.8, `SEGCAP=1`, fallback), clips and then the continuous run,
one process at a time, into `results/freeze/rt-adopted/`. `ADOPTED_ENGINES`
(`phase1` or `phase1-fast`) and `ADOPTED_PARTS` (`clips` or `long`) re-run one
row; move a flagged row's `results-*.jsonl` aside first. `adopted-post` runs
the oracle, `verify`, `rescore` and the summary with gates into
`results/freeze/rt-adopted/summary.md`, against the existing
`rt-control/rescored.jsonl`, which it only reads (run `post` first).

`tools/punct_replay.py config MODE OPTS [MODE OPTS …]` (`-` for no options)
replays any configuration offline, under the same labels as the pre-screen;
the post-hoc `SEGCAP`/`CAPSLC` replay in `BASELINE.md` was made with it. The
results are in `BASELINE.md`, "Punctuation freeze policy (2026-12-11)".

## Results

`--out` defaults to `results/`, which is git-ignored.

| File | Content |
|---|---|
| `results/results-<time>.jsonl` | One row per run: metrics, host facts (CPU model, AVX2/AVX-VNNI/AVX-512, kernel, `pip freeze` of the venv when the run started, sherpa_onnx version), sha256 of every model file and engine binary loaded (`model_sha256`), sha256 of the harness and engine sources (`code_sha256`), the exact engine command, flags, and per-word lags in ms. No transcript text. |
| `results/private/<run>.transcript.json` | Every stamped emission and the final display text; for the sherpa child also `ext` (stamp, segment, final, stable) and `raw` (stamp − punctuation time, segment, audio s, raw text, end). Keep it local. |
| `results/private/<run>.oracle.json` | `tools/punct_oracle.py` output: the full-context oracle tokens (transcript text), next to the transcript or in its `--out-dir`; `rescore.py --oracle-dir DIR` (repeatable) reads the latter. Keep it local. |
| `results/private/<run>.stderr` | The engine's stderr. |
| `results/private/media-<run>.json` | The media-load result. |

Flags a row can carry:

- `REFERENCE_NOT_HUMAN_VERIFIED`
- `HOST_CONTENDED`
- `PACING_LATE`
- `ENGINE_EXIT_NONZERO`
- `BACKLOG_AT_EOF`: the engine finished more than `--eof-backlog-s` after
  end of input, so it was behind real time
- `MEDIA_LOAD_MISSED_REALTIME`
- `MEDIA_ON_SEPARATE_CORES`: engine and media load were pinned to disjoint
  CPUs, so the row cannot show contention between them
- `APPLIANCE_FRAMES_DROPPED`, `APPLIANCE_ENCODER_STOPPED`
- `UNDECLARED_REVISIONS`: the child declared `revises: false` and rewrote
  shown text before its last token
- `PREFIX_VIOLATION`: the child declared `revises: false` and an update was not
  a prefix extension of the segment's previous text as displayed (D47's check;
  catches the last token too)
- `STABLE_VIOLATION`: a token below a declared `stable` count changed
- `FROZEN_CONFLICT`: the policy froze a word whose raw word later changed
  (kept as shown, counted in `engine_stats.frozen_conflict`)
- `PUNCT_MISMATCH`: the punctuation model returned a different token count
  from its input at least once
- `NOT_RESCORED` (rescore only): the transcript was missing
- `MODEL_NOT_IN_FETCH_LIST`: a sherpa model file `fetch.sh` never recorded
- `GPU_BUILD_IN_VENV`: the venv holds a CUDA build (`+cuda`, `onnxruntime-gpu`
  or `nvidia-*` packages), so the binary measured is not the CPU one even though
  the engine child runs with `CUDA_VISIBLE_DEVICES=""`

At launch, `run.py` hashes every model file an engine will load and compares
it with the list `fetch.sh` wrote when it unpacked the verified archive
(`$CACHE/models/.ID.files.sha256`). A file that changed since is refused.
`fetch.sh` copies files into the cache and never hard-links them to a seed,
so editing a seed cannot change the cache behind its back.

## Known limitations of the harness

- It measures to engine output, not to the phone (see Protocol 5).
- The media load covers the two opusenc encoders only, not Pion SRTP fan-out
  and not WebSocket fan-out. It cannot drop a frame itself (Protocol 13).
- There is no spin control: core-seconds include idle worker threads
  spinning, and so depend on the thread count as well as the model.
- The sherpa child is Python; its 10 ms loop is in its CPU figure.
- No confidence is emitted or scored.
- The harness itself is Python. It paces from a sleeping loop, and every row
  records its accuracy (`pacing_late_ms_max`).
- The Whisper policy is the simplest one (fixed chunks). LocalAgreement-2 or
  VAD-cut segments would change both lag and accuracy, and are not here.
- No music or audio-event gate is implemented for transducers. Criterion 5
  "after gating" cannot be fully judged until one exists.
- Pip packages are pinned by version, including dependencies, not by wheel
  hash, because the N100 may run a different CPython. `pip freeze` of the
  venv as it is at run time goes into every row.
- `whisper_engine` and `libwhisper.so` are built on the box from the pinned
  source, so they have no pinned hash; each row records their sha256.
- The whisper.cpp source tarball comes from GitHub's codeload, which generates
  it on request. Its sha256 is pinned as observed on 2026-12-11. A mismatch
  means re-checking that commit `96ec4d98` is tag v1.9.6, then re-pinning; it
  does not mean tampering, but treat it as tampering until checked.
- Two manifest entries have no publisher digest: the Zipformer-en and
  punctuation archives predate GitHub asset digests. Their hashes were computed
  from this host's download (`local:` in the manifest).

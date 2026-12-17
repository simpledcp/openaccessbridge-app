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
| `engines/event_gate.py` | The gate core (D47 "the gate holds back words only when nobody is speaking"), pure: per raw word, shown or held, from speech evidence over the word's token-timestamp span; fail-open deadline; integer sample clock. Imported by the engine child and by `tools/gate_replay.py`. |
| `engines/gate_scorer.py` | The gate's live evidence (Silero v6.2 VAD bit, AudioSet tagger speech/non-speech scores), computed inside the engine child the way `tools/gate_scores.py` computes it offline; also used by `gate_replay.py verify`. |
| `engines/whisper_engine.cpp` | Engine child for whisper.cpp with Silero VAD: fixed 2 s chunks, VAD-gated, append-only. |
| `harness/run.py` | The harness. It paces audio in real time into an engine child, stamps every emission, and measures CPU and RSS. |
| `harness/metrics.py` | Normalisation, WER, word lag and revision counting. Pure functions. |
| `harness/media_load.py` | Two gst-launch opusenc pipelines built exactly like D25's encoder, with real-time-kept checks. |
| `harness/summarize.py` | Turns result JSONL into a markdown table. It never includes transcript text. |
| `harness/rescore.py` | Re-scores saved runs against the current references and scoring code, from the stamped emissions kept in `results/private/`, so a run need not be repeated after a reference is human-verified. With `--load-report`, also checks each row against a `cmd/patron-loadgen` report (step 6). Stamps every row it re-scores with the full sha256 of the scoring code it ran (`scoring_code_sha256`), the num2words version (`scoring_deps`) and the corpus file's sha256 (`rescore_corpus_sha256`). |
| `harness/load_report.py` | The step 6 load check, pure: places each row's engine run on the report's clock and records whether the patron load held over it (`load` block, `LOAD_*` flags). Called by `rescore.py`. |
| `harness/judge.py` | Criterion 4, computed: the owner's accuracy rule (D47 item (e)) over re-scored clips-mode rows, against a frozen rule file (`oab-asr-phase1-rule/1`). Writes the rule template and prints its sha256; refuses inputs that are not the frozen, complete, declared run; gives each declared configuration PASS, FAIL or UNDECIDED and the criterion-4 verdict. `--rehearsal` runs the same computation on other data, stamped on every line and never "met". |
| `harness/test_judge.py` | Spike-local checks of the judge (synthetic rules, corpora and rows: PASS, FAIL, UNDECIDED, k = 1 against k = 5, each guard alone, every refusal, duplicate attempts, undeclared configurations, rehearsal stamping, determinism, the source-clustered bound). Run by hand; not in `make check`. |
| `harness/test_punct_metrics.py` | Spike-local checks of the punctuation metrics and policies (fake model, no audio). Run by hand; not in `make check`. |
| `harness/test_load_report.py` | Spike-local checks of the load check (synthetic reports and rows: coverage, margin, gaps, minimum 99, a pre-steady first hold window, load below step 6's, generator flags, clock basis and skew, mismatch and the target's host, attachment, summary labels). Run by hand; not in `make check`. |
| `harness/test_gate.py` | Spike-local checks of the gate core (order, fail-open deadline, finality, speech-conditioned rule, no hold of an open tail word, every preset and grid row able to hold, append-only into the punctuation policy), the held-word alignment and its time attribution, the gate-CPU basis, the pre-screen split, `tslag`, and the agreement of the live and offline evidence paths. Run by hand and by `gate.sh checks`. |
| `live/` | **Live test page**: engines side by side on the running app's own HI feed ("Live test"). Never a measurement. |
| `tools/refs.py` | Reference word-timing files: draft from a model, export to Audacity, import a human-corrected version, check. |
| `tools/seed_devhost_corpus.sh` | Builds the dev-host smoke corpus from the research clips. This is not the Phase 1 corpus. |
| `tools/punct_oracle.py` | Post-hoc full-context punctuation oracle for saved runs (the model once per final segment). |
| `tools/punct_replay.py` | **Offline replay pre-screen** of the commit policies over saved raw events; also the self-check and the re-drive check of real-time runs. Never a measurement. |
| `tools/mix_gate_corpus.py` | The gate test corpus's source list (every download pinned by sha256, licence recorded) and its builder: real excerpts, SMR mixes, derived references, `corpus.json`, `LICENCES.md`, and a check through `run.py`'s own loader. |
| `fetch_gate_corpus.sh` | Downloads (or seeds), verifies and decodes the gate test corpus's sources, then builds it in `$ASR_SPIKE_CACHE/corpus-gate/`. |
| `tools/gate_scores.py` | **Offline per-window scores** of the gate candidates (audio tagging and VAD models, manifest set `gate`): speech, music and singing evidence per trailing window, cost at 1 thread, a self-check. Never a gate measurement. |
| `tools/gate_replay.py` | **Offline replay pre-screen** of gate configurations over a real-time control run's saved raw lines and `gate_scores.py` output; also the exact re-drive check of gated real-time runs (`verify`), the gate-off regression check (`regress`), the decision rule on real-time rows (`gates`), the token-timestamp lags (`tslag`) and a self-check. Never a measurement. |
| `baseline.sh` | The exact runs behind `BASELINE.md`. |
| `freeze.sh` | The exact commands of the freeze-policy measurement, stage by stage. |
| `gate.sh` | The exact commands of the gate work, stage by stage: checks, offline scores, the real-time control and regression runs, the replay pre-screen, the real-time gated runs and the post stage (verify, rescore, summary, decision rule). |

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
    WebSocket fan-out. Those need the product running and
    `cmd/patron-loadgen`; see "Running Phase 1", step 6.
14. **Appliance frame drops** (`--appliance-log FILE`). When the appliance is
    running, its media process logs `audio.encoder.frames_dropped` (field
    `dropped_blocks`, the stream's cumulative `FramesDropped`) and
    `audio.encoder.stopped` as JSON lines. Point `--appliance-log` at a file
    that log is being appended to, for example
    `journalctl -fu openaccessbridge-media -o cat > media.log`. Each row then
    records new drops per stream and encoder stops during the run, and sets
    `APPLIANCE_FRAMES_DROPPED` or `APPLIANCE_ENCODER_STOPPED`. Drops are
    logged only when they happen, so a zero means "none logged".
    `lines_in_window` counts lines in the row's window; media logs nothing
    in steady state, so it is 0 under a steady load as well (step 6 rehearsal,
    2026-12-14) and shows the log was live only when something happened.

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

With the gate on (`--gate-kind`, README "Music gate"), and only then:

- `ready` also carries `gate_kind` and `gate_params`;
- a raw line is printed as soon as the raw text changes, before the gate and
  the policy run (so `p_ms` is 0), and carries `"ts"`: per word, `[t0, t1]`,
  the absolute audio seconds of its first and last token (sherpa-onnx token
  timestamps + the segment's `start_time`, 1 ms), or `null` when the token
  grouping does not reproduce the text. `--raw-ts` alone adds the same `ts`
  to the ungated child's raw lines and changes nothing else;
- `{"ev":"graw","seg":N,"a":S,"raw":"…","end":B,"p_ms":X}` after the policy
  step or segment end that consumed it: the gated text, i.e. the words the
  policy was driven with (same shape as `raw`);
- `{"ev":"gate","seg":N,"a":S,"n":K,"dec":"SSH…","first":[…],"at":[…],"rel":[…],"held":[[j,"WORD"],…]}`
  at every segment end: one decision code per raw word (`engines/event_gate.py`),
  each word's first-appearance, decision and release sample, and the held words;
- a segment whose every word was held prints no text and no `graw` end line;
- `stats` adds `gate_s` (scorer + decisions + token spans, wall time, INCLUDED
  in `engine_compute_s`, whose `engine_compute_basis` then says so),
  `gate_cpu_s` (the same work as CPU time on the child's main thread,
  `time.thread_time`; the scorer runs inline at `--gate-threads 1`, and
  `gate_cpu_basis` says so; this is the figure the gate's CPU bar reads),
  `gate_model_s`, `gate_model_cpu_s`, `gate_vad_frames`, `gate_tag_windows`, `gate_span_miss` and
  the gate's counters (`gate_words`, `gate_held`, `gate_shown_speech`,
  `gate_shown_no_evidence`, `gate_shown_no_nonspeech`,
  `gate_fail_open_deadline`, `gate_fail_open_end`, `gate_fail_open_pruned`,
  `gate_order_violation`, `gate_words_shrank`).

With the gate off and without `--raw-ts`, every line is what the child
printed before the gate existed (checked: `gate.sh regress`).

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

## Live test

Shows what the engines write for the audio a running app is carrying now. `tap`
joins the app as one more listener, so the app and its listeners are undisturbed.

```sh
go build -o ~/.cache/oab-asr-spike/bin/hi-tap ./spikes/asr/live/tap      # from the repo root
~/.cache/oab-asr-spike/venv/bin/python -I spikes/asr/live/live.py         # http://127.0.0.1:18100/
```

`--engines a,b` picks them by their `run.py` names, `--stream VI-N` the other
feed, and `--wav FILE` plays a 16 kHz mono file in real time instead. The page is
on loopback unless `--bind` says otherwise.

- Nothing is stored. The last 60 segments of text are in the process's memory.
- "Behind" runs from a word's end, by the engine's own word times, to its text
  leaving the engine. It leaves out the app's capture, Opus and network delay and
  the tap's 40 ms buffer, and engines date words differently, so it is not D47's
  word lag and does not rank them.
- There is no reference, so there is no accuracy figure.

**Against the film's own captions.** `live/compare.py RECORDING.jsonl DCP_FOLDER`
lines a recorded transcript up with the closed-caption track of the same film and
counts the words that differ. It needs `go build -o
~/.cache/oab-asr-spike/bin/dcp-cues ./spikes/asr/live/cues` and an unencrypted
caption track. Captions are edited for reading, so the figure is an upper
estimate of the error. A recording is film dialogue: keep it outside the
repository and delete it after the comparison.

First comparison, 2026-12-17: one 8-minute comedy, three showings, 425 caption
words. `nemotron-en-560-soft` got 77%, 77% and 80% of them, `nemotron-en-1120-soft`
80%, 76% and 77%. The worst lines were shouted, in a put-on accent, or overlapping.
The larger model was no better. One film is too few to judge D47's pass mark by.

**First film title, 2026-12-16 (dev host).** The owner judged Zipformer unusable
on it and Nemotron much better. Comparing Nemotron's settings afterwards showed
that the recogniser reset at every pause was costing it words: a fresh state
misses the start of the next phrase. `--soft-endpoint 600` (presets
`nemotron-en-560-soft`, `nemotron-en-1120-soft`) still ends the segment at a
pause, but keeps the state and resets only at the first pause after 10 minutes.
Word errors on the `corpus-gate` speech mixes, decoded offline (248 reference
words per level, the same three clips each time; machine-drafted references):

| Music bed | 560 reset | 560 soft | 1120 reset | 1120 soft |
|---|---|---|---|---|
| none | 8.1% | 4.4% | 9.7% | 4.4% |
| 20 dB below speech | 7.7% | 4.4% | 10.1% | 4.4% |
| 10 dB below | 10.1% | 4.8% | 10.1% | 4.0% |
| 5 dB below | 10.1% | 4.8% | 10.5% | 4.0% |
| level with speech | 12.1% | 6.0% | 11.7% | 6.9% |

Nearly all of the gain is deleted words (11 to 17 per level, down to 1 or 2).
None of the four wrote a word on the non-speech clips. Three clean-voiced clips
say nothing about film dialogue, a show longer than the 10-minute reset was not
run, and none of this is Phase 1 evidence. Parakeet Unified (streaming, 560 ms)
was tried and dropped: 52 s of compute for 11 s of audio at 2 threads, on a busy
host.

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
- `ref`, for speech items;
- for the Phase 1 corpus, on every speech item: `source`, the film or title
  it comes from (every scene of one film has the same source), and
  `music_level`, the level a person assigned to the scene before any scoring,
  one of the labels in the corpus's top-level `music_levels` list and in the
  frozen rule file (step 4). `run.py` refuses a level the corpus does not
  declare, and any `music_level` in a corpus with no `music_levels` list
  (`judge.py` refuses a Phase 1 corpus without the list). It copies both
  fields into each row with the corpus file's sha256 (`corpus_sha256`).
  Older corpora without them still load; their rows carry null.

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

### Gate test corpus

`./fetch_gate_corpus.sh` builds `$ASR_SPIKE_CACHE/corpus-gate/corpus.json`
(31 items, 1512 s). It is for D47's gate ("the gate holds back words only when
nobody is speaking"), on the dev host only. It is not the Phase 1 corpus, and
none of it is film audio. Licences, attributions and every file's sha256 are
in `corpus-gate/LICENCES.md`.

- **Non-speech, 645 s, real recordings:** 13 items of 45–50 s, each with a
  category that names it.
  - music (6, CC BY 4.0, Kevin MacLeod): orchestral strings, orchestral with
    woodwinds, ambient pad, solo piano, percussive action, tenor-sax lead;
  - effects (4, public domain or CC0): thunder, helicopter, traffic,
    fireworks;
  - crowd (3, CC0 or CC BY 4.0): a large crowd murmur with no distinct
    speech, and two applause recordings.
- **Lyrics, 170 s, real recordings:** three songs with English lyrics:
  Greensleeves and One Cute Leash (ccMixter, CC BY 3.0), and a 1923 Victor
  recording that is public domain in the US only.
- **Speech, 697 s, all synthetic mixes:** `gb1_60`, `jfk` and `two_cities`,
  each at SMR clean, +20, +10, +5 and 0 dB. The categories group them:
  `speech over music, SMR +10 dB (synthetic mix)`.
  - SMR is the RMS of the speech over the reference word spans against the
    RMS of the music over the same spans. It is re-measured from the written
    file (music = the mix minus the scaled speech) and stored per item as
    `smr_db_measured`.
  - Each clip keeps one bed at every level, and the three clips use three
    different beds: strings, piano and sax lead.
  - Speech is set to −23 dBFS RMS over its words, so mixes and non-speech
    items are at comparable levels. A mix is scaled down whole if its peak
    would pass −1 dBFS.
  - Each mix has 4 s of music only before the speech and 4 s after it
    (clean: digital silence). Words shown in those pads are insertions.
  - The references are corpus-devhost's machine drafts with times shifted by
    +4 s and bound to the new audio by sha256. They are **not**
    human-verified.

Rebuilding from the same downloads gives byte-identical audio. A different
ffmpeg build could decode MP3/Vorbis slightly differently. That would change
the audio hashes, but the references are rebuilt with the audio, so they
always match.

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
   example 99%, Ofcom NER 98%). Measured with the gate on, and reported
   overall and for dialogue over music at each music level, with the
   reference words the gate held back during speech counted beside it. **The pass threshold is 95% word accuracy
   (WER ≤ 5%), with the rule around it, set by the owner on 2026-12-14**
   (D47 item (e), `docs/research/asr-accuracy-threshold.md`); its
   engineering detail must be fixed BEFORE the run. A threshold chosen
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
| 4 | Normalised WER per item, pooled; `harness/judge.py` computes the owner's rule from the re-scored rows (step 8): pooled accuracy, the source-clustered one-sided bounds at max(1 − 0.05/k, 99%), PASS / FAIL / UNDECIDED per declared configuration at the thread count step 5 chose, each music level against its floor, the held words against the cap, and the verdict. | The licensed corpus. A judgement of continuous rows (refused). Proof that every attempt was reported: the judge refuses duplicate and mixed attempts in its inputs but cannot see a file it was not given. |
| 5 | Words shown per 10 minutes on non-speech, excluding lyrics; lyrics in their own column; every category in its own table, beside the engine's own words before the gate and the words the gate held. With a `+gate-*` preset the gate runs inside the engine child (README "Music gate"), so its CPU and delay land in criteria 1 and 2, and speech rows report the reference words it held per music level. | Which gate, if any, Phase 1 uses. On the dev host (2026-12-13, BASELINE.md "Music gate") the rule gave outcome (b): the ungated transducer already met criterion 5 on corpus-gate, 1 word in 645 s, so the gate's benefit is unmeasured; a gate would use `+gate-vad`, whose preset is now the measured SV=0.5, PRE=0.6, POST=0.3, D=1.6 (POST and D chosen post hoc; at D=1.6 it held that one word, the word D=1.6 was chosen for, and showed 0). Keeping one is the owner's call. Film score at film levels, effects under dialogue and a real HI feed: none of them is in corpus-gate. |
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
   Check every reference with `tools/refs.py check`. Give every speech item
   its `source` (one film or title) and `music_level` (assigned per scene by a
   person, before any scoring), and list the labels in the corpus's
   `music_levels` ("Corpus" above).
4. **Fix the accuracy rule's engineering detail** (D47 item (e); the owner
   set the rule on 2026-12-14) and write it down before step 5: the music-level
   bands, the cap on words per film, the declared configurations (k), and
   Part 2 of the decision line in `docs/research/asr-accuracy-threshold.md`.
   Write it as the rule file, then freeze it:
   ```sh
   $PY -I harness/judge.py template --corpus /path/outside/repo/phase1.json --out /path/outside/repo/phase1-rule.json \
     --config primary=zipformer-en-int8+punct-phase1 --config fast=zipformer-en-int8+punct-phase1-fast ...
   # fill in every "FILL IN" (seed, word cap, bands, how a level is assigned, who froze it and when)
   $PY -I harness/judge.py sha256 /path/outside/repo/phase1-rule.json
   ```
   and record it in D47 item (e) of `DECISIONS.md` as
   ``judged rule sha256 `<64 hex>` `` (exactly one such mark; write a
   superseded rule's sha256 there in other words). Outside `--rehearsal` the
   judge refuses a rule file whose sha256 is not that one, and rows (step 5's
   or step 6's) that ran before the rule's `frozen_utc`.
   `template` takes the hashes of the scoring code (`rescore.SCORING_CODE`,
   `metrics.py` among them), the num2words version, `judge.py`'s own hash and
   the corpus file's hash from disk, and each `--config` preset's gate and
   punctuation parameters from `run.py` and its endpoint rules from
   `run.ENDPOINT_RULES_S` (`--rule1/2/3`'s defaults; rows run with others are
   listed as an undeclared configuration, naming the parameter). A
   configuration without `:THREADS` is `sweep`: the judge computes its thread
   count from step 5's rows (`--sweep`), the lowest count whose
   audio-weighted core-s per audio-s and RTF (as `summarize.py`) are within
   criterion 2's caps, 2.0 and 0.5; none within them is "NOT JUDGED". Nobody
   types the count in after seeing results. Every configuration declared
   here is judged, and k is their number; one that never runs is "NOT RUN",
   not PASS, and still counts. Each is judged at a one-sided bound of
   max(1 − 0.05/k, 99%): the owner chose 99% (D47 (e)), and 1 − 0.05/k is
   stricter once more than five are declared. The judge
   refuses a rule that loosens D47 (T below 95%, alpha above 0.05, a
   confidence floor below 99%, fewer than 10,000 resamples, 40 sources, 12
   per level, three levels, a floor gap over 5 points, a held cap over 1%,
   criterion 2's caps raised, less than step 6's patron load of 100 audio and
   100 caption clients with 60 s past each row, a host other than the N100
   or one with an NVIDIA GPU). After freezing, changing any scoring module,
   num2words, `judge.py` or the corpus file makes the judge refuse, so a fix
   means a new rule and a new sha256 in D47, with the reason.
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
   The load generator is `cmd/patron-loadgen` (`make loadgen`; its usage and
   limits are in `cmd/patron-loadgen/doc.go`). It has run at 100 audio + 100
   caption clients, over the cap, as a join storm and in a rehearsal of this
   step, all on the dev host and never on the N100 (JOURNAL.md "A hundred
   phones that are not phones"). On the appliance: the Low-Cost Replacement
   profile, then a core restart (`core.log` shows
   `profile=low_cost_replacement max_clients=100`), the patron listener on
   the LAN address with admin on 127.0.0.1, the client interface set, and
   ONE show from `POST /api/admin/session` (issuing another ends it for every
   client). Copy its `join_url` into `join.url` (mode 0600) on ANOTHER
   machine on the patron network — phones are other devices; wired, with at
   least 2 free cores, unpinned — and run there:

   ```sh
   patron-loadgen --join-url @join.url --webrtc 100 --captions 100 --feeds HI:50,VI-N:50 \
     --ramp-per-s 5 --duration 0 --iface <nic> --label "N100 step 6, generator on <host>" \
     --out step6-load.json
   ```

   `--feeds HI:50,VI-N:50` is a guess at the audience; `--feeds HI` (the
   default) puts every client in one fan-out loop and is media's worst case
   for spread, so run it as well if time allows. 100 caption clients because
   the QR page opens a caption socket on load when the show has captions,
   even for a patron who only listens (`patron.js` `WANT_CAPTIONS`).
   Its defaults are a phone's, and the report records each: it offers SRTP
   profiles in Chrome's and Safari's order, so media should encrypt with
   AES_CM_128_HMAC_SHA1_80 (`audio.srtp_negotiated_derived` — derived from
   the answer and the two profile lists, because pion does not expose the
   negotiated profile; `--srtp pion` offers AES-256-GCM first, which is
   cheaper, for a comparison run if media is tight); from another machine it
   offers mDNS `.local` host candidates that media must resolve per peer
   (`config.mdns` = `gather`; this needs multicast on the patron network, as
   phones do, and has not been run at 100 against a real media process — a
   fallback to plain IPs shows as `ice:error` in `audio.pion_log_counts`, so
   check it and the join times); each patron loads the page, its assets and
   the caption languages after the QR redirect (`page_loads`); and an audio
   patron refused at the cap waits, as the page does, instead of re-offering
   (`idle_after_refusal`).

   Start the harness one report window (60 s) after the generator prints
   `steady:`; a run that never prints it is not a step 6 run. The wait is
   needed because the first hold window opens when the last patron is
   launched, before every one has joined, so its minimum can include the
   last joins and flag a row that overlaps it `LOAD_NOT_HELD` even though
   the row started after `steady:`. Give the harness `--load-report step6-load.json`
   (with `--appliance-log`, below): the report does not exist yet, because
   the generator writes it only when it stops, so `run.py` just records the
   name in each row (`load_report_declared`), with the row's engine run on
   the wall clock (`engine_utc`). After the harness finishes, wait at least
   one report window (60 s) before stopping the generator with Ctrl-C. Then
   copy `step6-load.json` next to the harness's `results-<time>.jsonl` and
   let `rescore.py` check every row (step 8 runs the same check over all the
   results):

   ```sh
   $PY -I harness/rescore.py --corpus /path/outside/repo/phase1.json --load-report results/step6-load.json \
     --load-clock-skew-s 0.1 --out results/rescored-step6.jsonl results/results-<step 6 time>.jsonl
   ```

   A row counts as under load (`load.status` HELD) only if every report
   window its engine run overlaps shows `audio_connected_min` and
   `captions_subscribed_min` at what the generator was asked for, which must
   itself be at least step 6's 100 and 100 (`--load-require-audio`,
   `--load-require-captions`), and no `GENERATOR_*` flag; the appliance the
   generator loaded is shown to be the row's host; the run started after
   `steady_utc`; and the hold windows go on without a gap to at least one
   window (60 s, `--load-margin-s`) past its end. With the generator on
   another machine, the appliance is tied to the N100 through the report's
   `target.base`: `run.py` records the N100's addresses and names, hashed
   (`host.addr_sha8`, `host.name_sha8`), when it starts, so put the N100's
   LAN address (or its `<hostname>.local`) in the join URL, not some other
   alias. Otherwise the row is flagged `LOAD_NOT_HELD`, `LOAD_NOT_COVERED`,
   `LOAD_REPORT_MISMATCH` (the report loaded an appliance that is not the
   row's host), `LOAD_TARGET_UNVERIFIED` (nothing recorded ties the loaded
   appliance to the row's host) or `LOAD_REPORT_MISSING`
   (`harness/load_report.py` has the rules). `summarize.py` puts each row's
   load in its mode, so loaded, partly loaded and idle rows never pool, and
   lists the figures under "Patron load"; a row that declared a report but
   has not been through `rescore.py --load-report` is "NOT CHECKED", in a
   group of its own and named at the top. The report's windows are on the
   generator machine's wall clock and the rows on the N100's: check that
   both are NTP-synchronised (`chronyc tracking` or `timedatectl
   timesync-status` on each, before and after the run) and pass the bound
   on their offset as `--load-clock-skew-s` (default 1 s); every row is
   widened by it at both ends, and records it. Under-load rows will carry
   `HOST_CONTENDED`; that is the load, and expected. If the check cannot
   run, fall back to reading the report by hand: every window a row
   overlaps must show 100 and 100 and no `GENERATOR_*` flag.
   [M, dev host] On the step 6 rehearsal (`results/loadgen/`, generator and
   appliance on one host, so one clock) both under-load rows came out HELD:
   100 and 100 in every window they overlap, no flag, starting 25 and 94 s
   after steady and ending 97 and 77 s before the generator stopped; their
   intervals were inferred from `utc`, as they predate `engine_utc`. The
   idle rows were left as they were. Copies of the report flagged both rows:
   cut after its third window, `LOAD_NOT_COVERED`; asked for 10 and 10,
   `LOAD_NOT_HELD`; run from another machine against another address,
   `LOAD_TARGET_UNVERIFIED` (these rows predate `host.addr_sha8`).

   Capture the media process's log to a file before the ramp
   (`journalctl -fu openaccessbridge-media -o cat > media.log`) and repeat
   step 5 with `--appliance-log media.log --load-report step6-load.json`. Media logs nothing in steady
   state (no status line; drops only when they happen), so `lines_in_window`
   is 0 in every row and does not show the log was live: show it from the
   `webrtc.peer.connected listeners=` lines during the ramp, which should
   reach 100 across the feed mix. **Do not add `--media-load` while the
   appliance runs:** that would add two more encoders, four in all, not
   D25's two. Use `--media-load` only when the appliance is not running.

   Record, with the harness results: `step6-load.json` and the generator's
   stderr; `media.log` and `core.log`; the appliance processes' CPU and RSS
   from the appliance (`pidstat -p <core,media pids> 10`, or /proc), idle
   with the show issued and under load, because the report's CPU is the
   generator's only; `grep avx_vnni /proc/cpuinfo`; and the generator
   machine's CPU and network path. Caption delivery delay is `null` across
   machines (no shared clock). The demo caption source publishes about 6
   states per minute per language, far below a live transcript, and the
   report says so in `state_changes_per_min`. Media's dev-host cost for 100
   encrypted streams (about 0.43 cores above idle [M, dev host]) is not an
   N100 figure; measure it there rather than scale it.
7. **Long run**, for each surviving model at its chosen thread count, with the
   appliance under the same load as step 6:
   ```sh
   $PY -I harness/run.py --corpus /path/outside/repo/phase1.json --engines E --threads N \
     --items <speech ids> --long-hours 3 --appliance-log media.log --load-report step7-load.json
   ```
   with the generator writing `--out step7-load.json` (started, and waited
   on, as in step 6), copied into `results/` and checked as in step 6.
   For the Zipformer, E is `zipformer-en-int8+punct-phase1` (or
   `zipformer-en-int8+punct-phase1-fast` if that is the one carried forward).
8. **Summarise.** Re-score every result file first, always with the step 6
   and step 7 load reports (both copied into `results/`; drop the step 7
   one only if step 7 was not run), so that the under-load rows are checked
   and rows outside the reports are left as they are; then summarise the
   re-scored file, never the raw `results-*.jsonl` (in which the step 6 and
   7 rows are NOT CHECKED):
   ```sh
   $PY -I harness/rescore.py --corpus /path/outside/repo/phase1.json \
     --load-report results/step6-load.json --load-report results/step7-load.json --load-clock-skew-s 0.1 \
     --out results/rescored.jsonl results/results-*.jsonl
   $PY -I harness/summarize.py results/rescored.jsonl --title "Phase 1 - N100" > results/summary.md
   ```
   If a reference is corrected afterwards, run both again; nothing needs
   re-running.
   Copy the table, never the `private/` transcripts, into the Phase 1 record.

   Then judge criterion 4 on the run declared as the judged one (step 6, the
   clips repeated under load), re-scored on its own, with the step 6 report:
   ```sh
   $PY -I harness/rescore.py --corpus /path/outside/repo/phase1.json --load-report results/step6-load.json \
     --load-clock-skew-s 0.1 --out results/rescored-judged.jsonl results/results-<step 6 time>.jsonl
   $PY -I harness/judge.py judge --rule /path/outside/repo/phase1-rule.json --corpus /path/outside/repo/phase1.json \
     --sweep results/results-<step 5 time>.jsonl results/rescored-judged.jsonl
   ```
   It prints the judgement and writes it, as JSON and markdown named by a
   hash of its inputs (the rule, the references, the judged and sweep rows),
   to `results/judge/`. It refuses (exit 2, "REFUSING") inputs that are not
   the frozen, complete, declared run: a rule file other than the one D47
   records, hashes that differ from the rule's, a corpus that fails it, a
   row not re-scored by the frozen code or against another version of its
   reference file, a row run before the rule was frozen, a continuous row, a
   missing item, an item twice for one configuration and thread count, rows
   of one configuration from two `run.py` invocations (attempts are never
   mixed: a repeated run is judged on its own, and both judgements are
   reported), rows only at a thread count other than the judged one, or a
   sweep that is not one complete idle run. Rows that cannot count (another
   host or an NVIDIA GPU, an unverified reference, load not HELD or HELD
   against less than step 6's load, an invalidating flag; the full list is
   in `judge.py`) turn a PASS into UNDECIDED. Criterion 4 is met only
   if a declared configuration is PASS on every part. Do not judge the step 7
   long run (one row per configuration; refused) or `rescored.jsonl` with
   both the idle and the loaded clips in it (the same items twice; refused).
   A dev-host rehearsal: `judge.py template --rehearsal` and `judge.py judge
   --rehearsal`, with `--source-field`/`--level-field` naming item fields
   that stand in (on corpus-gate, `speech_clip` and `category`); every line
   says "REHEARSAL - NOT A PHASE 1 RESULT" and it never says "met".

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

## Gate candidates: offline scores

D47's gate holds back words only while **no speech** is detected; music being
present is never by itself a reason (D47, "The gate holds back words only when
nobody is speaking"). Before a gate is built into the engine child, where its
delay and CPU land in criteria 1 and 2, `tools/gate_scores.py` scores the
candidate detectors offline, so a rule can be designed on low speech evidence.
`gate.sh scores` runs it (default corpus now corpus-gate; the dev-host run in
`BASELINE.md` used `CORPUS=$ASR_SPIKE_CACHE/corpus-devhost/corpus.json`
`MODELS=all WINS=0.48,0.64,0.96,1.92`); `./fetch.sh --gate` fetches the candidates
(manifest set `gate`; licences there, TEN VAD's is not plain Apache-2.0).

- **Audio tagging** (sherpa-onnx `AudioTagging`, 527 AudioSet labels): CED
  tiny/mini/small and Zipformer small/regular, int8. Each **trailing** window
  `[t − W, t)` is scored at window ends on the `--hop` grid, so a live gate
  could have the score at t; the first W seconds of an item have none (a live
  gate fails open there). Recorded per window: `speech` (the label Speech),
  `speech_family` (max over Speech and its ontology children), `voice_other`
  (Shout, Yell, Screaming, Whispering and the other Human-voice siblings that
  carry dialogue), `music` and `music_family` (the Music subtree),
  `singing_family`, the top 5 labels and the top 3 outside those families.
- **VAD** (sherpa-onnx `VadModel`): Silero v4 (k2-fsa export), Silero v6.2,
  TEN VAD. sherpa-onnx 2.0.4's Python API returns only `is_speech()`, a state
  machine (first frame above threshold says false; once triggered it holds
  while prob > threshold − 0.15), not the probability. So each VAD runs as a
  bank of 19 detectors (thresholds 0.05–0.95), framed as
  `VoiceActivityDetector` frames audio, and each frame records the bank's bits,
  `level` (the highest threshold that fired) and the stock detector's decision.
- **Cost:** process CPU seconds around the model calls per audio second, at
  `num_threads=1`, the process pinned to one CPU outside 2–5 (default 7). The
  VAD cost is one stock detector, not the bank. Dev host, not the N100.
- `summary` adds, for speech items, the reference words whose score stayed
  under a threshold over every window ending in [word start, word end + D]:
  an offline preview of what a gate keyed on that score alone could hold back,
  against machine-drafted references. It is not a gate result.

Every figure is labelled `[M, dev host, OFFLINE, unverified refs]`. The
results are in `BASELINE.md`, "Gate candidates: offline scores (2026-12-13)".

## Music gate

D47, "The gate holds back words only when nobody is speaking" (owner-agreed
2026-12-13). Film score runs under most dialogue, so music being present is
never, by itself, a reason to drop a word. The gate holds back words the
engine writes only while no speech is detected (score alone, effects,
crowd). Code: `engines/event_gate.py` (the decisions, pure) and
`engines/gate_scorer.py` (the detectors), both inside the engine child.

**What it does.** For every raw word the transducer writes, the gate decides
once whether it is SHOWN or HELD. Shown words go to the punctuation policy
and the display. A held word never reaches the policy or the screen, and it
is reported in the transcript's `gate` records so the harness can score it.
A word still undecided blocks every later word. The text the policy sees
therefore only grows by appending, in the transducer's order, and
`freeze-append` keeps `revises:false` (its `prefix_violation` must stay 0).

**What it does not do:**

- It does not cut audio: the engine decodes everything either way.
- It never holds a word because music is present. Every hold requires low
  speech evidence. Non-speech evidence (`N`) can only add a further condition
  for holding.
- It never changes anything already shown.
- It does not decide what to do with songs. `SING=1` treats singing as
  speech, and lyrics are reported in their own column.
- It emits no confidence.

**Decisions** (each one final; S, N, U, F, E and P are all shown):

| code | when |
|---|---|
| S | Some unit of evidence covering the word's window says speech: the VAD detector said speech, or the tagger's speech score reached `ST`. Checked first, at every 10 ms block. |
| H | Held. The word is closed (a later word exists in its segment, or the segment has ended; until then the transducer may still append tokens to it and its span may grow over audio not yet judged), every detector in the gate's kind is complete for the word (no later unit can cover its window), each has at least one unit covering it, all of those units say no speech, and, when `N` > 0, some tagger unit has non-speech evidence of at least `N`. For `vad+tag`, this means both detectors missed it. An open tail word whose evidence says H waits, its span following its tokens, and is shown at its deadline if nothing closes it first. |
| N | Shown, no evidence: a detector has no unit covering the word (for example, before a tagger's first window). It abstains. |
| U | Shown: speech evidence was low, but `N` > 0 and no non-speech evidence reached it. |
| F | Shown, fail open: still undecided at first appearance + `D`. |
| E | Shown, fail open: still undecided when its segment ended. |
| P | Shown, fail open: the window's evidence had already been pruned (30 s kept; not expected). |

**Where a word's evidence window sits.** The transducer writes a word some
time after it was spoken. The gate therefore does not look at the moment a
word appears. It looks at the word's own audio, taken from sherpa-onnx's
token timestamps (`rec.tokens/timestamps/start_time`). The window is
`[first-token time − PRE, last-token time + POST]`, and a unit covers the word
when it overlaps that window. An ad-hoc check during the build, on the
dev-host clips with `greedy_search` and endpointing as run, compared the
timestamps with the references like this. **These figures are UNRECORDED**:
no run, tool or BASELINE.md entry kept them, so they are not [M].
`tools/gate_replay.py tslag` measures them from `--raw-ts` rows, and
`gate.sh prescreen` runs it on the control first and keeps its output
(`results/gate/replay/tslag-*`):

- The first token lags the reference word start by p50 0.36–0.40 s, p95
  0.48–0.64 s.
- The last token lags the word end by p50 0.16 s.
- A word first appears 0.19–0.47 s after its first token.

Hence PRE = 0.6 s and POST = 0, the module defaults (`event_gate.DEFAULTS`).
The `+gate-vad` preset uses POST = 0.3 instead, chosen on corpus-gate's
split A after its data was seen (below). A word whose tokens cannot be grouped back
into the text (`gate_span_miss`) is placed at first appearance − 0.39 s. If
`tslag` on the control disagrees, PRE, POST and the fallback are revisited
before the pre-screen, and the change is written down here. On corpus-gate
(2026-12-13) `tslag` gave first token 0.36 / 0.56 s and last token 0.16 /
0.36 s after the reference (p50 / p95, 1161 equal pairs) and appearance 0.35
/ 0.47 s after the first token (1228 words); nothing was changed. This
paragraph sets no numeric test for "disagrees", so that was a judgement.

**How quickly it decides:**

- **A hold waits for the word to close**: for a later word in its segment, or
  for the segment's end. The tail word of a segment is therefore never held
  before the endpoint (rule 2: 1.2 s of trailing silence after decoded text,
  as the recogniser counts it; on corpus-gate's one false word the segment
  closed 1.63 s after its last token),
  and a tail word that stays open past `D` is shown (F). This costs benefit
  on isolated words in music (the forced-hold smoke on jfk, gate-zsat ST=1.0:
  18 of 22 held, 4 shown at their deadline, against 21 of 22 before the rule
  [M, dev host, unpaced smoke, not a measurement]); it is the price of never
  holding a word whose later tokens lie over speech.
- **Deadline against rule 2.** A one-token word first appears about 0.2–0.5 s
  after its token, and with nothing after it the endpoint closes it no sooner
  than 1.2 s after its last token. So at D = 1 s the deadline (appearance +
  1 s) usually comes before the endpoint, and an isolated word in music is
  shown (F): that is what happened to corpus-gate's one false word (deadline
  2.75 s, endpoint 3.03 s). The `+gate-vad` preset therefore has D = 1.6 s
  (2026-12-13, **post hoc**: chosen after the real-time run, to hold that one
  word; BASELINE.md "Music gate", "Deadline 1.6 s"). The cost is that a word
  with low speech evidence that nothing closes waits up to 1.6 s before it
  is shown. `harness/test_gate.py` `deadline_tests` checks the case: H at
  D = 1.6, F at D = 1, and F at D = 1.6 when the endpoint comes later still.
- **A VAD unit** is 36 ms long, so a VAD-only gate can decide a closed word at
  once.
- **A tagger hold** waits for the last window that overlaps the word's
  window. That window ends at least W − HOP after the word's window ends (up
  to one HOP more on the grid), so a one-token word is held about 0.25–0.57 s
  after it appears at W 0.96 s, and about 1.1–1.7 s after at W 1.92 s. The
  W 1.92 preset (`gate-cedt`) therefore has D = 2 s: at D = 1 s the deadline
  always came first and it could never hold (found in review;
  `harness/test_gate.py` `reach_tests` checks that every preset and grid row
  can hold a one-token word at appearance lags 0.19–0.47 s, at every grid
  phase). D = 2 s lets a low-evidence speech word wait up to 2 s, so its
  display-stable lag is what G3 and criterion 1 then judge.
- **A long multi-token word** can pass `D` and be shown.
- **Words in speech** are normally decided S at first appearance. The
  release delay, the time between a word's first appearance and its entry
  into the gated text, is reported per row.

**Flags** (engine child; `run.py` passes them from the presets):

| flag | meaning |
|---|---|
| `--gate-kind vad\|tag\|vad+tag` | Turns the gate on; off by default. |
| `--gate-vad PATH` | Silero v6.2 `.onnx`, for kinds `vad` and `vad+tag`. |
| `--gate-tagger ced:PATH` or `zipformer:PATH` | The tagger model, plus `--gate-labels CSV`. |
| `--gate-opts K=V,…` | Parameters (below). |
| `--gate-threads N` | Tagger threads, default 1. The VAD always runs at 1. |
| `--raw-ts` | Token spans on the raw lines with the gate off; nothing else changes. |

**Parameters** (`--gate-opts`, grammar `K=V[,K=V…]`; a later key overrides an
earlier one; unknown keys are refused). The defaults are the module's; each
preset below sets its own on top of them:

| key | kinds | default | meaning |
|---|---|---|---|
| `SV` | vad, vad+tag | 0.5 | VAD detector threshold (min speech/silence 1e-6 s). Must be on `gate_scores.py`'s bank (0.05–0.95 in steps of 0.05) so a replay reads the same bit. |
| `ST` | tag, vad+tag | 0.2 | Tagger speech threshold. The speech score is max(`speech_family`, `voice_other`), plus `singing_family` when `SING=1`. |
| `N` | tag, vad+tag | 0 | Non-speech evidence a hold also needs: max over the Music subtree and every label outside the speech, voice, music and singing families. 0 = not needed. |
| `SING` | tag, vad+tag | 0 | 1 = singing counts as speech. |
| `PRE`, `POST` | all | 0.6, 0 | The window around the token span (s). |
| `D` | all | 1.0 | Deadline after first appearance, in audio seconds. |
| `W`, `HOP` | tag, vad+tag | 0.96, 0.32 | Tagger trailing window and hop (s). |

**Presets** (`run.py`). Each is the D47 Phase 1 primary punctuation preset
(`freeze-append` M=1 L=8 H=0.8 s, SEGCAP=1) plus a gate. `--gate-opts` on the
`run.py` command line overrides a preset's parameters, and the row records
the ones it ran with (`gate_params`).

| preset | kind | detectors | default opts | licences |
|---|---|---|---|---|
| `zipformer-en-int8+punct-phase1+gate-vad` | vad | Silero v6.2 | SV=0.5, PRE=0.6, POST=0.3, D=1.6 (the measured configuration; POST and D chosen post hoc on corpus-gate) | MIT |
| `…+gate-zsat` | tag | Zipformer small AT int8 | ST=0.2, W=0.96, HOP=0.32 | Apache-2.0 (card); AudioSet audio [U] |
| `…+gate-vad-zsat` | vad+tag | both | SV=0.5, ST=0.2, W=0.96, HOP=0.32 | both |
| `…+gate-cedt` | tag | CED tiny int8 | ST=0.2, W=1.92, HOP=0.32, D=2 | weights Apache-2.0, export code GPL-3.0 (reach [U]); AudioSet [U] |

Each row records the sha256 of every gate model file, checked against
`fetch.sh`'s lists (`model_sha256`), and the gate licences (`gate_licence`).

**Per-row figures** (`harness/run.py` `gate_metrics`, recomputed by `rescore.py`):

- **Ungated figures, on every sherpa row:**
  - `gate_engine_words`: the transducer's own final words, normalised as for
    WER, before any gate;
  - `raw_wer`: the WER of those words with nothing held, before punctuation.
- **Gated rows only:**
  - `gate_held_words`;
  - `gate_held_lost_words` and `gate_held_lost_share` (G1's numerator), with
    `gate_held_ref_words`, `gate_held_sub_words`,
    `gate_held_ins_speech_words`, `gate_held_ins_pad_words`,
    `gate_held_ins_words` and `gate_held_reattributed`, defined just below;
  - `gate_release_delay_s`;
  - `gate_core_s_per_audio_s` (`gate_cpu_s`, CPU, per audio second fed; the
    G3 bar's quantity; absent on rows without `gate_cpu_s`) and
    `gate_wall_s_per_audio_s` (`gate_s`, wall time, beside it; never
    compared with the bar);
  - `gate_codes`, `gate_order_violation` and `gate_span_miss`.
- **Words held during speech (the gate's cost).** Each segment's final raw
  words are aligned with the reference words by `metrics.align_ops`, on the
  same Levenshtein path WER uses. Each held word is then attributed by time
  (`run.py` `held_attribution`): its first-token time comes from the token
  spans (`raw_ts`), or else its gate record's first appearance − 0.39 s, and
  the reference word times from the reference.
  - `gate_held_ref_words` and `gate_held_sub_words`: held words paired with
    a reference word as equal or as a substitution, whose first token lies
    within [reference start − 0.5 s, reference end + 1 s].
  - `gate_held_lost_words` is their sum: the reference words the patron lost
    to a hold (a substitution is a word they would have seen, wrongly).
    `gate_held_lost_share` is that count over the reference words; G1 and
    the tie-break read it.
  - `gate_held_ins_speech_words`: held words with no time-consistent
    reference partner whose first token lies inside the reference speech
    span (first reference start − 0.5 s to last reference end + 1 s), for
    example a split word. They are reported as cost beside G1.
  - `gate_held_ins_pad_words`: the same outside that span (for example, a
    mix's music-only pads): the holds the gate exists for.
    `gate_held_ins_words` is the sum of the two.
  - `gate_held_reattributed`: pairs the time check moved. A held equal or
    substitution partner too far from its reference word becomes an
    insertion; a held insertion with the same word and a fitting time takes
    over a reference word whose equal partner did not fit (a music-pad copy
    of an adjacent spoken word, which the alignment's tie-breaking can pair
    with the reference word instead of the spoken copy).
  - The tolerances come from the same unrecorded timestamp check as PRE;
    `tslag` re-measures it.
- **WER and false words.** WER is the shown text's WER with the gate on.
  False words per 10 minutes are the words shown.
- **summarize.py:**
  - groups rows by their gate configuration;
  - "Speech by music level" gives one row per level (clean, +20, +10, +5,
    0 dB, taken from the SMR in the category) with held reference words
    beside WER;
  - non-speech is grouped by category, with the engine's words and the held
    words beside the words shown, lyrics apart;
  - "Gate cost and integrity" gives gate core-s per audio-s (CPU), gate wall
    s per audio-s, release delay, decision counts and violations.

**Replay** (`tools/gate_replay.py`; every figure is labelled OFFLINE REPLAY):

- The replay drives the same `event_gate.py` code from a control run's saved
  raw lines plus `tools/gate_scores.py` evidence. The self-check confirms the
  live scorer and `gate_scores.py` produce identical units (tagger sp/ns to
  1e-4, VAD bits).
- `gate_scores.py` does not score the child's 2 s of trailing silence. A word
  whose window reaches into it fails open in replay; these are counted as
  `tail_words`.
- `verify` recomputes a gated run's evidence over its audio plus tail with
  the child's own scorer, then re-drives it. Decisions (code, decision sample
  and release sample of every word), the gated text sequence and the gate's
  counters must equal the child's **exactly**. The punctuation policy,
  re-driven over the child's `graw` lines, must also reproduce its display
  and stable counts exactly. There is no tolerance: the scorer is
  deterministic at 1 thread, and the child compares evidence after the same
  1e-4 rounding the replay uses.

## Music gate: procedure

`gate.sh` holds the exact commands. Run one stage at a time, in order, and
never run offline work beside a real-time stage. This is enforced: every
`gate.sh` stage but `summary` holds an exclusive lock
(`$ASR_SPIKE_CACHE/gate-stage.lock`); `harness/run.py` holds
`$ASR_SPIKE_CACHE/realtime.lock` for its whole life and refuses to start
beside another `run.py` or beside `gate_scores.py`, `gate_replay.py` or
`punct_replay.py` (`--allow-concurrent` overrides it, never for a
measurement); and `gate_scores.py` and `gate_replay.py` refuse to start
beside a `run.py`. Every figure is on the dev
host (i7-5820K, not the N100), against machine-draft references (not
human-verified), and corpus-gate's speech items are **synthetic** mixes.

1. **`checks`** (offline): `harness/test_gate.py`,
   `harness/test_punct_metrics.py`, `gate_scores.py selfcheck` and
   `gate_replay.py selfcheck`.
2. **`scores`** (offline): Silero v6.2, Zipformer small AT and CED tiny on
   corpus-gate, with tagging windows 0.96 and 1.92 s and hop 0.32 s.
3. **`control`** (real time, `--cpus 2-5 --threads 2`):
   `zipformer-en-int8+punct-phase1`, gate off, `--raw-ts`, on all 31 items,
   one `run.py` per kind. Private transcripts are kept.
4. **`regress`** (real time, about 3 min): gate off, with and without
   `--raw-ts`, on corpus-devhost jfk and gb1_60. The display text, stable
   counts, raw lines and end reasons must equal the adopted run's
   (20261211T213438) exactly, which shows gate-off is unchanged.
5. **`prescreen`** (offline replay): first `gate_replay.py tslag` on the
   control (the token-timestamp lags behind PRE, POST, the fallback and the
   attribution tolerances, now recorded), then the fixed 21-configuration
   grid in `gate_replay.py` (`GRID`), over the control plus the scores. The
   grid was amended on 2026-12-13 after review, still before any corpus-gate
   data was seen: the `gate-cedt` rows take the preset's D = 2 s, and the
   tagger rows' short deadline is D = 0.8 s instead of 0.6 s, because the
   deadline could otherwise come before a tagger hold was possible. The
   grid's `gate-vad` rows keep the preset defaults they were fixed with
   (SV=0.5, PRE=0.6, POST=0, D=1: `gate_replay.py` `GRID_BASE`), although the
   preset itself has since become SV=0.5, PRE=0.6, POST=0.3, D=1.6.
6. **`gated`** (real time): at most 3 configurations, passed as
   `GATED="PRESET[:OPTS];…"`, each on all 31 items.
7. **`post`**: `verify`, `rescore`, `summarize` and `gate_replay.py gates`,
   written to `results/gate/summary.md`.

Re-run any real-time row flagged HOST_CONTENDED, PACING_LATE or
BACKLOG_AT_EOF.

**Split.** corpus-gate has no held-out part. Configurations are therefore
chosen on split A: the speech clips jfk and two_cities at every level,
music-strings, music-piano, music-saxlead, fx-thunder, fx-traffic,
crowd-murmur and lyrics-greensleeves. A speech mix belongs to the split of
its `speech_clip` (its id is `jfk-smr10` and so on); the pre-screen refuses
a corpus on which either split lacks speech at some level, and
`gate_replay.py selfcheck` checks corpus-gate's split (A: 10 speech + 7
other items, B: 5 + 9). Split B is reported separately: gb1_60 at every
level, which carries most of the words, plus the other non-speech and lyrics
items.

Split B is held out from the pre-screen **ranking only, not from the gate's
design**. The defaults and the grid (ST = 0.2, the tagger windows 0.96 and
1.92 s, and PRE) were informed by the dev-host offline scores and timestamp
check on the same three speech clips, gb1_60 included, and corpus-gate's
clean items are that same audio with 4 s pads. Split B's figures are
therefore optimistic too, all-item figures more so, and the summary says
so.

**Choosing at most 3 configurations from the pre-screen** (split A, replay
figures):

- A configuration passes when it passes the replay versions of G0–G3 below,
  with G2 passing or unmeasured. The replay's G0 is no order or prefix
  violation; its G3 uses the replay's added display-stable p95 and the
  offline scorer cost.
- Passing configurations are ranked by fewest reference words lost to a
  hold (G1's numerator, below), then lowest cost.
- The choices are: (1) the first-ranked; (2) the first-ranked of another
  kind (`vad`, `tag`, `vad+tag`) than (1); (3) the cheapest passing
  configuration not already chosen.
- If none passes, the configuration with the fewest reference words lost to
  a hold among those passing G0 and G3 is run alone, labelled as having failed the
  pre-screen, so that the gate's real-time integrity and cost are still
  measured.

**DECISION RULE** (written 2026-12-13, before any corpus-gate data was seen;
**proposed by engineering; the owner may change them**). It applies to the
rescored real-time rows of each gated configuration against the ungated
control (`gate_replay.py gates`):

- **G0 integrity.** All 31 items are present for the configuration and the
  control. No row carries HOST_CONTENDED, PACING_LATE, BACKLOG_AT_EOF,
  ENGINE_EXIT_NONZERO, PREFIX_VIOLATION, UNDECLARED_REVISIONS,
  STABLE_VIOLATION, GATE_ORDER_VIOLATION, GATE_PREFIX_VIOLATION,
  MODEL_NOT_IN_FETCH_LIST, GPU_BUILD_IN_VENV or NOT_RESCORED. Every row
  declares `revises:false`, the child's `prefix_violation` and
  `gate_order_violation` are 0, and `gate_replay.py verify` passes for every
  gated run.
- **G1 safety, the owner's priority.** It counts the reference words lost
  to a hold (`gate_held_lost_words`: held equal and substitution partners,
  attributed by time); held insertions inside the speech span are reported
  beside it.
  - Clean speech: zero reference words lost.
  - +20 dB and +10 dB: reference words lost at most 0.5% of that level's
    reference words, each level separately.
  - +5 dB: at most 2%.
  - 0 dB: reported, not gated.
  - Judged on all items **and** on split B.
- **G2 benefit.** False words per 10 minutes on non-speech (score, effects
  and crowd; lyrics apart), gated against ungated.
  - If the ungated control is already at or under 1 per 10 minutes (it meets
    criterion 5), G2 is **"unmeasured on this material"**. That does not
    block, and any reduction is still reported.
  - Otherwise G2 passes only if the gated figure is lower than the ungated
    one.
  - Criterion 5 (gated, at most 1 per 10 minutes) is reported as pass or
    fail.
  - Words shown on lyrics, gated and ungated, are reported and not gated.
- **G3 cost.** Added display-stable p95 on speech (all speech items pooled,
  gated minus control) must be at most 0.3 s, and gate CPU at most 0.1
  core-s per audio-s. In real time the CPU is `gate_cpu_s` (CPU time on the
  child's main thread, `time.thread_time`) per audio-second on speech rows;
  in the pre-screen it is the offline scorer's process CPU from
  `gate_scores.py`. Both are CPU time, but they are measured differently, so
  a result near the bar is reported as near it, not as a clear pass or
  fail. `gate_s` (wall time, including preemption on the shared CPUs) is
  reported beside it and never compared with the bar.
- **Tie-break:** fewest reference words lost to a hold (all levels, 0 dB
  included), then lowest gate CPU.
- **Outcomes:**
  - **(a)** The control is over 1 per 10 minutes, and the first-ranked
    configuration passing G0–G3 is recommended.
  - **(b)** The control already meets criterion 5, so G2 is unmeasured. The
    first-ranked configuration passing G0, G1 and G3 is reported as the
    configuration a gate would use, with the statement that "the ungated
    transducer already meets criterion 5 on this material, so the gate's
    benefit is unmeasured here". Whether to keep a gate then rests on G1 and
    G3 plus the reason to keep one: film score at film levels, songs and
    effects beds that this corpus lacks. That is the owner's call.
  - **(c)** Nothing passes. Run ungated; criterion 5 is judged on the
    ungated transducer, and the summary names the gates that failed.

Nothing here is evidence for the N100 or for D47's budget. On the N100 the
chosen configuration is re-measured (as a `+gate-*` preset in the Phase 1
thread sweep and long run), and its cost lands in criteria 1 and 2 there.

## Results

`--out` defaults to `results/`, which is git-ignored.

| File | Content |
|---|---|
| `results/results-<time>.jsonl` | One row per run: metrics, host facts (CPU model, AVX2/AVX-VNNI/AVX-512, kernel, `pip freeze` of the venv when the run started, sherpa_onnx version), sha256 of every model file and engine binary loaded (`model_sha256`), sha256 of the harness and engine sources (`code_sha256`), the exact engine command, flags, and per-word lags in ms. No transcript text. |
| `results/private/<run>.transcript.json` | Every stamped emission and the final display text; for the sherpa child also `ext` (stamp, segment, final, stable) and `raw` (stamp − punctuation time, segment, audio s, raw text, end); with `--raw-ts` or a gate also `raw_ts` (token spans, parallel to `raw`); with a gate also `graw` (the gated text, same shape as `raw`) and `gate` (one decision record per segment, held words included). Keep it local. |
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
- `GATE_ORDER_VIOLATION`: the gate's own self-check saw its gated text do
  anything but append (a bug)
- `GATE_PREFIX_VIOLATION`: a gated row whose punctuation policy counted a
  prefix violation (the gate must keep `revises:false` true)
- `NOT_RESCORED` (rescore only): the transcript was missing
- `LOAD_NOT_HELD` (rescore `--load-report` only): a patron-loadgen window
  the row's engine run overlaps had fewer audio or caption clients than the
  generator was asked for, or a `GENERATOR_*` flag, or the generator was
  asked for less than step 6's 100 and 100 (`--load-require-audio`,
  `--load-require-captions`)
- `LOAD_NOT_COVERED`: the row started before the generator's `steady_utc`,
  or its hold windows stop (or have a gap) before one window past the row's
  end, or the row cannot be placed on the report's clock (no offset, a
  stepped clock)
- `LOAD_REPORT_MISMATCH`: the report's generator loaded an appliance that
  is not on the row's host: it ran on its own appliance's host and that is
  not the row's, or it ran on the row's host and loaded another, or its
  target address is not one the row's host had (`host.addr_sha8`)
- `LOAD_TARGET_UNVERIFIED`: the generator ran on another machine and nothing
  recorded ties the appliance it loaded to the row's host (a row without
  `host.addr_sha8`, or a target name the host was not recorded under); not
  under-load evidence
- `LOAD_REPORT_MISSING`: `run.py --load-report` named a report that was not
  given to rescore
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
- `--media-load` covers the two opusenc encoders only, not Pion SRTP fan-out
  and not WebSocket fan-out. It cannot drop a frame itself (Protocol 13).
  The fan-out load comes from `cmd/patron-loadgen` against a running
  appliance (step 6). `rescore.py --load-report` checks each row against
  its report after the run (`harness/load_report.py`); across two hosts the
  clock offset is assumed (`--load-clock-skew-s`), not measured. The check
  ties a report to the row's host, not to one appliance on it: two
  appliances on one host (different ports) are not told apart.
- The generator has run only on the dev host, on the same host as the
  appliance it loaded, so no network was in the path, mDNS candidates were
  off, and caption delivery delay was measurable only because both ends
  shared a clock. It drives the demo caption source's rate (about 6 states
  per minute per language), not a live transcript's, and it measures no
  glass-to-ear delay.
- There is no spin control: core-seconds include idle worker threads
  spinning, and so depend on the thread count as well as the model.
- The sherpa child is Python; its 10 ms loop is in its CPU figure.
- No confidence is emitted or scored.
- The harness itself is Python. It paces from a sleeping loop, and every row
  records its accuracy (`pacing_late_ms_max`).
- The Whisper policy is the simplest one (fixed chunks). LocalAgreement-2 or
  VAD-cut segments would change both lag and accuracy, and are not here.
- The music/audio-event gate is built (README "Music gate") and was measured
  in real time on corpus-gate on the dev host (BASELINE.md "Music gate",
  2026-12-13). The ungated transducer wrote 1 word in 645 s of non-speech
  there, so the gate's benefit is unmeasured. Criterion 5 met that way rests
  on one word, and none of the material is film audio or a real HI feed.
  The `+gate-vad` preset is the measured configuration (SV=0.5, PRE=0.6,
  POST=0.3, D=1.6), but POST=0.3 and D=1.6 were both chosen after
  corpus-gate's data was seen: POST=0.3 because POST=0 held 0 dB dialogue
  words in replay, D=1.6 to hold the one false word that D=1 showed. Its
  only demonstrated benefit is that word.
  corpus-gate's speech items are synthetic mixes, and the
  gate's configuration is chosen on the same corpus it is judged on (split A
  for selection; split B is held out from that ranking only, not from the
  design, which used the same speech clips). A segment's tail word is never
  held before it closes, so an isolated word in music fails open whenever
  its endpoint comes after its deadline; at D=1.6 that leaves room for an
  endpoint up to about 1.9 s after a one-token word's token (appearance
  about 0.35 s after it, plus 1.6 s). The one case on this corpus closed at
  1.63 s; nothing here shows how often endpoints come later.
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

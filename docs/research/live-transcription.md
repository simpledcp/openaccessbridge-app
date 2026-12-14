# Live transcription of the HI feed: research report

**Status:** research, 2026-12-11. Input to decision record D47 (accepted in
part 2026-12-11, `DECISIONS.md`) and to the Phase 1 measurement spike. Nothing in the appliance
has changed because of this report.

> **Errata — read before relying on this report.** Two later documents
> supersede parts of it. **D47** (`DECISIONS.md`) is newer wherever the two
> differ. **`spikes/asr/BASELINE.md`** is the Phase 1 harness run on the dev host
> (compute included, real-time paced, three clean speech clips and four
> synthetic non-speech clips, **every word timing a machine draft nobody has
> checked**); its figures are cited here as [M, dev host, unverified refs] and
> are not evidence for or against the budget. Corrected in place below, each
> marked *(corrected after D47)*:
>
> - **The punctuation model rewrites shown text.** Zipformer+punct made 0 word
>   revisions but 34 casing/punctuation changes to shown words on the clips and
>   369 in a 10-minute continuous run; display-stable p95 3.14 s continuous, over
>   the 2.5 s budget (§3.3, §3.5). "Transducers only append" holds for words, not
>   for the configuration the budget requires. A punctuation freeze policy is
>   needed before Phase 1.
> - **p95, compute-included lag, Nemotron EN 560 through the aligned harness,
>   and the Nemotron 3.5 560 ms cost have all now been measured** on the dev host
>   (§3.1, §3.2).
> - **Nemotron 3.5 has a published 560 ms export** (and 80, 320, 1120 ms); "only
>   160 ms, a larger export is our own work" was wrong. 160 ms fails criterion 2
>   on the dev host; 560 ms costs 1.00 core-s/s (§6.1, §8, §13).
> - **RTF × threads is not an upper bound** on CPU; measured core-seconds exceed
>   it for the sherpa engines (§5). One §5 row labelled fp32 held int8 figures.
> - **Whisper + Silero VAD was not clean on non-speech** in the harness
>   configuration: 7 false "you" on `music30` per model (§4.2, §7).
> - **The measured Whisper ratio is ~2.0–2.7× at p50**, against the ~1.5–1.8×
>   estimate, which is kept as [E] (§3.3).
> - **Nemotron EN's published archive (463,945,051 bytes) is under the 512 MiB
>   update cap**; unpacked (~662 MB) it is over (§6.2, §9.1).
> - **asr needs its own primary group and its own socket directory**, not just
>   its own uid (§12.3).
> - **Cue ids:** the logging mechanism was described wrongly, and "one id per
>   roll-up line" is replaced by one id per segment with an explicit hide (§12.4).
> - **Idle state copy** must not claim nobody is speaking: "Nothing transcribed
>   right now" (§10.5). The low-confidence state rests on an untested signal,
>   and the qualifier has a noise-floor estimate, not an SNR (§10.5).
> - **Profile gating** is two layers, profile permission and operator enable
>   (§2, §12.6).
> - **Authored-track failure** also arises on arbiter path 2 (§11). The
>   guardrail #1 reading is proposed, not adopted, and rests on naming (§11).
> - Licence status: Zipformer and punctuation model are "Apache-2.0 per model
>   card, not reviewed", not "cleared" (§8). Guardrail #3 is `buildplan.md:33`
>   (§4.3). The 30-character target needs a CSS change (§10.3).

**Question asked by the product owner:** can the appliance give patrons text for
films that have NO caption track, by transcribing the HI (hearing-assistance)
audio feed live? Latency comes first; D-Cinema conventions should be kept as
closely as possible.

**What this report is.** A first-draft synthesis was written from four research
tracks (Whisper, non-Whisper streaming ASR, standards, repo integration) and
then attacked by three adversarial reviews (facts, engineering, standards and
legal). This is the corrected report. Where the draft and a review disagreed, the
review won, and every claim kept here was re-checked against the benchmark
artifacts or the repo where that was practical. Appendix A lists what changed.

**Evidence labels used throughout**

| Label | Meaning |
|---|---|
| [M] | Measured on the dev host: i7-5820K (Haswell-E, 6C/12T, AVX2, no AVX-VNNI), CPU only. Runs were **contended** (1-minute load 4–12 from other work), so CPU figures are noisy. |
| [P] | Published by a vendor, paper, or standard. Not reproduced here unless also marked [M]. |
| [R] | A fact about this repo, with a file and line. Line numbers in `internal/web/assets/patron.*` are from **uncommitted** working-tree edits and will move. |
| [E] | Estimate. Says whose and from what. |
| [U] | Could not be verified. |

**Nothing in this report was measured on an N100, a Pi 5, or a real film HI
mix.** There is no real HI capture yet (B3).

---

## 1. Executive summary

1. **Recommendation: a native streaming transducer on sherpa-onnx, not
   Whisper.** sherpa-onnx is pre-built, Apache-2.0, ships C and Go APIs, and was
   released two days before this report (v2.0.4, 2026-12-09 [P]). Keep the
   engine behind a swappable interface so whisper.cpp (MIT) can be added later
   as a slower mode. The direction survived all three reviews; the numbers and
   several design details did not, and are corrected below.

2. **Reuse inference; build everything around it.** We do not write ASR
   inference, train models, or ship any Python streaming server. We build: the
   PCM tap in media, a new supervised `openaccessbridge-asr` process, the IPC, a
   roll-up formatter, hub source ownership, the activation arbiter, and the
   patron and staff states.

3. **Latency, in one number.** The metric is **word lag**: from the END of a
   spoken word at the HI input (per a human-verified word-timing reference) to
   that word being visible on the patron's phone, with audio fed at real-time
   pace so compute is included. That is stricter than FCC 47 CFR
   79.1(k)(2)(vi), which stops at the origination point.
   - **Best current estimate for a streaming transducer on an N100: ~1.0–1.1 s
     p50 / ~1.8–1.9 s p90. UNMEASURED on N100.**
   - Best Whisper (tiny.en, 2 s chunks, Silero VAD): **~1.9 s p50 / ~2.85 s
     p90** [E]. Whisper is **~1.5–1.8× worse** [E], not the 3–3.5× the draft
     said. *(corrected after D47)* In the later harness baseline it measured
     ~2.0× at p50 at 4 threads and ~2.7× at 2 threads [M, dev host, unverified
     refs].
   - Both rest on contended host data and a word-timing reference that has not
     been validated: against a second reference the same transducer runs give
     less than half the lag (§3.2). Phase 1 re-measures everything in one
     harness against a human-verified reference.

4. **ASR needs its own budget (D47).** D9's 400 ms target / 500 ms warning is for
   authored captions; no offline ASR measured meets it at p90, even on the dev
   host with compute excluded. **Proposed: word lag p50 ≤ 1.5 s and p95 ≤ 2.5 s
   on target hardware, under media load, with punctuation and casing included in
   the measured configuration.** A greedy streaming transducer only appends
   words — every saved run confirms it (§3.5) — so a bare transducer's word is
   final once the next word starts. *(corrected after D47)* The separate
   punctuation model the Zipformer needs does rewrite casing and punctuation of
   shown words, so that configuration is judged on display-stable lag and needs
   a freeze policy (§3.5).

5. **No model choice is supported by the evidence yet.** Accuracy evidence is
   anecdotal: two clips, one of which may be in a candidate's training data
   (§4.1). Nothing measured approaches the 98–99% word accuracy that live
   broadcast captioning is held to (FCC worked example 99%, Ofcom NER 98%). The
   non-speech evidence for transducers is synthetic (§4.2), so music and
   audio-event gating stays in v1.

6. **Licences narrow the field.** Of the cheap, fast candidates, the Zipformer
   (Apache-2.0 per its model card, not yet reviewed) is the cheapest permissive
   one, and it is trained on LibriSpeech read speech only. *(corrected after
   D47)* Nemotron 3.5's published 560 ms export (OpenMDW-1.1) is a second
   permissive candidate at about Nemotron EN's cost (§6.1). The NeMo 480 ms export is under the NGC Terms of Use, not
   CC-BY. Kroko is CC-BY-SA with a paid commercial tier. Nemotron EN is under the
   NVIDIA Open Model License, whose terms include automatic termination (§8).

7. **Compute.** Nemotron Speech Streaming EN 0.6B is **likely N305-only** [E]:
   *(corrected after D47)* it measured 1.04 core-seconds per audio-second at
   RTF 0.43 on 2 threads on the dev host [M], which becomes ~2.1–2.6 core-s/s at
   RTF ~0.9–1.1 if the N100 is 2–2.5× slower — over both criterion-2 caps (§5). Whether the N100 is faster or slower than this host
   for int8 models is genuinely unknown (AVX-VNNI vs single-channel memory, §5).

8. **What a patron would get, plainly.** Dialogue only, unverified, roughly a
   second or two behind the speech, with no speaker names, no sound or music
   cues, and with songs and non-English speech missing or wrong. It is called an
   **"Automatic transcript"**, never "captions", and it is disclosed as such.
   It is not ADA closed movie captioning and must never be advertised as
   captioning (§11).

9. **Effort: about 10–15 engineer-weeks** [E] to a lab-grade feature with
   pinned prebuilt sherpa-onnx/onnxruntime; building them from source adds about
   3–5 weeks. Field validation waits on B3.

10. **Next step: Phase 0 (draft D47, ~2 days) and Phase 1 (a measurement spike
    on an idle N100 with media load).** Phase 1 has six go criteria (§14), all
    of which must hold for at least one model. One of them, the accuracy pass
    threshold, has no default and must be set by the product owner **before**
    the run.

## 2. Decisions the product owner must make

Each has a safe default that D47 adopts unless the owner says otherwise.

| # | Decision | Safe default | Why the default is safe |
|---|---|---|---|
| (a) | Patron-facing name | **"Automatic transcript"**, with a hint that says what is missing (§10.1) | buildplan §5.4 (`buildplan.md:317-320`) and D40 reserve "captions" for caption-grade content; 28 CFR 36.303(g)(1)(v) defines closed movie captioning as dialogue **and** non-speech information. ASR output has neither speaker IDs nor sound cues. |
| (b) | Enabled by default in Patron-Facing and Low-Cost Replacement? | Allowed by every profile; operator-enable default **OFF** there, ON in Lab and Booth Diagnostic *(corrected after D47: two layers, see D47 "Profile gating")* | **This means v1 serves patrons in those profiles only after an operator turns it on.** In the deployments where patrons actually are, the feature does nothing until staff enable it. That is the product consequence of the safe default, and the owner should choose it knowingly. |
| (c) | Hardware SKU | N100; **N305 if Nemotron EN wins** Phase 1 | Nemotron EN is estimated not to fit an N100 beside media (§5). |
| (d) | Packaging of sherpa-onnx and onnxruntime | **Pin the official prebuilt release archives by sha256, mirror them offline, record their licences** (days) | No decision forbids pinned prebuilt native binaries; the appliance already ships distro GStreamer (§9.1). Building from source is 3–5 weeks on its own. |
| (e) | Accuracy pass threshold for Phase 1 | **Phase 1 does not run until a threshold is recorded.** No numeric default. | A threshold chosen after seeing results is not a gate. It will be reported next to the 98–99% live-caption norms. |

## 3. Latency

### 3.1 The metric

**Word lag** = time from the end of a spoken word at the HI input, per a
human-verified word-timing reference, to that word being visible on the
patron's phone. Audio is fed at real-time pace, so compute, queueing and
fan-out are all included.

- It is **stricter than** FCC 47 CFR 79.1(k)(2)(vi), which measures from the
  spoken word to captions "received at the same program origination point" and
  so excludes distribution and display. The draft said "matches"; it does not.
- It is **more favourable than** the FCC's own framing in 79.1(j)(2)(ii), which
  wants captions to appear when speech *begins*. Measuring from the end of a word
  flatters every engine by roughly one word's duration. This is a deliberate
  choice (a word cannot be recognised before it is spoken) and is stated so
  nobody mistakes it for the FCC's measure.
- The Phase 1 budget is stated at **p95**; every saved research measurement
  below is p90. *(corrected after D47)* The later harness baseline reports p95
  for every primary, licence-fallback and baseline candidate (Moonshine has no
  adapter; Kroko and NeMo-480 were not run), compute included, to engine output
  (`spikes/asr/BASELINE.md`) [M, dev host, unverified refs].

### 3.2 What was measured, and how far to trust it

Three different methods were used in the research, and their numbers are not
comparable with each other.

**Method 1 — aligned word lag, compute excluded.** The streaming runs saved the
time each word first appeared, in audio time (`emit_*.json`), and
`emit_lag.py` subtracted each word's end time in a reference alignment. One
60 s clip (a presidential address). I re-ran it against both saved
references [M]:

| Model (4 threads, int8 unless noted) | vs whisper alignment, p50 / p90 | vs Parakeet alignment, p50 / p90 |
|---|---|---|
| Zipformer-en 2023-06-26 | 0.98 / 1.74 s | 0.44 / 0.72 s |
| NeMo fast-conformer 480 ms | 1.08 / 1.72 s | 0.48 / 0.88 s |
| Kroko 2025-08-06 | 1.49 / 2.36 s | 0.78 / 1.52 s |
| Nemotron 3.5 ASR Streaming, 160 ms | 0.84 / 1.45 s | 0.30 / 0.60 s |

- **The reference decides the answer, and neither reference is validated.**
  Both are ASR output (whisper `-ml 1` and Parakeet), no forced aligner was used,
  and nobody checked them by ear. The whisper alignment looks early ("this" ends
  at 2.26 s vs 3.44 s in Parakeet) and gives commas their own 200 ms segments,
  so the Parakeet numbers may be closer to the truth. That is a judgement, not a
  measurement. The draft's "±0.15 s" error bar had no source and is withdrawn.
- **Compute is excluded** (audio time, not wall-clock), so real lag is higher.
- **Nemotron Speech Streaming EN 560 ms was never run through this method.**
  The "nemotron" row above is the multilingual Nemotron 3.5 model.
  *(corrected after D47)* The later harness ran it, compute included: 0.53–0.60 s
  p50 / 1.01–1.08 s p95 at 2–4 threads (0.74 / 1.23 s at 1 thread) to engine
  output [M, dev host, unverified refs].

**Method 2 — emission time minus the model's own token timestamp.**
`bench_sherpa.py` records `virt - ts[k]`. This leaves out the model's own
emission delay, so it is a **lower bound** and not a word lag at all: Zipformer
comes out at exactly 387 / 507 ms p50/p90 at clean, 10, 5 and 0 dB SNR, which
shows it reflects chunk timing, not speech. The draft's Config B ("Nemotron EN
560: p50 ~780–800 ms, p90 862 ms") and its "Zipformer 387 / 506 ms" came from
this method; they are not comparable with method 1 and are not used for any
estimate here. (Measured values for Nemotron EN 560: 716–801 ms p50, 867–882 ms
p90 by this method [M].)

**Method 3 — calculated chunk wait (Whisper).** The Whisper figures add a
calculated chunk-boundary wait to measured inference time. Not measured against
an alignment, and they leave out the time the VAD takes to decide speech has
ended.

**Thread counts.** The draft quoted Nemotron EN RTFs of 0.55 at 2 threads and
0.63 at 1 thread. **No saved result contains them; they are withdrawn.** The only
Nemotron EN 560 results are at 4 threads: RTF 0.326–0.359 [M].

**Contention.** In `sherpa.txt`, 4 threads ran slower than 2 (Zipformer-int8 RTF
0.224 vs 0.153; NeMo-480 0.281 vs 0.097) [M]. The host baseline is contaminated
by other load, which is why Phase 1 runs on an idle box.

### 3.3 Planning estimates for the N100

These are the shared numbers the whole Phase 0/1 package uses. They take the
**conservative** (whisper-alignment) end of method 1, add compute and fan-out,
and are **unmeasured on an N100**.

**Streaming transducer (Zipformer-class), int8:**

| Stage | Estimate | Basis |
|---|---|---|
| Capture framing | 10 ms | [R] D33; `internal/audio/pipeline/pipeline.go:678-682` |
| Tap, socket, 48→16 kHz resample | ~5 ms | [E] |
| Chunking, model lookahead, emission | ~0.98–1.08 s p50 / ~1.72–1.74 s p90 | [M] method 1, whisper reference, compute excluded |
| Inference per 100 ms feed on N100 | tens of ms; N100 speed relative to host unknown (§5) | [E] |
| Punctuation and casing model (Zipformer needs one) | small CPU cost (0.64 → 0.69 core-s/s at 2 threads); but it **rewrites shown words**, display-stable p95 1.59–1.68 s on clips, 3.14 s continuous *(corrected after D47)* | [M, dev host, unverified refs] |
| Fan-out: core, hub, WebSocket, Wi-Fi | 20–60 ms | [E]; Wi-Fi 5–30 ms per `buildplan.md:473` |
| Render | < 20 ms | [E] |
| **Word lag** | **~1.0–1.1 s p50 / ~1.8–1.9 s p90** | [E], unmeasured |

If the Parakeet reference proves right, the same runs imply roughly half that.
Neither figure includes the punctuation model. *(corrected after D47)* The later
harness, against Parakeet-drafted references with compute included, gave the
Zipformer 0.55–0.60 s p50 — consistent with the Parakeet end, which is not a
validation, since both references are machine drafts.

**Best Whisper (whisper.cpp tiny.en, 2 s chunks, full context, Silero segment
VAD):** ~1.4 s p50 / ~2.25 s p90 on the host [E from M], **~1.9 s p50 / ~2.85 s
p90 on an N100** [E]. Chunk wait is calculated (method 3); per-call inference
was measured at ~415 ms on the host [M]. The N100 p90 estimate is already above
the proposed p95 budget.

**Ratio:** Whisper is ~1.5–1.8× worse (1.9 / 1.05 s at p50; 2.85 / 1.85 s at
p90) [E]. The ranking probably holds; the size of the gap is not settled.
*(corrected after D47)* Measured in one harness: ~2.0× at p50 with tiny.en on 4
threads (1.21 s against ~0.59 s), ~2.7× on 2 threads, and 2.7–3.2× at p95
(2.23–2.63 s against ~0.83 s) [M, dev host, unverified refs].

**For context only:** Whisper-Streaming averaged 3.27 s on an A40 GPU [P, arXiv
2307.14743 Table 2]. Ofcom's live-subtitle guidance is an average delay of at
most 4.5 s [P, secondary: Ofcom's Plain English Summary of its Best Practice
Guidelines, found at search level; the primary text was not read].

### 3.4 The proposed ASR budget (for D47)

- **Word lag p50 ≤ 1.5 s, p95 ≤ 2.5 s**, on target hardware, under media load,
  with punctuation and casing **included** in the measured configuration.
- Separate from D9 (400 ms target, warn at 500 ms), which stays the budget for
  authored captions. ASR lag must never feed `Controller.OverBudget`
  (`internal/caption/controller.go:345`).
- No separate "committed" budget for greedy streaming transducers (§3.5). An
  engine that revises text (Whisper, Moonshine, and — measured since —
  the separate punctuation model) must report lag at the point a word stops
  changing, and is held to the same budget.

### 3.5 Transducers only append words: drop the stability-window commit

The draft proposed committing a word after N stable partials or ~600 ms, adding
"+0.3–1 s" for committed text, a muted provisional tail, a patron toggle, and
split aria handling. **The data contradicts the premise.**

- Every saved transducer emission sequence (`emit_{zipformer, zipformer-int8,
  nemo-int8, nemotron, kroko}_t4.json`, 43 to 139 updates each) only ever
  extended the previous text. The single non-prefix update in each run is a
  leading-space trim; **no word was ever revised** [M]. The runs used
  `decoding_method="greedy_search"`.
- Moonshine is different: 29 of its 30 updates were not a prefix extension of
  the one before [M].

**Consequence.** For a greedy streaming transducer a word is final as soon as the
next word-start token arrives — about one token later, not 0.3–1 s. Since
latency comes first, v1 has no stability window, no provisional tail and no
"show words as they're heard" toggle for transducers. A tail is needed only for
an engine that revises (Moonshine, Whisper) or if the online punctuation model
rewrites words already shown — Phase 1 checks that. This removes 1–2 weeks of
commit and UX work.

*(corrected after D47)* **It does.** In the harness baseline the online
punctuation model, run with `--punct-mode every`, re-punctuated the whole open
segment on every update: 34 casing/punctuation changes to shown words on the
clips, 369 in a 10-minute continuous run, one word changed 18.5 s after it was
spoken; display-stable p95 3.14 s continuous [M, dev host, unverified refs]. So
the budget-eligible Zipformer configuration is not append-only as it stands. D47
requires a punctuation freeze policy (for example, never touch words N or more
behind the tail) before Phase 1, judges such configurations on display-stable
lag, and makes them declare `revises:true` unless the policy makes them
append-only. Whether a short provisional tail is then needed for the newest N
words is a Phase 4 question to revisit with that policy's measured lag.

**Caveat that must stay attached:** sherpa-onnx hotwords (for character names)
require **modified beam search**, which does not have the append-only property.
Using hotwords brings the provisional tail back.

## 4. Accuracy, non-speech, and what the patron loses

### 4.1 Accuracy evidence is anecdotal

There are two clips.

1. **`two_cities.wav`** — Moonshine's own 44 s test file: the opening of *A Tale
   of Two Cities*, read audiobook-style, ~119 words. One word is 0.84%.
   - Measured [M], recomputed by the facts review: Zipformer 0.8% clean, 14.3%
     at 0 dB SNR; Nemotron EN 1.7% clean, 3.4–5.0% at 0 dB; Moonshine 29.4% and
     21.8% at 0 dB.
   - "1.7% vs 0.8%" is **two errors vs one**.
   - **Possible training-data contamination:** LibriSpeech is built from
     LibriVox audiobooks, and this passage is a famous public-domain text. A
     LibriSpeech-only model's clean score may be inflated. The clip's provenance
     was not verified.
   - The noise type mixed in for the SNR variants is not documented.
2. **A 60 s presidential address**, scored against a large-v3-turbo transcript
   used as a pseudo-reference (itself ASR, so its errors count against every
   candidate). Recomputed [M]: Kroko 0.137, NeMo-480 0.206, Zipformer 0.216,
   Nemotron 3.5 (160 ms) **0.294**. Against the whisper word alignment instead,
   Nemotron 3.5 scores **0.353**, the worst of all models in either scoring; it
   dropped names ("…Commander Laurel Clark, Captain David Brown…" became "Larl
   Clark David Brown"). **Nemotron EN 560 was never run on this clip.**

**What this supports:** nothing about which model to choose. It cannot tell the
candidates apart on film dialogue over music, and it was never meant to.

**The gap to live-caption norms, stated plainly.** The FCC's worked example in
47 CFR 79.1(k)(2)(iv) is 99% word accuracy, and Ofcom treats NER 98% as
acceptable for live subtitling [P, secondary for Ofcom]. Nothing measured here
approaches that, even before film music and effects are added. These are
broadcast-TV norms and do not bind a cinema; they are the yardstick a patron and
a reviewer will reach for. Phase 1 reports its result next to them, against a
threshold the owner sets beforehand.

### 4.2 Non-speech evidence for transducers is synthetic

The draft said transducers "produced no text on non-speech even without VAD" and
concluded "VAD: not required". The clips do not support that.

- `music30.wav` is synthesised tones whose spectral peaks sit exactly on
  equal-tempered pitches (196, 220, 247, 277, 294, 330 Hz). `roomtone30` has an
  RMS of 0.004, effectively silence. The others are `silence30` and `tones30`
  (1/3/5/7 kHz).
- No real film score, song with lyrics, sound effects or crowd chatter was run
  through any transducer. `gb1_music60` (speech over music) went through Whisper
  only.
- **Whisper, measured [M]:** without VAD, every model size wrote text on every
  non-speech clip ("you", "so", "♪", "BEEP" on almost every chunk). With
  whisper.cpp's Silero segment VAD the output was empty on all four in the
  research runs. A max-probability gate still let about half the music chunks
  through. *(corrected after D47)* In the harness configuration (2 s chunks,
  Silero VAD), tiny.en and base.en each wrote "you" 7 times on `music30` —
  about 140 per 10 minutes, against criterion 5's 1 — because Silero passed the
  synthesised music as speech [M, dev host]. The Whisper baseline fails
  criterion 5 on this host in that configuration.

**Consequence:** assume transducers will transcribe sung lyrics and background
chatter. **Music and audio-event gating stays in v1**, not "later", and Phase 1
counts false words on a real non-speech reel.

### 4.3 Losses a deaf patron depends on, disclosed

These are not bugs to fix in v1; they are limits to state.

- **Sung lyrics.** Captions carry lyrics (DCMP 602: verbatim with ♪; FCC
  79.1(j)(2)(i) covers "song lyrics"). A gate that holds words back when
  nobody is speaking may hold lyrics back too, or let them through garbled.
  Disclose it. *(corrected 2026-12-13: this said the music gate suppresses
  real lyrics; the gate holds back words only when no speech is detected, and
  music alone never drops words — D47.)*
- **Foreign-language dialogue.** Every candidate is English-only. An English
  model turns foreign speech into confident English nonsense, presented as
  dialogue. DCMP 604's `[speaking French]` rule needs language identification,
  which no candidate provides. **The `[speaking <Language>]` rule is dropped
  from v1.** Disclose it.
- **Speaker attribution.** With word lag of a second or more, no `>>`, and no
  placement, a line spoken just before a cut appears after it, under the wrong
  face; roll-up merges two speakers onto one line. Add a plain line break at
  engine endpoints (pauses), never marked `>>`, because a pause is not a speaker
  change.
- **Overlapping speakers** merge into one stream.
- **Character names** are where these models fail first (see the 0.353 run).
  Hotwords would help but cost the append-only property (§3.5).
- **Consumer analog input.** Guardrail #3 (`buildplan.md:33`) makes the 3.5 mm
  jack and USB dongle first-class inputs: hum, low level, clipping. Every test
  used clean digital audio and the design has no level normalisation before ASR.
  Phase 1 adds an input-level and analog-noise test.

ASR is below the plan's own "accessibility-critical caption rendering subset"
(readable multi-line cues, speaker labels, sound-effect and music notation;
`buildplan.md:1036`), and the label must say so.

## 5. Compute and target hardware

**Express cost in core-seconds per audio-second, not RTF.** RTF is wall-clock
time at N threads; it hides how much of the box is used.

| Engine (host, 4 threads unless noted) | RTF [M] | RTF × threads (NOT a bound) | RSS [M] |
|---|---|---|---|
| Zipformer-en int8, 60 s clip | 0.153 (2 thr) – 0.224 (4 thr), contended | ~0.3–0.9 | 173–177 MB |
| Zipformer-en int8, two_cities 44 s *(relabelled after D47; was "fp32")* | 0.087–0.091 | ~0.35 | 174–177 MB |
| Zipformer-en fp32, 60 s clip *(added after D47, from `sherpa.txt`)* | 0.189 (2 thr) / 0.284 (4 thr), contended | ~0.4–1.1 | 378–385 MB |
| NeMo-480 int8 | 0.097 (2 thr) – 0.281 (4 thr), contended | ~0.2–1.1 | 258–260 MB |
| Nemotron EN 560 int8 | 0.326–0.359 | ~1.3–1.4 | 964–976 MB |
| Nemotron EN 160 int8 | 0.877–0.938 | ~3.5–3.8 | 979–982 MB |
| Nemotron 3.5 160 int8 | 0.791 (4 thr) / 0.852 (2 thr) | ~1.7–3.2 | 982–987 MB |
| whisper.cpp tiny.en, 3 s chunks, full context | 0.139 | **0.55** measured (CPU time: 1,657 ms per 3 s chunk) | 163 MB |

The Nemotron EN RSS was **measured**, not estimated as the draft said.

*(corrected after D47)* The draft of this section called RTF × threads an
**upper bound** on CPU. It is not: the harness baseline measured core-seconds
**above** it — Nemotron EN at 4 threads 1.49 against 1.24, Zipformer+punct at 4
threads 1.05 against 0.88, Nemotron 3.5 160 at 2 threads 2.22 against 1.72
[M, dev host]. Much of the excess at higher thread counts looks like
onnxruntime threads spinning rather than work, so core-seconds depend on the
thread count as well as the model (sherpa-onnx 2.0.4 exposes no spin
control). Use measured core-seconds from `spikes/asr/BASELINE.md` instead of
this column.

**N100 scaling is unknown, and the research tracks disagreed** (×2–2.5 slower vs
0.6–1.5× the host's throughput). No public N100 benchmark for whisper.cpp or
sherpa-onnx was found. Two factors neither track considered:

- **AVX-VNNI.** Gracemont cores are reported to support AVX-VNNI, which Haswell
  lacks, and onnxruntime's int8 kernels can use it. That would favour the N100
  for int8 models. Intel's spec sheet does not list it [U]. Check with
  `grep avx_vnni /proc/cpuinfo` on the target.
- **Memory bandwidth.** The N100 has single-channel DDR5; the host has
  quad-channel DDR4 (not verified on this host: `dmidecode` needs root [U]). That hurts a ~650 MB encoder (Nemotron EN) more than a
  70 MB one.
- Gracemont's SIMD units are 128-bit, so one slowdown factor for both
  onnxruntime int8 and ggml fp16 is not justified [U].

**Nemotron EN is likely N305-only.** *(corrected after D47)* The draft applied
×2–2.5 to its 4-thread RTF and multiplied by 4 cores (2.5–3.5 core-s/s), which
rested on RTF × threads. From measured figures instead: 1.04 core-s/s at RTF
0.43 on 2 threads on the dev host [M]; at ×2–2.5 slower that is ~2.1–2.6
core-s/s at RTF ~0.9–1.1 on an N100 [E] — over both criterion-2 caps, with
little left for media. If the N100 is not slower than this host, it fits.

**Media's load is more than one Opus encode.** Two `gst-launch` opusenc children
at 10 ms frames (D25; `internal/audio/encode/stream.go:362`); Pion encrypting a
separate SRTP packet per client, 100 packets/s per stream, up to the D11 cap of
100 clients; and core pushing transcript updates over WebSocket to every client.
Phase 1 loads the N100 with all of it.

## 6. Candidates

### 6.1 Phase 1 shortlist

| Role | Candidate | Why |
|---|---|---|
| Primary | **sherpa-onnx streaming Zipformer-en 2023-06-26 int8 + online punctuation/casing model** | Only cleanly licensed (Apache-2.0) cheap candidate. LibriSpeech-only training is its risk. |
| Primary | **Nemotron Speech Streaming EN 0.6B, 560 ms, int8** | Native punctuation and casing; best published accuracy. Likely N305-only; NVIDIA OML terms. |
| Licence fallback | **Nemotron 3.5 ASR Streaming 0.6B, 560 ms export** | OpenMDW-1.1, more permissive than the NVIDIA OML. *(corrected after D47)* sherpa-onnx publishes 80, 160, 320, 560 and 1120 ms exports; no export work is ours. 160 ms fails criterion 2 on the dev host (2.22 core-s/s, RTF 0.86 at 2 threads); 560 ms measured 1.00 core-s/s (RTF 0.41) and 8.1% WER [M, dev host, unverified refs]. Punctuation and casing came back partial on some clips. |
| Baseline | whisper.cpp tiny.en and base.en with Silero VAD | The comparison every reviewer will ask for. |
| Optional | Moonshine v2 streaming | MIT. Needs Moonshine's own C API: it is **not** in sherpa-onnx's streaming API. |
| Measure only | Kroko | CC-BY-SA community licence; commercial models are sold separately. |
| Measure only, licence-blocked | NeMo fast-conformer 480 ms export | NGC Terms of Use, not CC-BY. |

### 6.2 Options matrix

N100 / Pi 5 columns are estimates. "pseudo-ref" WER is against a large-v3-turbo
transcript of one 60 s speech [M]; "OA" is the published Open ASR average [P].

| Candidate | Streaming | Host word lag (method 1, compute excluded) | Revises text? | Cost | Accuracy evidence | Punct / case | Licence | Integration |
|---|---|---|---|---|---|---|---|---|
| **Zipformer-en 2023-06-26 int8** (sherpa) | native chunked transducer | 0.44–0.98 s p50, 0.72–1.74 s p90 (reference-dependent) | no [M] | §5 table; int8 encoder 70.1 MB | pseudo-ref 0.216; Two Cities 0.8% clean / 14.3% at 0 dB (anecdotal, possible contamination); LibriSpeech only | ALL CAPS, none; needs online punctuation model (30.7 MB compressed asset; int8 size and latency [U]) | Apache-2.0 | sherpa C API; official Go binding (cgo + prebuilt .so) — we use a separate child process instead |
| **Nemotron Speech Streaming EN 0.6B 560 ms** (sherpa export 2026-04-25) | native cache-aware FastConformer-RNNT | **not measured** by method 1; harness, compute included: 0.53–0.60 s p50 / 1.01–1.08 s p95 at 2–4 threads (0.74 / 1.23 s at 1 thread) [M, dev host, unverified refs] *(after D47)* | no: 0 word and 0 display revisions in the harness [M] | RTF 0.33–0.36 at 4 thr [M]; likely N305-only [E]; int8 encoder 652,916,849 bytes, bundle ~662 MB | OA 7.07 (560) / 7.67 (160), averages without punctuation and casing [P]; Two Cities 1.7% / 3.4–5.0% at 0 dB (anecdotal) | built in | NVIDIA Open Model License (§8) | as sherpa; *(corrected after D47)* unpacked (~662 MB) it exceeds the 512 MiB update payload cap; the published archive (463,945,051 bytes) does not |
| Nemotron 3.5 ASR Streaming 0.6B, 160 ms | native | 0.30–0.84 s p50, 0.60–1.45 s p90 | no [M] | RTF 0.79–0.85 on host; fails criterion 2 on the dev host in the harness (2.22 core-s/s) [M] *(after D47)*; 560 ms export 1.00 core-s/s | pseudo-ref 0.294; 0.353 vs alignment — worst measured; English FLEURS 7.91 at 1.12 s chunk [P] | cased [M] | OpenMDW-1.1 | as sherpa |
| NeMo fast-conformer 480 ms int8 | native cache-aware | 0.48–1.08 s p50, 0.88–1.72 s p90 | no [M] | int8 encoder 131.5 MB; RSS 260 MB | pseudo-ref 0.206 | lowercase, none | **NGC Terms of Use** (export is `stt_en_fastconformer_hybrid_large_streaming_480ms` from NGC); redistribution terms not read | as sherpa |
| Kroko 2025-08-06 | native | 0.78–1.49 s p50, 1.52–2.36 s p90 | no [M] | RTF 0.07–0.11 [M] | **best pseudo-ref 0.137** | cased, partial | **CC-BY-SA** community models; paid commercial/OEM tier; repo LICENSE file empty, `license_name: test` | as sherpa |
| Moonshine v2 Streaming Tiny / Small | sliding-window encoder, lines re-decoded ~every 0.5 s | first appearance p50 0.6–1.3 s, **p90 2.9–4.2 s** [M, own harness] | **yes**, 29 of 30 updates [M] | RTF 0.22–0.23 (Tiny), 0.39–0.41 (Small) on host [M] | OA 12.01 / 7.84 [P]; Two Cities 29.4% / 21.8% at 0 dB | yes | MIT for streaming and English models [P] | own C API; no Go binding; not a streaming model in sherpa-onnx; Python helper downloads from a CDN |
| whisper.cpp tiny.en / base.en, chunked + Silero VAD | none: 30 s window re-encoded every call | ~1.9 s p50 / ~2.85 s p90 on N100 [E] (tiny.en, 2 s) | chunks independent; boundary words garbled (40 of 107 words straddle at 1 s chunks) [M] | 0.55 core-s/s tiny.en [M]; base.en 3 s marginal on N100 [E] | pseudo-ref tiny 2 s 0.235, base 3 s 0.206 [M] | native | MIT for whisper.cpp; model-card licence tags disagree [U] | C API; in-tree Go bindings |

**Moonshine's vendor latency, read correctly:** the vendor's figure is "time
between end of phrase and final transcript". 69 ms is Tiny on Linux x86 and
527 ms is Small on a Pi 5, so a "69–527 ms" range mixes two models and two
platforms; the vendor also notes its x86 and Pi 5 columns "read
pessimistically" [P]. The vendor table also lists **Moonshine Medium Streaming**
(245M parameters, 6.65% WER, 802 ms on Pi 5) [P], which the draft omitted; it was
not measured here.

**Rejected or reference-only:**

- whisper.cpp small.en with `audio_ctx` 625 (10 s chunks): best accuracy per CPU
  (pseudo-ref 0.067 at RTF 0.16 [M]) but ~8.5 s p50 on an N100 [E].
- whisper.cpp with `audio_ctx` below 10 s on stock models: repetition loops, WER
  0.6–32 [M], matching the maintainer's warning in whisper.cpp #137 [P].
- FUTO ACFT fine-tunes: fix truncated-context loops (tiny.en 5.50 vs stock 225.99
  on 128 LibriSpeech utterances [P]); last push 2024-06-26. Worth one spike run
  as a Whisper baseline, no more.
- whisper_streaming (LocalAgreement-2): self-described outdated; 3.3 s on an A40
  [P]; streaming roughly doubles WER for base and small (Simul-Whisper Table 1:
  base 5.89→12.73, small 4.18→9.29) [P].
- SimulStreaming / WhisperLiveKit (AlignAtt): MIT / Apache-2.0; "too slow for
  real-time" on CPU with large-v3 [P]; torch ≥ 2.6. Test bench only.
- WhisperLive (Collabora): MIT, v0.11.0; Python WebSocket server that downloads
  VAD at runtime. Reference only.
- Parakeet TDT 0.6B v3 (CC-BY-4.0, model created 2025-08-04; whisper.cpp
  `parakeet` support added 2026-06-16): offline only; dropped 65 of 102 words at
  5 s chunks [M], not root-caused.
- Vosk / Kaldi: last release 2024-04-22; accuracy figures [U]. Fallback only.
- Kyutai STT 1B (0.5 s delay, CC-BY-4.0) and Voxtral Mini 4B Realtime
  (Apache-2.0, needs a ≥16 GB GPU): not viable on CPU.

## 7. Is Whisper the right engine when latency comes first?

**No, not as the live engine.** It stays available as a "delayed, better text"
engine behind the same contract.

- **Fixed encoder cost per call.** whisper.cpp pads every call to a 30 s window.
  Encoder time per call on the host at 4 threads [M]: tiny.en 0.39 s, base.en
  0.90 s, small.en 3.5 s, large-v3-turbo q5_0 27.3 s. Turbo speeds up decoding,
  not encoding; with truncated context it ran at RTF 1.07–3.48 at 1–10 s chunks
  [M].
- **Shrinking the window** below 10 s sends stock models into repetition loops
  (§6.2).
- **Latency:** ~1.5–1.8× a streaming transducer [E] (§3.3; ~2.0–2.7× at p50
  measured in the later harness), with the N100 p90 already above the proposed
  p95 budget.
- **Safety:** without VAD it wrote text on every non-speech clip [M]; with Silero
  segment VAD it was clean on the four (synthetic) clips in the research runs
  [M], but in the harness configuration (2 s chunks) tiny.en and base.en each
  wrote "you" 7 times on `music30` [M, dev host] *(corrected after D47)*.

**What Whisper does better:** native punctuation and casing at every size; best
accuracy per CPU when ~10 s of latency is acceptable; a mature MIT ecosystem with
in-tree Go bindings and built-in Silero VAD; probably broader domain robustness
(general knowledge of its training data, not verified here); it sometimes emits
`♪`, though unreliably and on clips with no music.

**Packaging is not an argument against it:** whisper.cpp builds with CMake alone
and has no third-party dependencies, which is simpler than onnxruntime.

Revisit Whisper only if the ACFT models hold accuracy at short context on target
hardware, or the streaming models prove unacceptable on film audio. A delayed
Whisper second pass correcting shown text would break "shown text never changes"
and is out of scope for v1.

## 8. Licences

| Model / component | Licence | Key terms and status |
|---|---|---|
| sherpa-onnx v2.0.4 | Apache-2.0 [P] | Release date 2026-12-09 checked online by the facts review; the local wheel is 2.0.4. |
| onnxruntime (bundled `libonnxruntime.so`) | MIT [P] | Record in the licence manifest. |
| Zipformer-en 2023-06-26 | Apache-2.0 per model card [P] | Not reviewed by anyone qualified; no publisher hash for the archive. *(corrected after D47; was "Cleared")* |
| Online punctuation model (en, 2024-08-06) | Apache-2.0 per its Hugging Face card [P] | Not reviewed; training data not reviewed; no publisher hash. *(added after D47)* |
| **Nemotron Speech Streaming EN 0.6B** | **NVIDIA Open Model License**, version dated 2025-10-24 [P] | Commercial use and derivative models allowed. A Notice file ("Licensed by NVIDIA Corporation under the NVIDIA Open Model License") is required. **Rights terminate automatically if a safety guardrail is bypassed.** Termination on patent or copyright litigation. Indemnity and export-control clauses. Model card lists only NVIDIA GPUs as supported hardware; CPU use is through a third-party ONNX export. Whether sherpa's 2026-04-25 export was made from the 2026-03-13 checkpoint is [U] (an older 2026-01-14 export also exists). Needs review before shipping. |
| **Nemotron 3.5 ASR Streaming 0.6B** | **OpenMDW-1.1** (Linux Foundation, published 2026-05-27) [P] | Permissive; card says ready for commercial use; released 2026-06-04. The licence fallback if Nemotron EN's terms are unacceptable; its 560 ms export is the one Phase 1 measures. |
| **NeMo fast-conformer 480 ms export** | **NGC Terms of Use** [P] | Not CC-BY-4.0 (that is the different `..._streaming_multi` on Hugging Face). Redistribution terms not read. **Licence-blocked; measure only.** |
| **Kroko** | **CC-BY-SA** community licence (README); paid commercial/OEM models [P] | Share-alike plus a vendor steering commercial users to paid models. The model with the best pseudo-ref WER is effectively not available to us. **Measure only.** |
| Moonshine v2 streaming, English | MIT [P] | Only legacy non-English, non-streaming models are non-commercial. v0.1.6, 2026-11-06. |
| whisper.cpp | MIT [P] | v1.9.6, 2026-11-23 per GitHub; the local clone is shallow and untagged, so not verified locally. Hugging Face model-card licence tags disagree [U]. |
| Silero VAD | MIT [P] | Bundled with whisper.cpp's VAD path. |
| YAMNet, diart | [U] | Needed only if sound tags or diarization are added later. |

**Net:** *(corrected after D47)* the Zipformer is the cheapest candidate with a
permissive licence (not yet reviewed), and it is the least robust to noise on
the (anecdotal) evidence. Nemotron 3.5 at 560 ms is a second permissive
candidate (OpenMDW-1.1) at about Nemotron EN's dev-host cost (1.00 core-s/s), so
whether it fits an N100 is the same open question as Nemotron EN's. That is
the real model risk: the cheap permissive model is the weak one, and the strong
permissive model may not fit.

## 9. Build vs pre-built, layer by layer

### 9.1 Inference engine: reuse, never build

- sherpa-onnx C API plus a pinned streaming model, run in a small native child
  process (§12.3). Our Go binaries stay `CGO_ENABLED=0` (`Makefile:32`); the
  child is never linked into a Go binary.
- One engine covers the Zipformer, NeMo and Nemotron transducers, Kroko and Vosk
  as streaming models. **It does not cover Moonshine streaming** (sherpa-onnx has
  Moonshine only as an offline recognizer), so "models swap without code
  changes" is true only within the transducer family.
- **Packaging, re-planned.** The draft said prebuilt `.so` files "clash with
  D1/D20" and budgeted 1–2 weeks for a from-source build. Both were wrong:
  - D1 is the local Go toolchain and `GOTOOLCHAIN=local`. D2 is the pure-Go
    SQLite choice. The two D20 entries are config reconciliation and Pion. **No
    decision forbids pinned prebuilt native binaries**, and the appliance already
    installs distro GStreamer packages (`deploy/docker/Dockerfile:75-82`) that D5
    and D25 depend on.
  - The research never built sherpa-onnx; it used the PyPI wheel.
  - Building onnxruntime offline for amd64 and arm64 means vendoring its many
    CMake-fetched dependencies, and its standard build driver is Python. CI has
    no Python and must not need any (stated in D29, `DECISIONS.md:348-349`).
  - **Option 1 (default):** pin the official prebuilt sherpa-onnx and
    onnxruntime release archives by sha256, mirror them offline, record their
    licences. **Days.**
  - **Option 2:** build both from vendored, pinned source with a recorded
    compiler for amd64 and arm64. **About 3–5 weeks on its own.**
- **Model bundles.** Update payloads are capped at 512 MiB
  (`internal/update/bundle.go:60`) and read whole into RAM
  (`internal/update/service.go:177`), so verifying holds roughly 2× the payload.
  Nemotron EN unpacked (~662 MB) does not fit; its published archive
  (463,945,051 bytes) does, but holding ~2× it in RAM to verify is its own
  problem. Zipformer (70 MB encoder) and NeMo-480 (132 MB) fit. A separate signed model-bundle kind with a streaming verifier
  changes the update path that D32 treats as security-critical; it needs its own
  decision and its own tests, and is budgeted in Phase 3.

### 9.2 Commit policy: mostly unnecessary for transducers

For greedy transducers, commit at the word boundary (§3.5). What remains in Go
inside the asr process:

- **Endpoint and reset policy.** Every benchmark ran with
  `enable_endpoint_detection=False` on 30–60 s clips. Over a 2–3 h show the
  stream must be reset at endpoints (bounding result and token growth) without
  losing context mid-sentence. D47 specifies when.
- **Skip-to-live.** A streaming model carries state between chunks; dropping
  audio mid-stream corrupts that state. A skip is therefore an explicit stream
  reset plus a visible `[...]` gap marker and a `skipped_audio_ms` count, never a
  silent drop.
- **Verbatim vs filter policy.** A hallucination string filter could remove real
  profanity (which conflicts with "verbatim, profanity included"), and leaving it
  out risks invented profanity. D47 picks one and discloses it.
- If Whisper is ever used: LocalAgreement-2 on whisper.cpp token timestamps,
  with `whisper_online.py` (MIT) as reference; about 1–2 weeks [E].

**Rejected:** the Python streaming servers (WhisperLiveKit, SimulStreaming,
WhisperLive) on the appliance — torch and Python at runtime on an offline box,
runtime model and VAD downloads, size, and debug flags that write content to disk
(`--logdir`, `--event-log`, `save_output_recording`, `-sa`). Test benches only.
(The draft cited D4 for this; D4 is about embedded UI assets and no Node build,
and does not apply.)

### 9.3 Formatter: ours

Nothing off the shelf does this. Specified in §10.

### 9.4 Process, IPC and integration: ours

Specified in §12. Most of it can be built and tested in CI against a pure-Go fake
engine before any model is chosen.

### 9.5 Effort

| Work | Estimate [E] |
|---|---|
| Phase 0: D47 | ~2 days |
| Phase 1: harness, human-transcribed film-like corpus and non-speech reel (licensing included), N100 runs under load, 3 h run | 2–3 weeks |
| Phase 2: tap, `pcm-tap.sock`, asr supervisor, resampler, fake engine, hub ownership, arbiter, readiness, warnings, invariants, systemd and compose | 3–5 weeks |
| Phase 3: pinned prebuilt packaging, engine child, multi-arch Docker and CI stage, signed model-bundle kind with streaming verifier | 2–3 weeks |
| Phase 4: patron states, client-side layout, screen-reader region, staff tools | 1.5–2 weeks |
| Long-show, analog-input and level tests | ~1 week |
| **Total, lab-grade** | **about 10–15 engineer-weeks** |
| Building sherpa-onnx and onnxruntime from source instead | add ~3–5 weeks |

Excludes real-HI field validation, which waits on B3.

## 10. Presentation spec for live ASR text

### 10.1 Name and disclosure

- **Grade name: "Automatic transcript".** Never "captions", "closed captions"
  or "subtitles". "Captions" means caption-grade content in this repo
  (`buildplan.md:317-320`, D40), in 28 CFR 36.303(g)(1)(v), and in the WCAG
  glossary (which includes sound effects, music, laughter and speaker
  identification). Internal identifiers should match: the integration track's
  `live_transcription_active` warning already does.
- **Hint, per D40's rule that the page "says what is missing":** "Computer-generated
  from the film's audio. May contain errors. Speakers, music and sound effects
  are not shown. Songs and non-English speech may be missing or wrong."
  *(corrected after D47)* D47 proposes "Will contain errors", adds that the text
  runs a second or more behind the speech and what `[...]` means, and leaves
  the final wording to Phase 4.
- Shown before the patron opts in, and as a non-dismissible badge with the hint
  the whole time transcript text is on screen.
- **Today's `renderGrade` would mislabel it.** `patron.js:117-118` (working tree)
  says "Subtitles — this show has no closed-caption track, …" whenever
  `caption_grade === false`. An explicit transcript branch, keyed on a new
  `source` field, must come before that check. That change is Phase 4 work,
  rebased on the current uncommitted patron edits, not now.

### 10.2 Display model

- **3-row roll-up, base row at the bottom.** Justified on **latency**: pop-on
  would hold each phrase until it is complete, adding roughly one phrase length
  (~2–4 s) [E]. It is also broadcast real-time practice (DCMP describes real-time
  captions scrolling up to about three lines).
- **Not justified by FCC rules.** 47 CFR 79.101(f)(1) is a decoder standard for
  TV receivers that defines roll-up, pop-on and paint-on alike; it says nothing
  about which style live content should use, and none of Part 79 applies to
  cinemas. The FCC's own best practices treat real-time captioning as for live
  and near-live content, "not for prerecorded programming" (79.1(k)(2)(xvi)), and
  presume prerecorded programs are captioned offline (79.1(k)(1)(ii)(C)). Live
  transcription of a prerecorded film is a **stopgap** that FCC practice would
  call second-best. The 0.433 s scroll limit in 79.101 is a receiver performance
  requirement; here it is a borrowed convention, not a ceiling. Scroll in
  ≤ 0.25 s, or snap under reduced motion.
- **D-Cinema relationship, worded exactly:** the formatter **keeps the D-Cinema
  device limits** — 3 lines, 30 characters per line (ISDCF Doc 9), ISO 8859-1
  plus ♪, bottom-aligned — while **the presentation model departs from
  D-Cinema**: roll-up, not pre-timed pop-on. ST 428-10 constrains authored XML
  with TimeIn/TimeOut on a reel timeline, and ISDCF Doc 9 devices show one
  caption at a time; nothing here is emitted as ST 428-10.
- **Characters outside Latin-1 are mapped, not dropped:** curly quotes to
  straight quotes, en and em dashes to `-` and `--`, ellipsis to `...`; anything
  else unmappable is dropped and counted.
- **No italics.** DCMP 600 lists about nine uses of italics (off-screen speech,
  sound effects, music, emphasis, foreign words, thoughts and more), and caption
  devices ignore italics anyway. With no provisional tail for transducers (§3.5)
  the question mostly disappears.
- Left-aligned inside a centred block, so lines do not shift sideways as they
  grow.

### 10.3 Line layout happens on the client

The draft had the server compose fixed 30-character rows. That breaks the
patron's text-size control: the page has an A+ button (`patron.html:82`, the
`--fs` variable at `patron.css:4`), the plan requires adjustable font size
(`buildplan.md:505`), `.caption` is `max-width: 22ch` with `pre-wrap`
(`patron.css:53-54`), and the stage is `overflow: hidden` (`patron.css:47`). At
large sizes, server-made rows would re-wrap into 4–6 visual lines and the top of
the window would be clipped, silently, for exactly the low-vision deaf patrons
who use A+.

- **The server sends words and segment boundaries; the client lays out lines and
  rows for its actual width.** 30 characters is the target at the default size,
  matching the D-Cinema device convention. *(corrected after D47)* Today's
  `max-width: 22ch` means that target needs a CSS change in Phase 4.
- Test at maximum A+.

### 10.4 Screen readers: one append-only live region

`main#stage` is `aria-live="polite" aria-atomic="true"` (`patron.html:37`). With
an atomic region, every update re-reads the whole window, so screen-reader and
braille users (DeafBlind patrons) hear text repeated and fall behind.

- Announce only **newly shown words** through a separate, off-screen,
  append-only live region.
- Keep the visual roll-up window `aria-hidden`.

### 10.5 Patron and staff states (guardrail #7, D40)

| State | Patron sees | Staff sees |
|---|---|---|
| Idle: engine running, nothing transcribed for a while | "Nothing transcribed right now" *(corrected after D47: the appliance cannot know nobody is speaking — speech the gate fails to detect and decode failures also produce no text)* (never a blank box; D40 records a blank caption area as indistinguishable from a dead phone, `DECISIONS.md:806-815`) | — |
| Low confidence / high noise | "Hard to hear — text may be unreliable", driven by transducer confidence or the input qualifier's noise-floor estimate [E] *(corrected after D47: the qualifier has no SNR, `internal/audio/qualifier/qualifier.go:9,47`; whether confidence tracks noise or errors is untested, and Phase 1 measures it)* | matching warning |
| Running behind (word lag above a threshold, e.g. ~6 s [E]) | "Running behind" | `asr_lag_over_budget` |
| Skip to live | `[...]` in the text | `skipped_audio_ms` count |
| Engine died | existing `unavailable` state | `asr_engine_failed` |
| Authored captions failed, transcript substituting | "Closed captions are unavailable right now. An automatic transcript is shown instead." | authored-caption failure **stays critical** (§11) |

The low-confidence state is the only runtime signal of transcription quality;
without it, garbled text during loud music would be shown under the same badge
as good text, which guardrail #7 forbids.

### 10.6 Other rules

- Verbatim, no editing for reading rate (subject to the filter policy in §9.2).
- Mixed case and punctuation are required (FCC 79.1(j)(2)(i) asks for
  "appropriate punctuation and capitalization"; (k)(2)(v) counts punctuation that
  impedes comprehension as an error). An ALL-CAPS, unpunctuated stream is
  non-conforming; that is why the budget includes the punctuation model.
- **Reading rate.** Fast film dialogue (200+ words per minute) scrolls text off
  three rows in about 2–3 s with no way back (DCMP 601 covers presentation rate).
  Add a patron "show more lines" option or a short in-memory scrollback (memory
  only, per §9.4). Three rows stays the default.
- **No speaker or sound tags in v1.** If added later: `>>` only (never names),
  only from a diarizer that decides within the lag budget. DCMP 602's 5-second
  rule applies to **background music only** ("do not caption background music
  with a duration under 5 seconds"); brief effects such as `[laughter]` must not
  be 5-second gated, and DCMP places the nonessential-music icon upper right.

**Rules that cannot apply to live ASR:** pre-timed TimeIn/TimeOut, picture sync
within 250–500 ms, speaker names or placement, italics semantics, editing for
reading rate, lyric attribution, foreign-language tags (no language ID), and
errorless accuracy.

## 11. Legal and governance position

- **ADA.** 28 CFR 36.303(g)(2) requires closed movie captioning only for films
  "distributed with" captions. For a film with no caption track, ASR is
  **voluntary**, not compliance. ASR output does not meet the (g)(1)(v)
  definition of closed movie captioning.
- **When an authored track FAILS.** Arbiter path 2 (`OutputMode == disabled`
  under its policy flag; *added after D47*), path 3 (manual start with no ACSP
  link) and a playlist that will not load (D40 `caption_rpl_unavailable`) can
  all put ASR on a film that **does** have authored captions. Then the venue's
  (g)(2) duty is not being met and ASR does not meet it. D47 must state:
  - the authored-caption failure **stays a critical warning** while ASR runs;
  - the patron copy says authored captions are unavailable and the transcript is
    a temporary substitute (§10.5);
  - ASR showings are **never listed as "captioning"** in the 36.303(g)(8)
    notices.
- **Effective communication** (36.303(b)/(c)) analysis goes to the Phase 9 legal
  review; it has not been done.
- **Other regulators, not verified.** CRTC Broadcasting Regulatory Policy 2026-98
  (25 May 2026, closed captioning for online streaming) was never read: the
  saved copy is a bot-challenge page and crtc.gc.ca returned 403. The saved
  Ofcom guide is also a challenge page; the ≤ 4.5 s figure is from Ofcom's
  plain-English summary at search level. "No regulation requiring ASR labelling
  was found" is therefore **not established**; the labelling requirement here
  comes from the repo's own §5.4, D40 and guardrail #7. That is enough for this
  repo's own rules; whether any regulation requires more is not established.
- **Guardrail #1.** Guardrails 1–6 are "lifted directly from the brief … and
  treated as invariants" (`buildplan.md:29`); D47 cannot narrow them on its own
  — that needs sign-off from the owner of the brief. Guardrail #1 (`buildplan.md:31`)
  says captions come from the ST 430-10/-11 path, "never from the auditorium
  IR/RF emitter". Its subject is the emitter, so ASR arguably does not touch it,
  and naming the output a transcript rather than captions keeps that reading
  clean. *(corrected after D47)* D47 proposes the narrow reading, pending the
  brief owner's sign-off, and says plainly that it works mainly by declaring the
  output not-captions: the HI output being tapped is usually the same signal
  that feeds the emitter [E], so the difference is the tap point, not the
  source.

## 12. Integration design for this repo

### 12.1 Prerequisite: there is no real HI input yet

Media refuses real capture devices in this build (`cmd/openaccessbridge-media/main.go:251-255`,
B3/B4); the stand-ins are 440 Hz and 660 Hz tones (`main.go:303-306`). ASR must
refuse synthetic inputs (`model.SyntheticDevice`, `internal/model/readiness.go:241`):
Whisper produced text on tones [M].

### 12.2 Tap

- `Stream.Run` hands each 10 ms frame to `s.deliver(ctx, f)` at
  `internal/audio/pipeline/pipeline.go:282`. `deliver` returns at once when
  `Delivery == nil` (`:471-473`), before lane extraction (`:474`). Move
  extraction up beside the call and add `StreamConfig.Tap` with a non-blocking
  `Offer(stream, lane, rate, arrival)`; `arrival` stands in for the capture
  timestamp `capture.Frame` does not carry (`internal/audio/capture/capture.go:18-23`).
- The tap registry lives on the media manager so it survives `configure`
  (`cmd/openaccessbridge-media/main.go:236`; slots built at `:317-324`).
- **Queue: bounded (~0.5 s), drop-oldest — implemented by us.** The existing
  `WritePCM` (`internal/audio/encode/stream.go:204-231`) drops the **newest**
  buffer (its `default:` branch, `:224-230`), so it is not a model to copy. Any
  tap drop triggers the stream reset and `[...]` of §9.2.
- Added latency on the Opus path: microseconds [E]. Phase 1 confirms zero added
  frame drops (`FramesDropped`, warned at `pipeline.go:576-583`).

### 12.3 Process, transport, privilege

- **New `openaccessbridge-asr` process**, a pure-Go supervisor running a small
  native engine child (stdin 16 kHz PCM; stdout JSONL `{"t","seg","a0","a1","text"}`
  plus a stats line), following the D25 `gst-launch` pattern. Never inside media
  or core: an OOM there would kill HI delivery or the caption lease (§3.5,
  `buildplan.md:156-171`).
- **Engine stderr is discarded or reduced to an error class.** The 512-byte
  `tailWriter` (`internal/audio/encode/stream.go:150,399-416`) must not be reused:
  ASR stderr may contain dialogue.
- **Transport:** a new binary `pcm-tap.sock`, not the JSON IPC (its scanner caps
  lines at 1 MiB, `internal/ipc/ipc.go:363`). 48 kHz S16 mono is 96 KB/s.
  Resample 3:1 inside asr.
- **Separate uid.** Core and media both run as `openaccessbridge`
  (`deploy/systemd/openaccessbridge-{core,media}.service`). With the default
  `ipc.AllowOwner` (`internal/ipc/ipc.go:96-101`), any process under that uid
  could read raw show audio, and a C++ onnxruntime child sharing the uid gives
  process separation against OOM but not against compromise. **asr runs as its
  own uid**, with `ipc.AllowOwnerOrGroup` (`ipc.go:103-110`) on a dedicated
  group, or media connects out to asr. *(corrected after D47)* Its primary
  group must not be `openaccessbridge` either, because the firewall helper's
  socket admits any peer whose primary gid is `openaccessbridge`
  (`internal/ipc/ipc.go:103-110`); and asr cannot use `/run/openaccessbridge`
  (mode 0770) without being given filesystem reach to the firewall socket.
  D47 proposes asr's own runtime directory, with asr listening and core and
  media connecting in.
- **IPC shapes** (`internal/ipc/asr.go`; provisional, owned by Phase 2's own
  decision per D47): `asr.configure|start|stop|status`
  request/response; `asr.caption` fire-and-forget over `core-asr.sock` via
  `Client.Send` (`ipc.go:440`) — the 2 s status poll
  (`cmd/openaccessbridge-core/status.go:29`) is far too slow. `ASRConfig` carries
  `model_id` and `model_sha256` (mismatch means refuse). `ASRState` carries
  counts only. Liveness is a fourth `ProcessLiveness`
  (`internal/model/readiness.go:245-266`).

### 12.4 Hub and cue model

- **One new track kind** (D47 picks the name; `TrackLiveTranscript` matches the
  "transcript" naming), ranked below `unknown` (`internal/model/cue.go:35-48`)
  with `IsCaption() == false`.
- **New message fields:** `source`, `lag_ms` (`internal/caption/fanout/hub.go:42-63`).
  Keep `caption_grade` for existing clients.
- **Per-language owner — the most important hub change.** Today `PublishCue`
  sets the language's kind from whatever cue arrives (`hub.go:181-187`), so a late
  ASR update could relabel a DCP-served language. Add `SetOwner(lang, source)`
  and a `PublishCueFrom` that refuses non-owners.
- **Cue ids and log volume.** *(corrected after D47; the draft of this bullet
  described the mechanism wrongly and proposed "one id per roll-up line")* Cue
  ids are `ResourceID@StartMS` (`hub.go:171`). When one visible cue replaces
  another, the hub calls only `Observe(newID, true)` (`hub.go:195-202`), and
  the tracker writes a `caption.cue.visible_no_text` event only on a hide
  (`internal/logging/cuevisibility.go:76-100`). So ids that change per update
  or per segment do not log per update: they pile up in the tracker's `shown`
  map until `Blank()` writes them all at show end, with show-end durations.
  Roll-up keeps earlier segments on screen, so nothing hides them. **Scheme (D47):
  one id per endpoint-delimited segment, and the ASR path publishes an explicit
  hide of the previous segment's id when a new one starts** — or bypasses
  visibility tracking; Phase 2 picks one. The hub holds one cue per language
  (`hub.go:167-172`), so the roll-up history lives on the client. The 3 h test
  counts the events and the map's size.
- ASR bypasses `Controller.LoadReel` (`internal/caption/controller.go:56`) and
  never feeds `OverBudget` (`:345`).

### 12.5 Activation: a `caption.SourceArbiter` in core

Runs on every state emission (`internal/caption/acsp/machine.go:982-986`).

- **Eligible only when all hold:** enabled by profile and setting; engine
  `ready`; HI **input present and qualifier state acceptable**
  (`InputPresent`, `Quality` in `internal/model/readiness.go:203-211`); input not
  synthetic. **Not** "HI stream `streaming`": that state comes from counted RTP
  packets (D26), which need `Delivery` and would tie the transcript to HI audio
  being served to patrons.
- **…and one of:** (1) ACSP playing and the language absent from the
  **composition-level** RPL set (not per reel: an uncaptioned reel inside a
  captioned film is usually credits or music); (2) `OutputMode == disabled`
  under a policy flag (trailers and ads also arrive this way); (3) no ACSP link:
  staff start it manually, ending at `ShowEnded` (with no link, the appliance
  cannot tell whether the film has an authored track; the staff acknowledgement
  is the only safeguard). Paths 2 and 3 can run over a failed authored track;
  §11 applies.
- **DCP takes over immediately:** `SetOwner(L, "dcp")` before the controller
  publishes, then `asr.stop`. Back to ASR only on a composition change or
  Terminate Lease (`machine.go:678-689`).
- **Language:** venue default, no auto-detect; merge into the patron language
  list (`cmd/openaccessbridge-core/main.go:144`), avoiding `en` vs `en-US`
  clashes (`hub.go:337-365`).

### 12.6 Readiness, dashboard, profiles

- `CaptionReady()` (`internal/model/captionlink.go:117-124`) never becomes true
  from ASR; add a separate `TranscriptionReady`.
- Warnings alongside the existing codes (`internal/model/readiness.go:17-70`):
  `live_transcription_active`, `asr_lag_over_budget`, `asr_engine_failed`
  (critical only when ASR is the active source), `asr_tap_dropping`,
  `asr_model_unverified`, `asr_refused_synthetic_input`, `asr_low_confidence`.
- Pre-show checklist items next to the caption ones
  (`internal/readiness/checklist.go:215-232`), including a D30-style staff
  acknowledgement.
- Profile flag `AllowLiveTranscription` on `deploy.Profile`
  (`internal/deploy/profiles.go:12-41`): ON in Lab and Booth Diagnostic, **OFF by
  default in Patron-Facing and Low-Cost Replacement** — owner decision (b).
  *(corrected after D47)* That conflated two layers: a profile capability (like
  `AllowPacketCapture`, fixed per profile) cannot be turned on by an operator.
  D47 proposes the profile allows it everywhere and the operator-enable setting
  defaults OFF in Patron-Facing and Low-Cost Replacement.

### 12.7 §9.4 content handling

- Transcripts, hypotheses and audio rings in memory only; no debug WAVs or
  transcript files; engine debug off.
- Unit hardening as on the existing units (`PrivateTmp`, `LimitCORE=0`), plus
  `MemorySwapMax=0` (swap is persistent disk), `PrivateNetwork=yes` and
  `RestrictAddressFamilies=AF_UNIX`; confirm Unix sockets stay reachable in the
  D46 namespace test. (Untested: no existing unit uses these directives, and D46
  runs containers, not systemd units.)
- **Redaction is by key name** (`internal/logging/redact.go:16-38`). Errors from
  parsing the child's JSONL, logged under `err`, can carry transcript fragments.
  Add an invariant that plants transcript text through the error paths, next to
  `TestInvariant_NoContentInLogs` (`internal/invariants/invariants_test.go:154`).
- Further invariants: four-process separation, ASR never sets caption readiness,
  DCP owner beats ASR.

## 13. Risks and open questions

| Risk | Mitigation, or the test that resolves it |
|---|---|
| **Accuracy on real film HI mixes.** Only read speech, one speech and synthetic noise were tested; evidence is anecdotal (§4.1). | Phase 1 corpus: licensed dialogue-over-music material with human references, never show content (§9.4). Threshold set by the owner beforehand; reported next to 98–99%. |
| **No candidate is both cheap, cleanly licensed and noise-robust.** | Phase 1 measures all; Nemotron 3.5's published 560 ms export as licence fallback (1.00 core-s/s on the dev host); NVIDIA OML review before any Nemotron EN ship. |
| **Punctuation model rewrites shown text** *(added after D47)*. | Freeze policy before Phase 1; display-stable lag is the criterion-1 figure. |
| **N100 cost unknown; tracks disagree; host data contended.** | Idle N100 under full media load; core-seconds measured directly; AVX-VNNI and memory-bandwidth checks; N305 if Nemotron EN wins. |
| **Alignment reference unvalidated.** | Human-verified word timings for the Phase 1 clips; one harness for every candidate. |
| **Hallucination on music, songs, effects, crowd.** | Music/event gating in v1, as a named Phase 1 deliverable with its CPU and lag counted; Silero segment VAD for Whisper (not sufficient: 7 false words on synthetic music in the harness); false words per 10 min on a real non-speech reel; songs with lyrics reported separately. |
| **Foreign-language speech rendered as English nonsense.** | Disclosed; a foreign-language clip in the Phase 1 corpus; `[speaking X]` dropped until language ID exists. |
| **Analog input: hum, low level, clipping.** | Input-level and analog-noise test in Phase 1; level normalisation before ASR if needed. |
| **Long shows:** token growth, lost context at resets, lag drift, log volume. | Endpoint/reset policy in D47; 3 h run measuring RSS, lag drift and log lines. |
| **CPU contention breaking HI (D10 ≤ 150 ms).** | systemd `CPUWeight`, `Nice`, `AllowedCPUs` (≥ 1 core reserved for media), thread caps; ASR shutdown if media `FramesDropped` rises; HI measured with the latency harness under ASR load. |
| **Thermal throttling** in a fanless box pushes RTF over 1. | 3 h run at ambient; skip-to-live with `[...]`. |
| **Hotwords for character names** break append-only. | Not in v1; if needed, a provisional tail returns and is measured. |
| **Authored-caption failure masked by ASR.** | Critical warning stays; patron copy; never advertised as captioning (§11). |
| **Content leakage** via stderr, JSONL error paths, core dumps, swap, shared uid. | §12.3 and §12.7. |
| **Model bundle over 512 MiB**, RAM spike while verifying. | Model-bundle kind with streaming verifier (D32 path), or a model under the cap. |
| **Nemotron dropouts and Parakeet phrase loss** (not root-caused; may be harness bugs). | Debug endpoint and reset handling in the Phase 1 harness before ruling models out. |
| **ACSP behaviour for CPLs with no auxiliary resources.** | Test on the first target server; manual trigger covers venues without ACSP. |
| **Patron UX:** reading rate, captions seconds behind HI for patrons using both. | Scrollback option; usability sessions with Deaf and hard-of-hearing patrons in Phase 4. |

## 14. Phased plan with gates

### Phase 0 — decision record D47 (~2 days)

D47 records: the word-lag metric and the ASR budget (§3.4); the "Automatic
transcript" grade, hint and patron states; the guardrail #1 reading and the
sign-off it needs; the ADA behaviour when an authored track fails; the process
boundary, separate uid and engine contract; the endpoint/reset and cue-id
schemes; the verbatim-vs-filter policy; profile defaults; packaging option 1.
**Gate:** the product owner accepts ASR as a labelled, voluntary fallback, never
a replacement for authored captions, and sets the accuracy threshold (e).

### Phase 1 — measurement spike on target hardware (2–3 weeks; needs an N100, and a Pi 5 only if it is still a target)

- **Harness:** one reproducible harness in `spikes/asr/`, replacing the
  session-local research scripts (§15) — built since, with a dev-host baseline
  in `spikes/asr/BASELINE.md`. Real-time-paced feed, compute included,
  word lag against human-verified word timings, punctuation and casing included.
- **Box:** idle N100; check `avx_vnni` and memory configuration. Load: 2×
  opusenc at 10 ms (D25), a Pion load generator at the D11 client cap (100, the
  Low-Cost Replacement worst case), and WebSocket fan-out; neither load
  generator exists yet.
- **Models:** the §6.1 shortlist.
- **Corpus:** licensed film-like dialogue over music with human references; a
  non-speech reel (score, songs with lyrics noted separately, effects, crowd); a
  foreign-language clip; an analog-input and level set.
- **Go if all six hold for at least one model:**
  1. Word lag within budget: p50 ≤ 1.5 s, p95 ≤ 2.5 s.
  2. ASR steady-state CPU ≤ 2.0 core-seconds per audio-second **and** RTF ≤ 0.5
     at its thread count, with no lag drift over a 3 h run.
  3. The HI path stays within D10 with zero added frame drops. (Glass-to-ear D10
     needs the loopback rig; D47 states the proxy Phase 1 actually measures.)
  4. Word accuracy on the licensed corpus with human references, reported next
     to the 98–99% live-caption norms (FCC example 99%, Ofcom NER 98%), meets the
     threshold the owner set **before** the run. Gate on; reported overall and
     for dialogue over music at each music level, with the reference words the
     gate held back during speech counted beside it *(added 2026-12-13)*.
  5. False words on the non-speech reel ≤ 1 per 10 minutes after gating (songs
     with lyrics reported separately).
  6. Model licence cleared for commercial redistribution.
- **No-go options:** an N305 SKU; accept a Whisper-class ~2–3 s budget; or stop.

### Phase 2 — engine-agnostic integration with a fake engine (3–5 weeks; can overlap Phase 1)

Tap and `pcm-tap.sock`, the asr supervisor and uid, resampler, pure-Go fake
engine, hub ownership and source fields, arbiter, readiness and warnings,
systemd unit and compose container, formatter, invariants.
**Gate:** CI green with the new invariants; fake-engine path lag ≤ 100 ms [E
target].

### Phase 3 — real engine (2–3 weeks with prebuilt packaging)

Pinned prebuilt sherpa-onnx and onnxruntime for amd64 and arm64, engine child,
multi-arch Docker and CI stage, model-bundle kind with streaming verification.
**Gate:** offline build reproduces; sha-verified model loads; end-to-end lag on
recorded speech matches Phase 1 within ±20% [E].

### Phase 4 — patron UX and staff tools (1.5–2 weeks)

Grade, hint and states (§10.5); client-side layout; append-only screen-reader
region; scrollback option; staff acknowledgement. Rebased on the patron edits
then current.
**Gate:** Deaf and hard-of-hearing usability session; screen-reader and braille
check; test at maximum A+; labelling review against §5.4 and D40.

### Phase 5 — real HI and field validation (after B3, within Phase 9)

Live HI capture in an auditorium; ACSP activation behaviour on the target
server; legal review of positioning. Later and optional: `>>` via a diarizer,
sound tags via a classifier, a Whisper delayed mode.
**Gate:** field word lag and accuracy within the D47 budget; no HI regressions;
legal sign-off.

## 15. Evidence provenance

The benchmark artifacts behind every [M] in this report — whisper.cpp builds,
ggml and sherpa models, audio clips, `bench_sherpa.py`, `emit_lag.py`, the
`emit_*.json` and alignment files, `results.jsonl`, `sherpa.txt`, `key.txt` —
were **session-local** working files on the dev host. They are not in the repo
and should not be treated as a durable evidence home. **`spikes/asr/` is the
reproducible replacement**; its dev-host baseline (`spikes/asr/BASELINE.md`)
already supersedes several numbers here (see the errata at the top), and Phase 1
re-measures every number on target hardware with one harness.

Repo citations were checked against the working tree on 2026-12-11. Line
numbers in `internal/web/assets/patron.*` refer to uncommitted edits.

**Primary sources checked by the reviews:** eCFR 47 CFR 79.1 and 28 CFR 36.303;
47 CFR 79.101; SMPTE ST 428-10 §7; ISDCF Doc 9; DCMP Captioning Key 600, 601, 602
and 604; W3C Understanding WCAG 2.2 SC 1.2.2;
[NVIDIA Open Model License](https://www.nvidia.com/en-us/agreements/enterprise-software/nvidia-open-model-license/);
[OpenMDW-1.1](https://openmdw.ai/license/1-1/);
[NGC Terms of Use](https://ngc.nvidia.com/legal/terms);
[nvidia/nemotron-speech-streaming-en-0.6b](https://huggingface.co/nvidia/nemotron-speech-streaming-en-0.6b);
[Banafo/Kroko-ASR](https://huggingface.co/Banafo/Kroko-ASR);
[Ofcom plain English summary](https://www.ofcom.org.uk/__data/assets/pdf_file/0029/282809/Plain-English-Summary-Best-Practice-Guidelines.pdf)
(secondary for the figures quoted);
[Intel N100 specifications](https://www.intel.com/content/www/us/en/products/sku/231803/specifications.html);
Moonshine `LICENSE` and `docs/using/benchmarks.md`; sherpa-onnx
`scripts/nemo/fast-conformer-hybrid-transducer-ctc/export-onnx-transducer.py`;
arXiv 2307.14743 (Whisper-Streaming); Simul-Whisper Table 1; whisper.cpp issue
#137 and #89. **Not read:** CRTC 2026-98; Ofcom's primary guidelines text.

## Appendix A. Corrections to the first draft

| Draft said | Corrected to | Source of correction |
|---|---|---|
| Transducer N100 lag ~0.55 s p50 / ~0.95 s p90 provisional, ±0.15 s | ~1.0–1.1 s p50 / ~1.8–1.9 s p90, unmeasured; host range depends on an unvalidated reference; no error bar | engineering, facts |
| Whisper ~3–3.5× worse | ~1.5–1.8× worse | engineering |
| Config B Nemotron EN lag ~0.8 s; Zipformer 387/506 ms | Token-timestamp lower bound, not comparable; Nemotron EN never aligned | facts, engineering |
| Nemotron EN RTF 0.55 (2 thr), 0.63 (1 thr) | No source; withdrawn | facts |
| Nemotron ~1 GB [E]; "a third of the desktop" | RSS 964–987 MB measured; ~23% of 6 cores | facts, engineering |
| Stability-window commit, +0.3–1 s, provisional tail, toggle | Transducers append only; word final at next word start | engineering |
| Zipformer/Nemotron WERs as evidence of accuracy | Anecdotal: two clips, possible contamination; Nemotron 3.5 0.353 shown | facts, engineering |
| "VAD not required" for transducers | Non-speech clips synthetic; gating stays in v1 | engineering |
| NeMo-480 "CC-BY-4.0 if…" | NGC Terms of Use; licence-blocked | facts |
| Kroko "not cleared" | CC-BY-SA community + paid commercial tier | facts |
| Moonshine 69–527 ms; ~1.0–1.6 s | Vendor definition explained; measured p90 2.9–4.2 s; Medium listed; not in sherpa streaming | facts |
| NVIDIA OML "not reviewed" | Key terms listed | facts |
| One ×2–2.5 N100 factor; RTF as CPU | Core-seconds; AVX-VNNI and memory bandwidth open; Nemotron EN likely N305-only | facts, engineering |
| Packaging 1–2 weeks from source, "clashes with D1/D20" | Prebuilt pinned (days) or source (3–5 weeks); D1/D20/D4 misattributions fixed | engineering |
| Effort 7–11 weeks | 10–15 weeks | engineering |
| "Automatic captions" | "Automatic transcript" with a missing-content hint | standards |
| Roll-up as "the regulatory model"; 0.433 s ceiling | Justified by latency; borrowed convention; stopgap per FCC practice | standards |
| Server composes 30-char rows | Client-side layout so A+ works | standards |
| Tail `aria-hidden`, atomic stage | Separate append-only live region | standards |
| Clear after 6 s silence | Idle and low-confidence states | standards |
| (missing) | ADA behaviour when an authored track fails | standards |
| `[speaking X]` rule | Dropped from v1; lyrics, foreign speech, attribution losses disclosed | standards |
| "Follows D-Cinema display rules"; valid ST 428-10 instances | Keeps device limits; presentation model departs | standards |
| DCMP 600 "reserves italics for off-screen speech"; DCMP 602 5 s rule for all sound tags | ~nine italics uses; 5 s rule is background music only | standards |
| Metric "matches" FCC 79.1(k)(2)(vi) | Stricter than it | standards |
| "No ASR-labelling regulation found" | Not established; CRTC 2026-98 and Ofcom primary text not read | standards |
| Off by default in patron profiles (footnote) | Stated as a product decision for the owner | engineering |
| Drop-oldest "modelled on" `WritePCM` | `WritePCM` drops newest; implement drop-oldest | engineering |
| Eligible when HI `streaming` | Eligible on input present / qualifier state | engineering |
| Same `AllowOwner` socket policy | Separate uid for asr | engineering |
| 2 h soak | 3 h run with endpoint/reset, cue-id and log-volume checks | engineering |
| (missing) | Foreign-language, analog-input, hotword/beam-search risks | engineering |
| Evidence home in a scratch directory | Session-local; `spikes/asr/` is the reproducible replacement | task |

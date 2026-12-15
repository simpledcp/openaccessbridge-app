# Phase 1 accuracy threshold: a proposal for D47 item (e)

**Status:** proposal, 2026-12-14, for the product owner. On 2026-12-14 the
owner set T = 95% and then adopted the recommendation below for the rest of
Part 1 (recorded in D47 (e)), with the bound for k declared configurations
read as 1 − 0.05/k. The music-level bands, the words-per-film cap and Part 2
are fixed with the corpus before step 5.
Labels are those of `docs/research/live-transcription.md`: [M] measured, [P]
published, [R] repo fact, [E] estimate, [U] unverified. **Every [M] is from the
dev host (i7-5820K), not the N100. It was scored against machine-drafted
references nobody has checked, on speech that is not film.**

## What is being decided

Phase 1 passes only if at least one model's word accuracy on a licensed,
film-like corpus "meets the threshold set beforehand" (D47 criterion 4,
`DECISIONS.md:2152`; no default, `:2140`). A threshold chosen after the
results "is not a gate" (`DECISIONS.md:1428-1430`). One result can pass or
fail the same number depending on how it is judged, so the whole rule is
written down.

**Decision line for D47 (e).** Part 1 is the owner's (fill in, date and sign).
Part 2 is engineering detail, frozen and recorded before step 5, the thread
sweep (`spikes/asr/README.md`, "Running Phase 1 on the N100", step 4).

> **Part 1.** Set by ______ on ______, before any Phase 1 run.
> **T = ____ % word accuracy (WER ≤ ____ %)**: 1 − WER as the harness scores
> it, pooled over all speech words, in ______ mode (clips, or continuous only
> once the harness work in Appendix E exists).
> Judged models: ☐ only ______ (the other shortlisted engines then cannot pass
> criterion 4), or ☐ every shortlisted configuration, each judged at a 99%
> one-sided bound (Bonferroni, up to 5).
> PASS if the one-sided 95% lower bound is ≥ T. FAIL if the upper bound is
> < T. Otherwise UNDECIDED. Extension: ☐ none, UNDECIDED is no-go, or ☐ one,
> of ___ new sources, judged at 97.5% one-sided on the combined corpus.
> Corpus: ≥ ___ sources; a source is one film or title, and all its scenes
> count as one source; at most ___ reference words per source. ___ music
> levels, bands ______, assigned per scene by a person before scoring. At
> least ___ sources contribute to each level; one film may count at several.
> Guards, added to D47 (which only asks for these to be reported): each music
> level's point estimate ≥ T − ___ points; `gate_held_lost_share` (reference
> speech words held back by the gate, whether matched or substituted, divided
> by all reference speech words, pooled) ≤ ___ %.
> Reported next to FCC's worked example 99% (same form as 1 − WER, with a
> broader error definition) and NER 98% (the NER model's own target, used in
> Ofcom's 2013–15 monitoring; a different, weighted scale).
>
> **Part 2, frozen before step 5.** `metrics.py` sha256 ______; corpus
> specification sha256 ______; bootstrap over whole sources, 10,000 resamples,
> seed ____; threads = the lowest count meeting criterion 2 in the sweep; gate
> on or off as the separate gate decision says (ungated if no gate ships);
> under step-6 load, on the N100.

In plain words: PASS means the result is above T even after allowing for
chance in which films were picked; FAIL means it is below T even after
allowing for chance; UNDECIDED means the corpus was too small to tell.

**The metric.** Word accuracy means 1 − WER: every wrong, missing or extra
word is one error, divided by all reference words, after both texts are
lower-cased and stripped of punctuation. Punctuation and casing are reported
separately, with no pass mark in D47. Details in Appendix A.

## Candidate thresholds

Times assume about 140 words per minute of talk [E, design research]. Errors
cluster, so some scenes will be clean and others much worse.

| Accuracy (WER) | A patron meets | Against the norms |
|---|---|---|
| 99% (1%) | 1 word wrong, missing or extra per 100, about every 40 s | FCC worked-example arithmetic, not a pass mark |
| 98% (2%) | 1 per 50, about every 20 s | Same digits as NER 98%, but NER weights errors and forgives edits. On automatic text 1 − WER reads well below NER, so this is a harder bar [E, this note, from Thompson et al.] |
| 95% (5%) | 1 per 20, about every 9 s | Below both. Canada's retired verbatim test was 95%. NCRA certifies human stenographers at 95–96%, by NCRA's own error rules on dictated test material, not WER on film |
| 90% (10%) | 1 per 10, about every 4 s; most lines have an error | Far below all |

Dev-host scores are left out on purpose (a threshold picked from results "is
not a gate"); they are in Appendix A, from 248 words of read speech, and do
not predict film. **A miss** triggers D47's no-go options: an N305 SKU (D47 (c)
names it as the SKU if Nemotron EN wins), a Whisper-class 2–3 s budget, or
stop. How the bound behaves and the anti-gaming rules are in Appendices D–E.

## Recommendation

**T = 95% (WER ≤ 5%), scored in clips mode. Every shortlisted configuration
judged at the 99% bound, unless the owner names one model. No extension. At
least 40 films, three music levels, at least 12 films contributing to each.
Each level's point estimate ≥ 90% (G = 5). `gate_held_lost_share` ≤ 1%.**
The numbers are the owner's choice.

At about one error in 20 words, most lines are right and errors can usually
be worked out from context. Deaf viewers quoted by Romero-Fresco and Martínez
(DTV4ALL feedback) forgave recoverable errors ("I'm deaf, not stupid") but
called misleading ones "lies" [P, participant quotes, not a measured finding].
T sits below 98–99% on purpose: this is a labelled fallback, not captions.

Clips mode, because the harness scores a continuous run as one row, with one
music level and one error total, so the rule above cannot be computed from it
[R, `run.py:757, 1295-1301`]. Continuous running is reported beside it.

Against it: deaf and hard-of-hearing viewers rated automatic text at 17.2% WER
about level with human live TV captions when both were synchronised to the
audio (5.20 vs 5.09 out of 7), and above them with real delays (4.81 at about
2 s vs 3.66 at 7–12 s) [P]. An owner who weighs that may choose 90%. This
note advises against going lower.

Expect 95% to be hard. Published results put drama and speech over music far
above 5% WER, even for models trained on much more than read speech
(Appendix C), and the primary candidate was trained on LibriSpeech alone. If
Phase 1 misses, that is the gate working; it is not a reason to lower T
afterwards.

The dev-host 6.9% WER (93.1%) is in `spikes/asr/BASELINE.md` and
`results/gate/summary.md`, which the owner may have seen. Setting T now still
precedes the evidence: Phase 1 uses film with human references, on an N100
under load. The dev-host figure was not used to choose T, and must not be.

**Not covered:** criteria 1, 2, 3, 5 and 6; error severity (a dropped "not"
counts the same as "gonna"); speaker names, sound cues, lyrics, foreign
speech; a real HI feed, which waits on B3.

---

## Appendix: evidence

### A. Dev-host figures [M, i7-5820K, not the N100, unverified machine references]

| Figure | Value | Source | Caveat |
|---|---|---|---|
| Primary preset, gate corpus, all speech | WER 6.85% (85/1240), accuracy 93.15%. Levels: clean 6.45%, +20 dB 5.65%, +10 dB 6.85%, +5 dB 7.26%, 0 dB 8.06% | `spikes/asr/results/gate/summary.md:101-106`; recomputed here from `results/gate/post/control.rescored.jsonl` | 248 words reused at five synthetic music levels; read speech at −23 dBFS; no effects |
| Same, gate on (D=1.6 and D=1) | Identical; 0 reference words held at any level | `results/gate/summary.md:107-112` (D=1.6), `results/gate/summary-d1.md:227-232` (D=1); recomputed from `post/gated` and `post-d1/gated` | Gate parameters chosen post hoc on this corpus |
| Per clip over five levels | presidential address (gb1_60, prepared speech) 13.27% (71/535), clean alone 12.1% (13/107); jfk 3.64% (4/110), 0/22 at +5 dB; two_cities 1.68% (10/595), 2/119 at every level | Recomputed here, same files | gb1_60 holds 71 of the 85 errors. No pooled figure reaches 99%; single items do |
| jfk + two_cities | Gate corpus: WER 1.99% (14/705), the same 141 words at five synthetic levels. Corpus-devhost: 4.96% (7/141) | Gate: sum of the rows above. Devhost: `results/freeze/rt-adopted/rescored.jsonl` | Same references after normalisation; only the audio preparation differs. two_cities may be in LibriSpeech training data (`docs/research/live-transcription.md:351-355`) |
| Clean clips, one per process | Primary preset 7.7% (19/248, `results/freeze/rt-adopted/rescored.jsonl`); in the baseline, `zipformer-en-int8+punct` 7.7%, Nemotron EN 560 7.3%, Nemotron 3.5 560 8.1%, 3.5 160 9.7%, Whisper tiny/base 14.5%/14.1% | `spikes/asr/BASELINE.md:88-104` | Per `BASELINE.md:244`, WER on these clips "does not rank anything" |
| Same clips, continuous | Primary preset 12.2% (151/1240), `results/freeze/rt-adopted/rescored.jsonl`; `zipformer-en-int8+punct` 12.2% and 12.0% with rule 3 off (`BASELINE.md:105-106, 267-290`) | Cause not isolated; candidates include clips joined with no silence | The loops repeat the same audio. The row carries the first item's category and one error total |
| Audio preparation alone | Same words: 19 errors (corpus-devhost) vs 16 (gate corpus, clean) | Comparison by the evidence research | Shows how much small samples move |

None of these figures predicts film results.

**The metric in full [R].** No code computes "word accuracy", so it means
1 − WER (grep of `spikes/asr/harness/*.py`). Both texts are lower-cased,
numbers are spelled out, hyphens split, "dr.", "mr.", "mrs.", "st." and "vs."
expanded to doctor, mister, missus, saint and versus, and punctuation dropped
(`metrics.py:64, 77-87`). WER is total errors over total reference words,
pooled across items (`summarize.py:138-140`). "Gate on" scores the text after
the music gate: a held word that matched a reference word becomes a missing
word, and a held word that substituted for one was already an error. Both
count in `gate_held_lost_words` / `gate_held_lost_share` (`run.py:1089-1098`),
the "reference words lost to a hold" column `summarize.py` prints.
`gate_held_ref_share` counts matched words only. "Each music level" groups
items by level; today the level is read from a synthetic mix's label
(`summarize.py:274-277`), and for film a person must assign it before scoring.

Every speech row carries `REFERENCE_NOT_HUMAN_VERIFIED`
(`spikes/asr/harness/run.py:820`). The Phase 1 corpus does not exist
(`BLOCKERS.md:242`). Nothing in the repo yet specifies its size, its music
levels, how a level is assigned to real film, or its transcription rules.
Normalisation quirks found by running `norm_words` here: "1990" becomes six
words, "3.5%" becomes "three five", "café" becomes "caf", "St." always becomes
"saint", and contractions are not expanded.

### B. Norms [P]; none binds a cinema

- FCC 47 CFR 79.1(k)(2)(iv): 7,000 words with 70 errors "equals 0.99 or 99%
  accuracy". This is a worked example in voluntary best practices for live TV
  vendors, not a threshold. Its formula, (words − errors) / words, has the
  same form as 1 − WER; its errors also include misspellings and punctuation
  that impedes comprehension ((k)(2)(v)), and it names no insertion count. https://www.law.cornell.edu/cfr/text/47/79.1 .
  FCC 14-12 confirms the best practices are voluntary:
  https://docs.fcc.gov/public/attachments/fcc-14-12a1.pdf
- NER 98%: (N − E − R)/N. Errors are weighted 0.25, 0.5 or 1, and correct
  edits are not penalised. 98% is the NER model's own target, used in
  Ofcom's 2013–15 monitoring, not a figure Ofcom set. Seen only in secondary
  sources, because Ofcom's PDFs returned HTTP 403:
  https://www.mdpi.com/2076-3417/15/3/1387 and Romero-Fresco & Martínez's
  slides, https://webs.uab.cat/act/wp-content/uploads/sites/126/2017/03/ner-3.pdf
  ("Target = 98%"; "Used by Ofcom to assess the quality of live subtitles").
- CRTC 2019-308, NER 98 for live English TV: search snippet only [U].
- CRTC 2012–14 verbatim test: 95%, met by 19% of 265 human-captioned
  programmes [P, secondary, MDPI above].
- NCRA human certification: CRC 96% at 180 wpm
  (https://www.ncra.org/certification/certified-realtime-captioner); CRR 96%
  at 200 wpm for 5 minutes, no editing
  (https://www.ncra.org/certification/certified-realtime-reporter); RPR 95% on
  each leg at 180/200/225 wpm, with 75 minutes to transcribe
  (https://www.ncra.org/certification/registered-professional-reporter).
  Accuracy is counted by NCRA's own error rules on dictated test material,
  not WER on film.
- 28 CFR 36.303(g) (US cinemas) sets device counts but no accuracy figure,
  and it applies only to films distributed with captions.
  https://www.law.cornell.edu/cfr/text/28/36.303
- W3C WAI: automatic captions do not meet requirements "unless they are
  confirmed to be fully accurate". https://www.w3.org/WAI/media/av/captions/

### C. Viewer and hard-audio research [P]

- Thompson, Waller et al. (ASSETS 2026, arXiv 2609.11408): 216 participants
  and 70 live-TV clips. The automatic text scored mean WER 17.2% and NER
  94.34; human TV captions scored WER 33.8% and NER 95.28. With both
  synchronised to the audio (no delay), ratings were about equal (5.20 vs 5.09
  out of 7). With delay, automatic text at about 2 s scored 4.81 and TV
  captions as broadcast, 7–12 s late, 3.66. The authors find that WER
  overstates automatic quality and NER understates it.
- Kafle & Huenerfauth 2017 (arXiv 1712.02033), 30 deaf and hard-of-hearing
  participants: WER correlated poorly with their ratings (r ≈ 0.11). But
  every stimulus was held at 25–30% WER, matched within pairs by design, so
  this shows WER cannot rank texts of equal WER; it says nothing about
  thresholds between 90% and 99%.
- Whisper paper (arXiv 2212.04356), Table 2: a LibriSpeech-only model scored
  2.7% WER on LibriSpeech clean but 65.8% on CHiME-6.
- Music under Japanese lectures (arXiv 2008.12048): a clean-trained model went
  from 11.3% WER on clean speech to 46.6% at 5 dB and 79.0% at 0 dB.
- Sheffield's 2015 MGB challenge system (arXiv 1512.06643), BBC development
  set: news 13.2%, drama 37.1%, comedy 40.9% WER.
- Human transcribers are not error-free: 5.9% WER on Switchboard (arXiv
  1610.05256).
- No published WER was found for this Zipformer on film audio [U].

### D. Statistics [E, design and evidence research]

Words are not independent. For the 85/1240 dev-host result, the standard error
is 0.72 points if words are treated as independent, but 4.57 points when
clustered by source. The design researcher's simulation gives one-sided 95%
half-widths at 5% WER of ±1.7 points at 20 sources, ±1.3 at 40 and ±1.0 at 60;
at 10% WER they are ±3.3, ±2.2 and ±1.85. With about 6 sources per music
level, the per-level half-width is about ±6 points; at 12 per level, about
±2.2 at 5% WER and ±4.1 at 10% (a verifier's re-simulation with the same
assumptions). That is why the recommended level floor is judged on the point
estimate: a bound would be 2–4 points stricter right at the line. The
simulation assumed a between-source CV of 0.8 and errors in bursts of about 4
words, and it is not in the repo.

Shape of the rule: pooled accuracy, decided on a one-sided confidence bound
found by resampling whole films, not words or scenes. Scenes from one film
share speakers, recording and mix, so counting them as separate sources
makes the bound too narrow. Errors cluster: one dev-host clip held 71 of the
85 errors [M]. At 40 sources (about 70 minutes of talk) and T = 95%, a result
passes at about 96.3% or more, fails at 93.7% or less, and is undecided
between [E, design-research simulation, 95% bound]. The 99% Bonferroni bound
widens that band.

### E. Anti-gaming rules in full (design research)

1. Write the full specification (formula, bound, resamples, seed, guards) into
   D47 (e) before step 5, and record its sha256.
2. Freeze normalisation before any output is seen. Record hashes. Add no
   equivalences afterwards.
3. Freeze the reference conventions: disfluencies, fillers, numerals,
   contractions, names, non-English words, overlapping and unintelligible
   speech.
4. `rescore.py` must stamp the hash of the scoring code it ran. It did not
   when this was written [R, no `code_sha256` in `spikes/asr/harness/rescore.py`];
   it does now (below).
5. Freeze the corpus manifest, with source IDs and music levels set by a person
   before scoring. Fix the share of words per level. Use at least 30 sources.
6. Corpus selectors must not have seen any candidate output. Exclude any
   overlap with LibriSpeech or LibriVox.
7. Do not tune on the scored corpus. The gate's POST and D were already chosen
   post hoc on the dev-host corpus.
8. Declare the judged run in advance. Run each configuration once, repeat
   failed runs in full, and report every attempt.
9. Rows flagged unverified, not rescored or `LOAD_*` give FAIL or UNDECIDED.
   Dev-host and GTX 1080 figures never count.
10. Correct references only by a check that does not see any output. Apply it
    to all candidates and report scores before and after.
11. Held words stay in N. If no gate ships, judge the ungated configuration.
12. Name the primary model, or use a Bonferroni bound (99% one-sided for up
    to 5 candidates). D47 defers engine choice to Phase 1, so naming one
    model means the others cannot pass criterion 4.
13. UNDECIDED is no-go, unless the decision line allows one pre-declared
    extension with new sources, decided at 97.5% one-sided on the combined
    corpus.

Harness work this needs, in clips mode: source and music-level fields, a
pass/fail script, and hash stamping. It is pure Python, about a day of work
[E, design research]. **Built 2026-12-14** (`spikes/asr/README.md` steps 3, 4
and 8): corpus items carry `source` and `music_level`, and `run.py` copies
them and the corpus file's sha256 into each row; `rescore.py` stamps the full
sha256 of the scoring code it ran (rule 4) and of each reference file it
scored against; `harness/judge.py` writes the rule file
(`oab-asr-phase1-rule/1`) whose sha256 goes into D47 (rules 1, 2 and 5) and
refuses any other rule file and any row run before it was frozen, refuses
rows scored by other code or against another version of a reference (rule
10's re-scoring), continuous rows, incomplete runs, duplicate attempts and
rows of two attempts mixed (rule 8), works out a "sweep" configuration's
thread count from the step 5 rows as the lowest meeting criterion 2 (Part
2), turns a PASS into UNDECIDED for rows that cannot count (rule 9, with
the patron load held to step 6's 100 and 100 whatever `rescore.py` was
told), keeps held words in N, and computes the bound, guards and verdict.
It reads "99% for up to 5" (rule 12, D47 (e)) as a floor: each bound is at
max(1 − 0.05/k, 99%), the stricter of the two readings, which the owner has
not yet confirmed. Not mechanised: rules 3, 6, 7 and 10 (people and
procedure), which configurations are declared (rules 11 and 12), and whether
every attempt was reported (rule 8): the judge refuses duplicate and mixed
attempts among the files it is given but cannot see a file it was not given.
It was rehearsed only on dev-host rows [M, dev host].

Continuous mode cannot be judged by this rule today
[R]: a long run is one row with the first item's category
(`run.py:757`), one sub/del/ins total and windows that hold lag, RSS and CPU
but no word errors, so `summarize.py:300-301` files every word under the
first item's level and no per-source counts exist. Judging it would also need
per-item and per-source scoring inside a long run, and silence between joins;
that is more than the day above, and is not estimated here.

### F. Evidence not used

- The research-era two_cities and pseudo-reference figures
  (`docs/research/live-transcription.md:346-362`): their artifacts are not in
  the repo, and they were scored differently from the harness.
- Vendor leaderboard WERs: not reproduced, and scored without punctuation.
- Munteanu et al. 2006 ("25% WER is useful"): search summary only, from
  hearing users.
- Not verified, or the pages would not load: Ofcom's 2024 ASR statement, the
  outcome of the FCC 2019 ASR petition, NCRA's guide to counting errors, MITRE
  2024, and later FCC action on IP CTS.
- NER results for UK respeaking (about 98.3–98.4%; the one secondary source
  gives both) and one ASR product (98.56%): these are broadcast speech on a
  different scale, not film.

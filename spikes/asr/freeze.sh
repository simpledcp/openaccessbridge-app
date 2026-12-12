#!/usr/bin/env bash
# freeze.sh - the punctuation freeze-policy measurement (D47 "punctuation commit
# policy"): the exact commands, on the dev host (NOT target hardware, references
# NOT human-verified). Mirrors baseline.sh; README.md "Freeze policies:
# procedure" has the plan and the decision rule. Run ONE stage at a time, in
# order, never two at once (the real-time stages need the CPUs to themselves):
#
#   ./freeze.sh checks      # unit checks, replay validation (5.3), self-check     ~1 min
#   ./freeze.sh prescreen   # OFFLINE REPLAY pre-screen grid, 40 configurations      ~10-20 min
#   C4_OPTS=M=1,L=12,H=0.96 ./freeze.sh clips          # C0-C7, real time            ~37 min
#   L1_OPTS=M=1,L=12,H=0.8  ./freeze.sh long           # L1-L3, real time            ~29 min
#   L4_OPTS=... [L4_RULE3=300] ./freeze.sh long4       # optional L4                 ~10 min
#   ./freeze.sh posthoc     # AFTER the rule: C1 continuous (tie reading's pick)  ~10 min
#   ./freeze.sh post        # oracle, replay verify (5.5), rescore, summary, gates (both G2 readings)
#   ./freeze.sh adopted     # AFTER the owner's adoption (2026-12-11, D47 Phase 1):   ~25 min
#                           #   clips (all items, 2 threads) then the continuous run, each for
#                           #   phase1 (fa M=1 L=8 H=0.8 SEGCAP=1, primary) and phase1-fast
#                           #   (fa M=0 L=8 H=0.8 SEGCAP=1, fallback), into results/freeze/rt-adopted/
#                           #   (ADOPTED_ENGINES=phase1 or phase1-fast, ADOPTED_PARTS=clips or long:
#                           #   re-run one row; then move the flagged row's results-*.jsonl aside)
#   ./freeze.sh adopted-post  # oracle, replay verify, rescore, summary, gates for rt-adopted,
#                           #   against the existing rt-control (read only; run 'post' first)
#                           #   -> results/freeze/rt-adopted/summary.md
#
# C4_OPTS: the freeze-append configuration ranked first by the pre-screen if it
# is not C1-C3, else M=1,L=12,H=0.96. L1_OPTS: the freeze-append configuration
# among C1-C4 ranked first on the continuous-run replay that passed G0 on its
# real-time clip run. Re-run any row flagged HOST_CONTENDED, PACING_LATE or
# BACKLOG_AT_EOF. results/baseline/ is only ever READ; 'adopted' and 'adopted-post'
# write only into results/freeze/rt-adopted/ and only READ rt-control/.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CACHE="${ASR_SPIKE_CACHE:-$HOME/.cache/oab-asr-spike}"
PY="$CACHE/venv/bin/python"
OUT="${OUT:-$HERE/results/freeze}"
BASE="$HERE/results/baseline"
CORPUS="$CACHE/corpus-devhost/corpus.json"
Z=zipformer-en-int8+punct
LONG=(--items gb1_60,jfk,two_cities --long-hours 0.1667 --window-s 120)
R() { "$PY" -I "$HERE/harness/run.py" --corpus "$CORPUS" --allow-unverified-refs --cpus 2-5 --threads 2 "$@"; }
mkdir -p "$OUT/replay" "$OUT/rt" "$OUT/rt-control/private"

case "${1:-}" in
checks)
  "$PY" -I "$HERE/harness/test_punct_metrics.py"
  "$PY" -I "$HERE/tools/punct_replay.py" --out "$OUT/replay" validate
  "$PY" -I "$HERE/tools/punct_replay.py" --out "$OUT/replay" selfcheck --item jfk ;;
prescreen)
  "$PY" -I "$HERE/tools/punct_replay.py" --out "$OUT/replay" grid ;;
clips)
  # C0 every (control), C1 fa M1 L8, C2 fa M0 L12, C3 fa M1 L12, C5 ft M0 L12, C6 fp K2, C7 fp K3
  R --out "$OUT/rt" --label freeze-clips \
    --engines "$Z,$Z-fa-m1l8,$Z-fa-m0l12,$Z-fa-m1l12,$Z-ft-m0l12,$Z-fp-k2,$Z-fp-k3"
  # C4
  R --out "$OUT/rt" --label freeze-clips-c4 --engines "$Z" --punct-mode freeze-append --punct-opts "${C4_OPTS:-M=1,L=12,H=0.96}" ;;
long)
  : "${L1_OPTS:?set L1_OPTS to the chosen freeze-append configuration (section 6.2)}"
  R --out "$OUT/rt" --label freeze-long-l1 --engines "$Z" --punct-mode freeze-append --punct-opts "$L1_OPTS" "${LONG[@]}"
  R --out "$OUT/rt" --label freeze-long-l2l3 --engines "$Z-ft-m0l12,$Z-fp-k2" "${LONG[@]}" ;;
long4)
  : "${L4_OPTS:?set L4_OPTS (second-ranked freeze-append if L1 failed G2, else L1_OPTS with L4_RULE3=300)}"
  R --out "$OUT/rt" --label freeze-long-l4 --engines "$Z" --punct-mode freeze-append --punct-opts "$L4_OPTS" \
    --rule3 "${L4_RULE3:-20}" "${LONG[@]}" ;;
posthoc)
  # Run after the decision rule was applied, so labelled posthoc and kept apart: the
  # continuous real-time run of freeze-append M=1 L=8 H=0.8 (C1), the configuration
  # the tie reading of G2 would select (README.md "Freeze policies: procedure").
  mkdir -p "$OUT/rt-posthoc"
  R --out "$OUT/rt-posthoc" --label freeze-long-c1-posthoc --engines "$Z" --punct-mode freeze-append \
    --punct-opts "${C1_OPTS:-M=1,L=8,H=0.8}" "${LONG[@]}" ;;
post)
  RT=("$OUT"/rt/results-*.jsonl)
  PH=()
  compgen -G "$OUT/rt-posthoc/results-*.jsonl" > /dev/null && PH=("$OUT"/rt-posthoc/results-*.jsonl)
  # control for the continuous run: the baseline every run, read-only, oracle and rescore into rt-control/
  "$PY" -I "$HERE/tools/punct_oracle.py" --cpu 5 --out-dir "$OUT/rt-control/private" "$BASE/results-20261211T172054.jsonl"
  "$PY" -I "$HERE/harness/rescore.py" --corpus "$CORPUS" --oracle-dir "$OUT/rt-control/private" \
    --out "$OUT/rt-control/rescored.jsonl" "$BASE/results-20261211T172054.jsonl"
  "$PY" -I "$HERE/tools/punct_oracle.py" --cpu 5 "${RT[@]}" "${PH[@]}"
  "$PY" -I "$HERE/tools/punct_replay.py" --out "$OUT/replay" verify "${RT[@]}" "${PH[@]}"
  "$PY" -I "$HERE/harness/rescore.py" --corpus "$CORPUS" --out "$OUT/rt/rescored.jsonl" "${RT[@]}"
  RS=("$OUT/rt/rescored.jsonl")
  if [ ${#PH[@]} -gt 0 ]; then
    "$PY" -I "$HERE/harness/rescore.py" --corpus "$CORPUS" --out "$OUT/rt-posthoc/rescored.jsonl" "${PH[@]}"
    RS+=("$OUT/rt-posthoc/rescored.jsonl")
  fi
  {
    "$PY" -I "$HERE/harness/summarize.py" "${RS[@]}" "$OUT/rt-control/rescored.jsonl" \
      --title "Freeze policies - dev host (i7-5820K), NOT target hardware, references NOT human-verified"
    "$PY" -I "$HERE/tools/punct_replay.py" gates "${RS[@]}" "$OUT/rt-control/rescored.jsonl"
  } > "$OUT/summary.md"
  echo "$OUT/summary.md" ;;
adopted)
  # The owner's adoption (2026-12-11, "adopt freeze append"): the D47 Phase 1 primary
  # (C1 + SEGCAP) and fallback (L1 + SEGCAP), run after the decision rule and kept
  # apart. Real time, strictly serial: clips for both, then the continuous run for both.
  A="$OUT/rt-adopted"
  mkdir -p "$A"
  ENG=""
  IFS=, read -r -a EL <<< "${ADOPTED_ENGINES:-phase1,phase1-fast}"
  for e in "${EL[@]}"; do ENG="${ENG:+$ENG,}$Z-$e"; done
  case ",${ADOPTED_PARTS:-clips,long}," in *,clips,*)
    R --out "$A" --label freeze-adopted-clips --engines "$ENG" ;; esac
  case ",${ADOPTED_PARTS:-clips,long}," in *,long,*)
    R --out "$A" --label freeze-adopted-long --engines "$ENG" "${LONG[@]}" ;; esac ;;
adopted-post)
  A="$OUT/rt-adopted"
  CTRL="$OUT/rt-control/rescored.jsonl"
  [ -f "$CTRL" ] || { echo "freeze.sh: $CTRL missing; run ./freeze.sh post first" >&2; exit 1; }
  AR=("$A"/results-*.jsonl)
  "$PY" -I "$HERE/tools/punct_oracle.py" --cpu 5 "${AR[@]}"
  "$PY" -I "$HERE/tools/punct_replay.py" --out "$A" verify "${AR[@]}"
  "$PY" -I "$HERE/harness/rescore.py" --corpus "$CORPUS" --out "$A/rescored.jsonl" "${AR[@]}"
  {
    "$PY" -I "$HERE/harness/summarize.py" "$A/rescored.jsonl" "$CTRL" \
      --title "Freeze policies, ADOPTED for D47 Phase 1 (post-rule runs) - dev host (i7-5820K), NOT target hardware, references NOT human-verified"
    "$PY" -I "$HERE/tools/punct_replay.py" gates "$A/rescored.jsonl" "$CTRL"
  } > "$A/summary.md"
  echo "$A/summary.md" ;;
*)
  sed -n '2,30p' "$0"; exit 2 ;;
esac

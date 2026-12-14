#!/usr/bin/env bash
# gate.sh - D47's gate ("The gate holds back words only when nobody is speaking"):
# the exact commands, on the dev host (NOT target hardware, references NOT
# human-verified, speech items SYNTHETIC mixes). Mirrors freeze.sh; README.md
# "Music gate" and "Music gate: procedure" have the plan and the decision rule,
# written before any corpus-gate data was seen. Run ONE stage at a time, in
# order, never two at once; never run offline work (scores, prescreen, post)
# while a real-time stage runs. Enforced: every stage but `summary` holds an
# exclusive flock on $CACHE/gate-stage.lock, harness/run.py holds
# $CACHE/realtime.lock and refuses beside an offline spike tool, and
# gate_scores.py / gate_replay.py refuse beside a run.py:
#
#   ./fetch.sh --gate            # the detector models (manifest set "gate"), sha256-checked
#   ./fetch_gate_corpus.sh       # corpus-gate (31 items, 1512 s)
#   ./gate.sh checks             # unit tests, gate_scores + gate_replay self-checks (offline)  ~1 min
#   ./gate.sh scores             # OFFLINE detector scores on corpus-gate: $MODELS (silero-v6.2,   ~10 min
#                                #   zipformer-small-at, ced-tiny) at windows $WINS (0.96,1.92 s), hop $HOP
#                                #   -> results/gate/scores/gate-<stamp>/ (+ .last, summary.md)
#   ./gate.sh control            # REAL TIME: primary preset, gate OFF, --raw-ts, every corpus-gate   ~28 min
#                                #   item, one run.py per kind -> results/gate/control/ (private transcripts kept)
#   ./gate.sh regress            # REAL TIME: gate off vs the adopted run's raw stream, corpus-devhost  ~3 min
#                                #   jfk + gb1_60, without and with --raw-ts -> results/gate/regress/
#   ./gate.sh prescreen          # OFFLINE: token-timestamp lags on the control (tslag, the figures   ~10 min
#                                #   behind PRE/POST), then the REPLAY grid (21 configurations) over control
#                                #   + scores -> results/gate/replay/{tslag,replay-grid}-<stamp>.*; prints the <= 3 choices
#   GATED="gate-vad:SV=0.5;gate-vad-zsat:SV=0.5,ST=0.2" ./gate.sh gated
#                                # REAL TIME: each chosen configuration (PRESET[:OPTS], at most 3,  ~28 min each
#                                #   ';'-separated, from the prescreen), every corpus-gate item, one run.py
#                                #   per kind -> results/gate/gated/ (GATED_PARTS=speech,nonspeech,lyrics
#                                #   re-runs part of it; move a flagged row's results-*.jsonl aside first)
#   ./gate.sh post               # verify (replay must reproduce every gated run exactly), rescore,
#                                #   summary, decision rule -> results/gate/summary.md
#   ./gate.sh summary DIR        # re-print one scores run's summary (no model)
#
# Re-run any real-time row flagged HOST_CONTENDED, PACING_LATE or BACKLOG_AT_EOF
# (move its results-*.jsonl aside and re-run that part).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CACHE="${ASR_SPIKE_CACHE:-$HOME/.cache/oab-asr-spike}"
PY="$CACHE/venv/bin/python"
OUT="${OUT:-$HERE/results/gate}"
CORPUS="${CORPUS:-$CACHE/corpus-gate/corpus.json}"
DEVHOST="$CACHE/corpus-devhost/corpus.json"
ADOPTED="$HERE/results/freeze/rt-adopted/results-20261211T213438.jsonl"
P=zipformer-en-int8+punct-phase1
G=("$PY" -I "$HERE/tools/gate_scores.py" --cpu "${GATE_CPU:-7}")
RP=("$PY" -I "$HERE/tools/gate_replay.py" --cpu "${GATE_CPU:-7}" --corpus "$CORPUS")
R() { "$PY" -I "$HERE/harness/run.py" --allow-unverified-refs --cpus 2-5 --threads 2 "$@"; }
ids() { "$PY" -I -c "import json,sys; print(','.join(i['id'] for i in json.load(open(sys.argv[1]))['items'] if i['kind']==sys.argv[2]))" "$CORPUS" "$1"; }
mkdir -p "$OUT/scores" "$OUT/control" "$OUT/regress" "$OUT/replay" "$OUT/gated" "$OUT/post"
case "${1:-}" in
checks|scores|control|regress|prescreen|gated|post)
  exec 9>"$CACHE/gate-stage.lock"
  flock -n 9 || { echo "gate.sh: REFUSING: another gate.sh stage is running ($CACHE/gate-stage.lock); one stage at a time" >&2; exit 1; } ;;
esac

case "${1:-}" in
checks)
  "$PY" -I "$HERE/harness/test_gate.py"
  "$PY" -I "$HERE/harness/test_punct_metrics.py"
  "${G[@]}" selfcheck
  "$PY" -I "$HERE/tools/gate_replay.py" --cpu "${GATE_CPU:-7}" selfcheck ;;
scores)
  "${G[@]}" score --corpus "$CORPUS" --out "$OUT/scores" --models "${MODELS:-silero-v6.2,zipformer-small-at,ced-tiny}" \
    --win "${WINS:-0.96,1.92}" --hop "${HOP:-0.32}" | tee /dev/stderr | tail -1 > "$OUT/scores/.last"
  D=$(sed 's/.*-> //' "$OUT/scores/.last")
  "${G[@]}" summary "$D" --corpus "$CORPUS" > "$D/summary.md"
  echo "$D/summary.md" ;;
control)
  for k in speech nonspeech lyrics; do
    R --corpus "$CORPUS" --out "$OUT/control" --label "gate-control-$k" --engines "$P" --raw-ts --items "$(ids $k)"
  done ;;
regress)
  [ -f "$ADOPTED" ] || { echo "gate.sh: $ADOPTED missing (the adopted Phase 1 clip run)" >&2; exit 1; }
  R --corpus "$DEVHOST" --out "$OUT/regress" --label gate-regress --engines "$P" --items jfk,gb1_60
  R --corpus "$DEVHOST" --out "$OUT/regress" --label gate-regress-rawts --engines "$P" --items jfk,gb1_60 --raw-ts
  "$PY" -I "$HERE/tools/gate_replay.py" --corpus "$DEVHOST" regress "$OUT"/regress/results-*.jsonl --against "$ADOPTED" \
    | tee "$OUT/regress/regress.txt" ;;
prescreen)
  D="${SCORES:-$(sed 's/.*-> //' "$OUT/scores/.last")}"
  "${RP[@]}" --out "$OUT/replay" tslag "$OUT"/control/results-*.jsonl | tee "$OUT/replay/tslag-$(date +%Y%m%dT%H%M%S).txt"
  "${RP[@]}" --out "$OUT/replay" grid --control "$OUT"/control/results-*.jsonl --scores "$D" \
    | tee "$OUT/replay/prescreen-$(date +%Y%m%dT%H%M%S).txt" ;;
gated)
  : "${GATED:?set GATED to at most 3 ';'-separated PRESET[:OPTS] chosen by ./gate.sh prescreen}"
  IFS=';' read -r -a CFG <<< "$GATED"
  [ ${#CFG[@]} -le 3 ] || { echo "gate.sh: at most 3 configurations (README.md 'Music gate: procedure')" >&2; exit 2; }
  n=0
  for c in "${CFG[@]}"; do
    n=$((n + 1))
    pre="${c%%:*}"; opts=""; [ "$c" != "$pre" ] && opts="${c#*:}"
    case "$pre" in "$P"+*) eng="$pre" ;; *) eng="$P+$pre" ;; esac
    for k in speech nonspeech lyrics; do
      case ",${GATED_PARTS:-speech,nonspeech,lyrics}," in *,$k,*)
        R --corpus "$CORPUS" --out "$OUT/gated" --label "gate-gated-$n-$k" --engines "$eng" \
          ${opts:+--gate-opts "$opts"} --items "$(ids $k)" ;; esac
    done
  done ;;
post)
  CT=("$OUT"/control/results-*.jsonl)
  GT=("$OUT"/gated/results-*.jsonl)
  "${RP[@]}" --out "$OUT/post" verify "${GT[@]}" | tee "$OUT/post/verify.txt"
  VF=$(ls -t "$OUT"/post/verify-*.json | head -1)
  "$PY" -I "$HERE/harness/rescore.py" --corpus "$CORPUS" --out "$OUT/post/control.rescored.jsonl" "${CT[@]}"
  "$PY" -I "$HERE/harness/rescore.py" --corpus "$CORPUS" --out "$OUT/post/gated.rescored.jsonl" "${GT[@]}"
  {
    "$PY" -I "$HERE/harness/summarize.py" "$OUT/post/control.rescored.jsonl" "$OUT/post/gated.rescored.jsonl" \
      --title "Music gate - dev host (i7-5820K), NOT target hardware, references NOT human-verified, speech items SYNTHETIC mixes"
    "$PY" -I "$HERE/tools/gate_replay.py" --corpus "$CORPUS" gates "$OUT/post/control.rescored.jsonl" \
      --gated "$OUT/post/gated.rescored.jsonl" --verify "$VF"
  } > "$OUT/summary.md"
  echo "$OUT/summary.md" ;;
summary)
  : "${2:?usage: ./gate.sh summary results/gate/scores/gate-<stamp>}"
  "${G[@]}" summary "$2" ;;
*)
  sed -n '2,36p' "$0"; exit 2 ;;
esac

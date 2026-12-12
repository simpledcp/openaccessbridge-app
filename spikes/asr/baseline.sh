#!/usr/bin/env bash
# baseline.sh - the exact runs behind BASELINE.md (dev host, NOT target
# hardware, references NOT human-verified). On an N100, use README.md
# "Running Phase 1 on the N100" instead; this script is the smoke-scale version.
#
#   SRC=/path/to/research/clips ./baseline.sh
#
# Engine pinned to CPUs 2-5 (4 physical cores; their hyperthread siblings 8-11
# are NOT reserved, so other work on the host can still share those cores);
# media load pinned to CPUs 0-1, which are other physical cores, so the media
# rows cannot show engine/media contention (they carry MEDIA_ON_SEPARATE_CORES).
# Everything sequential: one engine process at a time.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CACHE="${ASR_SPIKE_CACHE:-$HOME/.cache/oab-asr-spike}"
PY="$CACHE/venv/bin/python"
OUT="${OUT:-$HERE/results/baseline}"
CORPUS="$CACHE/corpus-devhost/corpus.json"
[ -f "$CORPUS" ] || "$HERE/tools/seed_devhost_corpus.sh" ${SRC:?set SRC to the directory holding the research clips}
mkdir -p "$OUT"
R() { "$PY" -I "$HERE/harness/run.py" --corpus "$CORPUS" --out "$OUT" --allow-unverified-refs --cpus 2-5 "$@"; }

# 1. shortlist + whisper baseline, 2 and 4 threads, every speech and non-speech item
R --label core --engines zipformer-en-int8+punct,nemotron-en-560,nemotron-3.5-160,whisper-tiny.en-vad --threads 2,4
#    1 thread: CPU with the fewest idle worker threads (core-s includes onnxruntime spin; sherpa-onnx has no switch for it)
R --label spin --engines zipformer-en-int8+punct,nemotron-en-560 --threads 1
# 2. reference points: punctuation cost, the other Nemotron 3.5 chunk size, a bigger Whisper
R --label extra --engines zipformer-en-int8,nemotron-3.5-560 --threads 2,4
R --label extra --engines whisper-base.en-vad --threads 4
# 3. short media-load run: 2x D25 opusenc pipelines on CPUs 0-1 while the engine runs
R --label media --engines zipformer-en-int8+punct,nemotron-en-560 --threads 2 --items gb1_60,two_cities --media-load --media-cpus 0,1
# 4. long-run MECHANISM check (10 min, not the 3 h Phase 1 run): one process, endpoints on, looped speech
R --label long10m --engines zipformer-en-int8+punct --threads 2 --items gb1_60,jfk,two_cities --long-hours 0.1667 --window-s 120
#    same, with the 20 s maximum-segment endpoint (rule 3) effectively off, to see what forced resets cost
R --label long10m-rule3-300 --engines zipformer-en-int8+punct --threads 2 --items gb1_60,jfk,two_cities --long-hours 0.1667 --window-s 120 --rule3 300

# 5. score every saved run with the current scoring code (adds display-stable lag to rows that predate it)
"$PY" -I "$HERE/harness/rescore.py" --corpus "$CORPUS" --out "$OUT/rescored.jsonl" "$OUT"/results-*.jsonl
"$PY" -I "$HERE/harness/summarize.py" "$OUT/rescored.jsonl" \
  --title "Baseline - dev host (i7-5820K), NOT target hardware, references NOT human-verified" > "$OUT/summary.md"
echo "$OUT/summary.md"

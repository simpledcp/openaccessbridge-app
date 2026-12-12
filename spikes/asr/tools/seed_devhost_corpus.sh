#!/usr/bin/env bash
# seed_devhost_corpus.sh SRC_AUDIO_DIR [SRC_AUDIO_DIR2]
# Builds the DEV-HOST smoke corpus in $ASR_SPIKE_CACHE/corpus-devhost from the
# clips the 2026-12-11 research run left behind, and DRAFTS (machine-made, NOT
# human-verified) reference timings for the speech clips. This corpus exists
# to prove the harness end to end; it is NOT the Phase 1 corpus (README.md
# "Phase 1 corpus" says what that must be).
#   speech   : gb1_60 (first 60 s of whisper.cpp's samples/gb1.ogg, a 2003
#              presidential address), jfk (whisper.cpp samples/jfk.wav, 11 s),
#              two_cities (Moonshine's test clip, 44 s audiobook reading)
#   nonspeech: silence30, roomtone30 (RMS 0.004), music30 (synthesised
#              equal-tempered tones), tones30 (1/3/5/7 kHz) - ALL SYNTHETIC
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CACHE="${ASR_SPIKE_CACHE:-$HOME/.cache/oab-asr-spike}"
C="$CACHE/corpus-devhost"; mkdir -p "$C/audio" "$C/refs"
clips="gb1_60 jfk two_cities silence30 roomtone30 music30 tones30"
for c in $clips; do
  src=""
  for d in "$@"; do [ -f "$d/$c.wav" ] && src="$d/$c.wav" && break; done
  [ -n "$src" ] || { echo "seed: $c.wav not found in $*" >&2; exit 1; }
  # normalise to what the harness feeds: 16 kHz mono S16LE (a no-op for clips already in that form)
  ffmpeg -nostdin -loglevel error -y -i "$src" -ac 1 -ar 16000 -sample_fmt s16 -map_metadata -1 -fflags +bitexact "$C/audio/$c.wav"
done
for c in gb1_60 jfk two_cities; do
  [ -f "$C/refs/$c.ref.json" ] && continue
  "$CACHE/venv/bin/python" -I "$HERE/tools/refs.py" draft "$C/audio/$c.wav" --out "$C/refs/$c.ref.json" --threads "${ASR_SPIKE_DRAFT_THREADS:-2}"
done
cat > "$C/corpus.json" <<'JSON'
{"schema": "oab-asr-corpus/1",
 "note": "DEV-HOST smoke corpus. References are machine drafts, NOT human-verified. Non-speech clips are synthetic. Not the Phase 1 corpus.",
 "items": [
  {"id": "gb1_60", "kind": "speech", "category": "speech-clean-address", "audio": "audio/gb1_60.wav", "ref": "refs/gb1_60.ref.json", "synthetic": false},
  {"id": "jfk", "kind": "speech", "category": "speech-clean-address", "audio": "audio/jfk.wav", "ref": "refs/jfk.ref.json", "synthetic": false},
  {"id": "two_cities", "kind": "speech", "category": "speech-audiobook (LibriVox-style; possible training-set overlap)", "audio": "audio/two_cities.wav", "ref": "refs/two_cities.ref.json", "synthetic": false},
  {"id": "silence30", "kind": "nonspeech", "category": "silence", "audio": "audio/silence30.wav", "synthetic": true},
  {"id": "roomtone30", "kind": "nonspeech", "category": "room tone (near-silent)", "audio": "audio/roomtone30.wav", "synthetic": true},
  {"id": "music30", "kind": "nonspeech", "category": "music (synthesised tones, no lyrics)", "audio": "audio/music30.wav", "synthetic": true},
  {"id": "tones30", "kind": "nonspeech", "category": "test tones", "audio": "audio/tones30.wav", "synthetic": true}
 ]}
JSON
echo "$C/corpus.json"

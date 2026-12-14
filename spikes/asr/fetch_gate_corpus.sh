#!/usr/bin/env bash
# fetch_gate_corpus.sh - build the GATE TEST corpus for D47's gate ("the gate
# holds back words only when nobody is speaking") in $ASR_SPIKE_CACHE/corpus-gate:
# real licensed music, songs, effects and crowd (non-speech / lyrics items) and
# SYNTHETIC mixes of the dev-host speech clips over instrumental beds at SMR
# clean, +20, +10, +5 and 0 dB. README.md "Gate test corpus" has the method.
#
#   ./fetch_gate_corpus.sh                 download (or seed), verify, decode, mix, check
#   ./fetch_gate_corpus.sh --seed DIR      reuse any download found under DIR (by name,
#                                          depth <= 4) whose sha256 matches the pin
#   ./fetch_gate_corpus.sh --check         only load the built corpus through run.py
#
# Needs: the venv (./fetch.sh), ffmpeg, curl, and the dev-host corpus
# (tools/seed_devhost_corpus.sh): its three speech clips and machine-draft
# references are pinned by sha256 in tools/mix_gate_corpus.py. Every download
# is pinned by sha256 there too (the single source list; `mix_gate_corpus.py
# sources` prints it); a mismatch installs nothing. Downloads go to
# $CACHE/downloads/gate/, decoded sources to $CACHE/corpus-gate/src/, the corpus
# to $CACHE/corpus-gate/{audio,refs,corpus.json,LICENCES.md}. Nothing is written
# inside the repo. Light work (ffmpeg decode, numpy mixing): still, never run it
# while a real-time stage is running.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CACHE="${ASR_SPIKE_CACHE:-$HOME/.cache/oab-asr-spike}"
PY="$CACHE/venv/bin/python"
TOOL="$HERE/tools/mix_gate_corpus.py"
DL="$CACHE/downloads/gate"
OUT="$CACHE/corpus-gate"
SEEDS=(); CHECK_ONLY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --seed) SEEDS+=("$2"); shift 2 ;;
    --check) CHECK_ONLY=1; shift ;;
    -h|--help) sed -n 2,23p "$0"; exit 0 ;;
    *) echo "fetch_gate_corpus.sh: unknown argument $1" >&2; exit 2 ;;
  esac
done
case "$CACHE" in "$HERE"/*|"$(cd "$HERE/../.." && pwd)"/*) echo "fetch_gate_corpus.sh: refusing a cache inside the repo ($CACHE)" >&2; exit 2 ;; esac
[ -x "$PY" ] || { echo "fetch_gate_corpus.sh: no venv at $CACHE/venv; run ./fetch.sh first" >&2; exit 1; }
log() { printf '[gate-corpus] %s\n' "$*" >&2; }
if [ $CHECK_ONLY -eq 1 ]; then exec "$PY" -I "$TOOL" check --corpus "$OUT/corpus.json"; fi
command -v ffmpeg >/dev/null || { echo "fetch_gate_corpus.sh: ffmpeg not found" >&2; exit 1; }
mkdir -p "$DL" "$OUT/src"

verify() { [ "$(sha256sum "$1" | cut -d' ' -f1)" = "$2" ]; }

fail=0
while IFS=$'\t' read -r id file url sha referer; do
  dst="$DL/$file"
  if ! { [ -f "$dst" ] && verify "$dst" "$sha"; }; then
    got=""
    for s in "${SEEDS[@]}"; do
      [ -d "$s" ] || continue
      while IFS= read -r cand; do
        if verify "$cand" "$sha"; then cp --reflink=auto "$cand" "$dst.part" && mv "$dst.part" "$dst"; got=1; log "$id: seeded from $cand"; break; fi
      done < <(find "$s" -maxdepth 4 -type f -name "$file" 2>/dev/null)
      [ -n "$got" ] && break
    done
    if [ -z "$got" ]; then
      log "$id: downloading $url"
      hdr=(-A "Mozilla/5.0 (OAB ASR spike gate corpus)")
      [ -n "$referer" ] && hdr+=(-e "$referer")   # ccMixter refuses downloads without its upload page as Referer
      curl -fsSL --retry 3 --retry-delay 2 "${hdr[@]}" -o "$dst.part" "$url" || { log "$id: download failed"; fail=1; continue; }
      if ! verify "$dst.part" "$sha"; then
        log "$id: SHA256 MISMATCH - got $(sha256sum "$dst.part" | cut -d' ' -f1), want $sha; kept as $dst.part, nothing installed"
        fail=1; continue
      fi
      mv "$dst.part" "$dst"
    fi
  fi
  # decode: first audio stream only (some files carry cover art), mono, 16 kHz, S16, no metadata
  wav="$OUT/src/$id.wav"; stamp="$OUT/src/.$id.sha256"
  if ! { [ -f "$wav" ] && [ -f "$stamp" ] && [ "$(cat "$stamp")" = "$sha" ]; }; then
    ffmpeg -nostdin -loglevel error -y -i "$dst" -map 0:a:0 -vn -ac 1 -ar 16000 -sample_fmt s16 \
      -map_metadata -1 -fflags +bitexact "$wav"
    echo "$sha" > "$stamp"
  fi
done < <("$PY" -I "$TOOL" sources)
[ $fail -eq 0 ] || { log "one or more downloads failed verification; nothing mixed"; exit 1; }

"$PY" -I "$TOOL" build --src "$OUT/src" --devhost "$CACHE/corpus-devhost" --out "$OUT"
log "corpus ready: $OUT/corpus.json (licences: $OUT/LICENCES.md)"

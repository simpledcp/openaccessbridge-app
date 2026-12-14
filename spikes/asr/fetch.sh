#!/usr/bin/env bash
# fetch.sh - put every pinned engine/model for the ASR spike into a cache
# OUTSIDE the repo, verify each by sha256, create the Python venv and build the
# whisper.cpp engine. Re-running is cheap: verified items are skipped.
#
#   ./fetch.sh                      default set (shortlist + baselines + draft aligner)
#   ./fetch.sh --all                also optional, measure-only and gate models
#   ./fetch.sh --gate               also the gate candidates (set "gate": audio
#                                   tagging and VAD models for tools/gate_scores.py)
#   ./fetch.sh --seed DIR [--seed DIR2 ...]
#                                   before downloading, look for each file (by
#                                   name, depth <= 4) under DIR and reuse it if
#                                   its sha256 matches the manifest
#   ./fetch.sh --skip-venv --skip-build --only ID[,ID]
#
# Cache: $ASR_SPIKE_CACHE (default ~/.cache/oab-asr-spike).
# Every file placed in the cache is a COPY (never a hard link to a seed), and
# after unpacking each item the sha256 of every model file is written to
# $CACHE/models/.ID.files.sha256; harness/run.py checks the files an engine
# loads against those lists at launch and refuses one that changed.
# Offline mirror: point --seed at a directory holding the archives listed in
# manifest.tsv and nothing is downloaded.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CACHE="${ASR_SPIKE_CACHE:-$HOME/.cache/oab-asr-spike}"
SEEDS=(); ALL=0; GATE=0; SKIP_VENV=0; SKIP_BUILD=0; ONLY=""
IFS=: read -r -a _envseeds <<< "${ASR_SPIKE_SEED:-}"; for s in "${_envseeds[@]}"; do [ -n "$s" ] && SEEDS+=("$s"); done
while [ $# -gt 0 ]; do
  case "$1" in
    --seed) SEEDS+=("$2"); shift 2 ;;
    --all) ALL=1; shift ;;
    --gate) GATE=1; shift ;;
    --skip-venv) SKIP_VENV=1; shift ;;
    --skip-build) SKIP_BUILD=1; shift ;;
    --only) ONLY="$2"; shift 2 ;;
    -h|--help) sed -n 2,20p "$0"; exit 0 ;;
    *) echo "fetch.sh: unknown argument $1" >&2; exit 2 ;;
  esac
done
case "$CACHE" in "$HERE"/*|"$(cd "$HERE/../.." && pwd)"/*) echo "fetch.sh: refusing a cache inside the repo ($CACHE)" >&2; exit 2 ;; esac
mkdir -p "$CACHE/downloads" "$CACHE/models" "$CACHE/src" "$CACHE/bin"
log() { printf '[fetch] %s\n' "$*" >&2; }

verify() { # file expected_sha -> 0 if match
  local got; got=$(sha256sum "$1" | cut -d' ' -f1); [ "$got" = "${2#local:}" ]
}

place() { # id kind url sha -> verified file in downloads/
  local id="$1" kind="$2" url="$3" sha="$4" name dst
  name="${url##*/}"; [ "$id" = "whisper.cpp-v1.9.6" ] && name="whisper.cpp-${name:0:12}.tar.gz"
  dst="$CACHE/downloads/$name"
  case "$kind" in file=*) dst="$CACHE/downloads/${kind#file=}" ;; esac   # seeds are still looked up by the URL's name
  if [ -f "$dst" ] && verify "$dst" "$sha"; then echo "$dst"; return; fi
  for s in "${SEEDS[@]}"; do
    [ -d "$s" ] || continue
    while IFS= read -r cand; do
      if verify "$cand" "$sha"; then
        rm -f "$dst"; cp --reflink=auto "$cand" "$dst.part" && mv "$dst.part" "$dst"
        log "$id: seeded from $cand (sha256 ok)"; echo "$dst"; return
      fi
    done < <(find "$s" -maxdepth 4 -type f -name "$name" 2>/dev/null)
  done
  log "$id: downloading $url"
  curl -fsSL --retry 3 --retry-delay 2 -o "$dst.part" "$url"
  if ! verify "$dst.part" "$sha"; then
    log "$id: SHA256 MISMATCH - got $(sha256sum "$dst.part" | cut -d' ' -f1), want ${sha#local:}; file kept as $dst.part, nothing installed"
    return 1
  fi
  mv "$dst.part" "$dst"; echo "$dst"
}

fail=0
while IFS=$'\t' read -r id set kind url sha bytes licence note; do
  [ -z "$id" ] || [ "${id:0:1}" = "#" ] && continue
  if [ -n "$ONLY" ]; then [[ ",$ONLY," == *",$id,"* ]] || continue
  elif [ "$set" != default ] && [ $ALL -eq 0 ] && { [ "$set" != gate ] || [ $GATE -eq 0 ]; }; then continue; fi
  stamp="$CACHE/models/.$id.ok"; flist="$CACHE/models/.$id.files.sha256"
  if [ -f "$stamp" ] && [ "$(cat "$stamp")" = "$sha" ] && { [ -f "$flist" ] || [ "$id" = whisper.cpp-v1.9.6 ]; }; then
    log "$id: already verified"; continue; fi
  f=$(place "$id" "$kind" "$url" "$sha") || { fail=1; continue; }
  case "$kind" in
    file|file=*) rm -f "$CACHE/models/${f##*/}"; cp --reflink=auto "$f" "$CACHE/models/${f##*/}"
          (cd "$CACHE/models" && sha256sum "${f##*/}") > "$flist" ;;
    archive)
      if [ "$id" = whisper.cpp-v1.9.6 ]; then rm -rf "$CACHE/src/whisper.cpp"; mkdir -p "$CACHE/src/whisper.cpp"
        tar xzf "$f" -C "$CACHE/src/whisper.cpp" --strip-components=1
      else
        top=$(set +o pipefail; tar tjf "$f" 2>/dev/null | head -5 | sed 's|^\./||' | grep -v '^$' | head -1 | cut -d/ -f1)
        case "$top" in ""|.|..|*" "*) log "$id: cannot tell the archive's top directory ($top)"; fail=1; continue ;; esac
        rm -rf "${CACHE:?}/models/${top:?}"   # a fresh unpack, so nothing edited in place survives
        tar xjf "$f" -C "$CACHE/models"
        (cd "$CACHE/models" && find "$top" -type f -print0 | sort -z | xargs -0 sha256sum) > "$flist"
      fi ;;
  esac
  echo "$sha" > "$stamp"; log "$id: ok ($licence)"
done < "$HERE/manifest.tsv"
[ $fail -eq 0 ] || { log "one or more items failed verification; see above"; exit 1; }

if [ $SKIP_VENV -eq 0 ]; then
  if [ ! -x "$CACHE/venv/bin/python" ]; then log "creating venv $CACHE/venv"; python3 -m venv "$CACHE/venv"; fi
  "$CACHE/venv/bin/python" -m pip install -q --disable-pip-version-check -r "$HERE/requirements.txt"
  "$CACHE/venv/bin/python" -m pip freeze > "$CACHE/venv/freeze.txt"
  log "venv ok: $(tr '\n' ' ' < "$CACHE/venv/freeze.txt")"
fi

if [ $SKIP_BUILD -eq 0 ] && [ -d "$CACHE/src/whisper.cpp" ]; then
  W="$CACHE/src/whisper.cpp"; B="$W/build"
  if [ ! -f "$B/bin/libwhisper.so" ]; then
    log "building whisper.cpp v1.9.6 (cmake, CPU only, GGML_NATIVE=ON: build ON the machine you measure)"
    cmake -S "$W" -B "$B" -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=ON -DWHISPER_BUILD_TESTS=OFF \
      -DWHISPER_BUILD_EXAMPLES=ON -DGGML_NATIVE=ON >"$CACHE/src/whisper-cmake.log" 2>&1
    cmake --build "$B" -j "${ASR_SPIKE_BUILD_JOBS:-4}" --target whisper whisper-cli >"$CACHE/src/whisper-build.log" 2>&1
  fi
  log "building engines/whisper_engine.cpp"
  g++ -O2 -std=c++17 -I"$W/include" -I"$W/ggml/include" "$HERE/engines/whisper_engine.cpp" \
    -L"$B/bin" -lwhisper -lggml -lggml-base -Wl,-rpath,"$B/bin" \
    -o "$CACHE/bin/whisper_engine"
  log "whisper engine ok: $CACHE/bin/whisper_engine"
fi
log "cache ready: $CACHE"

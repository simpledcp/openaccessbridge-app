"""Reference word-timing files for the ASR spike (schema oab-asr-ref/1).

A reference says, for one exact audio file, which words were spoken and when
each ENDED. Word lag is measured against those end times, so the reference is
the ruler: the harness refuses to score against one that a person has not
checked, unless told to, and then flags every result.

  draft   AUDIO.wav --out X.ref.json [--backend parakeet|whisper]
          Machine draft from an offline model (default: Parakeet-TDT 0.6B v3
          int8 via sherpa-onnx token timestamps; fallback: whisper.cpp -ml 1
          word segments, known to run early). Always human_verified=false.
  labels  X.ref.json --out X.labels.txt
          Export as an Audacity label track (start<TAB>end<TAB>word). In
          Audacity: File > Import > Audio (the WAV), File > Import > Labels
          (this file); fix words and drag each label's END to where the word
          audibly ends; File > Export > Export Labels.
  import  X.labels.txt AUDIO.wav --draft X.ref.json --out X.ref.json --verified-by "Name"
          Turn the corrected label track back into a reference, marked
          human_verified=true with the verifier's name, the date and the audio's
          sha256. --draft is the file the labels were exported from: its
          drafted_by is kept, its sha256 is recorded, and the edits the person
          made (words changed/added/removed, end times moved) are counted into
          the reference. An import with NO edits is refused, because it is far
          more likely that nobody opened the labels than that a machine draft
          was perfect; if a person did listen and found nothing to fix, say so
          with --no-edits-needed "what was checked". Only run this after a
          person has listened through all of it.
  check   X.ref.json [AUDIO.wav]
          Validate: schema, audio sha256 present (and matching AUDIO if given),
          times monotonic and inside the audio, and - for a reference marked
          human-verified - the import provenance (draft sha256, edit count).

Run with the spike venv: $ASR_SPIKE_CACHE/venv/bin/python -I tools/refs.py ...
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import wave

CACHE = os.environ.get("ASR_SPIKE_CACHE", os.path.expanduser("~/.cache/oab-asr-spike"))


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def read16(path):
    import numpy as np
    with wave.open(path) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            sys.exit(f"{path}: need 16 kHz mono S16 WAV")
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def cut_points(x, win_s=40.0, search_s=6.0):
    """Split long audio for the offline drafter at the quietest 100 ms inside
    the last search_s of each window (a draft, so a cut word is acceptable)."""
    import numpy as np
    sr, n, pts, start = 16000, len(x), [0], 0
    while n - start > win_s * sr:
        lo, hi = start + int((win_s - search_s) * sr), start + int(win_s * sr)
        f = int(0.1 * sr)
        e = [float(np.mean(x[i:i + f] ** 2)) for i in range(lo, hi - f, f // 2)]
        cut = lo + int(np.argmin(e)) * (f // 2) + f // 2
        pts.append(cut)
        start = cut
    pts.append(n)
    return pts


def draft_parakeet(audio, threads):
    import sherpa_onnx
    d = os.path.join(CACHE, "models", "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8")
    rec = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=f"{d}/encoder.int8.onnx", decoder=f"{d}/decoder.int8.onnx", joiner=f"{d}/joiner.int8.onnx",
        tokens=f"{d}/tokens.txt", model_type="nemo_transducer", num_threads=threads)
    x = read16(audio)
    pts = cut_points(x)
    words = []
    for a, b in zip(pts, pts[1:]):
        s = rec.create_stream()
        s.accept_waveform(16000, x[a:b])
        rec.decode_stream(s)
        r = s.result
        off = a / 16000.0
        for tok, ts, du in zip(r.tokens, r.timestamps, r.durations):
            st, en = off + ts, off + ts + du
            if tok.startswith(" ") or not words:
                words.append([tok.strip(), st, en])
            elif tok.strip() and not tok.strip()[0].isalnum() and tok.strip() not in ("'",):
                words[-1][0] += tok.strip()  # punctuation: attach, do not extend the end time
            else:
                words[-1][0] += tok
                words[-1][2] = en
    return [w for w in words if w[0]], "sherpa-onnx 2.0.4 offline Parakeet-TDT 0.6B v3 int8 token timestamps+durations (draft)"


def draft_whisper(audio, threads):
    w = os.path.join(CACHE, "src", "whisper.cpp", "build", "bin", "whisper-cli")
    m = os.path.join(CACHE, "models", "ggml-base.en.bin")
    with tempfile.TemporaryDirectory() as td:
        subprocess.run([w, "-m", m, "-f", audio, "-t", str(threads), "-l", "en", "-ml", "1", "-sow", "-oj",
                        "-of", f"{td}/o", "-np"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        j = json.load(open(f"{td}/o.json"))
    words = []
    for seg in j["transcription"]:
        t = seg["text"].strip()
        if not t:
            continue
        a, b = seg["offsets"]["from"] / 1000.0, seg["offsets"]["to"] / 1000.0
        if not any(c.isalnum() for c in t) and words:
            words[-1][0] += t
        else:
            words.append([t, a, b])
    return words, "whisper.cpp v1.9.6 base.en -ml 1 -sow word segments (draft; known to run early)"


def write_ref(path, audio, words, drafted_by, verified_by=None, notes="", extra=None):
    with wave.open(audio) as w:
        dur = w.getnframes() / w.getframerate()
    ref = {
        "schema": "oab-asr-ref/1",
        "audio_file": os.path.basename(audio), "audio_sha256": sha256(audio), "duration_s": round(dur, 3),
        "human_verified": verified_by is not None,
        "verified_by": verified_by,
        "verified_on": dt.date.today().isoformat() if verified_by else None,
        "drafted_by": drafted_by, "notes": notes,
    }
    ref.update(extra or {})
    ref["words"] = [[w, round(a, 3), round(b, 3)] for w, a, b in words]
    with open(path, "w") as f:
        json.dump(ref, f, indent=0, ensure_ascii=False)
    return ref


def verified(ref):
    """True only for a reference a person signed AND that came through
    `import` with its provenance: the draft it was corrected from, and either
    at least one edit or a stated reason why none was needed. Used by the
    harness for both its refusal and its REFERENCE_NOT_HUMAN_VERIFIED flag."""
    if ref.get("human_verified") is not True or not ref.get("verified_by"):
        return False
    if not ref.get("draft_sha256") or not isinstance(ref.get("edits"), dict):
        return False
    return sum(ref["edits"].get(k, 0) for k in ("words_changed", "words_added", "words_removed", "ends_moved")) > 0 \
        or bool(ref.get("no_edits_reason"))


def validate(ref, audio=None, audio_sha=None):
    """Errors (a list of strings) for one reference. Empty = usable."""
    errs = []
    if ref.get("schema") != "oab-asr-ref/1":
        errs.append("schema is not oab-asr-ref/1")
    if not ref.get("audio_sha256"):
        errs.append("no audio_sha256: the reference is not bound to any audio")
    elif audio:
        if ref["audio_sha256"] != (audio_sha or sha256(audio)):
            errs.append("audio sha256 does not match this reference")
    if not ref.get("words"):
        errs.append("no words")
    prev_end = -1.0
    for i, (w, a, b) in enumerate(ref.get("words", [])):
        if not (0 <= a <= b):
            errs.append(f"word {i}: start/end out of order ({a}, {b})")
        if b < prev_end - 0.05:
            errs.append(f"word {i}: ends before the previous word ({b} < {prev_end})")
        if ref.get("duration_s") and b > ref["duration_s"] + 0.05:
            errs.append(f"word {i}: ends after the audio ({b} > {ref['duration_s']})")
        prev_end = max(prev_end, b)
    if ref.get("human_verified") is True and not verified(ref):
        errs.append("marked human_verified but has no import provenance (verified_by, draft_sha256, and edits or "
                    "no_edits_reason); re-import it with tools/refs.py import --draft")
    return errs


def check(path, audio=None):
    ref = json.load(open(path))
    errs = validate(ref, audio)
    if verified(ref):
        e = ref["edits"]
        status = (f"HUMAN-VERIFIED by {ref.get('verified_by')} on {ref.get('verified_on')} "
                  f"(from draft {ref.get('draft_sha256', '')[:12]} by {ref.get('drafted_by')}; edits: "
                  f"{e.get('words_changed')} changed, {e.get('words_added')} added, {e.get('words_removed')} removed, "
                  f"{e.get('ends_moved')} end times moved"
                  + (f"; no edits because: {ref['no_edits_reason']}" if ref.get("no_edits_reason") else "") + ")")
    else:
        status = "NOT human-verified (draft: %s)" % ref.get("drafted_by")
    print(f"{path}: {len(ref.get('words', []))} words, {status}")
    for e in errs:
        print("  ERROR", e)
    return not errs


def count_edits(draft_words, new_words, end_tol=0.010):
    """What the person changed relative to the draft: word-level diff
    (difflib on lower-cased words) plus, for words left equal, how many end
    times moved by more than end_tol seconds."""
    import difflib
    a = [w[0].lower() for w in draft_words]
    b = [w[0].lower() for w in new_words]
    ed = {"words_changed": 0, "words_added": 0, "words_removed": 0, "ends_moved": 0, "draft_words": len(a), "words": len(b)}
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if op == "equal":
            ed["ends_moved"] += sum(1 for k in range(i2 - i1) if abs(draft_words[i1 + k][2] - new_words[j1 + k][2]) > end_tol)
        elif op == "replace":
            n = min(i2 - i1, j2 - j1)
            ed["words_changed"] += n
            ed["words_removed"] += (i2 - i1) - n
            ed["words_added"] += (j2 - j1) - n
        elif op == "delete":
            ed["words_removed"] += i2 - i1
        else:
            ed["words_added"] += j2 - j1
    return ed


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    d = sp.add_parser("draft"); d.add_argument("audio"); d.add_argument("--out", required=True)  # noqa: E702
    d.add_argument("--backend", choices=["parakeet", "whisper"], default="parakeet"); d.add_argument("--threads", type=int, default=2)  # noqa: E702
    lb = sp.add_parser("labels"); lb.add_argument("ref"); lb.add_argument("--out", required=True)  # noqa: E702
    im = sp.add_parser("import"); im.add_argument("labels"); im.add_argument("audio")  # noqa: E702
    im.add_argument("--out", required=True); im.add_argument("--verified-by", required=True); im.add_argument("--notes", default="")  # noqa: E702
    im.add_argument("--draft", required=True, help="the machine-draft .ref.json the labels were exported from")
    im.add_argument("--no-edits-needed", default="", metavar="WHAT_WAS_CHECKED",
                    help="accept an import identical to the draft; say what the person checked")
    ck = sp.add_parser("check"); ck.add_argument("ref"); ck.add_argument("audio", nargs="?")  # noqa: E702
    a = ap.parse_args()
    if a.cmd == "draft":
        words, by = (draft_parakeet if a.backend == "parakeet" else draft_whisper)(a.audio, a.threads)
        write_ref(a.out, a.audio, words, by, notes="machine draft - correct before use")
        print(f"{a.out}: {len(words)} words, NOT human-verified")
    elif a.cmd == "labels":
        ref = json.load(open(a.ref))
        with open(a.out, "w") as f:
            for w, s, e in ref["words"]:
                f.write(f"{s:.3f}\t{e:.3f}\t{w}\n")
        print(f"{a.out}: {len(ref['words'])} labels")
    elif a.cmd == "import":
        draft_sha = sha256(a.draft)
        draft = json.load(open(a.draft))  # read before --out is written: it is often the same path
        if draft.get("human_verified"):
            sys.exit(f"refs.py: --draft {a.draft} is already a human-verified reference; import against the machine draft")
        audio_sha = sha256(a.audio)
        if draft.get("audio_sha256") != audio_sha:
            sys.exit(f"refs.py: --draft {a.draft} was drafted from different audio than {a.audio}")
        words = []
        for line in open(a.labels):
            p = line.rstrip("\n").split("\t")
            if len(p) >= 3 and p[0][:1] not in ("\\", ""):
                words.append([p[2], float(p[0]), float(p[1])])
        words.sort(key=lambda w: w[1])
        edits = count_edits(draft["words"], words)
        n_edits = edits["words_changed"] + edits["words_added"] + edits["words_removed"] + edits["ends_moved"]
        if n_edits == 0 and not a.no_edits_needed:
            sys.exit(f"refs.py: REFUSING - {a.labels} is identical to the machine draft {a.draft} (no word changed, "
                     f"no end time moved). A draft that nobody opened must not become a reference. If a person "
                     f"listened through all of it and found nothing to fix, pass --no-edits-needed \"what was checked\".")
        extra = {"draft_sha256": draft_sha, "draft_audio_sha256": draft.get("audio_sha256"),
                 "labels_file": os.path.basename(a.labels), "labels_sha256": sha256(a.labels), "edits": edits}
        if a.no_edits_needed:
            extra["no_edits_reason"] = a.no_edits_needed
        write_ref(a.out, a.audio, words, draft.get("drafted_by"), verified_by=a.verified_by, notes=a.notes, extra=extra)
        print(f"{a.out}: edits against the draft: {edits}")
        sys.exit(0 if check(a.out, a.audio) else 1)
    else:
        sys.exit(0 if check(a.ref, a.audio) else 1)


if __name__ == "__main__":
    main()

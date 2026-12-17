"""Compare a recorded live transcript with the film's own closed-caption track.

  compare.py RECORDING.jsonl DCP_FOLDER | TRACK.mxf|.xml [TRACK ...]

A DCP folder is read through its CPL (closed captions, reel order, reel length);
loose track files are taken in the order given and placed one after another, so
only their order matters. RECORDING lines are {"t","e","seg","text"}: wall clock,
engine, segment, its full text.

What the captions are good for, and not: they are written to be read, so they
are edited, leave words out and add speaker names and sounds. The difference
from them is therefore an UPPER estimate of the engine's error, not its word
error rate against what was said. Speaker names, bracketed sounds and song lines
are left out of the count. Prints figures only; --show prints the worst lines.
"""
import argparse
import bisect
import difflib
import glob
import json
import os
import re
import statistics
import subprocess
import sys
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "harness"))
import metrics  # noqa: E402

CUES = os.path.expanduser("~/.cache/oab-asr-spike/bin/dcp-cues")
SAME_PLACE_S = 20     # a run of equal words this far from the common offset is a coincidence


def local(el):
    return el.tag.rsplit("}", 1)[-1]


def child(el, name):
    return next((c.text.strip() for c in el if local(c) == name and c.text), None)


def tracks_from_dcp(folder, cpl):
    """[(caption file or None, EntryPoint s, reel start s)] for one composition."""
    amap = next(iter(glob.glob(os.path.join(folder, "ASSETMAP*"))), None) or sys.exit(f"{folder}: no ASSETMAP")
    paths = {}
    for a in ET.parse(amap).iter():
        if local(a) == "Asset":
            p = next((e.text for e in a.iter() if local(e) == "Path"), None)
            paths[child(a, "Id").lower()] = os.path.join(folder, re.sub(r"^file:/*", "", p.strip()))
    found = []
    for p in sorted(x for x in paths.values() if x.lower().endswith(".xml") and os.path.exists(x)):
        root = ET.parse(p).getroot()
        if local(root) != "CompositionPlaylist":
            continue
        out, at, n = [], 0.0, 0
        for reel in (e for e in root.iter() if local(e) == "Reel"):
            length, cc = 0.0, None
            for el in reel.iter():
                if child(el, "Id") is None or child(el, "EditRate") is None:
                    continue
                num, den = (child(el, "EditRate").split() + ["1"])[:2]
                rate = float(num) / float(den)
                entry = int(child(el, "EntryPoint") or 0)
                dur = int(child(el, "Duration") or int(child(el, "IntrinsicDuration") or 0) - entry) / rate
                if local(el) in ("MainPicture", "MainStereoscopicPicture", "MainSound"):
                    length = max(length, dur)
                elif local(el) in ("MainClosedCaption", "ClosedCaption") and cc is None:
                    cc, n = (paths.get(child(el, "Id").lower()), entry / rate), n + 1
            out.append((cc and cc[0], cc[1] if cc else 0.0, at))
            at += length
        if n:
            found.append((child(root, "ContentTitleText") or p, out))
    if cpl:
        found = [f for f in found if cpl in f[0]]
    if len(found) != 1:
        sys.exit("need exactly one composition with closed captions; found: " + (", ".join(f[0] for f in found) or "none")
                 + (" (choose with --cpl TEXT)" if found else ""))
    return found[0][1]


def load_cues(args):
    if len(args.captions) == 1 and os.path.isdir(args.captions[0]):
        tracks = tracks_from_dcp(args.captions[0], args.cpl)
    else:
        tracks = [(p, 0.0, None) for p in args.captions]
    cues, end = [], 0.0
    for path, entry, at in tracks:
        if not path:
            continue
        at = end if at is None else at
        r = subprocess.run([CUES, path], capture_output=True, text=True)
        if r.returncode:
            sys.exit(r.stderr.strip())
        for c in json.loads(r.stdout)["cues"]:
            cues.append((at + c["start_ms"] / 1000 - entry, at + c["end_ms"] / 1000 - entry, c["text"]))
            end = max(end, cues[-1][1])
    return sorted(cues)


def caption_words(text, in_song):
    """(words, is this a song line) of one cue, without speaker names and sounds."""
    song = in_song or bool(re.search(r"[♪♫#]", text))
    t = re.sub(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}", " ", text.replace("\n", " \n "))
    t = re.sub(r"(^|\n)\s*[-–—>]*\s*[A-Z][A-Z0-9 .'#&-]{1,24}:", " ", t)
    return metrics.norm_words(t), song


def load_transcript(path):
    """engine -> [(word, when its final form appeared)]"""
    eng, run = {}, 0
    for line in open(path):
        d = json.loads(line)
        if d.get("gap"):
            run += 1                      # the test page restarted: its segment numbers start again
            continue
        segs = eng.setdefault(d["e"], {})
        ws = metrics.norm_words(d["text"])
        old = segs.get((run, d["seg"]), [])
        segs[(run, d["seg"])] = [old[i] if i < len(old) and old[i][0] == w else (w, d["t"]) for i, w in enumerate(ws)]
    return {e: [w for s in segs.values() for w in s] for e, segs in eng.items()}


def compare(cues, hyp, show):
    ref, at, cue_of, song = [], [], [], []
    for k, (a, b, text) in enumerate(cues):
        ws, s = caption_words(text, False)
        for i, w in enumerate(ws):
            ref.append(w)
            at.append(a + (b - a) * (i + 1) / len(ws))
            cue_of.append(k)
            song.append(s)
    hw = [w for w, _ in hyp]
    blocks = [m for m in difflib.SequenceMatcher(None, ref, hw, autojunk=False).get_matching_blocks() if m.size >= 4]
    if len(blocks) < 3:
        return print("  no common passage found: is this the right film and the right part of it?")
    offs = [hyp[m.b][1] - at[m.a] for m in blocks]
    mid = statistics.median(offs)
    blocks = [m for m, o in zip(blocks, offs) if abs(o - mid) < SAME_PLACE_S]
    # only the part of the film that was recorded: from the first common passage to the last
    r0, h0 = blocks[0].a, blocks[0].b
    r1, h1 = blocks[-1].a + blocks[-1].size, blocks[-1].b + blocks[-1].size
    ops, r, h = [], r0, h0
    for m in blocks:
        _, _, _, o = metrics.align_ops(ref[r:m.a], hw[h:m.b])
        ops += [(c, None if i is None else i + r, None if j is None else j + h) for c, i, j in o]
        ops += [("=", m.a + i, m.b + i) for i in range(m.size)]
        r, h = m.a + m.size, m.b + m.size
    n, count, good, total, extra_song, last = 0, {"=": 0, "s": 0, "d": 0, "i": 0}, {}, {}, 0, r0
    for c, i, j in ops:
        last = last if i is None else i
        if song[last]:
            extra_song += c == "i"
            continue
        count[c] += 1
        if i is not None:
            n += 1
            total[cue_of[i]] = total.get(cue_of[i], 0) + 1
            good[cue_of[i]] = good.get(cue_of[i], 0) + (c == "=")
    if not n:
        return print("  only song lines in the recorded part")
    full = sum(good[k] == total[k] for k in total)
    lost = sum(good[k] == 0 for k in total)
    diff = count["s"] + count["d"] + count["i"]
    print(f"  film time {at[r0] / 60:.1f} to {at[r1 - 1] / 60:.1f} min: {n} caption words in {len(total)} captions")
    print(f"  words that differ: {100 * diff / n:.1f}%  (different {count['s']}, missing {count['d']}, extra {count['i']})")
    print(f"  caption words found: {100 * count['='] / n:.1f}%;  captions complete {100 * full / len(total):.0f}%, "
          f"with nothing right {100 * lost / len(total):.0f}%")
    bins = {}
    for c, i, j in ops:
        if i is not None and not song[i]:
            b = bins.setdefault(int(at[i] // 300), [0, 0])
            b[0] += 1
            b[1] += c == "="
    print("  found, by 5 min: " + "  ".join(f"{5 * k}:{100 * g / t:.0f}%" for k, (t, g) in sorted(bins.items())))
    if show:
        starts = sorted((i, j) for c, i, j in ops if c == "=")
        keys = [i for i, _ in starts]
        for k in sorted(total, key=lambda k: good[k] / total[k] - total[k] / 1000)[:show]:
            idx = [i for i, q in enumerate(cue_of) if q == k and r0 <= i < r1]
            a = bisect.bisect_left(keys, idx[0]) - 1
            b = bisect.bisect_right(keys, idx[-1])
            lo = starts[a][1] + 1 if a >= 0 else h0
            hi = starts[b][1] if b < len(starts) else h1
            print(f"    {cues[k][0] / 60:6.2f}  caption: {cues[k][2]!r}\n            heard:   {' '.join(hw[lo:hi])!r}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recording")
    ap.add_argument("captions", nargs="+")
    ap.add_argument("--cpl", default="", help="part of the title of the composition to use")
    ap.add_argument("--show", type=int, default=0, metavar="N", help="also print the N worst captions beside what was heard")
    args = ap.parse_args()
    cues = load_cues(args)
    for e, hyp in load_transcript(args.recording).items():
        print(f"{e}: {len(hyp)} words written")
        compare(cues, hyp, args.show)


if __name__ == "__main__":
    main()

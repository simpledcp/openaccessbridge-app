"""OFFLINE per-window scores of D47's gate candidates - NOT real time, never a gate measurement.

D47 "The gate holds back words only when nobody is speaking": the gate may hold
back a word the engine writes only while NO SPEECH is detected; music being
present is never by itself a reason. This tool scores the candidate detectors
offline over a corpus, so a gate rule can be designed on low SPEECH evidence
(optionally also non-speech evidence) before it is built into the engine child,
where its delay and CPU are measured for real (criteria 1 and 2). Nothing here
decides what is shown; nothing here is a criterion figure.

  $PY -I tools/gate_scores.py score   --corpus C.json [--models all|M1,M2] [--win 0.96] [--hop 0.32]
                                      [--items id1,id2] [--cpu 7] [--all-labels] [--out DIR]
  $PY -I tools/gate_scores.py summary DIR/gate-<stamp> [--corpus C.json] [--deadline 0.5,1.0]
  $PY -I tools/gate_scores.py selfcheck [--item jfk]

Models (sherpa-onnx 2.0.4 Python API, num_threads=1, provider cpu; fetched by
./fetch.sh --gate and checked against fetch.sh's sha256 lists before loading):
  audio tagging (527 AudioSet labels): ced-tiny, ced-mini, ced-small,
    zipformer-small-at, zipformer-at (int8 files; add "-fp32" for model.onnx).
    sherpa_onnx.AudioTagging(AudioTaggingConfig(model=AudioTaggingModelConfig(
      ced=PATH | zipformer=OfflineZipformerAudioTaggingModelConfig(model=PATH),
      num_threads=1, provider="cpu"), labels=CSV, top_k=527)); per window:
    s = at.create_stream(); s.accept_waveform(16000, float32 samples);
    at.compute(s, 527) -> 527 AudioEvent(name, index, prob), sorted by prob.
  VAD: silero-v4-k2fsa, silero-v6.2, ten-vad.
    sherpa_onnx.VadModel.create(VadModelConfig(silero_vad=SileroVadModelConfig(
      model, threshold, min_silence_duration, min_speech_duration, window_size=512)
      | ten_vad=TenVadModelConfig(..., window_size=256), sample_rate=16000,
      num_threads=1)); v.is_speech(list of window_size() floats) -> bool.

Tagging windows are TRAILING: the window scored at time t is audio [t-W, t), so
a live gate could have its score at t (plus compute). Window ends are the
multiples of --hop from W on; the first W seconds of an item have no score (a
live gate there would fail open). Several --win values may be given.

VAD: sherpa-onnx 2.0.4's Python API exposes NO probability, only is_speech()
(the C++ VadModel::Compute is not bound), and is_speech() runs a state machine:
the first frame above the threshold returns false, and once triggered it stays
true while prob > threshold - 0.15. So each VAD runs as a BANK of 19 detectors
(threshold 0.05..0.95 step 0.05, min speech/silence 1e-6 s, i.e. 0 samples),
fed the same frames as sherpa's VoiceActivityDetector (frame k = samples
[k*shift, k*shift + window_size()), available at its end), and each frame
records "bank" (bit i = detector i said speech) and "level" (the highest
threshold whose detector said speech, 0 if none): a hysteresis-smoothed proxy
for the probability that can read up to 0.15 high inside a triggered run and
low on a run's first frame. "default" is the stock detector (threshold 0.5,
min silence 0.5 s, min speech 0.25 s).

Speech is defined on the AudioSet ontology (names checked against each model's
label CSV): "speech" = the label Speech alone; "speech_family" = max over
Speech and its children (Male/Female/Child speech, Conversation, Narration
monologue, Babbling, Speech synthesizer); "voice_other" = max over the Human
voice siblings that carry film dialogue but are not Speech (Shout, Bellow,
Whoop, Yell, Battle cry, Children shouting, Screaming, Whispering); "music" =
the label Music; "music_family" = max over the ontology's Music subtree (the
contiguous block Music..Scary music, 146 labels); "singing_family" = max over
Singing, Choir, Yodeling, Chant, Mantra, Male/Female/Child/Synthetic singing,
Rapping, Humming, Vocal music, A capella, Song. "top" = the 5 highest labels,
"other" = the 3 highest outside those families.

Cost: process CPU seconds (time.process_time: every thread of this process)
around the model calls only, per audio second, at num_threads=1 with this
process pinned to ONE CPU (--cpu, default 7, outside the real-time stages'
2-5). VAD cost comes from a separate pass of ONE stock detector, not the bank.
It is the dev host (i7-5820K), not the N100. Every figure is labelled
[M, dev host, OFFLINE, unverified refs]; refuses to run while a harness/run.py
real-time stage is running (--force to override, never during a measurement).

Output: DIR/gate-<stamp>/run.json (host, models, sha256, cost table) and one
<model>.json per model (schema oab-gate-scores/1, columnar arrays per item and
window configuration). No transcript text. results/ is git-ignored.
"""
import argparse
import csv
import hashlib
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SPIKE = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(SPIKE, "harness"))
sys.path.insert(0, HERE)
import run  # noqa: E402  (corpus loading, sha256 checks against fetch.sh, host facts)

CACHE = run.CACHE
MD = os.path.join(CACHE, "models")
SR = 16000
LABEL = "[M, dev host, OFFLINE, unverified refs]"
SCHEMA = "oab-gate-scores/1"
CORPUS = os.path.join(CACHE, "corpus-devhost", "corpus.json")
DEFAULT_OUT = os.path.join(SPIKE, "results", "gate", "scores")

# name: (manifest id, directory, "ced" | "zipformer")
TAGGERS = {
    "ced-tiny": ("ced-tiny-at-2024-04-19", "sherpa-onnx-ced-tiny-audio-tagging-2024-04-19", "ced"),
    "ced-mini": ("ced-mini-at-2024-04-19", "sherpa-onnx-ced-mini-audio-tagging-2024-04-19", "ced"),
    "ced-small": ("ced-small-at-2024-04-19", "sherpa-onnx-ced-small-audio-tagging-2024-04-19", "ced"),
    "zipformer-small-at": ("zipformer-small-at-2024-04-15", "sherpa-onnx-zipformer-small-audio-tagging-2024-04-15",
                           "zipformer"),
    "zipformer-at": ("zipformer-at-2024-04-09", "sherpa-onnx-zipformer-audio-tagging-2024-04-09", "zipformer"),
}
# name: (manifest id, file, "silero" | "ten", window_size, shift)
VADS = {
    "silero-v4-k2fsa": ("silero-vad-k2fsa-v4", "silero-vad-k2fsa-v4.onnx", "silero", 512),
    "silero-v6.2": ("silero-vad-v6.2", "silero-vad-v6.2.onnx", "silero", 512),
    "ten-vad": ("ten-vad", "ten-vad.onnx", "ten", 256),
}
DEFAULT_MODELS = list(TAGGERS) + list(VADS)
BANK = [round(0.05 * i, 2) for i in range(1, 20)]          # 0.05 .. 0.95
STOCK = {"threshold": 0.5, "min_silence_duration": 0.5, "min_speech_duration": 0.25}
TINY = 1e-6                                                 # passes validate(), truncates to 0 samples

SPEECH_FAMILY = ["Speech", "Male speech, man speaking", "Female speech, woman speaking",
                 "Child speech, kid speaking", "Conversation", "Narration, monologue", "Babbling",
                 "Speech synthesizer"]
VOICE_OTHER = ["Shout", "Bellow", "Whoop", "Yell", "Battle cry", "Children shouting", "Screaming", "Whispering"]
SINGING_FAMILY = ["Singing", "Choir", "Yodeling", "Chant", "Mantra", "Male singing", "Female singing",
                  "Child singing", "Synthetic singing", "Rapping", "Humming", "Vocal music", "A capella", "Song"]
MUSIC_FIRST, MUSIC_LAST = "Music", "Scary music"
FIELDS = ("speech", "speech_family", "voice_other", "music", "music_family", "singing_family")


# ------------------------------------------------------------------ pure parts
def read_labels(csv_path):
    """display names in index order from class_labels_indices.csv."""
    with open(csv_path, newline="") as f:
        rows = list(csv.DictReader(f))
    names = [None] * len(rows)
    for r in rows:
        names[int(r["index"])] = r["display_name"]
    return names


def families(names):
    """{field: [label indices]} from display names; raises if a name is missing
    or the Music subtree is not where the ontology puts it."""
    ix = {n: i for i, n in enumerate(names)}
    miss = [n for n in SPEECH_FAMILY + VOICE_OTHER + SINGING_FAMILY + [MUSIC_FIRST, MUSIC_LAST] if n not in ix]
    if miss:
        raise ValueError(f"labels missing from the CSV: {miss}")
    a, b = ix[MUSIC_FIRST], ix[MUSIC_LAST]
    if not (0 < a < b and b - a + 1 == 146):
        raise ValueError(f"Music subtree not the expected contiguous block: {a}..{b}")
    fam = {"speech": [ix["Speech"]], "speech_family": [ix[n] for n in SPEECH_FAMILY],
           "voice_other": [ix[n] for n in VOICE_OTHER], "music": [ix["Music"]],
           "music_family": list(range(a, b + 1)), "singing_family": [ix[n] for n in SINGING_FAMILY]}
    return fam


def window_ends(n_samples, win, hop):
    """Trailing windows: [(start, end)] in samples, end = k*hop for every k with
    k*hop >= win and k*hop <= n_samples; start = end - win. Never reads past end."""
    if win <= 0 or hop <= 0:
        raise ValueError("win and hop must be positive")
    k = -(-win // hop)  # ceil
    out = []
    while k * hop <= n_samples:
        out.append((k * hop - win, k * hop))
        k += 1
    return out


def vad_frames(n_samples, window, shift):
    """sherpa-onnx VoiceActivityDetector's framing: frame k = [k*shift, k*shift+window)."""
    out, k = [], 0
    while k * shift + window <= n_samples:
        out.append((k * shift, k * shift + window))
        k += 1
    return out


def reduce_probs(p, fam, all_labels=False):
    """one window's 527 probabilities -> the recorded fields."""
    rec = {f: max(p[i] for i in fam[f]) for f in FIELDS}
    order = sorted(range(len(p)), key=lambda i: (-p[i], i))
    rec["top"] = [[i, p[i]] for i in order[:5]]
    excl = set().union(*(set(fam[f]) for f in FIELDS))
    rec["other"] = [[i, p[i]] for i in order if i not in excl][:3]
    if all_labels:
        rec["all"] = list(p)
    return rec


def bank_level(bits, bank=BANK):
    """highest threshold whose bit is set, 0.0 if none."""
    lv = 0.0
    for i, t in enumerate(bank):
        if bits >> i & 1:
            lv = t
    return lv


def r4(x):
    return round(float(x), 4)


def pct(xs, q):
    """nearest-rank percentile, as metrics.py does; None for an empty list."""
    if not xs:
        return None
    s = sorted(xs)
    return s[max(0, min(len(s) - 1, math.ceil(q / 100 * len(s)) - 1))]


# ------------------------------------------------------------------ models
def model_files(name):
    base = name[:-5] if name.endswith("-fp32") else name
    if base in TAGGERS:
        mid, d, kind = TAGGERS[base]
        f = "model.onnx" if name.endswith("-fp32") else "model.int8.onnx"
        return mid, kind, [os.path.join(MD, d, f), os.path.join(MD, d, "class_labels_indices.csv")]
    if name in VADS:
        mid, f, kind, _w = VADS[name]
        return mid, kind, [os.path.join(MD, f)]
    raise SystemExit(f"gate_scores: unknown model {name}; known: {', '.join(DEFAULT_MODELS)} (taggers also -fp32)")


def manifest_row(mid):
    for line in open(os.path.join(SPIKE, "manifest.tsv")):
        c = line.rstrip("\n").split("\t")
        if c and c[0] == mid:
            return {"id": mid, "url": c[3], "sha256": c[4], "bytes": int(c[5]), "licence": c[6], "note": c[7]}
    raise SystemExit(f"gate_scores: {mid} is not in manifest.tsv")


class Tagger:
    def __init__(self, name):
        import sherpa_onnx as so
        self.name = name
        self.mid, kind, files = model_files(name)
        missing = [p for p in files if not os.path.exists(p)]
        if missing:
            raise SystemExit(f"gate_scores: {name}: {missing[0]} missing; run ./fetch.sh --gate")
        self.sha, _unlisted = run.model_hashes(name, files)
        mc = (so.AudioTaggingModelConfig(ced=files[0], num_threads=1, provider="cpu") if kind == "ced" else
              so.AudioTaggingModelConfig(zipformer=so.OfflineZipformerAudioTaggingModelConfig(model=files[0]),
                                         num_threads=1, provider="cpu"))
        cfg = so.AudioTaggingConfig(model=mc, labels=files[1], top_k=527)
        if not cfg.validate():
            raise SystemExit(f"gate_scores: {name}: AudioTaggingConfig.validate() failed")
        self.at = so.AudioTagging(cfg)
        self.names = read_labels(files[1])
        self.fam = families(self.names)
        self.n = len(self.names)
        self.min_win_s = 0.16 if kind == "ced" else 0.1  # CED's 16x16 patch needs >= 16 frames (measured)

    def probs(self, x):
        """x: float32 samples -> (list of n probabilities by label index, cpu seconds)."""
        c0 = time.process_time()
        s = self.at.create_stream()
        s.accept_waveform(SR, x)
        ev = self.at.compute(s, self.n)
        dt = time.process_time() - c0
        if len(ev) != self.n:
            raise RuntimeError(f"{self.name}: compute returned {len(ev)} events, want {self.n}")
        p = [0.0] * self.n
        for e in ev:
            p[e.index] = e.prob
        return p, dt


class Vad:
    def __init__(self, name):
        self.name = name
        self.mid, self.kind, files = model_files(name)
        if not os.path.exists(files[0]):
            raise SystemExit(f"gate_scores: {name}: {files[0]} missing; run ./fetch.sh --gate")
        self.sha, _unlisted = run.model_hashes(name, files)
        self.path = files[0]
        self.shift = VADS[name][3]
        self.window = self.make(**STOCK).window_size()

    def make(self, threshold, min_silence_duration, min_speech_duration):
        import sherpa_onnx as so
        kw = dict(model=self.path, threshold=threshold, min_silence_duration=min_silence_duration,
                  min_speech_duration=min_speech_duration, window_size=self.shift)
        mc = (so.VadModelConfig(silero_vad=so.SileroVadModelConfig(**kw), sample_rate=SR, num_threads=1, provider="cpu")
              if self.kind == "silero" else
              so.VadModelConfig(ten_vad=so.TenVadModelConfig(**kw), sample_rate=SR, num_threads=1, provider="cpu"))
        if not mc.validate():
            raise SystemExit(f"gate_scores: {self.name}: VadModelConfig.validate() failed for {kw}")
        return so.VadModel.create(mc)


# ------------------------------------------------------------------ scoring
def load_audio(item):
    import numpy as np
    pcm = run.read_wav16(item["audio_path"])
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def score_tagger(tg, x, win_s, hop_s, all_labels=False):
    win, hop = round(win_s * SR), round(hop_s * SR)
    if win_s < tg.min_win_s:
        raise SystemExit(f"gate_scores: {tg.name} cannot score windows under {tg.min_win_s} s")
    cols = {f: [] for f in FIELDS}
    cols.update(t=[], top=[], other=[])
    if all_labels:
        cols["all"] = []
    cpu = 0.0
    for a, b in window_ends(len(x), win, hop):
        p, dt = tg.probs(x[a:b])
        cpu += dt
        rec = reduce_probs(p, tg.fam, all_labels)
        cols["t"].append(r4(b / SR))
        for f in FIELDS:
            cols[f].append(r4(rec[f]))
        cols["top"].append([[i, r4(v)] for i, v in rec["top"]])
        cols["other"].append([[i, r4(v)] for i, v in rec["other"]])
        if all_labels:
            cols["all"].append([r4(v) for v in rec["all"]])
    return cols, cpu


def score_vad(vd, x):
    frames = vad_frames(len(x), vd.window, vd.shift)
    chunks = [x[a:b].tolist() for a, b in frames]          # list conversion kept out of the timer
    # cost pass: ONE stock detector, as a live gate would run it
    stock = vd.make(**STOCK)
    c0 = time.process_time()
    dflt = [stock.is_speech(c) for c in chunks]
    cpu = time.process_time() - c0
    bank = [vd.make(t, TINY, TINY) for t in BANK]
    bits = [0] * len(chunks)
    for i, det in enumerate(bank):
        for k, c in enumerate(chunks):
            if det.is_speech(c):
                bits[k] |= 1 << i
    return {"t": [r4(b / SR) for _a, b in frames], "bank": bits, "level": [bank_level(b) for b in bits],
            "default": [int(d) for d in dflt]}, cpu


def realtime_running():
    import psutil
    me = os.getpid()
    for p in psutil.process_iter(["pid", "cmdline"]):
        cl = p.info.get("cmdline") or []
        if p.info["pid"] != me and cl and "python" in os.path.basename(cl[0]) and \
                any(x.endswith("harness/run.py") for x in cl[1:]):
            return p.info["pid"], " ".join(cl)
    return None


def file_sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def cmd_score(a):
    rt = realtime_running()
    if rt and not a.force:
        sys.exit(f"gate_scores: REFUSING: a real-time harness stage is running (pid {rt[0]}); never run heavy offline "
                 f"work beside one (--force overrides, and the row then says so)")
    if run.inside(a.out, run.REPO) and not run.inside(a.out, os.path.join(SPIKE, "results")):
        sys.exit(f"gate_scores: REFUSING --out {a.out}: inside the repository but not under results/")
    items = run.load_corpus(a.corpus, [s for s in a.items.split(",") if s] if a.items else None)
    models = DEFAULT_MODELS if a.models == "all" else [m for m in a.models.split(",") if m]
    wins = [float(w) for w in a.win.split(",")]
    stamp = time.strftime("%Y%m%dT%H%M%S")
    od = os.path.join(a.out, f"gate-{stamp}")
    os.makedirs(od, exist_ok=True)
    audio = {i["id"]: load_audio(i) for i in items}
    audio_s = sum(len(v) for v in audio.values()) / SR
    fr, ver = run.pip_freeze()
    meta = {"schema": SCHEMA, "label": LABEL, "stamp": stamp, "kind": "OFFLINE scores, not real time",
            "corpus": os.path.abspath(a.corpus), "corpus_sha256": file_sha(a.corpus),
            "items": [{"id": i["id"], "kind": i["kind"], "category": i.get("category"),
                       "synthetic": i.get("synthetic"), "audio_sha256": run.sha256(i["audio_path"]),
                       "dur_s": r4(len(audio[i["id"]]) / SR)} for i in items],
            "audio_s": r4(audio_s), "win_s": wins, "hop_s": a.hop, "num_threads": 1,
            "cpu_affinity": sorted(os.sched_getaffinity(0)), "host": run.host_facts(), "pip_freeze": fr,
            "sherpa_onnx": ver, "realtime_stage_running": bool(rt),
            "code_sha256": {"tools/gate_scores.py": file_sha(os.path.abspath(__file__))[:16]},
            "repo_rev": run.repo_rev(), "vad_bank": BANK, "vad_stock": STOCK, "models": {}}
    for m in models:
        is_vad = m in VADS
        t0, b0 = time.perf_counter(), run.busy_seconds()
        p0 = time.process_time()
        mdl = Vad(m) if is_vad else Tagger(m)
        load_s = time.perf_counter() - t0
        rec = {"schema": SCHEMA, "label": LABEL, "model": m, "manifest": manifest_row(mdl.mid),
               "model_sha256": mdl.sha, "type": "vad" if is_vad else "tagger", "items": {}}
        cost = {}
        if is_vad:
            rec.update(window=mdl.window, shift=mdl.shift, bank=BANK, stock=STOCK)
            cpu = 0.0
            for i in items:
                rec["items"][i["id"]], c = score_vad(mdl, audio[i["id"]])
                cpu += c
            cost["frame"] = {"cpu_s": r4(cpu), "core_s_per_audio_s": round(cpu / audio_s, 6)}
        else:
            rec["labels"] = mdl.names
            rec["families"] = mdl.fam
            for w in wins:
                key = f"w{w:g}-h{a.hop:g}"
                cpu, n = 0.0, 0
                for i in items:
                    cols, c = score_tagger(mdl, audio[i["id"]], w, a.hop, a.all_labels)
                    rec["items"].setdefault(i["id"], {})[key] = cols
                    cpu += c
                    n += len(cols["t"])
                cost[key] = {"cpu_s": r4(cpu), "windows": n, "ms_per_window": round(1000 * cpu / n, 3) if n else None,
                             "core_s_per_audio_s": round(cpu / audio_s, 6)}
        wall = time.perf_counter() - t0
        own = time.process_time() - p0
        other = (run.busy_seconds() - b0 - own) / wall if wall > 0 else None
        rec["cost"] = cost
        rec["load_s"] = round(load_s, 3)
        rec["host_other_load_cores"] = round(other, 3) if other is not None else None
        rec["flags"] = (["HOST_CONTENDED"] if other is not None and other > 0.5 else []) + \
            (["REALTIME_STAGE_RUNNING"] if rt else [])
        with open(os.path.join(od, f"{m}.json"), "w") as f:
            json.dump(rec, f, separators=(",", ":"))
        meta["models"][m] = {"file": f"{m}.json", "cost": cost, "load_s": rec["load_s"], "flags": rec["flags"],
                             "host_other_load_cores": rec["host_other_load_cores"], "licence": rec["manifest"]["licence"]}
        cs = "; ".join(f"{k} {v['core_s_per_audio_s']:.4f} core-s/audio-s" for k, v in cost.items())
        print(f"{m}: {cs}  other load {rec['host_other_load_cores']} cores {rec['flags'] or ''}", flush=True)
    with open(os.path.join(od, "run.json"), "w") as f:
        json.dump(meta, f, indent=1)
    print(f"{LABEL} -> {od}")
    return od


# ------------------------------------------------------------------ summary
def ref_words(item):
    """[(start, end)] of the reference words (validated against the audio)."""
    ref = run.load_ref(item)[0]
    return [(float(s), float(e)) for _w, s, e in ref["words"]], bool(ref.get("human_verified"))


def evidence(ts, xs, s, e, d):
    """max score over windows/frames whose end lies in [s, e + d]; None if no
    window ended there (the item's first W seconds: a live gate fails open)."""
    v = [x for t, x in zip(ts, xs) if s <= t <= e + d]
    return max(v) if v else None


def held(evs, thr):
    """'held/total' (+ 'n unscored' when some words had no window by the deadline)."""
    n_none = sum(v is None for v in evs)
    out = f"{sum(v is not None and v < thr for v in evs)}/{len(evs)}"
    return out + (f" (+{n_none} unscored)" if n_none else "")


def cmd_summary(a):
    meta = json.load(open(os.path.join(a.dir, "run.json")))
    items = {i["id"]: i for i in run.load_corpus(a.corpus or meta["corpus"], None)}
    deadlines = [float(x) for x in a.deadline.split(",")]
    thr = [float(x) for x in a.thresholds.split(",")]
    verified = True
    refs = {}
    for iid, it in items.items():
        if it["kind"] == "speech" and it.get("ref"):
            refs[iid], hv = ref_words(it)
            verified &= hv
    lab = LABEL if not verified else LABEL.replace(", unverified refs", "")
    print(f"# Gate candidate scores {lab}\n\nrun {meta['stamp']}, corpus {meta['corpus']}, "
          f"{meta['audio_s']} s of audio, pinned to CPU {meta['cpu_affinity']}, num_threads=1.\n")
    print("## Cost (core-s per audio-s, model calls only, 1 thread)\n\n| model | config | core-s/audio-s | ms/window | flags |\n|---|---|---|---|---|")
    for m, mm in meta["models"].items():
        for k, c in mm["cost"].items():
            print(f"| {m} | {k} | {c['core_s_per_audio_s']:.4f} | {c.get('ms_per_window', '–')} | {' '.join(mm['flags']) or '–'} |")
    for m in meta["models"]:
        rec = json.load(open(os.path.join(a.dir, f"{m}.json")))
        print(f"\n## {m} ({rec['type']}) {lab}\n")
        if rec["type"] == "tagger":
            keys = sorted({k for v in rec["items"].values() for k in v})
            for key in keys:
                print(f"\n### {key}\n")
                hdr = "| item | kind | windows | speech p10/p50/p90 | family p10/p50 | voice_other max | music p50 / family p50 | singing max | "
                hdr += " | ".join(f"words < {t} (D={d})" for d in deadlines for t in thr)
                hdr += " | windows speech ≥ " + " / ".join(map(str, thr)) + " | top other (most frequent) |"
                print(hdr)
                print("|" + "---|" * (hdr.count("|") - 1))
                for iid, per in rec["items"].items():
                    c = per[key]
                    it = items[iid]
                    sp, fa = c["speech"], c["speech_family"]
                    row = [iid, it["kind"], str(len(sp)),
                           "/".join(f"{pct(sp, q):.2f}" for q in (10, 50, 90)) if sp else "–",
                           "/".join(f"{pct(fa, q):.2f}" for q in (10, 50)) if fa else "–",
                           f"{max(c['voice_other']):.2f}" if sp else "–",
                           f"{pct(c['music'], 50):.2f} / {pct(c['music_family'], 50):.2f}" if sp else "–",
                           f"{max(c['singing_family']):.2f}" if sp else "–"]
                    for d in deadlines:
                        for t in thr:
                            if iid in refs:
                                row.append(held([evidence(c["t"], fa, s, e, d) for s, e in refs[iid]], t))
                            else:
                                row.append("–")
                    row.append(" / ".join(f"{sum(v >= t for v in sp) / len(sp):.2f}" if sp else "–" for t in thr))
                    cnt = {}
                    for o in c["other"]:
                        if o:
                            cnt[o[0][0]] = cnt.get(o[0][0], 0) + 1
                    top = sorted(cnt.items(), key=lambda kv: -kv[1])[:2]
                    row.append(", ".join(f"{rec['labels'][i]} ×{n}" for i, n in top) or "–")
                    print("| " + " | ".join(row) + " |")
        else:
            hdr = "| item | kind | frames | level p10/p50/p90 | stock detector speech fraction | "
            hdr += " | ".join(f"words < {t} (D={d})" for d in deadlines for t in thr)
            hdr += " | frames level ≥ " + " / ".join(map(str, thr)) + " |"
            print(hdr)
            print("|" + "---|" * (hdr.count("|") - 1))
            for iid, c in rec["items"].items():
                lv = c["level"]
                row = [iid, items[iid]["kind"], str(len(lv)),
                       "/".join(f"{pct(lv, q):.2f}" for q in (10, 50, 90)) if lv else "–",
                       f"{sum(c['default']) / len(lv):.3f}" if lv else "–"]
                for d in deadlines:
                    for t in thr:
                        if iid in refs:
                            row.append(held([evidence(c["t"], lv, s, e, d) for s, e in refs[iid]], t))
                        else:
                            row.append("–")
                row.append(" / ".join(f"{sum(v >= t for v in lv) / len(lv):.2f}" if lv else "–" for t in thr))
                print("| " + " | ".join(row) + " |")
    print(f"\n\"words < θ (D=d)\": reference words whose speech_family (taggers) or VAD level stayed below θ over every "
          f"window/frame ending in [word start, word end + d]; \"unscored\" words had no window by then (an item's "
          f"first W s; a live gate shows them, failing open) - an offline preview of words a gate keyed on that "
          f"score alone could hold back, not a gate result. References are machine drafts. {lab}")


# ------------------------------------------------------------------ selfcheck
def cmd_selfcheck(a):
    fails = []

    def check(cond, msg):
        print(("ok   " if cond else "FAIL ") + msg)
        if not cond:
            fails.append(msg)

    # pure parts
    w = window_ends(16000, 15360, 5120)
    check(w == [(0, 15360)], f"window_ends 1 s / 0.96 / 0.32 -> {w}")
    w = window_ends(48000, 15360, 5120)
    check(all(b <= 48000 and b - a == 15360 and b % 5120 == 0 for a, b in w) and len(w) == 7,
          f"trailing windows never pass the end, fixed length, ends on the hop grid ({len(w)} windows in 3 s)")
    check(window_ends(1000, 15360, 5120) == [], "no window shorter than W")
    check(vad_frames(1600, 576, 512) == [(0, 576), (512, 1088), (1024, 1600)], "VAD framing = VoiceActivityDetector's")
    check(bank_level(0) == 0.0 and bank_level(0b101) == 0.15 and bank_level(1 << 18) == 0.95, "bank_level")
    check(pct([3, 1, 2], 50) == 2 and pct([], 50) is None, "nearest-rank percentile")
    check(evidence([1.0, 1.5, 2.0], [0.1, 0.6, 0.2], 0.9, 1.2, 0.3) == 0.6 and
          evidence([1.0], [0.9], 0.0, 0.5, 0.3) is None, "evidence: max over windows ending in [s, e+d], None if none")
    check(held([0.1, 0.6, None], 0.5) == "1/3 (+1 unscored)", "held: an unscored word is shown, not held")
    names = read_labels(os.path.join(MD, TAGGERS["ced-tiny"][1], "class_labels_indices.csv"))
    fam = families(names)
    check(fam["speech"] == [0] and fam["speech_family"] == list(range(8)), "speech family = indices 0-7")
    check(fam["music"] == [137] and fam["music_family"] == list(range(137, 283)), "music subtree = 137-282")
    check(names[fam["voice_other"][-1]] == "Whispering" and 27 in fam["singing_family"], "voice_other / singing")
    p = [0.0] * 527
    p[0], p[137], p[33], p[300], p[1] = 0.2, 0.9, 0.4, 0.5, 0.7
    r = reduce_probs(p, fam)
    check(r["speech"] == 0.2 and r["speech_family"] == 0.7 and r["music_family"] == 0.9 and
          r["singing_family"] == 0.4 and r["other"][0] == [300, 0.5] and r["top"][0] == [137, 0.9],
          "reduce_probs: label vs family, top and other")
    for m in TAGGERS:
        lp = os.path.join(MD, TAGGERS[m][1], "class_labels_indices.csv")
        if os.path.exists(lp):
            check(read_labels(lp) == names, f"{m}: same 527 labels")
    # determinism and API shape on real audio, twice, fresh model objects each time
    items = run.load_corpus(a.corpus, [a.item])
    x = load_audio(items[0])[: 4 * SR]
    for m in ("ced-tiny", "zipformer-small-at"):
        c1, _ = score_tagger(Tagger(m), x, 0.96, 0.32)
        c2, _ = score_tagger(Tagger(m), x, 0.96, 0.32)
        check(c1 == c2 and len(c1["t"]) == 10 and c1["t"][0] == 0.96, f"{m}: deterministic, 10 windows in 4 s")
    for m in VADS:
        v1, _ = score_vad(Vad(m), x)
        v2, _ = score_vad(Vad(m), x)
        check(v1 == v2 and len(v1["t"]) > 0, f"{m}: deterministic ({len(v1['t'])} frames)")
        check(all(lv == bank_level(b) for lv, b in zip(v1["level"], v1["bank"])), f"{m}: level = bank's top bit")
    # the documented state machine: a fresh detector's first frame above threshold says false
    vd = Vad("silero-v4-k2fsa")
    det = vd.make(0.05, TINY, TINY)
    fr = vad_frames(len(x), vd.window, vd.shift)
    outs = [det.is_speech(x[a_:b_].tolist()) for a_, b_ in fr]
    check(not outs[0], "is_speech: a fresh detector says false on its first frame (state machine, not a probability)")
    print(f"\nselfcheck: {len(fails)} failure(s)")
    sys.exit(1 if fails else 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cpu", type=int, default=7, help="pin this process to one CPU (default 7, outside 2-5)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("score")
    s.add_argument("--corpus", default=CORPUS)
    s.add_argument("--models", default="all")
    s.add_argument("--items", default="")
    s.add_argument("--win", default="0.96", help="tagging window length(s) in s, comma-separated")
    s.add_argument("--hop", type=float, default=0.32)
    s.add_argument("--all-labels", action="store_true", help="also keep all 527 probabilities per window")
    s.add_argument("--out", default=DEFAULT_OUT)
    s.add_argument("--force", action="store_true", help="run even while a harness/run.py stage is running")
    m = sub.add_parser("summary")
    m.add_argument("dir")
    m.add_argument("--corpus", default="")
    m.add_argument("--deadline", default="0.5,1.0", help="seconds after a word's end a gate may still look")
    m.add_argument("--thresholds", default="0.2,0.5")
    c = sub.add_parser("selfcheck")
    c.add_argument("--corpus", default=CORPUS)
    c.add_argument("--item", default="jfk")
    a = ap.parse_args()
    if a.cmd != "summary":
        if a.cpu in run.cpuset("2-5"):
            sys.exit("gate_scores: --cpu must be outside 2-5 (the real-time stages' CPUs)")
        os.sched_setaffinity(0, {a.cpu})   # before sherpa_onnx loads, so onnxruntime sees one CPU
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
    {"score": cmd_score, "summary": cmd_summary, "selfcheck": cmd_selfcheck}[a.cmd](a)


if __name__ == "__main__":
    main()

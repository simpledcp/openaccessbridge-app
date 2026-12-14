"""Live evidence for the gate (engines/event_gate.py): the detectors, run on the
audio as it is fed. Used INSIDE the engine child (so its CPU and delay land in
criteria 1 and 2) and by tools/gate_replay.py verify (to recompute a run's
evidence exactly). It computes the same numbers tools/gate_scores.py writes
offline, by the same sherpa-onnx calls on the same sample ranges:

  VAD (Silero v6.2): one detector, threshold SV, min speech/silence 1e-6 s,
    fed frames [k*512, k*512 + window_size()) (576 samples: 512 + 64 context),
    each available at its end; unit sp = is_speech() as 1/0. This is the bit
    tools/gate_scores.py's bank records for threshold SV.
  Tagger (Zipformer small AT / CED tiny, 527 AudioSet labels): trailing windows
    [k*HOP - W, k*HOP) for every k*HOP >= W, each scored on its own fresh stream;
    unit sp = max(speech_family, voice_other[, singing_family when SING=1]),
    ns = max(Music subtree, best label outside the speech/voice/music/singing
    families), each rounded to 1e-4 as tools/gate_scores.py rounds them.

sherpa_onnx is imported lazily, so harness/run.py can read the model table
without loading it.
"""
import csv
import os
import time

SR = 16000
TINY = 1e-6

# name: dict(type, arch, path relative to $CACHE/models, manifest id, licence)
MODELS = {
    "silero-v6.2": {"type": "vad", "arch": "silero", "files": ["silero-vad-v6.2.onnx"], "shift": 512,
                    "manifest": "silero-vad-v6.2",
                    "licence": "MIT (snakers4/silero-vad LICENSE at tag v6.2)"},
    "zipformer-small-at": {"type": "tag", "arch": "zipformer",
                           "files": ["sherpa-onnx-zipformer-small-audio-tagging-2024-04-15/model.int8.onnx",
                                     "sherpa-onnx-zipformer-small-audio-tagging-2024-04-15/class_labels_indices.csv"],
                           "manifest": "zipformer-small-at-2024-04-15",
                           "licence": "Apache-2.0 (parent HF card marcoyang/icefall-audio-tagging-audioset-zipformer-2024-03-12; "
                                      "sherpa card has no licence tag); trained on AudioSet (YouTube audio, unlicensed) [U]"},
    "ced-tiny": {"type": "tag", "arch": "ced",
                 "files": ["sherpa-onnx-ced-tiny-audio-tagging-2024-04-19/model.int8.onnx",
                           "sherpa-onnx-ced-tiny-audio-tagging-2024-04-19/class_labels_indices.csv"],
                 "manifest": "ced-tiny-at-2024-04-19",
                 "licence": "weights Apache-2.0 (HF mispeech/ced-tiny); export code RicherMans/CED GPL-3.0, reach [U]; "
                            "trained on AudioSet [U]"},
}

# AudioSet ontology families, by display name (the same lists as tools/gate_scores.py;
# harness/test_gate.py checks the indices agree)
SPEECH_FAMILY = ["Speech", "Male speech, man speaking", "Female speech, woman speaking",
                 "Child speech, kid speaking", "Conversation", "Narration, monologue", "Babbling",
                 "Speech synthesizer"]
VOICE_OTHER = ["Shout", "Bellow", "Whoop", "Yell", "Battle cry", "Children shouting", "Screaming", "Whispering"]
SINGING_FAMILY = ["Singing", "Choir", "Yodeling", "Chant", "Mantra", "Male singing", "Female singing",
                  "Child singing", "Synthetic singing", "Rapping", "Humming", "Vocal music", "A capella", "Song"]
MUSIC_FIRST, MUSIC_LAST = "Music", "Scary music"


def r4(x):
    return round(float(x), 4)


def model_paths(name, models_dir):
    if name not in MODELS:
        raise ValueError(f"unknown gate model {name} (known: {', '.join(MODELS)})")
    return [os.path.join(models_dir, f) for f in MODELS[name]["files"]]


def read_labels(csv_path):
    with open(csv_path, newline="") as f:
        rows = list(csv.DictReader(f))
    names = [None] * len(rows)
    for r in rows:
        names[int(r["index"])] = r["display_name"]
    return names


def families(names):
    ix = {n: i for i, n in enumerate(names)}
    miss = [n for n in SPEECH_FAMILY + VOICE_OTHER + SINGING_FAMILY + [MUSIC_FIRST, MUSIC_LAST] if n not in ix]
    if miss:
        raise ValueError(f"labels missing from the CSV: {miss}")
    a, b = ix[MUSIC_FIRST], ix[MUSIC_LAST]
    if not (0 < a < b and b - a + 1 == 146):
        raise ValueError(f"Music subtree not the expected contiguous block: {a}..{b}")
    return {"speech_family": [ix[n] for n in SPEECH_FAMILY], "voice_other": [ix[n] for n in VOICE_OTHER],
            "singing_family": [ix[n] for n in SINGING_FAMILY], "music_family": list(range(a, b + 1))}


def reduce_tag(p, fam, sing):
    """527 probabilities -> (sp, ns) as the gate reads them (each field r4 first,
    as tools/gate_scores.py records them; max of rounded = rounded max)."""
    sf = r4(max(p[i] for i in fam["speech_family"]))
    vo = r4(max(p[i] for i in fam["voice_other"]))
    sg = r4(max(p[i] for i in fam["singing_family"]))
    sp = max(sf, vo, sg) if sing else max(sf, vo)
    excl = fam["_excl"]
    other = r4(max(p[i] for i in range(len(p)) if i not in excl))
    ns = max(r4(max(p[i] for i in fam["music_family"])), other)
    return sp, ns


def from_scores(cols, sing):
    """The same (sp, ns) from one tools/gate_scores.py tagger window record
    (columnar fields at one index), for the replay."""
    sp = max(cols["speech_family"], cols["voice_other"], cols["singing_family"]) if sing else \
        max(cols["speech_family"], cols["voice_other"])
    ns = max(cols["music_family"], cols["other"][0][1] if cols["other"] else 0.0)
    return sp, ns


class _Buf:
    """The fed audio as float32, trimmed behind the oldest sample still needed."""

    def __init__(self):
        import numpy as np
        self.np = np
        self.x = np.zeros(0, dtype=np.float32)
        self.off = 0          # sample index of x[0]

    def push(self, x):
        self.x = self.np.concatenate([self.x, x])

    @property
    def total(self):
        return self.off + len(self.x)

    def get(self, a, b):
        return self.x[a - self.off:b - self.off]

    def trim(self, keep_from):
        k = keep_from - self.off
        if k > 0:
            self.x = self.x[k:]
            self.off = keep_from


class VadSource:
    def __init__(self, path, threshold, threads=1, shift=512):
        import sherpa_onnx as so
        cfg = so.VadModelConfig(silero_vad=so.SileroVadModelConfig(
            model=path, threshold=threshold, min_silence_duration=TINY, min_speech_duration=TINY, window_size=shift),
            sample_rate=SR, num_threads=threads, provider="cpu")
        if not cfg.validate():
            raise SystemExit(f"gate_scorer: VadModelConfig.validate() failed for {path}")
        self.v = so.VadModel.create(cfg)
        self.win, self.shift = self.v.window_size(), shift
        self.k = 0
        self.n = 0

    def feed(self, buf):
        out = []
        while self.k * self.shift + self.win <= buf.total:
            a = self.k * self.shift
            b = a + self.win
            out.append(("vad", a, b, 1 if self.v.is_speech(buf.get(a, b).tolist()) else 0, None))
            self.k += 1
            self.n += 1
        return out

    def need_from(self):
        return self.k * self.shift


class TagSource:
    def __init__(self, arch, model, labels, win_s, hop_s, sing, threads=1):
        import sherpa_onnx as so
        mc = (so.AudioTaggingModelConfig(ced=model, num_threads=threads, provider="cpu") if arch == "ced" else
              so.AudioTaggingModelConfig(zipformer=so.OfflineZipformerAudioTaggingModelConfig(model=model),
                                         num_threads=threads, provider="cpu"))
        cfg = so.AudioTaggingConfig(model=mc, labels=labels, top_k=527)
        if not cfg.validate():
            raise SystemExit(f"gate_scorer: AudioTaggingConfig.validate() failed for {model}")
        self.at = so.AudioTagging(cfg)
        self.names = read_labels(labels)
        self.fam = families(self.names)
        self.fam["_excl"] = set().union(*(set(v) for v in self.fam.values()))
        self.n_labels = len(self.names)
        self.win, self.hop = int(round(win_s * SR)), int(round(hop_s * SR))
        self.k = -(-self.win // self.hop)
        self.sing = bool(sing)
        self.n = 0

    def probs(self, x):
        s = self.at.create_stream()
        s.accept_waveform(SR, x)
        ev = self.at.compute(s, self.n_labels)
        p = [0.0] * self.n_labels
        for e in ev:
            p[e.index] = e.prob
        return p

    def feed(self, buf):
        out = []
        while self.k * self.hop <= buf.total:
            b = self.k * self.hop
            a = b - self.win
            sp, ns = reduce_tag(self.probs(buf.get(a, b)), self.fam, self.sing)
            out.append(("tag", a, b, sp, ns))
            self.k += 1
            self.n += 1
        return out

    def need_from(self):
        return self.k * self.hop - self.win


class Scorer:
    """All the sources a gate kind needs; feed(x) takes each block of float32
    samples and returns the units that became available, timing itself."""

    def __init__(self, kind, params, vad_path=None, tagger=None, labels=None, threads=1):
        import event_gate
        self.sources = []
        if "vad" in event_gate.SOURCES[kind]:
            if not vad_path:
                raise SystemExit("gate_scorer: this gate kind needs --gate-vad")
            self.vad = VadSource(vad_path, params["SV"])
            self.sources.append(self.vad)
        if "tag" in event_gate.SOURCES[kind]:
            if not tagger or not labels:
                raise SystemExit("gate_scorer: this gate kind needs --gate-tagger ARCH:PATH and --gate-labels")
            arch, _, path = tagger.partition(":")
            if arch not in ("ced", "zipformer"):
                raise SystemExit("gate_scorer: --gate-tagger must be ced:PATH or zipformer:PATH")
            self.tag = TagSource(arch, path, labels, params["W"], params["HOP"], params["SING"], threads)
            self.sources.append(self.tag)
        self.buf = _Buf()
        self.s = 0.0        # wall time in feed()
        self.cpu_s = 0.0    # this thread's CPU time in feed() (thread_time)

    def feed(self, x):
        t0, c0 = time.perf_counter(), time.thread_time()
        self.buf.push(x)
        out = []
        for src in self.sources:
            out += src.feed(self.buf)
        self.buf.trim(min(src.need_from() for src in self.sources))
        self.s += time.perf_counter() - t0
        self.cpu_s += time.thread_time() - c0
        return out

    def counts(self):
        return {"vad_frames": getattr(getattr(self, "vad", None), "n", 0),
                "tag_windows": getattr(getattr(self, "tag", None), "n", 0)}

    def sources_for_gate(self, kind, params):
        """event_gate Source objects matching this scorer's framing."""
        import event_gate
        vw = self.vad.win if hasattr(self, "vad") else 576
        vh = self.vad.shift if hasattr(self, "vad") else 512
        return event_gate.make_sources(kind, params, vw, vh)

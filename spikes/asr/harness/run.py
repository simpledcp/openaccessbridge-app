"""ASR spike harness: measures every engine the SAME way.

  python harness/run.py --corpus C.json --engines E1,E2 --threads 2,4 [--media-load]
                        [--cpus 2-5] [--allow-unverified-refs] [--out results/]
  python harness/run.py --corpus C.json --engines E --threads 2 --long-hours 3 --items id1,id2

Method (README.md "Protocol" has the reasoning):
  * Each (engine, threads, item) runs in a FRESH engine child process.
  * After the child reports ready, the harness writes the item's 16 kHz mono
    S16LE audio to the child's stdin in 10 ms blocks, each block written at the
    wall-clock moment its last sample would have been captured (absolute
    schedule, no drift), followed by --tail-s of real-time-paced silence (a
    live feed does not stop when the dialogue does).
  * Every line the child prints is stamped with the harness's monotonic clock on
    arrival. Word lag = that stamp (when the word reached its final displayed
    form) - the word's end time in the reference. Compute, queueing and pipe
    backlog are therefore INCLUDED; nothing is added afterwards.
  * CPU is the child's own user+sys time (all threads and children) from
    ready to PROCESS EXIT (wait4 rusage minus the /proc reading at ready), so
    work an engine does on a backlog after end of input is counted; peak RSS
    from wait4(). The time from end of input to the last emission is recorded
    and flagged BACKLOG_AT_EOF when large.
  * Nothing is scored against a reference that is not bound to its audio by
    sha256 and valid (tools/refs.py validate); speech is refused against a
    reference that is not human-verified unless --allow-unverified-refs.
"""
import argparse
import datetime as dt
import fcntl
import hashlib
import ipaddress
import json
import os
import platform
import shlex
import socket
import subprocess
import sys
import threading
import time
import uuid
import wave

import psutil

HERE = os.path.dirname(os.path.abspath(__file__))
SPIKE = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(SPIKE, "tools"))
sys.path.insert(0, os.path.join(SPIKE, "engines"))
import event_gate  # noqa: E402  (pure: gate parameter parsing)
import gate_scorer  # noqa: E402  (its model table only; sherpa_onnx is not imported)
import metrics  # noqa: E402
import punct_policy  # noqa: E402  (pure: parameter parsing and each mode's revises declaration)
import refs as refs_tool  # noqa: E402

CACHE = os.environ.get("ASR_SPIKE_CACHE", os.path.expanduser("~/.cache/oab-asr-spike"))
BLOCK_MS = 10
# sherpa endpoint rules 1-3 (s), the --rule1/2/3 defaults; harness/judge.py's template
# writes these into a declared configuration, so a change here shows as a mismatch there
ENDPOINT_RULES_S = (2.4, 1.2, 20.0)
BLOCK_BYTES = 16000 * BLOCK_MS // 1000 * 2

ZIP = "sherpa-onnx-streaming-zipformer-en-2023-06-26"
ZB = "epoch-99-avg-1-chunk-16-left-128"
PUNCT = "sherpa-onnx-online-punct-en-2024-08-06"


def _tr(d, enc, dec, joi):
    return {"type": "sherpa", "dir": d, "encoder": enc, "decoder": dec, "joiner": joi}


_I8 = ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx")
ENGINES = {
    # shortlist
    "zipformer-en-int8+punct": dict(_tr(ZIP, f"encoder-{ZB}.int8.onnx", f"decoder-{ZB}.onnx", f"joiner-{ZB}.int8.onnx"),
                                    punct=PUNCT, role="shortlist", licence="Apache-2.0 per model cards (+ punct Apache-2.0 per HF card); not reviewed"),
    "nemotron-en-560": dict(_tr("sherpa-onnx-nemotron-speech-streaming-en-0.6b-560ms-int8-2026-04-25", *_I8),
                            role="shortlist", licence="NVIDIA Open Model License"),
    # the same family with no reset at a pause (sherpa_engine.py --soft-endpoint): see README.md "Live test"
    "nemotron-en-560-soft": dict(_tr("sherpa-onnx-nemotron-speech-streaming-en-0.6b-560ms-int8-2026-04-25", *_I8), soft_endpoint=600,
                                 role="live-test candidate", licence="NVIDIA Open Model License"),
    "nemotron-en-1120-soft": dict(_tr("sherpa-onnx-nemotron-speech-streaming-en-0.6b-1120ms-int8-2026-04-25", *_I8), soft_endpoint=600,
                                  role="live-test candidate", licence="NVIDIA Open Model License"),
    "nemotron-3.5-160": dict(_tr("sherpa-onnx-nemotron-3.5-asr-streaming-0.6b-160ms-int8-2026-06-11", *_I8),
                             role="shortlist", licence="OpenMDW-1.1"),
    # reference points
    "zipformer-en-int8": dict(_tr(ZIP, f"encoder-{ZB}.int8.onnx", f"decoder-{ZB}.onnx", f"joiner-{ZB}.int8.onnx"),
                              role="comparison (no punctuation: fails the punctuation/casing requirement)", licence="Apache-2.0 per model card; not reviewed"),
    "whisper-tiny.en-vad": {"type": "whisper", "model": "ggml-tiny.en.bin", "vad": "ggml-silero-v6.2.0.bin",
                            "chunk_s": 2.0, "role": "baseline", "licence": "MIT (model-card licence tags disagree, [U])"},
    "whisper-base.en-vad": {"type": "whisper", "model": "ggml-base.en.bin", "vad": "ggml-silero-v6.2.0.bin",
                            "chunk_s": 2.0, "role": "baseline", "licence": "MIT (model-card licence tags disagree, [U])"},
    # optional / measure-only (./fetch.sh --all)
    "nemotron-3.5-560": dict(_tr("sherpa-onnx-nemotron-3.5-asr-streaming-0.6b-560ms-int8-2026-06-11", *_I8),
                             role="optional", licence="OpenMDW-1.1"),
    "kroko-en": dict(_tr("sherpa-onnx-streaming-zipformer-en-kroko-2025-08-06", "encoder.onnx", "decoder.onnx", "joiner.onnx"),
                     role="measure-only (CC-BY-SA community licence)", licence="CC-BY-SA"),
    "nemo-fc-480": dict(_tr("sherpa-onnx-nemo-streaming-fast-conformer-transducer-en-480ms-int8", *_I8),
                        role="measure-only (NGC Terms of Use, licence-blocked)", licence="NGC Terms of Use"),
}

# Punctuation freeze-policy configurations (D47 "punctuation commit policy"), as
# engines with a FIXED --punct-mode/--punct-opts, so baseline-style runs take
# them by name. The plain zipformer-en-int8+punct takes --punct-mode/--punct-opts
# from the command line instead (default: every, the baseline control).
FREEZE_PRESETS = {
    "zipformer-en-int8+punct-fa-m1l8": ("freeze-append", "M=1,L=8,H=0.8"),       # C1 (design 2)
    "zipformer-en-int8+punct-fa-m0l12": ("freeze-append", "M=0,L=12,H=0.8"),     # C2 (design 3)
    "zipformer-en-int8+punct-fa-m1l12": ("freeze-append", "M=1,L=12,H=0.8"),     # C3 (graft)
    "zipformer-en-int8+punct-fa-m1l12h096": ("freeze-append", "M=1,L=12,H=0.96"),  # C4 default slot
    "zipformer-en-int8+punct-ft-m0l12": ("freeze-tail", "M=0,L=12,H=0.8"),       # C5
    "zipformer-en-int8+punct-fp-k2": ("freeze-prov", "K=2,Tcap=0.7,Wn=whole"),   # C6 (design 1)
    "zipformer-en-int8+punct-fp-k3": ("freeze-prov", "K=3,Tcap=0.7,Wn=whole"),   # C7
    # Adopted by the owner 2026-12-11 ("adopt freeze append") for the Phase 1 N100 run
    # (D47); run after the decision rule, so measured apart in results/freeze/rt-adopted/:
    "zipformer-en-int8+punct-phase1": ("freeze-append", "M=1,L=8,H=0.8,SEGCAP=1"),       # D47 Phase 1 primary (C1 + SEGCAP)
    "zipformer-en-int8+punct-phase1-fast": ("freeze-append", "M=0,L=8,H=0.8,SEGCAP=1"),  # D47 Phase 1 fallback (L1 + SEGCAP)
}
for _n, (_m, _o) in FREEZE_PRESETS.items():
    ENGINES[_n] = dict(ENGINES["zipformer-en-int8+punct"], punct_mode=_m, punct_opts=_o,
                       role=f"freeze-policy candidate ({_m} {_o}); shortlist engine")

# Gate configurations (D47 "The gate holds back words only when nobody is
# speaking"; README.md "Music gate") on the D47 Phase 1 primary punctuation
# preset: (kind, {source: gate_scorer.MODELS name}, default --gate-opts).
# --gate-opts on the command line overrides parameters of a gate preset (the
# row records the parameters it ran with, gate_params).
GATE_PRESETS = {
    # POST=0.3 and D=1.6 are the configuration measured in real time (BASELINE.md "Music gate",
    # "Deadline 1.6 s"). Both were chosen on corpus-gate after its data was seen (post hoc):
    # POST=0.3 from the pre-screen grid, and D=1.6 so that an isolated word in music, closed only
    # by the endpoint (rule 2: >= 1.2 s of trailing silence), is decided before its deadline.
    # event_gate.DEFAULTS and the pre-screen grid (gate_replay.GRID_BASE) keep POST=0, D=1.
    "zipformer-en-int8+punct-phase1+gate-vad": ("vad", {"vad": "silero-v6.2"}, "SV=0.5,PRE=0.6,POST=0.3,D=1.6"),
    "zipformer-en-int8+punct-phase1+gate-zsat": ("tag", {"tag": "zipformer-small-at"}, "ST=0.2,W=0.96,HOP=0.32"),
    "zipformer-en-int8+punct-phase1+gate-vad-zsat": ("vad+tag", {"vad": "silero-v6.2", "tag": "zipformer-small-at"},
                                                     "SV=0.5,ST=0.2,W=0.96,HOP=0.32"),
    # D=2: a tagger hold needs every trailing window that overlaps the word's window
    # (W - HOP = 1.6 s past it, up to one HOP more on the grid); at D=1 the deadline
    # always came first and the preset could never hold (test_gate.py reach_tests)
    "zipformer-en-int8+punct-phase1+gate-cedt": ("tag", {"tag": "ced-tiny"}, "ST=0.2,W=1.92,HOP=0.32,D=2"),
}
for _n, (_k, _ms, _o) in GATE_PRESETS.items():
    ENGINES[_n] = dict(ENGINES["zipformer-en-int8+punct-phase1"], gate_kind=_k, gate_models=_ms, gate_opts=_o,
                       gate_licence="; ".join(f"{m}: {gate_scorer.MODELS[m]['licence']}" for m in _ms.values()),
                       role=f"gate candidate ({_k} {'+'.join(_ms.values())}) on the D47 Phase 1 primary preset")


def gate_config(name, args):
    """(kind, params) the engine runs its gate with, or (None, None)."""
    e = ENGINES[name]
    if not e.get("gate_kind"):
        if getattr(args, "gate_opts", None):
            sys.exit(f"run.py: --gate-opts given but {name} has no gate (use a +gate-* preset)")
        return None, None
    try:
        return e["gate_kind"], event_gate.parse_opts(e["gate_kind"], e["gate_opts"] + "," + (getattr(args, "gate_opts", None) or ""))
    except ValueError as ex:
        sys.exit(f"run.py: {name}: {ex}")


def punct_config(name, args):
    """(mode, params) the engine runs with: a preset's own, else the command
    line's (default every). None for an engine without the punctuation model."""
    e = ENGINES[name]
    if not e.get("punct"):
        return None, None
    if e.get("punct_mode"):
        if args.punct_mode not in (None, e["punct_mode"]) or args.punct_opts not in (None, "", e["punct_opts"]):
            sys.exit(f"run.py: {name} has a fixed punctuation policy ({e['punct_mode']} {e['punct_opts']}); "
                     f"drop --punct-mode/--punct-opts or use zipformer-en-int8+punct")
        mode, opts = e["punct_mode"], e["punct_opts"]
    else:
        mode, opts = args.punct_mode or "every", args.punct_opts or ""
    try:
        return mode, punct_policy.parse_opts(mode, opts)
    except ValueError as ex:
        sys.exit(f"run.py: {name}: {ex}")


def engine_cmd(name, threads, args):
    e = ENGINES[name]
    m = os.path.join(CACHE, "models")
    if e["type"] == "sherpa":
        d = os.path.join(m, e["dir"])
        cmd = [os.path.join(CACHE, "venv", "bin", "python"), "-I", os.path.join(SPIKE, "engines", "sherpa_engine.py"),
               "--encoder", f"{d}/{e['encoder']}", "--decoder", f"{d}/{e['decoder']}",
               "--joiner", f"{d}/{e['joiner']}", "--tokens", f"{d}/tokens.txt", "--threads", str(threads),
               "--rule1", str(args.rule1), "--rule2", str(args.rule2), "--rule3", str(args.rule3)]
        if e.get("punct"):
            mode, params = punct_config(name, args)
            cmd += ["--punct-dir", os.path.join(m, e["punct"]), "--punct-mode", mode]
            if params:
                cmd += ["--punct-opts", punct_policy.opts_str(params)]
        if e.get("soft_endpoint"):
            cmd += ["--soft-endpoint", str(e["soft_endpoint"])]
        need = [f"{d}/{e[k]}" for k in ("encoder", "decoder", "joiner")] + [f"{d}/tokens.txt"]
        if e.get("punct"):
            need += [os.path.join(m, e["punct"], "model.int8.onnx"), os.path.join(m, e["punct"], "bpe.vocab")]
        gk, gp = gate_config(name, args)
        if gk:
            cmd += ["--gate-kind", gk, "--gate-opts", event_gate.opts_str(gp), "--gate-threads", "1"]
            for src, mname in e["gate_models"].items():
                paths = gate_scorer.model_paths(mname, m)
                need += paths
                if src == "vad":
                    cmd += ["--gate-vad", paths[0]]
                else:
                    cmd += ["--gate-tagger", f"{gate_scorer.MODELS[mname]['arch']}:{paths[0]}", "--gate-labels", paths[1]]
        elif getattr(args, "raw_ts", False):
            cmd += ["--raw-ts"]
    else:
        cmd = [os.path.join(CACHE, "bin", "whisper_engine"), "--model", os.path.join(m, e["model"]),
               "--vad", os.path.join(m, e["vad"]), "--threads", str(threads), "--chunk-s", str(e["chunk_s"])]
        need = [cmd[0], cmd[2], cmd[4]]
        lib = os.path.join(CACHE, "src", "whisper.cpp", "build", "bin", "libwhisper.so")
        if os.path.exists(lib):
            need.append(lib)
    for p in need:
        if not os.path.exists(p):
            sys.exit(f"run.py: {name}: missing {p} - run ./fetch.sh (--all for optional/measure-only models)")
    if args.cpus:
        cmd = ["taskset", "-c", args.cpus] + cmd
    return cmd, need


# ---------------------------------------------------------------- corpus / refs

_SHA = {}


def sha256(path):
    st = os.stat(path)
    key = (os.path.realpath(path), st.st_ino, st.st_size, st.st_mtime_ns)
    if key not in _SHA:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
        _SHA[key] = h.hexdigest()
    return _SHA[key]


def fetch_hashes():
    """Every model file fetch.sh extracted or placed, with the sha256 it had
    right after the verified archive/file was unpacked ($CACHE/models/.ID.files.sha256)."""
    out = {}
    md = os.path.join(CACHE, "models")
    for n in os.listdir(md) if os.path.isdir(md) else []:
        if n.startswith(".") and n.endswith(".files.sha256"):
            for line in open(os.path.join(md, n)):
                h, _, rel = line.rstrip("\n").partition("  ")
                if rel:
                    out[os.path.normpath(os.path.join(md, rel))] = h
    return out


def model_hashes(name, files):
    """sha256 of every file the engine will load, checked against what fetch.sh
    recorded. A model file that changed since fetch (the cache can hold hard
    links to other copies) is refused; a file fetch.sh never recorded (engine
    binaries built here) is hashed and reported, not checked."""
    known = fetch_hashes()
    got, unlisted = {}, []
    for p in files:
        h = sha256(p)
        got[os.path.relpath(p, CACHE)] = h
        want = known.get(os.path.normpath(p))
        if want is None:
            unlisted.append(os.path.relpath(p, CACHE))
        elif want != h:
            sys.exit(f"run.py: {name}: {p} changed since fetch.sh verified it (sha256 {h[:12]} != {want[:12]}); re-run ./fetch.sh")
    return got, unlisted


def code_hashes():
    """sha256 of the spike's own source, so every row says which harness,
    scoring and engine code produced it (the directory may be untracked)."""
    out = {}
    for rel in ("harness/run.py", "harness/metrics.py", "harness/media_load.py", "tools/refs.py",
                "engines/sherpa_engine.py", "engines/punct_policy.py", "engines/whisper_engine.cpp",
                "engines/event_gate.py", "engines/gate_scorer.py"):
        try:
            out[rel] = sha256(os.path.join(SPIKE, rel))[:16]
        except OSError:
            out[rel] = None
    return out


def inside(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root + os.sep)


REPO = os.path.dirname(os.path.dirname(SPIKE))


def read_wav16(path):
    with wave.open(path) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            sys.exit(f"run.py: {path} must be 16 kHz mono S16 WAV "
                     f"(ffmpeg -i in -ac 1 -ar 16000 -sample_fmt s16 out.wav)")
        return w.readframes(w.getnframes())


KINDS = ("speech", "nonspeech", "lyrics")


def load_corpus(path, ids):
    if inside(path, REPO):
        sys.exit(f"run.py: REFUSING corpus {path}: it is inside the repository. Corpus audio and transcripts are "
                 f"licensed content and must live outside the repo (e.g. under $ASR_SPIKE_CACHE).")
    c = json.load(open(path))
    base = os.path.dirname(os.path.abspath(path))
    levels = c.get("music_levels")
    if levels is not None and (not isinstance(levels, list) or not all(isinstance(x, str) and x for x in levels)):
        sys.exit(f"run.py: {path}: music_levels must be a list of level labels")
    items = []
    for it in c["items"]:
        if ids and it["id"] not in ids:
            continue
        it = dict(it)
        if it.get("kind") not in KINDS:
            sys.exit(f"run.py: item {it.get('id')}: kind must be one of {KINDS} (lyrics = songs with lyrics, reported apart)")
        # Phase 1 (README.md "Corpus"): the film or title an item comes from and the
        # music level a person assigned to it; optional, so older corpora still load
        for k in ("source", "music_level"):
            if it.get(k) is not None and (not isinstance(it[k], str) or not it[k]):
                sys.exit(f"run.py: item {it.get('id')}: {k} must be a non-empty string when present")
        if levels is None and it.get("music_level") is not None:
            sys.exit(f"run.py: item {it.get('id')}: music_level {it['music_level']!r}, but the corpus has no "
                     f"music_levels list to declare it in (README.md \"Corpus\")")
        if levels is not None and it.get("music_level") is not None and it["music_level"] not in levels:
            sys.exit(f"run.py: item {it.get('id')}: music_level {it['music_level']!r} is not one of the corpus's "
                     f"music_levels {levels}")
        it["audio_path"] = os.path.join(base, it["audio"])
        if it.get("ref"):
            it["ref_path"] = os.path.join(base, it["ref"])
        items.append(it)
    if ids and len(items) != len(ids):
        sys.exit(f"run.py: unknown item ids: {set(ids) - {i['id'] for i in items}}")
    return items


def load_ref(item):
    ref = json.load(open(item["ref_path"]))
    errs = refs_tool.validate(ref, item["audio_path"], sha256(item["audio_path"]))
    if errs:
        sys.exit(f"run.py: REFUSING {item['ref_path']} for {item['audio_path']}:\n  " + "\n  ".join(errs))
    words, ends = [], []
    for w, _start, end in ref["words"]:
        for nw in metrics.norm_words(w):
            words.append(nw)
            ends.append(float(end))
    return ref, words, ends


def load_ref_tokens(item):
    """The reference's display tokens with their own punctuation and casing
    (e.g. "so,", "Americans,"), for punctuation quality. Validated as load_ref."""
    ref = load_ref(item)[0]
    return [w for w, _s, _e in ref["words"]]


# ---------------------------------------------------------------- host facts

def host_facts():
    flags, model = set(), platform.processor()
    try:
        for line in open("/proc/cpuinfo"):
            if line.startswith("model name") and model in ("", "x86_64"):
                model = line.split(":", 1)[1].strip()
            if line.startswith("flags"):
                flags = set(line.split(":", 1)[1].split())
                break
    except OSError:
        pass
    return {"cpu": model, "logical_cpus": os.cpu_count(), "avx2": "avx2" in flags,
            "avx_vnni": "avx_vnni" in flags, "avx512f": "avx512f" in flags,
            "kernel": platform.release(), "hostname_sha8": hashlib.sha256(platform.node().encode()).hexdigest()[:8],
            **host_identity(),
            "nvidia_gpus_loaded": len(os.listdir("/proc/driver/nvidia/gpus")) if os.path.isdir("/proc/driver/nvidia/gpus") else 0}


def host_identity():
    """This host's addresses and names, hashed like hostname_sha8, so that
    rescore.py can tell whether a patron-loadgen report's target (an address
    or name in its target.base) was this host's appliance when the generator
    ran on another machine (load_report.target_on_row_host). Read once, when
    the harness starts."""
    def h(s):
        return hashlib.sha256(s.encode()).hexdigest()[:8]
    addrs = set()
    try:
        for snics in psutil.net_if_addrs().values():
            for a in snics:
                if a.family in (socket.AF_INET, socket.AF_INET6):
                    try:
                        ip = ipaddress.ip_address(a.address.split("%", 1)[0])
                    except ValueError:
                        continue
                    if not ip.is_loopback:
                        addrs.add(h(ip.compressed))
    except OSError:
        pass
    n = platform.node().lower().rstrip(".")
    names = {n, n + ".local"} if n else set()
    return {"addr_sha8": sorted(addrs), "name_sha8": sorted(h(x) for x in names)}


def gpu_build_in_venv(freeze):
    """A CUDA build of sherpa-onnx or onnxruntime measures a different binary
    even with provider="cpu" (PEP 440 lets ==2.0.4 match 2.0.4+cuda...)."""
    return any("+cuda" in p or p.startswith(("onnxruntime-gpu", "nvidia-")) for p in freeze)


def pip_freeze():
    """What is installed in the venv NOW (not at fetch time), plus the
    sherpa_onnx version the engine child will import."""
    py = os.path.join(CACHE, "venv", "bin", "python")
    try:
        fr = subprocess.run([py, "-m", "pip", "freeze", "--disable-pip-version-check"], capture_output=True,
                            text=True, timeout=60).stdout.split()
    except Exception:
        fr = []
    try:
        ver = subprocess.run([py, "-I", "-c", "import sherpa_onnx; print(sherpa_onnx.__version__)"], capture_output=True,
                             text=True, timeout=60).stdout.strip() or None
    except Exception:
        ver = None
    return fr, ver


def repo_rev():
    try:
        r = subprocess.run(["git", "-C", SPIKE, "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=5)
        d = subprocess.run(["git", "-C", SPIKE, "status", "--porcelain", "--", "."], capture_output=True, text=True, timeout=5)
        return r.stdout.strip() + ("+dirty-spike" if d.stdout.strip() else "")
    except Exception:
        return None


def busy_seconds():
    t = psutil.cpu_times()
    return t.user + t.nice + t.system + t.irq + t.softirq + getattr(t, "steal", 0)


def proc_cpu(ps):
    try:
        c = ps.cpu_times()
        return c.user + c.system + c.children_user + c.children_system
    except psutil.Error:
        return None


def proc_rss(ps):
    try:
        r = ps.memory_info().rss
        for ch in ps.children(recursive=True):
            r += ch.memory_info().rss
        return r
    except psutil.Error:
        return None


# ---------------------------------------------------------------- one run

class MediaLoad:
    def __init__(self, args, source, outdir, tag):
        self.out = os.path.join(outdir, f"media-{tag}.json")
        self.ready = self.out + ".ready"
        py = os.path.join(CACHE, "venv", "bin", "python")
        cmd = [py, "-I", os.path.join(HERE, "media_load.py"), "--streams", str(args.media_streams),
               "--source", source, "--out", self.out, "--ready-file", self.ready]
        if args.media_cpus:
            cmd = ["taskset", "-c", args.media_cpus] + cmd
        self.p = subprocess.Popen(cmd)
        for _ in range(100):
            if os.path.exists(self.ready):
                break
            time.sleep(0.05)
        self.ps = psutil.Process(self.p.pid)
        time.sleep(1.0)  # let the encoders settle before the engine starts

    def stop(self):
        self.p.terminate()
        try:
            self.p.wait(30)
        except subprocess.TimeoutExpired:
            self.p.kill()
        try:
            os.unlink(self.ready)
        except OSError:
            pass
        try:
            return json.load(open(self.out))
        except Exception as e:
            return {"error": f"media load result unreadable: {e}"}


class ApplianceLog:
    """Criterion 3's frame-drop half, read from the appliance itself: the media
    process logs `audio.encoder.frames_dropped` (field dropped_blocks, the
    stream's cumulative internal/audio/encode StreamStats.FramesDropped) and
    `audio.encoder.stopped` as JSON lines. Point --appliance-log at a file that
    log is being appended to (e.g. `journalctl -fu openaccessbridge-media -o cat
    > media.log`). Per run this records the new drops and stops in the window.
    Drops are logged only when they happen, so 0 means "none logged"; whether
    the log was live is shown by lines_in_window and by the operator."""
    DROP, STOP = "audio.encoder.frames_dropped", "audio.encoder.stopped"

    def __init__(self, path):
        self.path = path

    def _parse(self, data):
        out = []
        for line in data.splitlines():
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if isinstance(o, dict):
                out.append(o)
        return out

    def start(self):
        with open(self.path, "rb") as f:
            data = f.read()
        self.off = len(data)
        self.last = {}
        for o in self._parse(data):
            if o.get("event") == self.DROP:
                self.last[str(o.get("stream"))] = int(o.get("dropped_blocks") or 0)

    def stop(self, settle_s):
        time.sleep(settle_s)  # the pipeline reports drops on its status tick, not instantly
        with open(self.path, "rb") as f:
            f.seek(self.off)
            new = self._parse(f.read())
        drops, stops = {}, 0
        for o in new:
            if o.get("event") == self.DROP:
                st = str(o.get("stream"))
                n = int(o.get("dropped_blocks") or 0)
                drops[st] = max(drops.get(st, 0), n - self.last.get(st, 0))
            elif o.get("event") == self.STOP:
                stops += 1
        return {"log": os.path.basename(self.path), "lines_in_window": len(new), "settle_s": settle_s,
                "frames_dropped_new": drops, "frames_dropped_total_new": sum(drops.values()),
                "encoder_stopped_events": stops}


def run_engine(cmd, pcm, tail_s, stderr_path, sample_every=1.0):
    """Feed pcm (bytes, 16k mono s16) + tail silence in real time. Returns raw
    observations: events [(t_rel, obj)], cpu/rss series, timings."""
    errf = open(stderr_path, "w")
    # Measured runs are CPU-only: the target has no GPU, so hide any the dev host has.
    env = dict(os.environ, CUDA_VISIBLE_DEVICES="")
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errf, bufsize=0, env=env)
    try:
        fcntl.fcntl(p.stdin.fileno(), 1031, 1 << 20)  # F_SETPIPE_SZ: a slow engine shows up as lag, not as a blocked feeder
    except OSError:
        pass
    ps = psutil.Process(p.pid)
    events, ready = [], threading.Event()
    clock = {"t0": None}
    lines = []

    def reader():
        for raw in p.stdout:
            t = time.monotonic()
            try:
                obj = json.loads(raw)
            except ValueError:
                lines.append(raw[:200])
                continue
            if obj.get("ev") == "ready":
                clock["ready"] = obj
                ready.set()
            else:
                events.append((t, obj))
        ready.set()

    rt = threading.Thread(target=reader, daemon=True)
    rt.start()
    # the wall clock beside the monotonic one, at launch and at exit: the row's
    # engine_utc, which rescore.py places against a patron-loadgen report's
    # wall-clock windows (load_report.py); nothing measured uses it
    wall_launch, t_launch = time.time(), time.monotonic()
    ready.wait(600)
    if "ready" not in clock:
        p.kill()
        errf.close()
        raise RuntimeError(f"engine never became ready; see {stderr_path}")
    load_wall = time.monotonic() - t_launch
    cpu_ready = proc_cpu(ps)
    rss_ready = proc_rss(ps)
    busy0, self0 = busy_seconds(), proc_cpu(psutil.Process())
    series = []
    stop = threading.Event()

    def sampler():
        while not stop.wait(sample_every):
            series.append((time.monotonic(), proc_cpu(ps), proc_rss(ps)))

    st = threading.Thread(target=sampler, daemon=True)
    total = pcm + b"\0" * (int(tail_s * 16000) * 2)
    nblk = (len(total) + BLOCK_BYTES - 1) // BLOCK_BYTES
    t0 = time.monotonic() + 0.05
    clock["t0"] = t0
    st.start()
    late_max, late_n = 0.0, 0
    w = p.stdin
    for k in range(nblk):
        due = t0 + (k + 1) * BLOCK_MS / 1000.0
        d = due - time.monotonic()
        if d > 0:
            time.sleep(d)
        late = time.monotonic() - due
        late_max = max(late_max, late)
        late_n += late > 0.020
        w.write(total[k * BLOCK_BYTES:(k + 1) * BLOCK_BYTES])
    t_end_feed = time.monotonic()
    cpu_eof = proc_cpu(ps)
    rss_eof = proc_rss(ps)
    busy1, self1 = busy_seconds(), proc_cpu(psutil.Process())
    stop.set()
    w.close()
    _, status, ru = os.wait4(p.pid, 0)
    p.returncode = os.waitstatus_to_exitcode(status)
    rt.join(10)
    errf.close()
    t_exit, wall_exit = time.monotonic(), time.time()
    stats = next((o for _, o in reversed(events) if o.get("ev") == "stats"), {})
    texts = [(t - t0, o.get("seg", 0), bool(o.get("final")), o.get("text", "")) for t, o in events if o.get("ev") == "text"]
    # spike diagnostics (sherpa child only): the declared stable count per text
    # line, and the transducer's raw text per change stamped at when it was
    # available (arrival minus the punctuation time spent in that step)
    ext = [(t - t0, o.get("seg", 0), bool(o.get("final")), o.get("stable")) for t, o in events if o.get("ev") == "text"]
    raw = [(t - t0 - (o.get("p_ms") or 0) / 1000.0, o.get("seg", 0), o.get("a"), o.get("raw", ""), bool(o.get("end")))
           for t, o in events if o.get("ev") == "raw"]
    # gate / --raw-ts (sherpa child): per-word token spans parallel to raw; the gated
    # text the policy was driven with (graw, same shape as raw); one decision record per segment
    raw_ts = [o.get("ts") for _t, o in events if o.get("ev") == "raw"]
    graw = [(t - t0 - (o.get("p_ms") or 0) / 1000.0, o.get("seg", 0), o.get("a"), o.get("raw", ""), bool(o.get("end")))
            for t, o in events if o.get("ev") == "graw"]
    gate = [dict(o, t=round(t - t0, 4)) for t, o in events if o.get("ev") == "gate"]
    # why each segment ended (sherpa child, newer runs): [seg, "silence"|"forced"|"eof", seconds since reset]
    end_reasons = [[o.get("seg", 0), o["reason"], o.get("seg_s")] for _t, o in events
                   if o.get("ev") == "raw" and o.get("end") and o.get("reason")]
    t_last_text = max((t for t, o in events if o.get("ev") == "text"), default=None)
    feed_wall = t_end_feed - t0
    cpu_exit = ru.ru_utime + ru.ru_stime  # the child and every descendant it reaped
    return {
        "exit": p.returncode, "texts": texts, "ext": ext if any(x[3] is not None for x in ext) else None,
        "raw": raw or None, "end_reasons": end_reasons or None, "stats": stats, "bad_lines": len(lines), "ready": clock["ready"],
        "raw_ts": raw_ts if any(x is not None for x in raw_ts) or gate else None,
        "graw": graw if gate else None, "gate": gate or None,
        "load_s": round(load_wall, 3), "feed_wall_s": round(feed_wall, 3),
        "wall": (wall_launch, wall_exit, t_exit - t_launch),
        # criterion 2: ready -> process exit, so a backlog decoded after end of input is counted
        "cpu_stream_s": (cpu_exit - cpu_ready) if cpu_ready is not None else None,
        # ready -> end of input only (used for the host-contention estimate, which covers the feed window)
        "cpu_to_eof_s": (cpu_eof - cpu_ready) if cpu_eof is not None and cpu_ready is not None else None,
        "eof_to_last_text_s": round(t_last_text - t_end_feed, 3) if t_last_text is not None else None,
        "eof_to_exit_s": round(t_exit - t_end_feed, 3),
        "cpu_total_s": cpu_exit, "peak_rss_mb": ru.ru_maxrss / 1024.0,
        "rss_ready_mb": (rss_ready or 0) / 2**20, "rss_eof_mb": (rss_eof or 0) / 2**20,
        "series": [(t - t0, c, (r or 0) / 2**20) for t, c, r in series],
        "host_busy_cores": (busy1 - busy0) / feed_wall if feed_wall > 0 else None,
        "harness_cores": (self1 - self0) / feed_wall if feed_wall > 0 else None,
        "pacing_late_ms_max": round(late_max * 1000, 2), "pacing_late_over_20ms": late_n,
    }


def engine_utc(wall_launch, wall_exit, mono_s):
    """The engine run's interval on this host's wall clock (UTC), for
    load_report.py. wall_s against monotonic_s shows a clock step."""
    u = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat(timespec="microseconds")  # noqa: E731
    return {"launch": u(wall_launch), "exit": u(wall_exit), "basis": "wall clock UTC (time.time), harness host",
            "wall_s": round(wall_exit - wall_launch, 3), "monotonic_s": round(mono_s, 3)}


def cpuset(spec):
    out = set()
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-")
            out |= set(range(int(a), int(b) + 1))
        elif part.strip():
            out.add(int(part))
    return out


def reference_block(items, refs):
    return {"files": sorted({os.path.basename(i["ref_path"]) for i in items}),
            "human_verified": all(refs_tool.verified(r) for r in refs),
            "drafted_by": sorted({str(r.get("drafted_by")) for r in refs}),
            "draft_sha256": sorted({str(r.get("draft_sha256"))[:16] for r in refs if r.get("draft_sha256")}),
            "verified_by": sorted({str(r.get("verified_by")) for r in refs if r.get("verified_by")}),
            "edits": [r.get("edits") for r in refs if r.get("edits")] or None}


def drift(windows):
    """First window with matched words -> last, for word lag AND display-stable
    lag (the criterion-1 figure for a configuration that rewrites shown text)."""
    out = {}
    for key, pre in (("lag", "lag"), ("dlag", "display_stable_lag")):
        wl = [w for w in windows if w.get(key, {}).get("n")]
        if len(wl) > 1:
            out[f"{pre}_p50_drift_s"] = round(wl[-1][key]["p50"] - wl[0][key]["p50"], 3)
            out[f"{pre}_p95_drift_s"] = round(wl[-1][key]["p95"] - wl[0][key]["p95"], 3)
    return out


def _one(values):
    """The single value of a set, or None when it has none or several."""
    return next(iter(values)) if len(values) == 1 else None


def summarise_lags(lags):
    r = lambda x: None if x is None else round(x, 3)  # noqa: E731
    return {"n": len(lags), "p50": r(metrics.pct(lags, .5)), "p90": r(metrics.pct(lags, .9)),
            "p95": r(metrics.pct(lags, .95)), "max": r(max(lags)) if lags else None}


def one(args, name, threads, items, outdir, private, run_tag, long_loops=1):
    pcm = b"".join(read_wav16(i["audio_path"]) for i in items)
    audio_s = len(pcm) / 32000.0
    pcm_all = pcm * long_loops
    cmd, files = engine_cmd(name, threads, args)
    mhash, unlisted = model_hashes(name, files)
    rid = f"{run_tag}-{name}-t{threads}-{'+'.join(i['id'] for i in items)}{'-ml' if args.media_load else ''}-{uuid.uuid4().hex[:6]}"
    media = MediaLoad(args, items[0]["audio_path"], private, rid) if args.media_load else None
    applog = ApplianceLog(args.appliance_log) if args.appliance_log else None
    if applog:
        applog.start()
    la0 = os.getloadavg()[0]
    obs = run_engine(cmd, pcm_all, args.tail_s, os.path.join(private, rid + ".stderr"))
    media_res = media.stop() if media else None
    app_res = applog.stop(args.appliance_log_settle_s) if applog else None
    la1 = os.getloadavg()[0]
    e = ENGINES[name]
    fed_s = len(pcm_all) / 32000.0 + args.tail_s
    engine_cpu_cores = obs["cpu_to_eof_s"] / obs["feed_wall_s"] if obs["cpu_to_eof_s"] is not None else None
    media_cores = (media_res or {}).get("cpu_core_s_per_s") or 0.0
    other = None
    if obs["host_busy_cores"] is not None and engine_cpu_cores is not None:
        other = obs["host_busy_cores"] - engine_cpu_cores - (obs["harness_cores"] or 0) - media_cores
    rec = {
        "schema": "oab-asr-spike-result/1", "run_id": rid, "label": args.label,
        "utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "engine_utc": engine_utc(*obs["wall"]),
        "load_report_declared": args.load_report or None,
        "host": HOST, "spike_rev": REV, "code_sha256": CODE, "model_sha256": mhash,
        "model_files_not_in_fetch_list": unlisted, "engine": name, "engine_type": e["type"], "role": e["role"], "licence": e["licence"],
        "engine_cmd": " ".join(shlex.quote(c) for c in cmd).replace(CACHE, "$ASR_SPIKE_CACHE"),
        "threads": threads, "cpus_pinned": args.cpus or None,
        "media_cpus_pinned": (args.media_cpus or None) if args.media_load else None,
        "declared_revises": obs["ready"].get("revises"),
        "punct_mode": punct_config(name, args)[0],
        "punct_params": punct_config(name, args)[1],
        "gate_kind": gate_config(name, args)[0], "gate_params": gate_config(name, args)[1],
        "gate_models": e.get("gate_models"), "gate_licence": e.get("gate_licence"),
        "raw_ts": bool(obs["raw_ts"]),
        "endpoint_rules_s": [args.rule1, args.rule2, args.rule3] if e["type"] == "sherpa" else None,
        "pacing": "real-time wall clock, 10 ms blocks, absolute schedule",
        "items": [i["id"] for i in items], "kind": items[0]["kind"],
        "category": items[0].get("category"), "synthetic": any(i.get("synthetic") for i in items),
        # the corpus file the row ran from, and its Phase 1 fields (harness/judge.py): one
        # value when every item of the row has it (a clips row has one item), else null
        "corpus_sha256": sha256(args.corpus),
        "source": _one({i.get("source") for i in items}), "music_level": _one({i.get("music_level") for i in items}),
        "audio_s": round(audio_s * long_loops, 3), "tail_s": args.tail_s, "loops": long_loops,
        "media_load": media_res, "appliance": app_res, "exit": obs["exit"], "load_s": obs["load_s"],
        "rtf": round(obs["stats"].get("engine_compute_s", float("nan")) / fed_s, 4) if obs["stats"] else None,
        "cpu_core_s_per_audio_s": round(obs["cpu_stream_s"] / fed_s, 4) if obs["cpu_stream_s"] is not None else None,
        "cpu_basis": "ready to process exit (includes post-EOF backlog)",
        "cpu_core_s_per_audio_s_to_eof": round(obs["cpu_to_eof_s"] / fed_s, 4) if obs["cpu_to_eof_s"] is not None else None,
        "eof_to_last_text_s": obs["eof_to_last_text_s"], "eof_to_exit_s": obs["eof_to_exit_s"],
        "peak_rss_mb": round(obs["peak_rss_mb"], 1), "rss_ready_mb": round(obs["rss_ready_mb"], 1),
        "rss_eof_mb": round(obs["rss_eof_mb"], 1), "rss_drift_mb": round(obs["rss_eof_mb"] - obs["rss_ready_mb"], 1),
        "engine_stats": obs["stats"], "bad_stdout_lines": obs["bad_lines"],
        "pacing_late_ms_max": obs["pacing_late_ms_max"], "pacing_late_over_20ms": obs["pacing_late_over_20ms"],
        "host_other_load_cores": round(other, 2) if other is not None else None,
        "loadavg_1m": [la0, la1], "flags": [],
    }
    if other is not None and other > args.contended_cores:
        rec["flags"].append("HOST_CONTENDED")
    if obs["pacing_late_over_20ms"]:
        rec["flags"].append("PACING_LATE")
    if obs["exit"] != 0:
        rec["flags"].append("ENGINE_EXIT_NONZERO")
    if media_res and not media_res.get("kept_realtime", False):
        rec["flags"].append("MEDIA_LOAD_MISSED_REALTIME")
    if media_res and args.cpus and args.media_cpus and not (cpuset(args.cpus) & cpuset(args.media_cpus)):
        rec["flags"].append("MEDIA_ON_SEPARATE_CORES")  # no CPU contention between engine and media was possible
    if app_res and app_res["frames_dropped_total_new"]:
        rec["flags"].append("APPLIANCE_FRAMES_DROPPED")
    if app_res and app_res["encoder_stopped_events"]:
        rec["flags"].append("APPLIANCE_ENCODER_STOPPED")
    if max(obs["eof_to_last_text_s"] or 0, obs["eof_to_exit_s"]) > args.eof_backlog_s:
        rec["flags"].append("BACKLOG_AT_EOF")
    if unlisted and ENGINES[name]["type"] == "sherpa":
        rec["flags"].append("MODEL_NOT_IN_FETCH_LIST")
    if gpu_build_in_venv(HOST.get("pip_freeze") or []):
        rec["flags"].append("GPU_BUILD_IN_VENV")

    transcript = {"run_id": rid, "events": obs["texts"], "ext": obs["ext"], "raw": obs["raw"],
                  "end_reasons": obs["end_reasons"]}
    for k in ("raw_ts", "graw", "gate"):
        if obs.get(k):
            transcript[k] = obs[k]
    ref_for_gate = ref_spans_for_gate = None
    if obs["end_reasons"]:
        rec["end_reasons"] = {k: sum(1 for x in obs["end_reasons"] if x[1] == k) for k in ("silence", "forced", "eof")}
    if items[0]["kind"] == "speech":
        ref_words, ref_ends, refs, ref_toks, ref_spans = [], [], [], [], []
        off = 0.0
        for _ in range(long_loops):
            for i in items:
                ref, w, en = load_ref(i)
                refs.append(ref)
                ref_words += w
                ref_ends += [x + off for x in en]
                ref_spans += ref_word_spans(ref, off)
                ref_toks += [x for x, _s, _e in ref["words"]]
                off += len(read_wav16(i["audio_path"])) / 32000.0
        verified = all(refs_tool.verified(r) for r in refs)
        rec["reference"] = reference_block(items, refs)
        if not verified:
            rec["flags"].append("REFERENCE_NOT_HUMAN_VERIFIED")
        if long_loops == 1:
            sc = metrics.score_speech(obs["texts"], ref_words, ref_ends)
            windows = None
        else:
            sc, windows = score_long(obs, ref_words, ref_ends, audio_s, long_loops, args.window_s, args.long_lag_window_s)
        rec.update({
            "word_lag_s": summarise_lags(sc["lags"]), "first_appearance_lag_s_p50": metrics.pct(sc["first_lags"], .5),
            "word_lags_ms": [round(x * 1000) for x in sc["lags"]],
            "display_stable_lag_s": summarise_lags(sc["display_lags"]),
            "display_stable_lags_ms": [round(x * 1000) for x in sc["display_lags"]],
            "wer": round(sc["wer"], 4) if sc["wer"] is not None else None, "ref_words": sc["ref_words"],
            "sub": sc["sub"], "del": sc["del"], "ins": sc["ins"], "matched_words": sc["matched"],
            "revisions_words": sc["revisions_words"], "revisions_display": sc["revisions_display"],
            "text_updates": sc["updates"], "has_punct": sc["has_punct"], "has_mixed_case": sc["has_mixed_case"],
            "windows": windows, "long_alignment": sc.get("alignment"),
        })
        transcript["display"] = sc["display"]
        if obs["ready"].get("revises") is False and sc["revisions_display"]:
            rec["flags"].append("UNDECLARED_REVISIONS")
        rec.update(policy_metrics(obs["texts"], obs["ext"], obs["raw"], ref_words, ref_ends, ref_toks, sc))
        rec["flags"] += policy_flags(rec)
        ref_for_gate, ref_spans_for_gate = ref_words, ref_spans
        if windows:
            rec.update(drift(windows))
            ser = [(t, r) for t, _c, r in obs["series"] if t > 60]
            if len(ser) > 1 and ser[-1][0] > ser[0][0]:
                rec["rss_slope_mb_per_h"] = round((ser[-1][1] - ser[0][1]) / (ser[-1][0] - ser[0][0]) * 3600, 2)
    else:  # nonspeech or lyrics: every displayed word counts; summarize.py reports lyrics apart
        sc = metrics.score_nonspeech(obs["texts"])
        rec.update({"false_words": sc["false_words"],
                    "false_words_per_10min": round(sc["false_words"] / (audio_s * long_loops) * 600, 2),
                    "text_updates": sc["updates"], "revisions_display": sc["revisions_display"],
                    "prefix_violations": sc["prefix_violations"], "visible_rewrites": sc["visible_rewrites"]})
        if obs["ready"].get("revises") is False and sc["revisions_display"]:
            rec["flags"].append("UNDECLARED_REVISIONS")
        # the same policy checks as speech rows (engine-stat flags and D47's prefix check)
        rec["flags"] += policy_flags(rec)
        transcript["display"] = sc["display"]
    if e["type"] == "sherpa":  # (no raw lines = the engine wrote nothing)
        rec.update(gate_metrics(obs["raw"] or [], obs.get("gate"), ref_for_gate, obs["stats"], fed_s,
                                obs.get("raw_ts"), ref_spans_for_gate))
        rec["flags"] += gate_flags(rec)
    if obs["series"]:
        rec["rss_series_mb"] = [[round(t), round(r, 1)] for t, _c, r in obs["series"][:: max(1, len(obs["series"]) // 400)]]
    tp = os.path.join(private, rid + ".transcript.json")
    json.dump(transcript, open(tp, "w"))
    rec["transcript_file"] = os.path.relpath(tp, outdir)
    return rec


ALIGN_CELLS_MAX = 2e7  # above this, the extra full alignments of policy_metrics are skipped


def policy_metrics(texts, ext, raw, ref_words, ref_ends, ref_toks, sc, oracle=None):
    """Freeze-policy metrics for one speech row (README.md "Metrics"). sc is the
    row's score (score_speech or score_long). ext/raw may be None (other
    engines, rows that predate them): stable-based figures are then None and
    the raw word lag falls back to the row's word lag (the same words with
    punctuation stripped, stamped with the punctuation time inside).
    oracle: tools/punct_oracle.py's {"tokens", "seg_first"}; against it, each
    segment's first word is left out of CAP (the oracle, run per segment,
    always capitalises it; a policy carrying casing across segments must not)."""
    r3 = lambda x: None if x is None else round(x, 4)  # noqa: E731
    out = {"prefix_violations": sc.get("prefix_violations"), "visible_rewrites": sc.get("visible_rewrites")}
    ages = sc.get("rewrite_ages") or []
    out["rewrite_age_s"] = {"p95": r3(metrics.pct(ages, .95)), "max": r3(max(ages)) if ages else None}
    out["rewrite_ages_ms"] = [round(x * 1000) for x in ages if x > 0.0005]  # only words that changed after first shown
    out["rewrite_age_words"] = len(ages)
    dages = sc.get("display_only_ages") or []
    out["display_only_age_s"] = {"p95": r3(metrics.pct(dages, .95)), "max": r3(max(dages)) if dages else None}
    out["display_only_ages_ms"] = [round(x * 1000) for x in dages if x > 0.0005]  # the rest are 0 (rewrite_age_words in all)
    cheap = len(ref_words) * max(1, len(sc.get("display", "").split())) <= ALIGN_CELLS_MAX
    out["stable_violations"] = metrics.stable_violations(ext, texts) if ext else None
    out["sr_lag_s"], out["sr_lags_ms"] = None, None
    if ext and cheap:
        sr = metrics.score_speech(metrics.stable_events(ext, texts), ref_words, ref_ends)
        out["sr_lag_s"] = summarise_lags(sr["display_lags"])
        out["sr_lags_ms"] = [round(x * 1000) for x in sr["display_lags"]]
    if raw and cheap:
        rs = metrics.score_speech([(t, seg, end, txt) for t, seg, _a, txt, end in raw], ref_words, ref_ends)
        rl, out["raw_lag_source"] = rs["lags"], "raw events"
    else:
        rl, out["raw_lag_source"] = sc["lags"], "word lag (no raw events)"
    out["raw_word_lag_s"] = summarise_lags(rl)
    out["raw_word_lags_ms"] = [round(x * 1000) for x in rl]
    dp, rp = metrics.pct(sc["display_lags"], .95), metrics.pct(rl, .95)
    out["delta95_s"] = r3(dp - rp) if dp is not None and rp is not None else None
    hyp = sc.get("display", "").split()
    if cheap:
        out["punct_q_ref"] = metrics.punct_quality(hyp, ref_toks)
        if oracle is not None:
            out["punct_q_oracle"] = metrics.punct_quality(hyp, oracle["tokens"], set(oracle.get("seg_first") or []))
            out["punct_q_ceiling"] = metrics.punct_quality(oracle["tokens"], ref_toks)
    return out


def policy_flags(rec):
    fl = []
    es = rec.get("engine_stats") or {}
    if rec.get("declared_revises") is False and rec.get("prefix_violations"):
        fl.append("PREFIX_VIOLATION")
    if rec.get("stable_violations"):
        fl.append("STABLE_VIOLATION")
    if es.get("frozen_conflict"):
        fl.append("FROZEN_CONFLICT")
    if es.get("punct_mismatch"):
        fl.append("PUNCT_MISMATCH")
    return fl


# Attribution of a held word by time (README.md "Music gate"): a held engine word
# paired on the WER path with a reference word counts against that word only if
# its first token lies within [ref start - ATTR_PRE_S, ref end + ATTR_POST_S]; a
# held insertion is a SPEECH-TIME insertion if its first token lies within
# [first ref start - ATTR_PRE_S, last ref end + ATTR_POST_S], else a pad insertion.
# (First token vs reference start lagged p50 0.36-0.40 s, p95 up to 0.64 s in the
# build's unrecorded check; tools/gate_replay.py tslag re-measures it.)
ATTR_PRE_S = 0.5
ATTR_POST_S = 1.0


def gate_words(raw, gate, raw_ts=None, times=False):
    """Every word the engine wrote, in order: [(normalised word, held)], from
    each segment's FINAL raw text (its end line), with held = the gate held
    the raw token the word came from (gate record of that segment, code H).
    gate None or empty: nothing held (an ungated row). times=True adds a third
    field, the raw token's first-token time (s): its token span on the end line
    (raw_ts, parallel to raw), else its gate record's first appearance minus
    event_gate.FALLBACK_LAG, else None."""
    recs = {g["seg"]: g for g in (gate or [])}
    out = []
    for k, (_t, seg, _a, txt, end) in enumerate(raw):
        if not end:
            continue
        g = recs.get(seg) or {}
        d = g.get("dec", "")
        first = g.get("first") or []
        ts = raw_ts[k] if raw_ts and k < len(raw_ts) else None
        for j, tok in enumerate(txt.split()):
            h = j < len(d) and d[j] == "H"
            t = None
            if ts and j < len(ts) and ts[j]:
                t = float(ts[j][0])
            elif j < len(first) and first[j] is not None:
                t = round(first[j] / event_gate.SR - event_gate.FALLBACK_LAG, 3)
            for w in metrics.norm_words(tok):
                out.append((w, h, t) if times else (w, h))
    return out


def ref_word_spans(ref, off=0.0):
    """[(start, end)] per normalised reference word, parallel to load_ref's words."""
    out = []
    for w, start, end in ref["words"]:
        for _nw in metrics.norm_words(w):
            out.append((float(start) + off, float(end) + off))
    return out


def held_attribution(ops, hyp, held, times, ref_words, ref_spans):
    """Split the held words on the WER path (ops from metrics.align_ops) into:
    ref   held '=' whose time fits its reference word (a reference word lost)
    sub   held 's' whose time fits its reference word (a reference word lost,
          shown wrong without the gate)
    ins_speech / ins_pad   held words with no time-consistent reference
          partner, inside / outside the reference speech span
    reattributed   pairs the time check moved (a held '='/'s' too far from
          its reference word became an insertion, or a held insertion with the
          same word and a fitting time took over a reference word whose
          '=' partner did not fit: the pad-copy case)
    Without times or reference spans every pair counts as on the path."""
    n = {"ref": 0, "sub": 0, "ins_speech": 0, "ins_pad": 0, "reattributed": 0}
    have = ref_spans is not None and len(ref_spans) == len(ref_words)
    span = (ref_spans[0][0] - ATTR_PRE_S, ref_spans[-1][1] + ATTR_POST_S) if have and ref_spans else None

    def fits(r, h):
        t = times[h]
        return not have or t is None or ref_spans[r][0] - ATTR_PRE_S <= t <= ref_spans[r][1] + ATTR_POST_S

    def ins(h):
        t = times[h]
        n["ins_pad" if span is not None and t is not None and not span[0] <= t <= span[1] else "ins_speech"] += 1
    free = []      # reference words whose '=' partner did not fit in time
    loose = []     # held insertions (and moved pairs), candidates for a free reference word
    for op, r, h in ops:
        if h is None or not held[h]:
            if op == "=" and h is not None and not fits(r, h):
                free.append(r)
            continue
        if op in "=s" and fits(r, h):
            n["ref" if op == "=" else "sub"] += 1
        elif op in "=s":
            n["reattributed"] += 1
            loose.append(h)
            if op == "=":
                free.append(r)
        else:
            loose.append(h)
    for h in loose:
        took = None
        for r in free:
            if have and ref_words[r] == hyp[h] and fits(r, h):
                took = r
                break
        if took is not None:
            free.remove(took)
            n["ref"] += 1
            n["reattributed"] += 1
        else:
            ins(h)
    return n


def gate_metrics(raw, gate, ref_words, stats, fed_s, raw_ts=None, ref_spans=None):
    """Gate figures for one row (README.md "Music gate"). Computed for every
    sherpa row with raw lines, gated or not, so an ungated control row carries
    the same ungated figures (raw_wer, gate_engine_words).

    HELD WORDS DURING SPEECH (the gate's cost): the engine's words (gate_words:
    every segment's final raw text, normalised as for WER) are aligned with the
    reference words by metrics.align_ops (the same Levenshtein path WER uses),
    and each held word is attributed by time (held_attribution; raw_ts /
    the gate records give the word's first-token time, ref_spans the
    reference word times). gate_held_ref_words: held EQUAL partners;
    gate_held_sub_words: held substitution partners; their sum,
    gate_held_lost_words (share gate_held_lost_share), is the reference words
    the patron lost to a hold, G1's numerator. gate_held_ins_speech_words:
    held words with no reference partner inside the reference speech span
    (reported as cost, e.g. a split word); gate_held_ins_pad_words: outside
    it (a mix's music-only pads: the holds the gate exists for);
    gate_held_ins_words is their sum and gate_held_reattributed counts pairs
    the time check moved. raw_wer is the WER of the engine's words with
    nothing held (the display's WER without a gate, before punctuation).
    Release delay: per shown word, the audio time it entered the gated text
    minus its first appearance."""
    words = gate_words(raw, gate, raw_ts, times=True)
    hyp = [w for w, _h, _t in words]
    held = [h for _w, h, _t in words]
    times = [t for _w, _h, t in words]
    gated = bool(gate) or bool(stats.get("gate_kind"))
    out = {"gate_engine_words": len(hyp), "gate_held_words": sum(held) if gated else None}
    if gated:
        dl = []
        codes = {}
        for g in gate or []:
            for c, f, r in zip(g["dec"], g.get("first") or [None] * len(g["dec"]), g.get("rel") or [None] * len(g["dec"])):
                codes[c] = codes.get(c, 0) + 1
                if r is not None and f is not None:
                    dl.append((r - f) / event_gate.SR)
        out["gate_codes"] = codes
        out["gate_release_delay_s"] = summarise_lags(dl)
        out["gate_release_delays_ms"] = [round(x * 1000) for x in dl if x > 0.0005]
        # gate CPU: the child's main-thread CPU time in the gate (gate_cpu_s, thread_time; the
        # scorer runs at 1 thread inline), the G3 bar's quantity; gate_s is wall time, the
        # basis of engine_compute_s. Rows from before gate_cpu_s have no core-s figure.
        out["gate_s"] = stats.get("gate_s")
        out["gate_cpu_s"] = stats.get("gate_cpu_s")
        out["gate_core_s_per_audio_s"] = round(stats["gate_cpu_s"] / fed_s, 4) if stats.get("gate_cpu_s") is not None else None
        out["gate_wall_s_per_audio_s"] = round(stats["gate_s"] / fed_s, 4) if stats.get("gate_s") is not None else None
        out["gate_order_violation"] = stats.get("gate_order_violation")
        out["gate_span_miss"] = stats.get("gate_span_miss")
        out["gate_units"] = {"vad_frames": stats.get("gate_vad_frames"), "tag_windows": stats.get("gate_tag_windows")}
    if ref_words is not None and len(ref_words) * max(1, len(hyp)) <= ALIGN_CELLS_MAX:
        S, D, I, ops = metrics.align_ops(ref_words, hyp)
        out["raw_wer"] = round((S + D + I) / len(ref_words), 4) if ref_words else None
        out["raw_matched_words"] = sum(1 for op, _r, _h in ops if op == "=")
        if gated:
            n = held_attribution(ops, hyp, held, times, ref_words, ref_spans)
            out["gate_held_ref_words"] = n["ref"]
            out["gate_held_sub_words"] = n["sub"]
            out["gate_held_lost_words"] = n["ref"] + n["sub"]
            out["gate_held_ins_speech_words"] = n["ins_speech"]
            out["gate_held_ins_pad_words"] = n["ins_pad"]
            out["gate_held_ins_words"] = n["ins_speech"] + n["ins_pad"]
            out["gate_held_reattributed"] = n["reattributed"]
            out["gate_held_timed"] = ref_spans is not None and len(ref_spans) == len(ref_words)
            out["gate_held_ref_share"] = round(n["ref"] / len(ref_words), 5) if ref_words else None
            out["gate_held_lost_share"] = round((n["ref"] + n["sub"]) / len(ref_words), 5) if ref_words else None
    return out


def gate_flags(rec):
    fl = []
    if rec.get("gate_order_violation"):
        fl.append("GATE_ORDER_VIOLATION")
    if rec.get("gate_kind") and (rec.get("engine_stats") or {}).get("prefix_violation"):
        fl.append("GATE_PREFIX_VIOLATION")
    return fl


def score_long(obs, ref_words, ref_ends, loop_s, loops, window_s, lag_window_s=30.0, force_per_loop=False):
    """Long run: one full alignment while that is affordable (about 20M cells).
    Beyond that (a 3 h run), align loop by loop, in order: loop k's reference
    is aligned against the hypothesis words not yet used whose first
    appearance is before the loop's end + lag_window_s, with hypothesis words
    after the best end left free for loop k+1 (metrics.align_prefix). A word
    shown up to lag_window_s after its loop ends therefore keeps its lag, so
    lag drift does not push the largest lags out of the sample; a word later
    than that is lost to the error count (and a lag that large fails the budget
    anyway). The row records which method was used in long_alignment."""
    tl = metrics.Timeline()
    for t, seg, _f, text in obs["texts"]:
        tl.apply(t, seg, text)
    hyp, since, first, dsince = tl.words, tl.flat("since"), tl.flat("first"), tl.flat("dsince")
    per = len(ref_words) // loops
    lags, first_lags, lag_at, dlags = [], [], [], []
    S = D = I = 0
    full = len(ref_words) * max(1, len(hyp)) <= 2e7 and not force_per_loop  # full alignment while it costs < ~30 s of Python
    if full:
        S, D, I, pairs = metrics.align(ref_words, hyp)
        for r, h in pairs:
            lags.append(since[h] - ref_ends[r]); first_lags.append(first[h] - ref_ends[r]); lag_at.append(ref_ends[r])  # noqa: E702
            dlags.append(dsince[h] - ref_ends[r])
    cursor = 0
    for k in range(0 if full else loops):
        last = k == loops - 1
        rw, re_ = ref_words[k * per:(k + 1) * per], ref_ends[k * per:(k + 1) * per]
        if last:
            rw, re_ = ref_words[k * per:], ref_ends[k * per:]
            hidx = list(range(cursor, len(hyp)))
            s_, d_, i_, pairs = metrics.align(rw, [hyp[j] for j in hidx])
            used = len(hidx)
        else:
            hi = (k + 1) * loop_s + lag_window_s
            end = cursor
            for j in range(cursor, len(hyp)):
                if first[j] < hi:
                    end = j + 1
            hidx = list(range(cursor, end))
            s_, d_, i_, pairs, used = metrics.align_prefix(rw, [hyp[j] for j in hidx])
        cursor += used
        S += s_; D += d_; I += i_  # noqa: E702
        for r, h in pairs:
            lags.append(since[hidx[h]] - re_[r]); first_lags.append(first[hidx[h]] - re_[r]); lag_at.append(re_[r])  # noqa: E702
            dlags.append(dsince[hidx[h]] - re_[r])
    windows = []
    series = obs["series"]
    nwin = int((loop_s * loops) // window_s) + 1
    for w in range(nwin):
        a, b = w * window_s, (w + 1) * window_s
        lw = [x for x, at in zip(lags, lag_at) if a <= at < b]
        dw = [x for x, at in zip(dlags, lag_at) if a <= at < b]
        rs = [r for t, _c, r in series if a <= t < b]
        cs = [(t, c) for t, c, _r in series if a <= t < b and c is not None]
        cps = (cs[-1][1] - cs[0][1]) / (cs[-1][0] - cs[0][0]) if len(cs) > 1 and cs[-1][0] > cs[0][0] else None
        windows.append({"from_s": a, "lag": summarise_lags(lw), "dlag": summarise_lags(dw),
                        "rss_mb_last": round(rs[-1], 1) if rs else None,
                        "cpu_cores": round(cps, 3) if cps is not None else None})
    sc = {"lags": lags, "first_lags": first_lags, "display_lags": dlags, "wer": (S + D + I) / len(ref_words) if ref_words else None,
          "ref_words": len(ref_words), "sub": S, "del": D, "ins": I, "matched": len(lags),
          "revisions_words": tl.rev_words, "revisions_display": tl.rev_display, "updates": tl.updates,
          "prefix_violations": tl.prefix_violations, "visible_rewrites": tl.visible_rewrites,
          "rewrite_ages": [d - f for d, f in zip(dsince, first)],
          "display_only_ages": [d - s for d, s in zip(dsince, since)],
          "display": tl.display(), "has_punct": None, "has_mixed_case": None,
          "alignment": "full" if full else f"per-loop, in order, lag window {lag_window_s:g} s"}
    d = tl.display()
    sc["has_punct"] = any(c in d for c in ".,?!")
    sc["has_mixed_case"] = any(c.islower() for c in d) and any(c.isupper() for c in d)
    return sc, windows


OFFLINE_TOOLS = ("tools/gate_scores.py", "tools/gate_replay.py", "tools/punct_replay.py")
_RT_LOCK = None


def take_realtime_lock():
    """One harness/run.py at a time on this host, mechanically: an exclusive
    flock on $CACHE/realtime.lock held for the life of the process (so
    gate.sh, freeze.sh or a hand-typed run cannot start a second real-time
    stage beside a running one), and no start while one of the spike's heavy
    offline tools runs. Returns None, or why it refuses."""
    global _RT_LOCK
    os.makedirs(CACHE, exist_ok=True)
    f = open(os.path.join(CACHE, "realtime.lock"), "a+")
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return f"another harness/run.py holds {os.path.join(CACHE, 'realtime.lock')}"
    me = os.getpid()
    for p in psutil.process_iter(["pid", "cmdline"]):
        cl = p.info.get("cmdline") or []
        if p.info["pid"] != me and cl and "python" in os.path.basename(cl[0]) and \
                any(x.endswith(t) for x in cl[1:] for t in OFFLINE_TOOLS):
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            f.close()
            return f"an offline tool is running (pid {p.info['pid']}: {' '.join(cl)[:160]})"
    _RT_LOCK = f
    return None


def main():
    global HOST, REV, CODE
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--engines", required=True, help="comma list; known: " + ", ".join(ENGINES))
    ap.add_argument("--threads", default="1,2,4")
    ap.add_argument("--items", default="", help="comma list of corpus item ids (default: all)")
    ap.add_argument("--out", default=os.path.join(SPIKE, "results"))
    ap.add_argument("--label", default="")
    ap.add_argument("--cpus", default="", help="taskset CPU list for the engine, e.g. 2-5")
    ap.add_argument("--media-load", action="store_true", help="run 2x D25 opusenc pipelines during every run")
    ap.add_argument("--media-streams", type=int, default=2)
    ap.add_argument("--media-cpus", default="", help="taskset CPU list for the media load")
    ap.add_argument("--tail-s", type=float, default=2.0)
    ap.add_argument("--punct-mode", choices=list(punct_policy.MODES), default=None,
                    help="punctuation policy for zipformer-en-int8+punct (default every); README.md 'Punctuation modes'")
    ap.add_argument("--punct-opts", default=None, help="policy parameters, e.g. M=1,L=8,H=0.8 (punct_policy.DEFAULTS)")
    ap.add_argument("--gate-opts", default=None,
                    help="override parameters of a +gate-* preset, e.g. SV=0.3,D=0.8 (engines/event_gate.py DEFAULTS)")
    ap.add_argument("--raw-ts", action="store_true",
                    help="sherpa child: add per-word token-timestamp spans to the raw lines (ungated control for "
                         "tools/gate_replay.py; changes no other line); gated presets always have them")
    ap.add_argument("--rule1", type=float, default=ENDPOINT_RULES_S[0])
    ap.add_argument("--rule2", type=float, default=ENDPOINT_RULES_S[1])
    ap.add_argument("--rule3", type=float, default=ENDPOINT_RULES_S[2])
    ap.add_argument("--allow-unverified-refs", action="store_true",
                    help="score against references not marked human_verified (every result is flagged)")
    ap.add_argument("--contended-cores", type=float, default=0.5,
                    help="flag HOST_CONTENDED when other processes used more than this many cores on average")
    ap.add_argument("--long-hours", type=float, default=0, help="loop the --items audio for this long in ONE engine process")
    ap.add_argument("--window-s", type=float, default=600)
    ap.add_argument("--long-lag-window-s", type=float, default=30.0,
                    help="per-loop alignment of very long runs: how late after its loop a word may become final and still be scored")
    ap.add_argument("--eof-backlog-s", type=float, default=1.0,
                    help="flag BACKLOG_AT_EOF when the last text, or the engine's exit, comes more than this long after end of input")
    ap.add_argument("--appliance-log", default="",
                    help="file the running appliance media process's JSON log is appended to; frame drops and encoder "
                         "stops in each run's window are recorded (criterion 3)")
    ap.add_argument("--appliance-log-settle-s", type=float, default=3.0)
    ap.add_argument("--load-report", default="",
                    help="step 6: the patron-loadgen report (--out) these rows run under. It is written only when the "
                         "generator stops, so it is only recorded here (load_report_declared; a relative path is "
                         "read by rescore.py from the results file's directory); rescore.py checks each row "
                         "against it afterwards (harness/load_report.py)")
    ap.add_argument("--allow-concurrent", action="store_true",
                    help="start even while another run.py or an offline spike tool runs (rows will be contended; "
                         "never for a measurement)")
    args = ap.parse_args()

    if not args.allow_concurrent:
        why = take_realtime_lock()
        if why:
            sys.exit(f"run.py: REFUSING: {why}. Run one real-time stage at a time, and no offline work beside it.")

    spike_results = os.path.join(SPIKE, "results")
    if inside(args.out, REPO) and not inside(args.out, spike_results):
        sys.exit(f"run.py: REFUSING --out {args.out}: inside the repository but not under {spike_results} "
                 f"(the only git-ignored place for results, transcripts and engine stderr)")
    HOST, REV, CODE = host_facts(), repo_rev(), code_hashes()
    engines = [x for x in args.engines.split(",") if x]
    for n in engines:
        if n not in ENGINES:
            sys.exit(f"run.py: unknown engine {n}")
        punct_config(n, args)  # refuses a bad --punct-opts, or one given to a fixed preset, before anything runs
        gate_config(n, args)   # refuses a bad --gate-opts, or one given to an engine without a gate
    threads = [int(x) for x in args.threads.split(",") if x]
    items = load_corpus(args.corpus, [x for x in args.items.split(",") if x])
    speech = [i for i in items if i["kind"] == "speech"]
    for i in speech:
        if not i.get("ref_path"):
            sys.exit(f"run.py: speech item {i['id']} has no reference timing file")
        ref = load_ref(i)[0]  # refuses an unbound (no audio sha256), mismatched or invalid reference outright
        if not refs_tool.verified(ref) and not args.allow_unverified_refs:
            sys.exit(f"run.py: REFUSING - {i['ref_path']} is not a human-verified reference.\n"
                     f"  Correct it (tools/refs.py labels -> edit in Audacity -> tools/refs.py import --draft DRAFT --verified-by NAME),\n"
                     f"  or pass --allow-unverified-refs to get results that are flagged REFERENCE_NOT_HUMAN_VERIFIED.")
    os.makedirs(args.out, exist_ok=True)
    private = os.path.join(args.out, "private")
    os.makedirs(private, exist_ok=True)
    HOST["pip_freeze"], HOST["sherpa_onnx_version"] = pip_freeze()  # as installed now, not at fetch time
    run_tag = dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    jl = os.path.join(args.out, f"results-{run_tag}.jsonl")
    if args.long_hours > 0:
        if len({i["kind"] for i in items}) != 1:
            sys.exit("run.py: --long-hours needs items of one kind")
        loop_s = sum(len(read_wav16(i["audio_path"])) / 32000.0 for i in items)
        loops = max(1, round(args.long_hours * 3600 / loop_s))
        plan = [(n, t, items, loops) for n in engines for t in threads]
    else:
        plan = [(n, t, [i], 1) for n in engines for t in threads for i in items]
    for n, t, its, loops in plan:
        print(f"[run] {n} threads={t} items={[i['id'] for i in its]} loops={loops}"
              f"{' +media-load' if args.media_load else ''}", file=sys.stderr, flush=True)
        rec = one(args, n, t, its, args.out, private, run_tag, loops)
        with open(jl, "a") as f:
            f.write(json.dumps(rec) + "\n")
        lag = rec.get("word_lag_s") or {}
        print(f"      lag p50={lag.get('p50')} p95={lag.get('p95')} wer={rec.get('wer')} "
              f"false/10min={rec.get('false_words_per_10min')} cpu={rec['cpu_core_s_per_audio_s']} rtf={rec['rtf']} "
              f"{'' if rec.get('gate_held_words') is None else 'held=' + str(rec['gate_held_words']) + ' held_ref=' + str(rec.get('gate_held_ref_words')) + ' '}"
              f"rss={rec['peak_rss_mb']} flags={rec['flags']}", file=sys.stderr, flush=True)
    print(jl)


HOST, REV, CODE = {}, None, {}
if __name__ == "__main__":
    main()

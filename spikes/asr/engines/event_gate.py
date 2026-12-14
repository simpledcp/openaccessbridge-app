"""The gate core for the ASR spike (D47 "The gate holds back words only when nobody is speaking").

Imported by engines/sherpa_engine.py (the measured child) and by
tools/gate_replay.py (offline), so the replay runs the IDENTICAL decision code.
Pure: no clock, no I/O, no model. Every time is an integer count of 16 kHz
SAMPLES (audio fed), never wall time, so the child and a replay that sees the
same raw lines and the same evidence make the same decisions.

What it decides. The engine keeps decoding all audio; the gate decides, per
raw word the transducer writes, whether the word is SHOWN (passed on to the
punctuation policy and the display) or HELD (never shown). Decisions are final.
A word that is still undecided blocks every later word, so the gated text the
policy sees only ever grows by appending, in the transducer's order (the raw
tail word may still grow, "AM" -> "AMERICAN", exactly as without a gate).

Inputs:
  update(words, spans, a)   the open segment's raw words (greedy search only
                            appends words and grows the tail word) and, per word,
                            (t0, t1) = absolute audio seconds of its first and
                            last token (sherpa-onnx token timestamps, rounded to
                            1 ms by the caller), or None; a = samples fed. A word
                            seen for the first time gets first-appearance a.
  add_unit(src, start, end, sp, ns=None)
                            one unit of evidence from source src ("vad" or
                            "tag"), covering samples [start, end), available
                            once `end` samples have been fed; sp = speech
                            evidence (VAD: 1/0 = the detector said speech or
                            not; tagger: max(speech_family, voice_other
                            [, singing_family if SING=1]), rounded to 1e-4),
                            ns = non-speech evidence (tagger only: max over the
                            Music subtree and every label outside the speech,
                            voice, music and singing families, rounded to 1e-4).
  tick(a)                   decide what can be decided at a; returns the
                            indices newly decided.
  end(a)                    the segment ended (endpoint or EOF): tick, then
                            every undecided word is SHOWN (fail open), and the
                            segment's record is returned and cleared.
  gated()                   the shown words, in order, up to the first undecided
                            word: the text the punctuation policy is driven with.

Evidence window of a word (README.md "Music gate"): the span
[t0 - PRE, t1 + POST], where t0/t1 come from the transducer's token
timestamps. An ad-hoc check during the build, on the dev-host clips, found
the first token's timestamp lagging the reference word start by p50
0.36-0.40 s (p95 up to 0.64 s) and the last token's lagging the word end by
p50 0.16 s [UNRECORDED: no run or tool kept it; `tools/gate_replay.py tslag`
re-measures it on the control, `gate.sh prescreen` runs it first], hence PRE
0.6 s and POST 0 by default. A word without timestamps (never seen so far) is
placed at a_first - FALLBACK_LAG (the median first-appearance minus
first-token time in that same unrecorded check, 0.39 s). A unit COVERS the word when its span overlaps the
evidence window (start < x1 and end > x0).

The rule (speech-conditioned by construction; music never holds a word):
  S  shown: some unit of any source in the gate's kind covering the word has
     sp >= its threshold (tag: ST; vad: the detector's own decision, SV being
     the detector's threshold). Checked first, every tick.
  H  held: the word is CLOSED (a later word exists in its segment, or the
     segment has ended: until then the transducer may still append tokens to
     it, "A" -> "AMERICAN", and its span may grow over audio not yet judged),
     every source in the kind is COMPLETE for the word (no later unit can
     cover it: last_end + hop - win >= x1), every source has at least one unit
     covering it, every such unit has sp below threshold, and, when N > 0, some
     tagger unit covering it has ns >= N. For kind "vad+tag" that means both
     detectors missed it. An open tail word whose evidence says H waits
     (undecided; its span keeps following its tokens) and is shown at its
     deadline if it is not closed by then.
  N  shown, no evidence: complete, but some source in the kind has no unit
     covering the word (e.g. the tagger's first W seconds); it abstains, so the
     word is shown.
  U  shown: low speech, but N > 0 and no tagger unit had ns >= N.
  F  shown, fail open: still undecided once a >= a_first + D.
  E  shown, fail open: still undecided when its segment ended.
  P  shown, fail open: the evidence for its window had already been pruned
     (never expected: units are kept for KEEP_S of audio).
An evidence decision (S/H/N/U) taken at the same tick as the deadline wins.

Parameters (--gate-opts, e.g. "SV=0.5,PRE=0.6,D=1"; DEFAULTS per kind):
  SV   VAD detector threshold (Silero v6.2 via sherpa-onnx is_speech(), min
       speech/silence 1e-6 s); must be one of tools/gate_scores.py's bank
       thresholds 0.05..0.95 so a replay reads the same bit
  ST   tagger speech threshold
  N    tagger non-speech evidence a hold also needs (0 = not needed)
  SING 1 = singing_family counts as speech evidence (never held as non-speech)
  PRE, POST  evidence window around the token span (s)
  D    deadline after first appearance (audio s); undecided -> shown
  W, HOP  tagger trailing window and hop (s)
"""
import collections

SR = 16000
KINDS = ("vad", "tag", "vad+tag")
SOURCES = {"vad": ("vad",), "tag": ("tag",), "vad+tag": ("vad", "tag")}
_VAD = {"SV": 0.5}
_TAG = {"ST": 0.2, "N": 0.0, "SING": 0, "W": 0.96, "HOP": 0.32}
_WIN = {"PRE": 0.6, "POST": 0.0, "D": 1.0}
DEFAULTS = {"vad": dict(_VAD, **_WIN), "tag": dict(_TAG, **_WIN), "vad+tag": dict(_VAD, **_TAG, **_WIN)}
_TYPES = {"SV": float, "ST": float, "N": float, "SING": int, "PRE": float, "POST": float, "D": float,
          "W": float, "HOP": float}
BANK = [round(0.05 * i, 2) for i in range(1, 20)]   # tools/gate_scores.py's VAD bank
FALLBACK_LAG = 0.39   # s: a_first minus first-token time, p50 on the dev-host clips (unrecorded; see tslag)
KEEP_S = 30.0         # s of evidence kept behind the newest unit
SHOWN = "SNUFEP"
CODES = "SHNUFEP"
STAT_KEYS = ("words", "held", "shown_speech", "shown_no_evidence", "shown_no_nonspeech", "fail_open_deadline",
             "fail_open_end", "fail_open_pruned", "order_violation", "words_shrank")


def parse_opts(kind, s):
    """'SV=0.5,D=1' -> the kind's full parameter dict (defaults filled), validated."""
    if kind not in DEFAULTS:
        raise ValueError(f"unknown gate kind {kind} (known: {', '.join(KINDS)})")
    out = dict(DEFAULTS[kind])
    for part in (s or "").split(","):
        part = part.strip()
        if not part:
            continue
        k, _, v = part.partition("=")
        k = k.strip()
        if k not in out:
            raise ValueError(f"--gate-opts: {k} is not a parameter of gate kind {kind} (known: {sorted(out)})")
        out[k] = _TYPES[k](v)
    if "SV" in out and out["SV"] not in BANK:
        raise ValueError(f"SV must be one of {BANK} (tools/gate_scores.py's bank, so a replay reads the same bit)")
    if "ST" in out and not 0.0 < out["ST"] <= 1.0:
        raise ValueError("ST must be in (0, 1]")
    if "N" in out and not 0.0 <= out["N"] < 1.0:
        raise ValueError("N must be in [0, 1)")
    if "SING" in out and out["SING"] not in (0, 1):
        raise ValueError("SING must be 0 or 1")
    for k, lo, hi in (("PRE", 0.0, 3.0), ("POST", 0.0, 3.0), ("D", 0.01, 5.0)):
        if not lo <= out[k] <= hi:
            raise ValueError(f"{k} must be in [{lo}, {hi}]")
    if "W" in out:
        if not 0.16 <= out["W"] <= 10.0 or not 0.0 < out["HOP"] <= out["W"]:
            raise ValueError("need 0.16 <= W <= 10 and 0 < HOP <= W")
    return out


def opts_str(p):
    return ",".join(f"{k}={p[k]:g}" if isinstance(p[k], float) else f"{k}={p[k]}" for k in sorted(p))


def samples(t):
    return int(round(t * SR))


class Source:
    """One evidence stream: units of `win` samples ending every `hop` samples
    from `first_end` on (VAD frames: win 576, hop 512, first_end 576; tagger:
    win W, hop HOP, first_end = ceil(W/HOP)*HOP). thr = the sp a unit needs to
    count as speech."""

    def __init__(self, name, win, hop, first_end, thr):
        self.name, self.win, self.hop, self.thr = name, win, hop, thr
        self.first_end = first_end
        self.last_end = first_end - hop    # virtual unit before the first
        self.units = collections.deque()   # (start, end, sp, ns), by end
        self.pruned_to = None              # units ending at or before this were dropped

    def add(self, start, end, sp, ns):
        if end <= self.last_end:
            raise ValueError(f"{self.name}: unit ending at {end} not after {self.last_end}")
        self.units.append((start, end, sp, ns))
        self.last_end = end

    def complete(self, x1):
        """No unit still to come can overlap [.., x1): the next one starts at or after x1."""
        return self.last_end + self.hop - self.win >= x1

    def covering(self, x0, x1):
        return [u for u in self.units if u[0] < x1 and u[1] > x0]

    def prune(self, before):
        while self.units and self.units[0][1] <= before:
            self.units.popleft()
            self.pruned_to = before


def make_sources(kind, params, vad_win=576, vad_hop=512):
    """The Source objects for a kind, from its parameters (VAD framing as
    sherpa-onnx's Silero v6.2 frames it: window_size() 576 = 512 + 64 context)."""
    out = {}
    if "vad" in SOURCES[kind]:
        out["vad"] = Source("vad", vad_win, vad_hop, vad_win, 0.5)
    if "tag" in SOURCES[kind]:
        w, h = samples(params["W"]), samples(params["HOP"])
        out["tag"] = Source("tag", w, h, -(-w // h) * h, params["ST"])
    return out


class Gate:
    def __init__(self, kind, params, sources=None):
        self.kind, self.p = kind, dict(params)
        self.src = sources if sources is not None else make_sources(kind, params)
        if set(self.src) != set(SOURCES[kind]):
            raise ValueError(f"gate kind {kind} needs sources {SOURCES[kind]}, got {sorted(self.src)}")
        self.pre, self.post, self.dl = samples(self.p["PRE"]), samples(self.p["POST"]), samples(self.p["D"])
        self.fallback = samples(FALLBACK_LAG)
        self.N = self.p.get("N", 0.0)
        self.st = collections.Counter({k: 0 for k in STAT_KEYS})
        self._reset()

    def _reset(self):
        # per word: [text, a_first, x0, x1, code, a_dec, a_rel]
        self.w = []
        self.rel = 0          # words [0, rel) are decided
        self._last_gated = []
        self._ending = False  # end() is deciding: every word of the segment is closed

    # ---------------------------------------------------------------- inputs
    def _span(self, j, span, a_first):
        if span is None:
            c = a_first - self.fallback
            return c - self.pre, c + self.post
        return samples(span[0]) - self.pre, samples(span[1]) + self.post

    def update(self, words, spans, a):
        if len(words) < len(self.w):
            self.st["words_shrank"] += 1      # greedy search never removes words; kept as they were
        for j, txt in enumerate(words):
            sp = spans[j] if spans is not None and j < len(spans) else None
            if j < len(self.w):
                rec = self.w[j]
                rec[0] = txt
                if rec[4] is None:            # the span may still grow while the word is undecided
                    rec[2], rec[3] = self._span(j, sp, rec[1])
            else:
                x0, x1 = self._span(j, sp, a)
                self.w.append([txt, a, x0, x1, None, None, None])
                self.st["words"] += 1

    def add_unit(self, src, start, end, sp, ns=None):
        s = self.src[src]
        s.add(start, end, sp, ns)
        lo = end - samples(KEEP_S)
        if lo > 0:
            s.prune(lo)

    # ---------------------------------------------------------------- decisions
    def _decide(self, rec, a, closed=True):
        x0, x1 = rec[2], rec[3]
        cov = {}
        for name, s in self.src.items():
            if s.pruned_to is not None and x0 < s.pruned_to:
                return "P"
            cov[name] = s.covering(x0, x1)
            if any(u[2] >= s.thr for u in cov[name]):
                return "S"
        if all(s.complete(x1) for s in self.src.values()):
            if any(not cov[n] for n in self.src):
                return "N"
            if self.N > 0 and not any(u[3] is not None and u[3] >= self.N for u in cov.get("tag", [])):
                return "U"
            if closed:
                return "H"
            # an open tail word may still grow: no hold yet (showing is always allowed)
        if a >= rec[1] + self.dl:
            return "F"
        return None

    _STAT = {"S": "shown_speech", "H": "held", "N": "shown_no_evidence", "U": "shown_no_nonspeech",
             "F": "fail_open_deadline", "E": "fail_open_end", "P": "fail_open_pruned"}

    def tick(self, a):
        new = []
        last = len(self.w) - 1
        for j in range(self.rel, len(self.w)):
            rec = self.w[j]
            if rec[4] is not None:
                continue
            c = self._decide(rec, a, self._ending or j < last)
            if c is not None:
                rec[4], rec[5] = c, a
                self.st[self._STAT[c]] += 1
                new.append(j)
        self._release(a)
        return new

    def _release(self, a):
        while self.rel < len(self.w) and self.w[self.rel][4] is not None:
            rec = self.w[self.rel]
            if rec[4] in SHOWN:
                rec[6] = a
            self.rel += 1

    def gated(self):
        g = [r[0] for r in self.w[:self.rel] if r[4] in SHOWN]
        old = self._last_gated
        # self-check: append-only at word level, the old last word may only have grown
        if len(g) < len(old) or any(g[k] != old[k] for k in range(len(old) - 1)) or \
                (old and not g[len(old) - 1].startswith(old[-1])):
            self.st["order_violation"] += 1
        self._last_gated = g
        return g

    def end(self, a):
        """Segment end: decide what can be decided, show the rest (fail open);
        returns the segment's record and clears it."""
        self._ending = True
        self.tick(a)
        for rec in self.w[self.rel:]:
            if rec[4] is None:
                rec[4], rec[5] = "E", a
                self.st["fail_open_end"] += 1
        self._release(a)
        out = self.record()
        self._reset()
        return out

    def record(self):
        """The open segment's decisions: dec (one code per word), first/at/rel
        (samples), held [[index, text]]."""
        return {"n": len(self.w), "dec": "".join(r[4] or "?" for r in self.w),
                "first": [r[1] for r in self.w], "at": [r[5] for r in self.w], "rel": [r[6] for r in self.w],
                "held": [[j, r[0]] for j, r in enumerate(self.w) if r[4] == "H"]}

    def stats(self):
        return {k: int(self.st[k]) for k in STAT_KEYS}


def group_tokens(tokens, timestamps, start_time):
    """sherpa-onnx token list -> (words, spans): a token beginning with a space
    (or U+2581) starts a word; span = (first token time, last token time),
    absolute (start_time + timestamp), rounded to 1 ms."""
    words, spans, new = [], [], True
    for tok, ts in zip(tokens, timestamps):
        t = round(start_time + ts, 3)
        lead = tok[:1] in (" ", "▁")
        body = tok.lstrip(" ▁")
        if lead or not words:
            new = True
        if not body:
            continue
        if new:
            words.append(body)
            spans.append([t, t])
            new = False
        else:
            words[-1] += body
            spans[-1][1] = t
    return words, spans


def blocks(total, block=160):
    """The child's block ends for `total` samples fed: block, 2*block, ...,
    and a final partial block at total."""
    out = list(range(block, total, block))
    if total > 0:
        out.append(total)
    return out


def drive(gate, raw_lines, units, total, block=160):
    """Re-drive a gate exactly as the child does, from its raw lines and the
    evidence units (both on the sample grid).

    raw_lines: [(a_samples, words, spans, end[, seg])] in the child's order
    (spans per word or None). units: [(src, start, end, sp, ns)]. total:
    samples the child was fed (audio + tail). In each block the child applies
    the raw change (update), then adds every unit whose end <= samples fed,
    then ticks; at a segment end (an end line at that block) it then calls
    end(). Yields ("tick", a, newly decided, gated, seg) per block and ("end",
    a, record, shown words of the segment, seg) per segment end; seg = the seg
    of the last line applied (None without seg in the lines)."""
    us = sorted(units, key=lambda u: (u[2], u[0]))
    ui = li = 0
    seg = None
    if raw_lines and raw_lines[-1][0] > total:
        raise ValueError(f"raw line at {raw_lines[-1][0]} after the end of input {total}")
    for s in blocks(total, block):
        ends = []
        while li < len(raw_lines) and raw_lines[li][0] <= s:
            a, words, spans, end = raw_lines[li][:4]
            if a != s:
                raise ValueError(f"raw line at sample {a} is not on the block grid (next block {s})")
            lseg = raw_lines[li][4] if len(raw_lines[li]) > 4 else None
            if end:
                ends.append((a, words, spans, lseg))
            else:
                gate.update(words, spans, a)
                seg = lseg
            li += 1
        while ui < len(us) and us[ui][2] <= s:
            gate.add_unit(*us[ui])
            ui += 1
        new = gate.tick(s)
        yield "tick", s, new, gate.gated(), seg
        for a, words, spans, lseg in ends:
            gate.update(words, spans, a)
            rec = gate.end(a)
            yield "end", a, rec, [w for w, c in zip(words, rec["dec"]) if c in SHOWN], lseg

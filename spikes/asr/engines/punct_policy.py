"""Punctuation commit policies for the ASR spike (D47 "punctuation freeze policy").

Imported by engines/sherpa_engine.py (the measured child) and by
tools/punct_replay.py / tools/punct_selfcheck.py (offline), so the replay runs
the IDENTICAL policy code. Pure: no clock, no I/O, no model. A policy sees

  step(raw_text, a_s)  - the transducer's raw text for the open segment changed
  tick(a_s)            - a 10 ms block passed and the raw text did not change
  end(raw_text, a_s, reason=None)
                       - the segment ended: reason "silence" (endpoint rule 1/2),
                         "forced" (rule 3, the segment-length limit), "eof",
                         or None (unknown: the policy behaves as for "forced")

where a_s = audio samples fed / 16000 (never wall time), and calls the model
through the `model` callable given at construction:

  model(list_of_lower_case_words) -> list of output tokens

(the child wraps sherpa-onnx OnlinePunctuation.add_punctuation_with_case and
times it). Each call returns a list of emissions {text, stable, final} for the
open segment: `text` is the segment's full displayed text, `stable` the number
of leading display tokens the policy promises never to change again.

The policy is therefore a pure function of the raw event sequence, its sample
positions, the end reasons and the model's output; the model is deterministic at
num_threads=1, so tools/punct_replay.py --verify can re-drive a real-time run
and must reproduce the child's text sequence exactly.

Modes (README.md "Punctuation modes" has the prose):

  none          no punctuation model: raw text; revises=false
  every         the whole open segment re-punctuated on every change (the
                baseline control); revises=true
  endpoint      raw text, punctuated once at segment end; revises=true
  freeze-append append-only display: a word is shown once the next raw word
                starts, its mark decided M words later (M in {0,1}) and
                appended to it; a stall of H audio-seconds shows the tail;
                model input bounded to L context + MAXNEW+2 words; revises=false
  freeze-tail   freeze-append + the uncommitted tail word shown provisionally
                (cased, no mark); only the display's LAST token may change;
                revises=true
  freeze-prov   design 1: the model's guess for the whole open segment shown
                provisionally; a word freezes after K calls that saw it as
                non-tail, or Tcap audio-seconds; revises=true

"revises" (D47 engine contract): false only if EVERY update of a segment is a
string-prefix extension of the previous one as displayed (casing and
punctuation included). A mode that may change even the last displayed token
declares true; its "stable" count says which prefix is final.
"""
import collections
import difflib

MARKS = ".,?!;:"
STOPS = ".?!"
CLOSERS = "\"'”’)]"
I_WORDS = {"i", "i'm", "i'll", "i've", "i'd"}

MODES = ("every", "endpoint", "freeze-append", "freeze-tail", "freeze-prov")
DEFAULTS = {
    "none": {}, "every": {}, "endpoint": {},
    "freeze-append": {"M": 1, "L": 8, "H": 0.8, "MAXNEW": 8},
    "freeze-tail": {"M": 0, "L": 12, "H": 0.8, "MAXNEW": 8},
    "freeze-prov": {"K": 2, "Tcap": 0.7, "Wn": "whole"},
}
REVISES = {"none": False, "every": True, "endpoint": True,
           "freeze-append": False, "freeze-tail": True, "freeze-prov": True}
# Opt-in casing variants, added AFTER the decision rule was applied (patron review;
# off unless given, so every pre-registered configuration is unchanged and its
# label and parameters stay as recorded):
#   SEGCAP=1  capitalise a segment's first word when the previous segment ended
#             at a SILENCE endpoint (like rule (a); no synthetic stop is added)
#   CAPSLC=1  lower-case a model token whose body is 3+ letters, all upper case
#             (O'CLOCK), before rules (a)-(c); I-forms kept. Lower-cases real
#             acronyms (NASA) too.
OPTIN = {"freeze-append": {"SEGCAP": 0, "CAPSLC": 0}, "freeze-tail": {"SEGCAP": 0, "CAPSLC": 0},
         "freeze-prov": {"SEGCAP": 0, "CAPSLC": 0}}
_TYPES = {"M": int, "L": int, "MAXNEW": int, "K": int, "H": float, "Tcap": float, "SEGCAP": int, "CAPSLC": int}
EPS = 1e-6
STAT_KEYS = ("frozen_conflict", "prefix_violation", "case_override", "deferred_mark",
             "punct_mismatch", "stall_fired")


def parse_opts(mode, s):
    """'M=1,L=8,H=0.8' -> {'M': 1, 'L': 8, 'H': 0.8, 'MAXNEW': 8} (defaults filled)."""
    if mode not in DEFAULTS:
        raise ValueError(f"unknown punct mode {mode}")
    out = dict(DEFAULTS[mode])
    for part in (s or "").split(","):
        part = part.strip()
        if not part:
            continue
        k, _, v = part.partition("=")
        k = k.strip()
        if k not in out and k not in OPTIN.get(mode, {}):
            raise ValueError(f"--punct-opts: {k} is not a parameter of {mode} "
                             f"(known: {sorted(set(out) | set(OPTIN.get(mode, {}))) or 'none'})")
        if k == "Wn":
            out[k] = "whole" if v.strip() == "whole" else int(v)
        else:
            out[k] = _TYPES[k](v)
    for k in ("M", "SEGCAP", "CAPSLC"):
        if k in out and out[k] not in (0, 1):
            raise ValueError(f"{k} must be 0 or 1")
    for k in ("L", "MAXNEW", "K"):
        if k in out and out[k] < (0 if k == "L" else 1):
            raise ValueError(f"{k} out of range")
    if isinstance(out.get("Wn"), int) and out["Wn"] < 0:
        raise ValueError("Wn out of range")
    return out


def opts_str(params):
    return ",".join(f"{k}={params[k]}" for k in sorted(params))


def split_tok(tok):
    """'word,"' is not split specially; trailing run of .,?!;: -> (body, mark):
    mark = the run's FIRST character, ; and : mapped to ','."""
    i = len(tok)
    while i > 0 and tok[i - 1] in MARKS:
        i -= 1
    run = tok[i:]
    mark = run[:1]
    if mark and mark in ";:":
        mark = ","
    return tok[:i], mark


def ends_stop(tok):
    if tok is None:
        return False
    t = tok.rstrip(CLOSERS)
    return bool(t) and t[-1] in STOPS


def _first_alpha(s):
    for i, ch in enumerate(s):
        if ch.isalpha():
            return i
    return -1


def _set_first(s, upper):
    i = _first_alpha(s)
    if i < 0:
        return s
    return s[:i] + (s[i].upper() if upper else s[i].lower()) + s[i + 1:]


def end_reason(seg_s, trailing_s, rule2, rule3):
    """Why a non-empty segment ended, from what the child can see (sherpa-onnx
    does not say which endpoint rule fired): "forced" when the segment had run
    for at least rule3 - 0.5 s and the transducer's text last changed less
    than rule2 s before the end (rule 3, the length limit: often mid-sentence,
    even mid-word), else "silence" (rules 1/2). trailing_s is measured from the
    last raw text change, which is a little after the word's audio, so it
    under-reads the true silence."""
    return "forced" if seg_s >= rule3 - 0.5 and trailing_s < rule2 else "silence"


def _all_caps(body):
    letters = [ch for ch in body if ch.isalpha()]
    return len(letters) >= 3 and all(ch.isupper() for ch in letters) and body.lower() not in I_WORDS


def case_word(body, prev_tok, pm, stats=None, cap=False, capslc=False):
    """The common casing rule for a word being committed (or shown first after
    the committed text). prev_tok = last committed/displayed token of the
    stream (None at stream start); pm = the model's token for the previous
    word in THIS call (None if it was not in the input). Opt-in: cap = this is
    a segment's first word after a silence endpoint (SEGCAP), treated like (a);
    capslc = lower-case an all-caps body of 3+ letters first (CAPSLC)."""
    if capslc and _all_caps(body):
        if stats is not None:
            stats["case_override"] += 1
        body = body.lower()
    if cap or prev_tok is None or ends_stop(prev_tok):                # (a)
        return _set_first(body, True)
    i = _first_alpha(body)
    if (pm is None or ends_stop(pm)) and i >= 0 and body[i].isupper() and body.lower() not in I_WORDS:  # (b)
        if stats is not None:
            stats["case_override"] += 1
        return _set_first(body, False)
    return body                                                      # (c)


class Base:
    revises = True
    mode = "?"

    def __init__(self, model=None, SEGCAP=0, CAPSLC=0):
        self.model = model
        self.st = collections.Counter({k: 0 for k in STAT_KEYS})
        self._last = None  # (text, stable) last emitted in the open segment
        self.segcap, self.capslc = bool(SEGCAP), bool(CAPSLC)
        self.after_silence = False  # the previous segment ended at a silence endpoint

    def _seg_cap(self, j):
        """SEGCAP: capitalise word j of the open segment (j == 0 only) after a silence endpoint."""
        return self.segcap and self.after_silence and j == 0

    def _ended(self, reason):
        self.after_silence = reason == "silence"

    def stats(self):
        return {k: int(self.st[k]) for k in STAT_KEYS}

    def call(self, words):
        """Model over `words` (lower case); returns one (body, mark, token) per
        input word. Tokens are matched to words by lower-cased body when the
        counts differ; an unmatched word gets its raw lower-case form, no mark."""
        toks = self.model(words)
        if len(toks) == len(words):
            return [split_tok(t) + (t,) for t in toks]
        self.st["punct_mismatch"] += 1
        bodies = [split_tok(t)[0].lower() for t in toks]
        res = [(w, "", w) for w in words]
        sm = difflib.SequenceMatcher(None, [w.lower() for w in words], bodies, autojunk=False)
        for a, b, size in sm.get_matching_blocks():
            for k in range(size):
                t = toks[b + k]
                res[a + k] = split_tok(t) + (t,)
        return res

    def _emit(self, text, stable, final):
        if not final and (not text or (self._last is not None and self._last == (text, stable))):
            return []
        if not self.revises and self._last is not None and not text.startswith(self._last[0]):
            self.st["prefix_violation"] += 1
        self._last = None if final else (text, stable)
        return [{"text": text, "stable": stable, "final": final}]

    def tick(self, a):
        return []


class Null(Base):
    """No punctuation model: the transducer's raw text. Greedy search never
    changes a non-tail word, so stable = n-1 (n at the end)."""
    revises = False
    mode = "none"

    def step(self, raw, a):
        w = raw.split()
        return self._emit(raw, max(0, len(w) - 1), False)

    def end(self, raw, a, reason=None):
        return self._emit(raw, len(raw.split()), True)


class Every(Base):
    """Baseline control: the whole open segment through the model on every change."""
    mode = "every"

    def _p(self, raw):
        return " ".join(self.model([x.lower() for x in raw.split()]))

    def step(self, raw, a):
        return self._emit(self._p(raw), 0, False)

    def end(self, raw, a, reason=None):
        t = self._p(raw)
        return self._emit(t, len(t.split()), True)


class Endpoint(Base):
    """Raw text while the segment is open; punctuated once at its end."""
    mode = "endpoint"

    def step(self, raw, a):
        return self._emit(raw, 0, False)

    def end(self, raw, a, reason=None):
        t = " ".join(self.model([x.lower() for x in raw.split()]))
        return self._emit(t, len(t.split()), True)


class FreezeAppend(Base):
    """Append-only display (revises=false). Parameters M (mark delay, 0/1),
    L (left context words, across segments), H (stall, audio s), MAXNEW."""
    revises = False
    mode = "freeze-append"
    tail = False

    def __init__(self, model, M=1, L=8, H=0.8, MAXNEW=8, **optin):
        super().__init__(model, **optin)
        self.M, self.L, self.H, self.MAXNEW = M, L, H, MAXNEW
        self.ctx = collections.deque(maxlen=L + 1)  # committed raw words, lower case, across segments
        self.prev_tok = None                        # last committed display token with a decided mark
        self._reset_seg()

    def _reset_seg(self):
        self.F = []         # [body, mark] with mark None = PENDING (only the last entry)
        self.rawF = []
        self.conf = set()
        self.w = []
        self.a_change = None
        self.stalled = False
        self.prov = []
        self._out = None    # (out, s, k0) of the last call, for the provisional tail

    # -- helpers
    def _pending(self):
        return len(self.F) - 1 if self.F and self.F[-1][1] is None else None

    def _decided(self):
        return len(self.F) - (1 if self._pending() is not None else 0)

    def _disp(self, j):
        b, m = self.F[j]
        return b + (m or "")

    def _check_frozen(self, w):
        for j, r in enumerate(self.rawF):
            if (j >= len(w) or w[j] != r) and j not in self.conf:
                self.conf.add(j)
                self.st["frozen_conflict"] += 1

    def _input(self, s, e):
        lc = list(self.ctx)
        if self._pending() is not None and lc:
            lc = lc[:-1]  # the pending word is in ctx already; it is fed as w[s]
        lc = lc[-self.L:] if self.L else []
        return lc, lc + [x.lower() for x in self.w[s:e]]

    def _advance(self, S, D):
        """Show up to S words and decide marks up to D, in calls of at most
        MAXNEW new words. Returns the number of model calls made."""
        w, n = self.w, len(self.w)
        S = min(max(S, len(self.F)), n)
        D = min(D, S)
        calls = 0
        while len(self.F) < S or D > self._decided():
            p = self._pending()
            s = p if p is not None else len(self.F)
            new_hi = min(S, len(self.F) + self.MAXNEW)
            d_hi = min(D, new_hi)
            last = new_hi == S
            e = n if (self.tail and last) else min(n, s + self.MAXNEW + 1 + self.M)
            lc, inp = self._input(s, e)
            out = self.call(inp)
            calls += 1
            k0 = len(lc)
            self._out = (out, s, k0)
            if p is not None and p < d_hi:
                mark = out[k0][1]
                self.F[p][1] = mark
                if mark:
                    self.st["deferred_mark"] += 1
                self.prev_tok = self._disp(p)
            for j in range(len(self.F), new_hi):
                body, mark, _tok = out[k0 + j - s]
                pm = out[k0 + j - s - 1][2] if k0 + j - s - 1 >= 0 else None
                body = case_word(body, self.prev_tok, pm, self.st, self._seg_cap(j), self.capslc)
                dec = j < d_hi
                self.F.append([body, mark if dec else None])
                self.rawF.append(w[j])
                self.ctx.append(w[j].lower())
                if dec:
                    self.prev_tok = body + mark
        return calls

    def _provisional(self, called):
        """freeze-tail: the uncommitted words w[len(F):n), cased, marks stripped."""
        n = len(self.w)
        if not self.tail or len(self.F) >= n:
            self.prov = []
            return
        if not called or self._out is None or self._out[1] + (len(self._out[0]) - self._out[2]) < n:
            p = self._pending()
            s = p if p is not None else len(self.F)
            lc, inp = self._input(s, n)
            self._out = (self.call(inp), s, len(lc))
        out, s, k0 = self._out
        prev = self._disp(len(self.F) - 1) if self.F else self.prev_tok
        prov = []
        for j in range(len(self.F), n):
            body = out[k0 + j - s][0]
            pm = out[k0 + j - s - 1][2] if k0 + j - s - 1 >= 0 else None
            body = case_word(body, prev, pm, None, self._seg_cap(j), self.capslc)
            prov.append(body)
            prev = body
        self.prov = prov

    def _text(self):
        return " ".join([self._disp(j) for j in range(len(self.F))] + self.prov)

    # -- events
    def step(self, raw, a):
        w = raw.split()
        self._check_frozen(w)
        self.w = w
        self.a_change, self.stalled = a, False
        n = len(w)
        called = self._advance(n - 1, n - 1 - self.M)
        self._provisional(called)
        return self._emit(self._text(), self._decided(), False)

    def tick(self, a):
        if self.H is None or self.stalled or self.a_change is None or len(self.F) >= len(self.w):
            return []
        if a - self.a_change < self.H - EPS:
            return []
        self.stalled = True
        self.st["stall_fired"] += 1
        n = len(self.w)
        self._advance(n, n - 1)
        self.prov = []
        return self._emit(self._text(), self._decided(), False)

    def end(self, raw, a, reason=None):
        w = raw.split()
        self._check_frozen(w)
        self.w = w
        n = len(w)
        self._advance(n, n)
        self.prov = []
        em = self._emit(self._text(), self._decided(), True)
        self._reset_seg()
        self._ended(reason)
        return em


class FreezeTail(FreezeAppend):
    """freeze-append + one provisional (uncommitted) tail word; revises=true."""
    revises = True
    mode = "freeze-tail"
    tail = True

    def __init__(self, model, M=0, L=12, H=0.8, MAXNEW=8, **optin):
        super().__init__(model, M=M, L=L, H=H, MAXNEW=MAXNEW, **optin)


class FreezeProv(Base):
    """Design 1: the model's current guess for the open segment is shown; a word
    freezes after K calls that saw it as non-tail, or Tcap audio-seconds after
    it first became non-tail. Grafts: Tcap on audio samples; the common casing
    rule with prev_tok across segments; a frozen-word conflict is counted and
    the frozen token kept (never truncated)."""
    revises = True
    mode = "freeze-prov"

    def __init__(self, model, K=2, Tcap=0.7, Wn="whole", **optin):
        super().__init__(model, **optin)
        self.K, self.Tcap, self.Wn = K, Tcap, Wn
        self.prev_tok = None
        self._reset_seg()

    def _reset_seg(self):
        self.F, self.rawF, self.conf = [], [], set()
        self.w, self.c, self.t0 = [], [], []
        self.out, self.lo = None, 0

    def _check_frozen(self, w):
        for j, r in enumerate(self.rawF):
            if (j >= len(w) or w[j] != r) and j not in self.conf:
                self.conf.add(j)
                self.st["frozen_conflict"] += 1

    def _call(self):
        f = len(self.F)
        self.lo = 0 if self.Wn == "whole" else max(0, f - self.Wn)
        self.out = self.call([x.lower() for x in self.w[self.lo:]])

    def _tok(self, j):
        return self.out[j - self.lo] if j >= self.lo else None

    def _pm(self, j):
        t = self._tok(j - 1) if j - 1 >= self.lo else None
        return t[2] if t else None

    def _freeze_one(self):
        j = len(self.F)
        body, mark, _ = self._tok(j)
        body = case_word(body, self.prev_tok, self._pm(j), self.st, self._seg_cap(j), self.capslc)
        self.F.append(body + mark)
        self.rawF.append(self.w[j])
        self.prev_tok = body + mark

    def _freeze(self, a, by_count):
        n = len(self.w)
        while len(self.F) < n - 1:
            f = len(self.F)
            if by_count and self.c[f] >= self.K:
                self._freeze_one()
            elif self.t0[f] is not None and a - self.t0[f] >= self.Tcap - EPS:
                self.st["stall_fired"] += 1
                self._freeze_one()
            else:
                break

    def _text(self):
        toks = list(self.F)
        f = len(self.F)
        for j in range(f, len(self.w)):
            body, mark, _ = self._tok(j)
            if j == f:
                body = case_word(body, self.prev_tok, self._pm(j), None, self._seg_cap(j), self.capslc)
            toks.append(body + mark)
        return " ".join(toks)

    def step(self, raw, a):
        w = raw.split()
        self._check_frozen(w)
        self.w = w
        n = len(w)
        while len(self.c) < n:
            self.c.append(0)
            self.t0.append(None)
        self._call()
        for i in range(n - 1):
            self.c[i] += 1
            if self.t0[i] is None:
                self.t0[i] = a
        self._freeze(a, True)
        return self._emit(self._text(), len(self.F), False)

    def tick(self, a):
        if self.out is None or len(self.F) >= len(self.w) - 1:
            return []
        f0 = len(self.F)
        self._freeze(a, False)
        if len(self.F) == f0:
            return []
        return self._emit(self._text(), len(self.F), False)

    def end(self, raw, a, reason=None):
        w = raw.split()
        self._check_frozen(w)
        if w != self.w or self.out is None:
            self.w = w
            self._call()
        while len(self.F) < len(self.w):
            self._freeze_one()
        em = self._emit(" ".join(self.F), len(self.F), True)
        self._reset_seg()
        self._ended(reason)
        return em


CLASSES = {"none": Null, "every": Every, "endpoint": Endpoint, "freeze-append": FreezeAppend,
           "freeze-tail": FreezeTail, "freeze-prov": FreezeProv}


def make(mode, model, params=None):
    params = dict(DEFAULTS[mode], **(params or {}))
    cls = CLASSES[mode]
    return cls(model, **params) if params else cls(model)


def drive(policy, raw_events, block=160, sr=16000):
    """Re-drive a policy from raw events exactly as the child does.
    raw_events: [(a_s, raw, end)] or [(a_s, raw, end, reason)] in the order
    the child printed its "raw" lines (reason: the end line's end reason). Ticks are replayed at every block (10 ms = 160 samples) strictly
    between two lines, and at a line's own block when the raw text did not
    change there (an end line not preceded by a step line at the same block),
    which is the order the child calls step/tick/end in.
    Yields (kind, a_s, emissions, i): kind in {step, tick, end}; i = index of
    the raw line (for a tick: of the last line before it, -1 if none)."""
    prev_s = 0
    prev_line_s = None
    for i, ev in enumerate(raw_events):
        a, raw, end = ev[:3]
        reason = ev[3] if len(ev) > 3 else None
        s = int(round(a * sr))
        k = (prev_s // block + 1) * block
        while k < s:
            em = policy.tick(k / sr)
            if em:
                yield "tick", k / sr, em, i - 1
            k += block
        if end:
            if prev_line_s != s:
                em = policy.tick(s / sr)
                if em:
                    yield "tick", s / sr, em, i - 1
            yield "end", a, policy.end(raw, a, reason), i
        else:
            yield "step", a, policy.step(raw, a), i
        prev_s = s
        prev_line_s = s

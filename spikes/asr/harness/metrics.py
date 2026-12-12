"""Scoring for the ASR spike: text normalisation, WER, word lag, revisions.

Everything here is pure (no I/O) so it can be checked by hand.

Definitions (README.md "Metrics" is the prose version):

* Normalised word: lower-case, digits spelled out (num2words), hyphens split,
  every character except a-z and the apostrophe dropped. "Dr." -> "doctor",
  "Mr." -> "mister", "Mrs." -> "missus", "St." -> "saint". Used for WER and for
  matching hypothesis words to reference words.

* Displayed text at time t: the concatenation of every segment's latest text
  (final segments plus the open one), exactly what a patron would be shown.

* A word's EMISSION time: the harness-clock time (seconds after audio sample 0
  was due to be captured) from which the word at that position of the
  normalised displayed text held its FINAL value without changing again. So a
  transducer showing "AM" -> "AMERICAN" -> "AMERICANS" is charged at
  "AMERICANS". Its first-appearance time is reported too, for information.

* WORD LAG = emission time - the word's end time in the reference, for every
  hypothesis word the alignment pairs with an identical reference word.
  Substituted / inserted words have no lag (they count in WER instead).

* DISPLAY-STABLE lag: the same, but the clock stops only when the displayed
  TOKEN carrying the word (with its casing and punctuation) also stopped
  changing. Equal to word lag for engines that never re-case or re-punctuate;
  larger when a punctuation model rewrites words already shown.

* REVISION: an update that changes or removes a word that was NOT the last word
  of the displayed text before that update. Growth of the tail word is not a
  revision. Counted twice: on normalised words (did the WORDS change?) and on
  raw display tokens (did anything the patron saw change, e.g. a punctuation
  model re-casing or re-punctuating earlier words?).

* Percentiles are nearest-rank: p(q) = sorted[ceil(q*n) - 1].
"""
import math
import re

try:
    from num2words import num2words
except ImportError:  # the venv has it; keep the module importable for --help
    num2words = None

_ABBR = {"dr": "doctor", "mr": "mister", "mrs": "missus", "st": "saint", "vs": "versus"}


def _num(m):
    s = m.group(0)
    if num2words is None:
        return " " + s + " "
    try:
        return " " + num2words(int(s)) + " "
    except Exception:
        return " " + s + " "


def norm_words(text):
    t = text.lower().replace("’", "'").replace("-", " ").replace("—", " ")
    t = re.sub(r"\b(dr|mr|mrs|st|vs)\.", lambda m: _ABBR[m.group(1)], t)
    t = re.sub(r"\d+", _num, t)
    t = re.sub(r"[^a-z0-9' ]", " ", t)
    out = []
    for w in t.split():
        w = w.strip("'")
        if w:
            out.append(w)
    return out


def raw_tokens(text):
    return text.split()


def pct(xs, q):
    if not xs:
        return None
    s = sorted(xs)
    k = max(1, math.ceil(q * len(s)))
    return s[min(k, len(s)) - 1]


def align(ref, hyp):
    """Levenshtein alignment. Returns (S, D, I, pairs) where pairs lists
    (ref_index, hyp_index) for every EQUAL match on the chosen path."""
    S, D, I, pairs, _ = _align(ref, hyp, False)
    return S, D, I, pairs


def align_prefix(ref, hyp):
    """Align ALL of ref against a PREFIX of hyp: hypothesis words after the
    chosen end are free (not insertions) and are left for the next piece.
    Among equally cheap ends the shortest prefix wins, so nothing is taken from
    the next piece to pad this one. Returns (S, D, I, pairs, consumed)."""
    return _align(ref, hyp, True)


def _align(ref, hyp, hyp_end_free):
    n, m = len(ref), len(hyp)
    # cost matrix as rows of ints; fine for clips of a few thousand words
    prev = list(range(m + 1))
    back = [bytearray(m + 1) for _ in range(n + 1)]  # 0 diag-eq, 1 sub, 2 del, 3 ins
    for j in range(1, m + 1):
        back[0][j] = 3
    for i in range(1, n + 1):
        cur = [i] + [0] * m
        back[i][0] = 2
        ri = ref[i - 1]
        for j in range(1, m + 1):
            if ri == hyp[j - 1]:
                best, op = prev[j - 1], 0
            else:
                best, op = prev[j - 1] + 1, 1
            if prev[j] + 1 < best:
                best, op = prev[j] + 1, 2
            if cur[j - 1] + 1 < best:
                best, op = cur[j - 1] + 1, 3
            cur[j] = best
            back[i][j] = op
        prev = cur
    end = m
    if hyp_end_free:
        lo = min(prev)
        end = prev.index(lo)
    i, j = n, end
    S = D = I = 0
    pairs = []
    while i > 0 or j > 0:
        op = back[i][j]
        if op == 0:
            pairs.append((i - 1, j - 1)); i -= 1; j -= 1
        elif op == 1:
            S += 1; i -= 1; j -= 1
        elif op == 2:
            D += 1; i -= 1
        else:
            I += 1; j -= 1
    pairs.reverse()
    return S, D, I, pairs, end


class Timeline:
    """Replays the engine's text events (already stamped by the harness) and
    tracks, per word position, when it last changed. Work per update is
    proportional to the updated SEGMENT, not the whole show, so a 3 h run
    replays in seconds."""

    def __init__(self):
        self.order = []          # segment ids in display order
        self.seg = {}            # id -> dict(text, words, toks, since, first)
        self.rev_words = 0
        self.rev_display = 0
        self.updates = 0

    def apply(self, t, seg, text):
        text = text.strip()
        if seg not in self.seg:
            self.order.append(seg)
            self.seg[seg] = {"text": "", "words": [], "toks": [], "since": [], "first": [], "tsince": [], "dsince": []}
        st = self.seg[seg]
        self.updates += 1
        is_last = self.order[-1] == seg
        nt = raw_tokens(text)
        nw, owner = [], []  # normalisation is token-local, so each word knows its display token
        for ti, tok in enumerate(nt):
            for w in norm_words(tok):
                nw.append(w)
                owner.append(ti)
        for old, new, attr in ((st["words"], nw, "rev_words"), (st["toks"], nt, "rev_display")):
            # the tail word of the whole display may still grow; anything before it is settled
            settled = max(0, len(old) - 1) if is_last else len(old)
            changed = sum(1 for k in range(settled) if k >= len(new) or new[k] != old[k])
            setattr(self, attr, getattr(self, attr) + changed)
        since, first, tsince = [], [], []
        for k, tok in enumerate(nt):
            tsince.append(st["tsince"][k] if k < len(st["toks"]) and st["toks"][k] == tok else t)
        for k, w in enumerate(nw):
            since.append(st["since"][k] if k < len(st["words"]) and st["words"][k] == w else t)
            first.append(st["first"][k] if k < len(st["first"]) else t)
        # display-stable: the word AND everything shown with it (case, punctuation) stopped changing
        dsince = [max(since[k], tsince[owner[k]]) for k in range(len(nw))]
        st.update(text=text, words=nw, toks=nt, since=since, first=first, tsince=tsince, dsince=dsince)

    def flat(self, key):
        o = []
        for s in self.order:
            o.extend(self.seg[s][key])
        return o

    @property
    def words(self):
        return self.flat("words")

    def display(self):
        return " ".join(self.seg[s]["text"] for s in self.order if self.seg[s]["text"])


def score_speech(events, ref_words, ref_ends):
    """events: [(t_rel_s, seg, final, text)], t_rel relative to audio sample 0.
    ref_words/ref_ends: normalised reference words with their end times (s).
    Returns a dict of metrics plus the per-word lag list."""
    tl = Timeline()
    for t, seg, _final, text in events:
        tl.apply(t, seg, text)
    hyp, since, first, dsince = tl.words, tl.flat("since"), tl.flat("first"), tl.flat("dsince")
    S, D, I, pairs = align(ref_words, hyp)
    lags, first_lags, lag_at, dlags = [], [], [], []
    for r, h in pairs:
        lags.append(since[h] - ref_ends[r])
        first_lags.append(first[h] - ref_ends[r])
        dlags.append(dsince[h] - ref_ends[r])
        lag_at.append(ref_ends[r])
    disp = tl.display()
    return {
        "ref_words": len(ref_words), "hyp_words": len(hyp),
        "sub": S, "del": D, "ins": I,
        "wer": (S + D + I) / len(ref_words) if ref_words else None,
        "matched": len(lags), "lags": lags, "lag_at": lag_at, "first_lags": first_lags, "display_lags": dlags,
        "revisions_words": tl.rev_words, "revisions_display": tl.rev_display,
        "updates": tl.updates, "display": disp,
        "has_punct": bool(re.search(r"[.,?!]", disp)),
        "has_mixed_case": bool(re.search(r"[a-z]", disp)) and bool(re.search(r"[A-Z]", disp)),
    }


def score_nonspeech(events):
    tl = Timeline()
    for t, seg, _final, text in events:
        tl.apply(t, seg, text)
    return {"false_words": len(tl.words), "updates": tl.updates, "display": tl.display(),
            "revisions_words": tl.rev_words, "revisions_display": tl.rev_display}

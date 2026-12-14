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

* PREFIX VIOLATION (D47's revises:false contract): an update whose segment
  text, as displayed, does not start with the segment's previous text.
  VISIBLE REWRITE: an (update, position) pair, the tail INCLUDED, where the old
  display token is not a prefix of the new one (re-casing, a mark removed or
  replaced, a word changed or removed). Growth ("AM" -> "AMERICAN", "word" ->
  "word,") is neither. The revision counts above exclude the tail token, so
  they cannot see a re-cased or re-marked newest word; these two can.

* REWRITE AGE of a word: display-stable time - first appearance (how long the
  word was on screen before its token stopped changing; growth included).

* STABLE VIOLATION: a display token below a "stable" count the engine declared
  earlier in the same segment that later changes (stable_violations()).

* Punctuation quality (punct_quality()): STOP / COMMA / CAP precision, recall
  and F1 of a hypothesis token sequence against reference tokens, over the
  words the alignment pairs (definitions at the function).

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


def align_ops(ref, hyp):
    """The same alignment as align() (same costs, same tie-breaking, so the same
    path), returning every pair on it: (S, D, I, ops) with ops = [(op, r, h)],
    op "=" equal, "s" substitution, "d" deletion (h None), "i" insertion (r None)."""
    ops = []
    S, D, I, _pairs, _ = _align(ref, hyp, False, ops)
    return S, D, I, ops


def align_prefix(ref, hyp):
    """Align ALL of ref against a PREFIX of hyp: hypothesis words after the
    chosen end are free (not insertions) and are left for the next piece.
    Among equally cheap ends the shortest prefix wins, so nothing is taken from
    the next piece to pad this one. Returns (S, D, I, pairs, consumed)."""
    return _align(ref, hyp, True)


def _align(ref, hyp, hyp_end_free, ops=None):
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
        if ops is not None:
            ops.append(("=sdi"[op], i - 1 if op != 3 else None, j - 1 if op != 2 else None))
        if op == 0:
            pairs.append((i - 1, j - 1)); i -= 1; j -= 1
        elif op == 1:
            S += 1; i -= 1; j -= 1
        elif op == 2:
            D += 1; i -= 1
        else:
            I += 1; j -= 1
    pairs.reverse()
    if ops is not None:
        ops.reverse()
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
        self.prefix_violations = 0
        self.visible_rewrites = 0
        self.updates = 0

    def apply(self, t, seg, text):
        text = text.strip()
        if seg not in self.seg:
            self.order.append(seg)
            self.seg[seg] = {"text": "", "words": [], "toks": [], "since": [], "first": [], "tsince": [], "dsince": []}
        st = self.seg[seg]
        self.updates += 1
        if not text.startswith(st["text"]):
            self.prefix_violations += 1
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
        old = st["toks"]
        self.visible_rewrites += sum(1 for k in range(len(old)) if k >= len(nt) or not nt[k].startswith(old[k]))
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
        "prefix_violations": tl.prefix_violations, "visible_rewrites": tl.visible_rewrites,
        "rewrite_ages": [d - f for d, f in zip(dsince, first)],
        # display-only part: display-stable time minus when the WORD stopped changing (a growing tail
        # word, AM -> AMERICAN, is the transducer's own growth and is left out)
        "display_only_ages": [d - s for d, s in zip(dsince, since)],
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
            "revisions_words": tl.rev_words, "revisions_display": tl.rev_display,
            "prefix_violations": tl.prefix_violations, "visible_rewrites": tl.visible_rewrites}


# ---------------------------------------------------------------- policy checks

def stable_violations(ext, texts):
    """ext: [(t, seg, final, stable)] parallel to texts [(t, seg, final, text)].
    Counts (update, position) pairs where a token below a stable count declared
    EARLIER in the same segment differs from what it was when declared."""
    held = {}  # seg -> frozen token list (longest declared prefix)
    bad = 0
    for (_t, seg, _f, stable), (_t2, seg2, _f2, text) in zip(ext, texts):
        nt = raw_tokens(text.strip())
        fr = held.get(seg, [])
        bad += sum(1 for p in range(len(fr)) if p >= len(nt) or nt[p] != fr[p])
        if stable is not None and stable > len(fr):
            held[seg] = fr + nt[len(fr):stable]
    return bad


def stable_events(ext, texts):
    """The screen-reader feed: each update's text cut to its first `stable`
    tokens (the whole text when an engine declares no stable count)."""
    out = []
    for (_t, _s, _f, stable), (t, seg, final, text) in zip(ext, texts):
        toks = raw_tokens(text.strip())
        out.append((t, seg, final, " ".join(toks if stable is None else toks[:stable])))
    return out


# ---------------------------------------------------------------- punctuation quality

_CLOSE = "\"”’)]"
_I = {"i", "i'm", "i'll", "i've", "i'd"}
_ABBR_TOK = re.compile(r"^(dr|mr|mrs|st|vs)\.$", re.I)


def boundary_class(tok):
    """STOP (. ? !), COMMA (, ; : —) or NONE for the mark after a token,
    closing quotes/brackets stripped first; Dr./Mr./Mrs./St./Vs. are NONE."""
    if _ABBR_TOK.match(tok):
        return "NONE"
    t = tok.rstrip(_CLOSE)
    if t[-1:] and t[-1] in ".?!":
        return "STOP"
    if t[-1:] and t[-1] in ",;:—":
        return "COMMA"
    return "NONE"


def _cap(tok):
    """True/False = first letter upper/lower; None = excluded from CAP scoring."""
    nw = norm_words(tok)
    if not any(ch.isalpha() for ch in tok) or (len(nw) == 1 and nw[0] in _I):
        return None
    return next(ch for ch in tok if ch.isalpha()).isupper()


def _expand(tokens):
    w, own, first, last = [], [], [], []
    for i, tok in enumerate(tokens):
        nw = norm_words(tok)
        for k, x in enumerate(nw):
            w.append(x)
            own.append(i)
            first.append(k == 0)
            last.append(k == len(nw) - 1)
    return w, own, first, last


def _prf(tp, fp, fn):
    return {"tp": tp, "fp": fp, "fn": fn,
            "p": tp / (tp + fp) if tp + fp else None,
            "r": tp / (tp + fn) if tp + fn else None,
            "f1": None if tp + fp + fn == 0 else 2 * tp / (2 * tp + fp + fn)}


def punct_quality(hyp_tokens, ref_tokens, ref_cap_skip=None):
    """STOP / COMMA / CAP agreement of hyp_tokens with ref_tokens (display
    tokens, e.g. text.split()). Tokens are expanded to normalised words
    (norm_words) and aligned (align); a pair whose words are the LAST of their
    token on both sides is a boundary pair, scored for STOP and COMMA
    (boundary_class); a pair whose words are the FIRST of their token on both
    sides is a CAP pair (first letter upper case), except "I"-forms and tokens
    without a letter. Per class: TP both X, FP hyp X only, FN ref X only (a
    STOP/COMMA swap is an FN of one class and an FP of the other). F1 =
    2TP/(2TP+FP+FN): 0.0 when TP=0 and FP+FN>0, None when nothing to score.
    mark_ratio = hyp marks / ref marks over boundary pairs; case_accuracy =
    share of CAP pairs whose case agrees; token_agreement = share of first-word
    pairs whose whole token strings are identical. ref_cap_skip: reference
    token indices left out of CAP scoring (used against the oracle, whose
    segment-first word is capitalised because the model saw no earlier
    segment)."""
    hw, hown, hfirst, hlast = _expand(hyp_tokens)
    rw, rown, rfirst, rlast = _expand(ref_tokens)
    _S, _D, _I2, pairs = align(rw, hw)
    c = {k: [0, 0, 0] for k in ("STOP", "COMMA", "CAP")}
    hm = rm = nb = 0
    cap_pairs = cap_same = tok_pairs = tok_same = 0
    for r, h in pairs:
        rt, ht = ref_tokens[rown[r]], hyp_tokens[hown[h]]
        if rlast[r] and hlast[h]:
            nb += 1
            rc, hc = boundary_class(rt), boundary_class(ht)
            hm += hc != "NONE"
            rm += rc != "NONE"
            for k in ("STOP", "COMMA"):
                if hc == k and rc == k:
                    c[k][0] += 1
                elif hc == k:
                    c[k][1] += 1
                elif rc == k:
                    c[k][2] += 1
        if rfirst[r] and hfirst[h]:
            tok_pairs += 1
            tok_same += rt == ht
            rcap, hcap = _cap(rt), _cap(ht)
            if rcap is None or hcap is None or (ref_cap_skip and rown[r] in ref_cap_skip):
                continue
            cap_pairs += 1
            cap_same += rcap == hcap
            if hcap and rcap:
                c["CAP"][0] += 1
            elif hcap:
                c["CAP"][1] += 1
            elif rcap:
                c["CAP"][2] += 1
    out = {k.lower(): _prf(*v) for k, v in c.items()}
    out.update({"boundary_pairs": nb, "hyp_marks": hm, "ref_marks": rm,
                "mark_ratio": hm / rm if rm else None,
                "cap_pairs": cap_pairs, "case_accuracy": cap_same / cap_pairs if cap_pairs else None,
                "token_pairs": tok_pairs, "token_agreement": tok_same / tok_pairs if tok_pairs else None})
    return out


def merge_quality(qs):
    """Pool punct_quality results (sums the counts, recomputes the ratios)."""
    qs = [q for q in qs if q]
    if not qs:
        return None
    out = {}
    for k in ("stop", "comma", "cap"):
        out[k] = _prf(*(sum(q[k][x] for q in qs) for x in ("tp", "fp", "fn")))
    for k in ("boundary_pairs", "hyp_marks", "ref_marks", "cap_pairs", "token_pairs"):
        out[k] = sum(q[k] for q in qs)
    cs = sum((q["case_accuracy"] or 0) * q["cap_pairs"] for q in qs)
    ts = sum((q["token_agreement"] or 0) * q["token_pairs"] for q in qs)
    out["mark_ratio"] = out["hyp_marks"] / out["ref_marks"] if out["ref_marks"] else None
    out["case_accuracy"] = cs / out["cap_pairs"] if out["cap_pairs"] else None
    out["token_agreement"] = ts / out["token_pairs"] if out["token_pairs"] else None
    return out

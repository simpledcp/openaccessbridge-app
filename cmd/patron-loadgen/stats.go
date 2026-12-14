package main

// The counting this tool's report rests on, kept free of sockets so every rule
// in it is unit-tested (stats_test.go): sequence tracking across the 16-bit
// wrap, RFC 3550 interarrival jitter, a log-bucket histogram, the Opus TOC
// byte, and the two cross-client tables that tell fan-out skew and upstream
// loss apart from loss on one client's path.

import (
	"math"
	"sort"
	"strconv"
	"sync"
	"time"
)

// --- log-bucket histogram ---------------------------------------------------

// Buckets grow by 2% from 50 µs to 30 s: fine enough to tell a 10 ms packet
// gap from an 11 ms one, wide enough to hold a multi-second stall.
const (
	histMinS  = 50e-6
	histMaxS  = 30.0
	histRatio = 1.02
)

var (
	histLogRatio = math.Log(histRatio)
	// histBuckets is underflow + the log range + overflow.
	histBuckets = int(math.Ceil(math.Log(histMaxS/histMinS)/histLogRatio)) + 2
)

// hist is a latency histogram. The zero value is empty and ready to use; its
// buckets are allocated on the first sample, so a client that never receives
// anything costs nothing.
type hist struct {
	counts []uint64
	n      uint64
	maxS   float64
}

func histIndex(s float64) int {
	if s < histMinS {
		return 0
	}
	i := 1 + int(math.Log(s/histMinS)/histLogRatio)
	if i >= histBuckets {
		return histBuckets - 1
	}
	return i
}

// histUpper is the upper edge of bucket i, in seconds.
func histUpper(i int) float64 {
	if i <= 0 {
		return histMinS
	}
	return histMinS * math.Pow(histRatio, float64(i))
}

func (h *hist) add(d time.Duration) { h.addSeconds(d.Seconds()) }

func (h *hist) addSeconds(s float64) {
	if s < 0 {
		s = 0
	}
	if h.counts == nil {
		h.counts = make([]uint64, histBuckets)
	}
	h.counts[histIndex(s)]++
	h.n++
	if s > h.maxS {
		h.maxS = s
	}
}

func (h *hist) merge(o *hist) {
	if o == nil || o.n == 0 {
		return
	}
	if h.counts == nil {
		h.counts = make([]uint64, histBuckets)
	}
	for i, c := range o.counts {
		h.counts[i] += c
	}
	h.n += o.n
	if o.maxS > h.maxS {
		h.maxS = o.maxS
	}
}

// quantileS returns the upper edge of the bucket holding quantile q, capped at
// the exact maximum, in seconds. An empty histogram returns 0.
func (h *hist) quantileS(q float64) float64 {
	if h.n == 0 {
		return 0
	}
	rank := uint64(math.Ceil(q * float64(h.n)))
	if rank < 1 {
		rank = 1
	}
	var cum uint64
	for i, c := range h.counts {
		cum += c
		if cum >= rank {
			return math.Min(histUpper(i), h.maxS)
		}
	}
	return h.maxS
}

// pcts is the report's percentile block, in milliseconds.
type pcts struct {
	N    uint64  `json:"n"`
	P50  float64 `json:"p50"`
	P95  float64 `json:"p95"`
	P99  float64 `json:"p99"`
	P999 float64 `json:"p999"`
	Max  float64 `json:"max"`
}

func (h *hist) pcts() pcts {
	return pcts{
		N:    h.n,
		P50:  ms(h.quantileS(0.50)),
		P95:  ms(h.quantileS(0.95)),
		P99:  ms(h.quantileS(0.99)),
		P999: ms(h.quantileS(0.999)),
		Max:  ms(h.maxS),
	}
}

// ms converts seconds to milliseconds rounded to 3 decimals (1 µs).
func ms(s float64) float64 { return round3(s * 1000) }

func round3(v float64) float64 { return math.Round(v*1000) / 1000 }

// Period histograms are kept twice: once for the report's windows and once for
// the stderr progress line, which run on different clocks. Each is taken (and
// emptied) by its own reader.
const (
	perWindow = iota
	perProgress
	nPeriods
)

// take returns h and leaves it empty.
func (h *hist) take() hist {
	out := *h
	*h = hist{}
	return out
}

// --- per-client RTP sequence tracking ----------------------------------------

// seqWindow is how far back a late packet can still be told apart from a
// duplicate. 1024 packets is ten seconds of D25's 10 ms frames.
const seqWindow = 1024

// seqTracker follows one RTP session's sequence numbers. Sequence numbers are
// extended past the 16-bit wrap, so loss is counted correctly over a show of
// any length.
type seqTracker struct {
	started   bool
	first     int64
	max       int64
	unique    int64
	dups      int64
	reordered int64
	tooLate   int64 // older than the window: cannot tell late from duplicate
	maxRun    int64 // longest gap seen on arrival (an upper bound: reorders may fill it)
	seen      [seqWindow / 64]uint64
}

func (s *seqTracker) bit(ext int64) (word int, mask uint64) {
	i := ext % seqWindow
	return int(i / 64), 1 << uint(i%64)
}

// observe records one arriving sequence number and returns its extended value.
func (s *seqTracker) observe(seq uint16) int64 {
	if !s.started {
		// Start one cycle up so a packet reordered before the first one cannot
		// produce a negative extended number.
		ext := int64(1<<16) + int64(seq)
		s.started, s.first, s.max, s.unique = true, ext, ext, 1
		w, m := s.bit(ext)
		s.seen[w] |= m
		return ext
	}
	delta := int64(int16(seq - uint16(s.max)))
	ext := s.max + delta
	switch {
	case delta > 0:
		// Clear the bits of the sequence numbers this advance moves into the
		// window, so an old packet's bit is not mistaken for a new one's.
		if delta >= seqWindow {
			s.seen = [seqWindow / 64]uint64{}
		} else {
			for e := s.max + 1; e < ext; e++ {
				w, m := s.bit(e)
				s.seen[w] &^= m
			}
		}
		if delta > 1 && delta-1 > s.maxRun {
			s.maxRun = delta - 1
		}
		s.max = ext
		w, m := s.bit(ext)
		s.seen[w] |= m
		s.unique++
	case s.max-ext >= seqWindow:
		s.tooLate++
	default:
		w, m := s.bit(ext)
		if s.seen[w]&m != 0 {
			s.dups++
			return ext
		}
		s.seen[w] |= m
		s.unique++
		s.reordered++
		if ext < s.first {
			s.first = ext
		}
	}
	return ext
}

// expected is the number of packets between the first and the highest seen.
// Loss after the last packet received is not counted: it cannot be told apart
// from the session ending.
func (s *seqTracker) expected() int64 {
	if !s.started {
		return 0
	}
	return s.max - s.first + 1
}

func (s *seqTracker) lost() int64 { return s.expected() - s.unique }

// --- RFC 3550 interarrival jitter ---------------------------------------------

// jitterEstimator is RFC 3550 §6.4.1's J, kept in RTP timestamp units.
type jitterEstimator struct {
	clockHz     float64
	have        bool
	lastTransit float64
	j           float64
}

// observe feeds one packet's arrival (seconds on any monotonic origin) and RTP
// timestamp, in arrival order, and returns the running estimate in seconds.
func (e *jitterEstimator) observe(arrivalS float64, rtpTS uint32) float64 {
	transit := arrivalS*e.clockHz - float64(rtpTS)
	if e.have {
		d := transit - e.lastTransit
		// The RTP timestamp wraps every 2^32 ticks (a day at 48 kHz); a jump of
		// more than half the space is the wrap, not jitter.
		if d > 1<<31 {
			d -= 1 << 32
		} else if d < -(1 << 31) {
			d += 1 << 32
		}
		e.j += (math.Abs(d) - e.j) / 16
	}
	e.lastTransit, e.have = transit, true
	return e.j / e.clockHz
}

// --- Opus TOC byte (RFC 6716 §3.1) ------------------------------------------

// opusPacketMS returns the audio duration one Opus packet carries, read from
// its TOC byte (and, for code 3, the frame-count byte). Nothing is decoded.
func opusPacketMS(payload []byte) (float64, bool) {
	if len(payload) == 0 {
		return 0, false
	}
	toc := payload[0]
	config := int(toc >> 3)
	var frame float64
	switch {
	case config < 12: // SILK
		frame = []float64{10, 20, 40, 60}[config%4]
	case config < 16: // Hybrid
		frame = []float64{10, 20}[config%2]
	default: // CELT
		frame = []float64{2.5, 5, 10, 20}[config%4]
	}
	switch toc & 3 {
	case 0:
		return frame, true
	case 1, 2:
		return 2 * frame, true
	default:
		if len(payload) < 2 {
			return 0, false
		}
		return float64(payload[1]&0x3f) * frame, true
	}
}

func opusKey(msv float64) string { return strconv.FormatFloat(msv, 'f', -1, 64) }

// --- cross-client RTP table (one per named stream) ----------------------------

const (
	fanSlots = 4096
	// fanFinalAfter is how long a sequence number stays open for more clients
	// to report it. Two seconds is 200 packets: far longer than any honest
	// fan-out skew, short enough that the ring never laps itself.
	fanFinalAfter = 2 * time.Second
	// fanMaxAttributedGap bounds "lost by every client": a hole longer than
	// ten seconds is an outage (encoder stop, everyone reconnecting) and is
	// counted as such rather than as packet loss.
	fanMaxAttributedGap = 1000
	// fanMaxTicksPerPacket is the longest Opus packet (120 ms) in 48 kHz RTP
	// ticks: the most one sequence step can move the RTP timestamp, short of
	// DTX, which the slack in finalizeLocked allows for.
	fanMaxTicksPerPacket = 5760
	fanClockHz           = 48000
)

type fanSlot struct {
	used, final bool
	seq         uint16
	ts          uint32 // RTP timestamp; shared by every client, as seq is
	first, last time.Time
	count       int32
	expect      int32
	missed      int32 // clients counted as missing it when it was finalised
}

// fanTable keeps, per sequence number, when the first and last clients of a
// stream received it and how many did. All clients of a stream share
// rtpopuspay's sequence space (pion rewrites only SSRC and payload type), so
// the spread between first and last is the skew of pion's serial per-client
// encrypt-and-send loop, measured on one clock.
type fanTable struct {
	mu        sync.Mutex
	slots     [fanSlots]fanSlot
	receivers func() int // clients of this stream receiving right now

	spreadTotal hist
	spreadPer   [nPeriods]hist

	haveFinal      bool
	lastFinal      int64
	lastTS         uint32
	lastAt         time.Time
	lostAll        int64 // missed by every client that was receiving
	lostSome       int64 // packets missed by at least one, not all, receivers
	clientMisses   int64 // (packet, client) pairs missed
	outageGaps     int64 // holes longer than fanMaxAttributedGap, and restarts
	restarts       int64 // jumps to a new sequence space (a republished stream)
	lateAfterFinal int64 // arrivals after their slot was finalised
	late           hist  // how long after the first client they came
}

// takeSpread empties and returns one period's spread histogram.
func (t *fanTable) takeSpread(k int) hist {
	t.mu.Lock()
	defer t.mu.Unlock()
	return t.spreadPer[k].take()
}

func (t *fanTable) observe(seq uint16, ts uint32, at time.Time) {
	t.mu.Lock()
	defer t.mu.Unlock()
	s := &t.slots[seq%fanSlots]
	// Another packet in this slot: a different seq, one too old to be the
	// same packet, or the same seq in a republished stream (its timestamp
	// differs; every copy of one packet carries the same one).
	if s.used && (s.seq != seq || s.ts != ts || at.Sub(s.first) > 30*time.Second) {
		if !s.final {
			t.finalizeLocked([]*fanSlot{s})
		}
		*s = fanSlot{}
	}
	if s.final {
		// It did arrive, only later than fanFinalAfter: take back the miss
		// finalisation charged (if one was), and keep how late it came.
		t.lateAfterFinal++
		t.late.add(at.Sub(s.first))
		if s.missed > 0 {
			s.missed--
			t.clientMisses--
			if s.missed == 0 {
				t.lostSome--
			}
		}
		return
	}
	if !s.used {
		exp := 0
		if t.receivers != nil {
			exp = t.receivers()
		}
		*s = fanSlot{used: true, seq: seq, ts: ts, first: at, last: at, count: 1, expect: int32(exp)}
		return
	}
	s.count++
	if at.After(s.last) {
		s.last = at
	}
}

// sweep finalises every slot older than fanFinalAfter (all of them with force).
func (t *fanTable) sweep(now time.Time, force bool) {
	t.mu.Lock()
	defer t.mu.Unlock()
	var due []*fanSlot
	for i := range t.slots {
		s := &t.slots[i]
		if s.used && !s.final && (force || now.Sub(s.first) >= fanFinalAfter) {
			due = append(due, s)
		}
	}
	t.finalizeLocked(due)
}

func (t *fanTable) finalizeLocked(due []*fanSlot) {
	sort.Slice(due, func(i, j int) bool { return due[i].first.Before(due[j].first) })
	for _, s := range due {
		s.final = true
		if s.count >= 2 {
			d := s.last.Sub(s.first)
			t.spreadTotal.add(d)
			for k := range t.spreadPer {
				t.spreadPer[k].add(d)
			}
		}
		if missed := s.expect - s.count; missed > 0 {
			s.missed = missed
			t.lostSome++
			t.clientMisses += int64(missed)
		}
		if !t.haveFinal {
			t.haveFinal, t.lastFinal = true, int64(1<<16)+int64(s.seq)
			t.lastTS, t.lastAt = s.ts, s.first
			continue
		}
		dseq := int64(int16(s.seq - uint16(t.lastFinal)))
		dts := int64(int32(s.ts - t.lastTS))
		if !t.sameSpaceLocked(dseq, dts, s.first) {
			// A new sequence space: the stream was republished (a new
			// rtpopuspay picks a random seqnum and timestamp offset). Judge
			// nothing across the jump, and follow the new space at once.
			t.restarts++
			t.outageGaps++
			t.lastFinal = ((t.lastFinal>>16)+2)<<16 | int64(s.seq)
			t.lastTS, t.lastAt = s.ts, s.first
			continue
		}
		if dseq <= 0 {
			continue // finalised out of order; the gap was already judged
		}
		if gap := dseq - 1; gap > 0 {
			if gap <= fanMaxAttributedGap && s.expect > 0 {
				t.lostAll += gap
			} else {
				t.outageGaps++
			}
		}
		t.lastFinal += dseq
		t.lastTS, t.lastAt = s.ts, s.first
	}
}

// sameSpaceLocked reports whether a slot dseq sequence steps and dts RTP ticks
// from the last finalised one belongs to the same stream. In one stream the
// timestamp moves with the sequence: forward by at most one longest Opus
// packet per step, plus the wall time between them (DTX) and slack. A
// republished stream starts from random offsets, which fail that test with
// near certainty, in either direction.
func (t *fanTable) sameSpaceLocked(dseq, dts int64, first time.Time) bool {
	if dseq <= 0 {
		// A small step back is a slot finalised out of order; its timestamp
		// must be behind too, by no more than the steps allow.
		return dseq > -fanMaxAttributedGap && dts <= 0 && dts >= dseq*fanMaxTicksPerPacket
	}
	wall := first.Sub(t.lastAt).Seconds()
	if wall < 0 {
		wall = 0
	}
	limit := dseq*fanMaxTicksPerPacket + int64((wall+10)*fanClockHz)
	return dts > 0 && dts <= limit
}

// --- cross-client caption table ---------------------------------------------

// capFinalAfter is how long a caption state stays open. A client subscribed
// before the first arrival and still subscribed this long after it that never
// received the state was coalesced past it (latest-state delivery).
const capFinalAfter = 5 * time.Second

type capKey struct {
	lang string
	seq  int64
}

type capEntry struct {
	first, last time.Time
	count       int
	visible     bool
	got         []uint64 // bitset of caption client indexes
}

// cueOut is one finalised visible:false state, kept for the same-host delivery
// measurement against core's caption.cue.visible_no_text events.
type cueOut struct {
	lang        string
	first, last time.Time
}

// capTable is the caption counterpart of fanTable, keyed by (language, seq).
// The hub's seq is one counter across languages, so a gap in one language's
// sequence is not loss; only coalescing judged against other clients of the
// same language is reported.
type capTable struct {
	mu      sync.Mutex
	entries map[capKey]*capEntry
	nbits   int
	// covered reports whether caption client i was subscribed to lang from
	// before `since` until now.
	covered func(i int, lang string, since time.Time) bool

	spreadTotal hist
	spreadPer   [nPeriods]hist
	coalesced   int64
	// finalSeq is the highest finalised seq per language, so a state that
	// reaches a client after its entry closed does not open a second one.
	finalSeq  map[string]int64
	distinct  map[string]int64
	firstSeen map[string]time.Time
	cueOuts   []cueOut

	// finals keeps finalised states for capLateKeep, so a client that gets
	// one after capFinalAfter is counted as late, with its delay, and not as
	// coalesced past it.
	finals         map[capKey]*capFinal
	lateAfterFinal int64
	late           hist // from the state's first arrival, for late ones only
}

type capFinal struct {
	first time.Time
	got   []uint64 // clients that had it by finalisation, or since
	coal  []uint64 // clients counted as coalesced past it
}

// capLateKeep is how long a finalised state is remembered for late arrivals.
const capLateKeep = 5 * time.Minute

const maxCueOuts = 100000

func newCapTable(clients int, covered func(int, string, time.Time) bool) *capTable {
	return &capTable{
		entries:   map[capKey]*capEntry{},
		finalSeq:  map[string]int64{},
		nbits:     clients,
		covered:   covered,
		distinct:  map[string]int64{},
		firstSeen: map[string]time.Time{},
		finals:    map[capKey]*capFinal{},
	}
}

// observe records client i receiving (lang, seq). It returns false when this
// client already reported this state, or the state was already finalised (a
// late arrival, which is counted as late and is not in the spread).
func (t *capTable) observe(i int, lang string, seq int64, visible bool, at time.Time) bool {
	t.mu.Lock()
	defer t.mu.Unlock()
	k := capKey{lang, seq}
	e := t.entries[k]
	w, m := i/64, uint64(1)<<uint(i%64)
	if e == nil {
		if last, ok := t.lastFinalLocked(lang); ok && seq <= last {
			f := t.finals[k]
			if f == nil {
				// Finalised so long ago it was forgotten, or never seen by
				// anyone in time: late, by an unknown amount.
				t.lateAfterFinal++
				return false
			}
			if w >= len(f.got) || f.got[w]&m != 0 {
				return false
			}
			f.got[w] |= m
			t.lateAfterFinal++
			t.late.add(at.Sub(f.first))
			if f.coal[w]&m != 0 {
				f.coal[w] &^= m
				t.coalesced--
			}
			return false
		}
		e = &capEntry{first: at, last: at, visible: visible, got: make([]uint64, (t.nbits+63)/64)}
		t.entries[k] = e
		if _, ok := t.firstSeen[lang]; !ok {
			t.firstSeen[lang] = at
		}
	}
	if w >= len(e.got) || e.got[w]&m != 0 {
		return false
	}
	e.got[w] |= m
	e.count++
	if at.After(e.last) {
		e.last = at
	}
	return true
}

func (t *capTable) lastFinalLocked(lang string) (int64, bool) {
	v, ok := t.finalSeq[lang]
	return v, ok
}

// takeSpread empties and returns one period's spread histogram.
func (t *capTable) takeSpread(k int) hist {
	t.mu.Lock()
	defer t.mu.Unlock()
	return t.spreadPer[k].take()
}

func (t *capTable) sweep(now time.Time, force bool) {
	t.mu.Lock()
	defer t.mu.Unlock()
	for k, f := range t.finals {
		if now.Sub(f.first) > capLateKeep {
			delete(t.finals, k)
		}
	}
	for k, e := range t.entries {
		if !force && now.Sub(e.first) < capFinalAfter {
			continue
		}
		delete(t.entries, k)
		if prev, ok := t.finalSeq[k.lang]; !ok || k.seq > prev {
			t.finalSeq[k.lang] = k.seq
		}
		t.distinct[k.lang]++
		if e.count >= 2 {
			d := e.last.Sub(e.first)
			t.spreadTotal.add(d)
			for k := range t.spreadPer {
				t.spreadPer[k].add(d)
			}
		}
		f := &capFinal{first: e.first, got: e.got, coal: make([]uint64, len(e.got))}
		t.finals[k] = f
		if !force && t.covered != nil {
			for i := 0; i < t.nbits; i++ {
				if e.got[i/64]&(uint64(1)<<uint(i%64)) != 0 {
					continue
				}
				if t.covered(i, k.lang, e.first) {
					t.coalesced++
					f.coal[i/64] |= uint64(1) << uint(i%64)
				}
			}
		}
		if !e.visible && len(t.cueOuts) < maxCueOuts {
			t.cueOuts = append(t.cueOuts, cueOut{lang: k.lang, first: e.first, last: e.last})
		}
	}
}

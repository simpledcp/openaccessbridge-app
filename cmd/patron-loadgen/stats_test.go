package main

import (
	"io"
	"math"
	"testing"
	"time"
)

func feed(s *seqTracker, seqs ...uint16) {
	for _, q := range seqs {
		s.observe(q)
	}
}

// Loss must be counted across the 16-bit wrap: a show sends 100 packets a
// second, so the sequence number wraps every eleven minutes.
func TestSeqTrackerAcrossTheWrap(t *testing.T) {
	var s seqTracker
	feed(&s, 65533, 65534, 65535, 0, 1, 2)
	if s.expected() != 6 || s.lost() != 0 {
		t.Fatalf("in order across the wrap: expected %d lost %d, want 6 and 0", s.expected(), s.lost())
	}
	var g seqTracker
	feed(&g, 65534, 65535, 2, 3) // 0 and 1 missing, across the wrap
	if g.expected() != 6 || g.lost() != 2 || g.maxRun != 2 {
		t.Fatalf("gap across the wrap: expected %d lost %d run %d, want 6, 2, 2", g.expected(), g.lost(), g.maxRun)
	}
}

func TestSeqTrackerDuplicatesAndReorders(t *testing.T) {
	var s seqTracker
	feed(&s, 10, 11, 13, 12, 12, 14, 11)
	if s.dups != 2 {
		t.Errorf("duplicates = %d, want 2 (the second 12 and the late 11)", s.dups)
	}
	if s.reordered != 1 {
		t.Errorf("reordered = %d, want 1 (12 after 13)", s.reordered)
	}
	if s.lost() != 0 || s.expected() != 5 {
		t.Errorf("expected %d lost %d, want 5 and 0", s.expected(), s.lost())
	}
	// A packet older than the first one seen widens the session, not the loss.
	var e seqTracker
	feed(&e, 100, 99)
	if e.expected() != 2 || e.lost() != 0 {
		t.Errorf("early packet: expected %d lost %d, want 2 and 0", e.expected(), e.lost())
	}
	// Further back than the window, late and duplicate cannot be told apart.
	var w seqTracker
	w.observe(0)
	w.observe(seqWindow + 5)
	w.observe(1)
	if w.tooLate != 1 {
		t.Errorf("tooLate = %d, want 1", w.tooLate)
	}
}

// A long advance must clear the bitmap, or a stale bit makes a fresh packet a
// "duplicate".
func TestSeqTrackerWindowReuse(t *testing.T) {
	var s seqTracker
	for q := uint16(0); q < 3000; q++ {
		s.observe(q)
	}
	if s.dups != 0 || s.lost() != 0 || s.unique != 3000 {
		t.Fatalf("3000 in order: dups %d lost %d unique %d", s.dups, s.lost(), s.unique)
	}
}

// RFC 3550 §6.4.1, by hand at 48 kHz: transits 0, 0, +240, 0 ticks give
// J = 0, 0, 240/16 = 15, then 15 + (240-15)/16 = 29.0625 ticks.
func TestJitterAgainstAHandComputedSequence(t *testing.T) {
	e := jitterEstimator{clockHz: 48000}
	steps := []struct {
		arrival float64
		ts      uint32
		wantTk  float64
	}{
		{0, 0, 0},
		{0.010, 480, 0},
		{0.025, 960, 15},
		{0.030, 1440, 29.0625},
	}
	for i, st := range steps {
		got := e.observe(st.arrival, st.ts) * 48000
		if math.Abs(got-st.wantTk) > 1e-6 {
			t.Fatalf("step %d: J = %.4f ticks, want %.4f", i, got, st.wantTk)
		}
	}
}

func TestHistogramPercentiles(t *testing.T) {
	var h hist
	for i := 1; i <= 1000; i++ {
		h.add(time.Duration(i) * time.Millisecond)
	}
	for _, c := range []struct {
		q    float64
		want float64
	}{{0.5, 0.500}, {0.99, 0.990}} {
		got := h.quantileS(c.q)
		if got < c.want || got > c.want*1.021 {
			t.Errorf("q%.2f = %.4f s, want within 2%% above %.3f s", c.q, got, c.want)
		}
	}
	if h.maxS != 1.0 || h.quantileS(1) != 1.0 {
		t.Errorf("max = %v, q1 = %v; want exactly 1 s", h.maxS, h.quantileS(1))
	}
	var m hist
	m.merge(&h)
	m.add(5 * time.Second)
	if m.n != 1001 || m.maxS != 5 {
		t.Errorf("merged n %d max %v", m.n, m.maxS)
	}
	var empty hist
	if empty.quantileS(0.5) != 0 || empty.pcts().N != 0 {
		t.Error("an empty histogram must report zeros")
	}
	var tiny hist
	tiny.add(time.Microsecond) // below the bottom bucket
	tiny.add(time.Minute)      // above the top one
	if tiny.n != 2 || tiny.maxS != 60 {
		t.Errorf("out-of-range samples: n %d max %v", tiny.n, tiny.maxS)
	}
}

// D25 sends 10 ms Opus frames; the TOC byte says so without decoding.
func TestOpusTOCFrameDuration(t *testing.T) {
	cases := []struct {
		payload []byte
		want    float64
	}{
		{[]byte{30 << 3}, 10},         // CELT fullband 10 ms, one frame
		{[]byte{31 << 3}, 20},         // CELT fullband 20 ms
		{[]byte{29 << 3}, 5},          // CELT 5 ms
		{[]byte{0 << 3}, 10},          // SILK narrowband 10 ms
		{[]byte{3 << 3}, 60},          // SILK 60 ms
		{[]byte{12 << 3}, 10},         // Hybrid 10 ms
		{[]byte{30<<3 | 1, 0}, 20},    // two equal frames
		{[]byte{30<<3 | 3, 0x03}, 30}, // code 3, three frames
	}
	for _, c := range cases {
		got, ok := opusPacketMS(c.payload)
		if !ok || got != c.want {
			t.Errorf("TOC %08b: %v ms (ok=%v), want %v", c.payload[0], got, ok, c.want)
		}
	}
	if _, ok := opusPacketMS(nil); ok {
		t.Error("an empty payload has no duration")
	}
	if _, ok := opusPacketMS([]byte{30<<3 | 3}); ok {
		t.Error("code 3 without its frame-count byte has no duration")
	}
}

// Three clients of one stream: seq 100 reaches all three (spread 3 ms), 101
// reaches two (one path lost it), 102 reaches nobody (lost upstream or by the
// whole generator), 103 reaches all three.
func TestFanTableTellsUpstreamLossFromPathLoss(t *testing.T) {
	tab := &fanTable{receivers: func() int { return 3 }}
	t0 := time.Unix(1000, 0)
	at := func(ms int) time.Time { return t0.Add(time.Duration(ms) * time.Millisecond) }
	// One stream: the RTP timestamp moves 480 ticks (10 ms) per sequence step.
	obs := func(seq uint16, ms int) { tab.observe(seq, uint32(seq)*480, at(ms)) }
	obs(100, 0)
	obs(100, 1)
	obs(100, 3)
	obs(101, 10)
	obs(101, 11)
	obs(103, 30)
	obs(103, 30)
	obs(103, 31)
	tab.sweep(at(1000), false)
	if tab.spreadTotal.n != 0 {
		t.Fatal("slots finalised before their two seconds were up")
	}
	tab.sweep(at(2500), false)
	if tab.lostAll != 1 {
		t.Errorf("lost_all_clients = %d, want 1 (seq 102)", tab.lostAll)
	}
	if tab.lostSome != 1 || tab.clientMisses != 1 {
		t.Errorf("lost_some_clients = %d, missed = %d; want 1 and 1 (seq 101)", tab.lostSome, tab.clientMisses)
	}
	if tab.spreadTotal.n != 3 || math.Abs(tab.spreadTotal.maxS-0.003) > 1e-9 {
		t.Errorf("spread n %d max %v; want 3 samples, max 3 ms", tab.spreadTotal.n, tab.spreadTotal.maxS)
	}
	// A copy arriving after its slot closed is not a new packet: it is late,
	// and the slot it reached everyone in charged no miss to take back.
	obs(100, 2600)
	if tab.lateAfterFinal != 1 || tab.late.n != 1 || math.Abs(tab.late.maxS-2.6) > 1e-9 {
		t.Errorf("late after final = %d (n %d, max %v s), want 1 at 2.6 s", tab.lateAfterFinal, tab.late.n, tab.late.maxS)
	}
	if tab.lostSome != 1 || tab.clientMisses != 1 {
		t.Errorf("a late copy of a fully delivered packet changed the misses: %d/%d", tab.lostSome, tab.clientMisses)
	}
	// A hole longer than ten seconds is an outage, not packet loss.
	obs(103+fanMaxAttributedGap+5, 3000)
	tab.sweep(at(6000), false)
	if tab.lostAll != 1 || tab.outageGaps != 1 {
		t.Errorf("after an outage: lost_all %d outages %d; want 1 and 1", tab.lostAll, tab.outageGaps)
	}
	// Each period histogram is handed out once.
	if w := tab.takeSpread(perWindow); w.n != 3 {
		t.Errorf("window spread n = %d, want 3", w.n)
	}
	if w := tab.takeSpread(perWindow); w.n != 0 {
		t.Error("a taken period histogram must come back empty")
	}
}

func TestFanTableAcrossTheSequenceWrap(t *testing.T) {
	tab := &fanTable{receivers: func() int { return 1 }}
	t0 := time.Unix(1000, 0)
	for i, q := range []uint16{65534, 65535, 1} { // 0 missing
		tab.observe(q, uint32(q+2)*480, t0.Add(time.Duration(i)*10*time.Millisecond))
	}
	tab.sweep(t0.Add(5*time.Second), false)
	if tab.lostAll != 1 {
		t.Errorf("lost_all_clients across the wrap = %d, want 1", tab.lostAll)
	}
}

// Caption delivery is latest-state: a client subscribed throughout that never
// got a state was coalesced past it. That is by design and is not loss.
func TestCapTableCoalescingAndSpread(t *testing.T) {
	coveredBy := map[int]bool{0: true, 1: true, 2: true}
	tab := newCapTable(3, func(i int, lang string, since time.Time) bool { return coveredBy[i] && lang == "en" })
	t0 := time.Unix(2000, 0)
	if !tab.observe(0, "en", 5, false, t0) || !tab.observe(1, "en", 5, false, t0.Add(2*time.Millisecond)) {
		t.Fatal("first reports must be accepted")
	}
	if tab.observe(1, "en", 5, false, t0.Add(3*time.Millisecond)) {
		t.Fatal("a client's second report of one state must be refused")
	}
	tab.observe(2, "es", 6, true, t0)
	tab.sweep(t0.Add(6*time.Second), false)
	if tab.coalesced != 1 {
		t.Errorf("coalesced = %d, want 1 (client 2 on en)", tab.coalesced)
	}
	if tab.spreadTotal.n != 1 || math.Abs(tab.spreadTotal.maxS-0.002) > 1e-9 {
		t.Errorf("spread n %d max %v; want one sample of 2 ms", tab.spreadTotal.n, tab.spreadTotal.maxS)
	}
	if tab.distinct["en"] != 1 || tab.distinct["es"] != 1 {
		t.Errorf("distinct = %v", tab.distinct)
	}
	if len(tab.cueOuts) != 1 || tab.cueOuts[0].lang != "en" {
		t.Errorf("cue-outs = %+v, want the one visible:false state", tab.cueOuts)
	}
	// Client 2 does get en/5, two seconds after the entry closed: late, not
	// coalesced, and its delay is kept apart from the spread.
	if tab.observe(2, "en", 5, false, t0.Add(7*time.Second)) {
		t.Error("a state that reaches a client after its entry closed must not open a second entry")
	}
	if tab.coalesced != 0 || tab.lateAfterFinal != 1 || tab.late.n != 1 || math.Abs(tab.late.maxS-7) > 1e-9 {
		t.Errorf("late arrival: coalesced %d late %d (n %d max %v s); want 0, 1, one sample of 7 s",
			tab.coalesced, tab.lateAfterFinal, tab.late.n, tab.late.maxS)
	}
	if tab.spreadTotal.n != 1 || tab.spreadTotal.maxS > 0.0021 {
		t.Errorf("a late arrival reached the spread: n %d max %v", tab.spreadTotal.n, tab.spreadTotal.maxS)
	}
	tab.observe(2, "en", 5, false, t0.Add(8*time.Second))
	if tab.lateAfterFinal != 1 {
		t.Error("one client's second late copy of a state is not a second late arrival")
	}
}

// A republished stream (encoder restart) starts a new rtpopuspay with random
// sequence and timestamp offsets. Whether the new sequence lands behind or
// just ahead of the old one, the table must follow it at once and go on
// judging loss, not skip every slot until the numbers climb past, nor charge
// the jump as lost packets.
func TestFanTableFollowsARepublishedStream(t *testing.T) {
	for _, c := range []struct {
		name string
		jump int
	}{{"backward", -20000}, {"small backward", -300}, {"small forward", 600}} {
		t.Run(c.name, func(t *testing.T) {
			tab := &fanTable{receivers: func() int { return 2 }}
			t0 := time.Unix(5000, 0)
			now := t0
			seq, ts := uint16(40000), uint32(1_000_000)
			send := func(n int, dropEvery int) {
				for i := 0; i < n; i++ {
					seq++
					ts += 480
					now = now.Add(10 * time.Millisecond)
					if dropEvery > 0 && i%dropEvery == 0 {
						continue // lost upstream: no client gets it
					}
					tab.observe(seq, ts, now)
					tab.observe(seq, ts, now.Add(time.Millisecond))
					if i%25 == 0 { // the sampler sweeps every 250 ms
						tab.sweep(now, false)
					}
				}
			}
			send(300, 0)
			// The republish: new offsets, a reconnect pause.
			seq = uint16(int(seq) + c.jump)
			ts += 0x7000_0000
			now = now.Add(1500 * time.Millisecond)
			send(6000, 10) // 60 s, every tenth packet lost upstream
			tab.sweep(now.Add(time.Minute), true)
			if tab.restarts != 1 || tab.outageGaps != 1 {
				t.Errorf("restarts %d outages %d, want 1 and 1", tab.restarts, tab.outageGaps)
			}
			if tab.lostAll != 599 && tab.lostAll != 600 {
				// The first packet of the new space is the one lost at i=0,
				// so it is the gap's edge, not inside it.
				t.Errorf("lost_all_clients = %d, want the 599-600 packets lost after the republish", tab.lostAll)
			}
		})
	}
}

// A packet that reaches one client after its slot was finalised did arrive:
// the miss charged at finalisation is taken back and the delay kept.
func TestFanTableLateArrivalIsNotAMiss(t *testing.T) {
	tab := &fanTable{receivers: func() int { return 2 }}
	t0 := time.Unix(6000, 0)
	tab.observe(7, 7*480, t0)
	tab.observe(8, 8*480, t0.Add(10*time.Millisecond))
	tab.observe(8, 8*480, t0.Add(11*time.Millisecond))
	tab.sweep(t0.Add(2500*time.Millisecond), false)
	if tab.lostSome != 1 || tab.clientMisses != 1 {
		t.Fatalf("before the late copy: lost_some %d missed %d, want 1 and 1", tab.lostSome, tab.clientMisses)
	}
	tab.observe(7, 7*480, t0.Add(3*time.Second))
	if tab.lostSome != 0 || tab.clientMisses != 0 || tab.lateAfterFinal != 1 {
		t.Errorf("after: lost_some %d missed %d late %d, want 0, 0, 1", tab.lostSome, tab.clientMisses, tab.lateAfterFinal)
	}
	if math.Abs(tab.late.maxS-3) > 1e-9 {
		t.Errorf("late by %v s, want 3", tab.late.maxS)
	}
}

func TestMatchDeliveryPairsCueOutsByLanguage(t *testing.T) {
	t0 := time.Unix(3000, 0)
	at := func(ms int) time.Time { return t0.Add(time.Duration(ms) * time.Millisecond) }
	events := []cueOutEvent{
		{lang: "en", at: at(0)},
		{lang: "es", at: at(100)},
		{lang: "en", at: at(10000)}, // nothing follows within 2 s
	}
	outs := []cueOut{
		{lang: "es", first: at(103), last: at(110)},
		{lang: "en", first: at(4), last: at(9)},
		{lang: "en", first: at(13000), last: at(13001)},
	}
	d := matchDelivery(events, outs)
	if d.Matched != 2 || d.Unmatched != 1 {
		t.Fatalf("matched %d unmatched %d, want 2 and 1", d.Matched, d.Unmatched)
	}
	if d.ToFirstClient.Max != 4 || d.ToLastClient.Max != 10 {
		t.Errorf("to first max %v, to last max %v; want 4 and 10 ms", d.ToFirstClient.Max, d.ToLastClient.Max)
	}
}

func TestAssignFeedsIsDeterministicAndProportional(t *testing.T) {
	got := assignFeeds(4, []feedWeight{{"HI", 50}, {"VI-N", 50}})
	want := []string{"HI", "VI-N", "HI", "VI-N"}
	for i := range want {
		if got[i] != want[i] {
			t.Fatalf("50/50 mix = %v, want %v", got, want)
		}
	}
	c := feedCounts(assignFeeds(100, []feedWeight{{"HI", 3}, {"VI-N", 1}}))
	if c["HI"] != 75 || c["VI-N"] != 25 {
		t.Errorf("3:1 over 100 = %v, want 75/25", c)
	}
	if all := feedCounts(assignFeeds(100, []feedWeight{{"HI", 1}})); all["HI"] != 100 {
		t.Errorf("HI only = %v", all)
	}
}

func TestCountCPUList(t *testing.T) {
	for in, want := range map[string]int{"0-11": 12, "4-5,10-11": 4, "3": 1, "": 0, "x": 0, "5-2": 0} {
		if got := countCPUList(in); got != want {
			t.Errorf("countCPUList(%q) = %d, want %d", in, got, want)
		}
	}
}

// The hold window is closed on counts taken before any client is cancelled:
// a teardown that falls on a sampler tick must not drag its _min to zero.
func TestHoldWindowClosesBeforeTheTeardown(t *testing.T) {
	cfg := &config{window: time.Hour, progress: time.Hour, webrtc: 100, captions: 100}
	r := &runner{cfg: cfg, stderr: io.Discard, aAgg: newAudioAgg(), cAgg: newCaptionAgg(),
		streams: map[string]*streamState{}, flagged: map[string]bool{}, minRecvHold: -1, minSubHold: -1,
		capTable: newCapTable(0, nil)}
	r.started, r.startCost = time.Now(), sampleCost()
	r.receiving.Store(100)
	r.subscribed.Store(100)
	r.setPhase("hold")
	stop, done, windowEnd := make(chan struct{}), make(chan struct{}), make(chan chan struct{})
	go func() {
		defer close(done)
		r.sampler(stop, windowEnd)
	}()
	time.Sleep(600 * time.Millisecond) // two ticks of hold

	// execute's order: phase, then the window handshake, then the cancel.
	r.setPhase("stopping")
	ack := make(chan struct{})
	windowEnd <- ack
	<-ack
	r.receiving.Store(0)
	r.subscribed.Store(0)
	time.Sleep(400 * time.Millisecond) // a teardown long enough to span a tick
	close(stop)
	<-done

	var hold []windowOut
	for _, w := range r.windows {
		if w.Phase == "hold" {
			hold = append(hold, w)
		}
	}
	if len(hold) != 1 {
		t.Fatalf("hold windows = %d (%+v), want 1", len(hold), r.windows)
	}
	if w := hold[0]; w.AudioConnectedMin != 100 || w.CaptionsSubscribedMin != 100 {
		t.Errorf("last hold window min audio %d captions %d, want 100 and 100", w.AudioConnectedMin, w.CaptionsSubscribedMin)
	}
	for _, w := range r.windows {
		if w.Phase == "stopping" {
			t.Errorf("a stopping window was reported: %+v", w)
		}
	}
}

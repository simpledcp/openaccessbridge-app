package main

// Run-wide outcome counters for the two client kinds. Each is one mutex over a
// few maps: outcomes are per join or per drop, never per packet, so contention
// here is negligible beside the per-packet paths in stats.go.

import (
	"strconv"
	"sync"
	"time"
)

// counts is a string-keyed counter set.
type counts map[string]int64

func (c counts) add(k string, n int64) int64 {
	c[k] += n
	return c[k]
}

// maxUnavailableEvents bounds the event list a pathological run could grow.
const maxUnavailableEvents = 1000

type unavailableEvent struct {
	UTC    string `json:"utc"`
	Stream string `json:"stream"`
	Reason string `json:"reason"`
}

type audioAgg struct {
	mu        sync.Mutex
	c         counts // attempted, connected, refused_*, reconnects, ...
	failed    counts // stage buckets
	failedSt  counts // bucket:status or bucket:close code
	sentences counts // refusal sentence → n
	notAvail  counts // not_available reason sentence → n
	drops     counts
	wsCloses  counts // close code → n, for drops during listening
	srtp      counts // derived negotiated SRTP profile → connected sessions

	offerToAnswer, answerToConnected, connectedToFirstRTP, total, dialToOffer hist

	disconnectedEvents int64
	disconnectedMax    time.Duration
	unavailable        []unavailableEvent
	unavailableTotal   int64
}

func newAudioAgg() *audioAgg {
	return &audioAgg{c: counts{}, failed: counts{}, failedSt: counts{}, sentences: counts{},
		notAvail: counts{}, drops: counts{}, wsCloses: counts{}, srtp: counts{}}
}

func (a *audioAgg) inc(k string) int64 {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.c.add(k, 1)
}

func (a *audioAgg) reconnect() { a.inc("reconnects") }

// fail records a join that ended at a stage. detail is an HTTP status or a
// close code when one is known (0 = none).
func (a *audioAgg) fail(bucket string, detail int) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.failed.add(bucket, 1)
	if detail != 0 {
		a.failedSt.add(bucket+":"+strconv.Itoa(detail), 1)
	}
}

func (a *audioAgg) notAvailable(reason string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.failed.add("not_available", 1)
	if reason == "" {
		reason = "(no audio_state offered the stream)"
	}
	a.notAvail.add(reason, 1)
}

func (a *audioAgg) refusal(sentence string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.c.add(classifyRefusal(sentence), 1)
	a.sentences.add(sentence, 1)
}

func (a *audioAgg) srtpNegotiated(profile string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.srtp.add(profile, 1)
}

func (a *audioAgg) drop(kind string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.drops.add(kind, 1)
}

func (a *audioAgg) wsClosed(code int) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.drops.add("ws_closed", 1)
	a.wsCloses.add(strconv.Itoa(code), 1)
}

// disconnected records a `disconnected` transition (d == 0) or its recovery
// after d.
func (a *audioAgg) disconnected(d time.Duration) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if d == 0 {
		a.disconnectedEvents++
		return
	}
	if d > a.disconnectedMax {
		a.disconnectedMax = d
	}
}

func (a *audioAgg) streamUnavailable(at time.Time, stream, why string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.unavailableTotal++
	if len(a.unavailable) < maxUnavailableEvents {
		a.unavailable = append(a.unavailable, unavailableEvent{UTC: utc(at), Stream: stream, Reason: why})
	}
}

func (a *audioAgg) connectedAfter(dialToOffer, offerToAnswer, answerToConnected, connectedToFirst, total time.Duration) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.c.add("connected", 1)
	a.dialToOffer.add(dialToOffer)
	a.offerToAnswer.add(offerToAnswer)
	a.answerToConnected.add(answerToConnected)
	a.connectedToFirstRTP.add(connectedToFirst)
	a.total.add(total)
}

type captionAgg struct {
	mu          sync.Mutex
	c           counts // attempted, subscribed, refused_at_cap, http_*, ...
	closes      counts // close code → n
	byType      counts
	byStatus    counts
	clientsLang counts // serving language → subscriptions
	substituted counts
	// firstSub is when each serving language first had a subscriber: the
	// start of the window its state-change rate is measured over.
	firstSub map[string]time.Time
	bytesSum int64
	bytesMax int64
	msgs     int64
}

func newCaptionAgg() *captionAgg {
	return &captionAgg{c: counts{}, closes: counts{}, byType: counts{}, byStatus: counts{},
		clientsLang: counts{}, substituted: counts{}, firstSub: map[string]time.Time{}}
}

func (a *captionAgg) inc(k string) int64 {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.c.add(k, 1)
}

func (a *captionAgg) reconnect() { a.inc("reconnects") }

func (a *captionAgg) closed(code int) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.closes.add(strconv.Itoa(code), 1)
}

func (a *captionAgg) message(typ string, n int, status string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.msgs++
	switch typ {
	case "language", "state", "show_ended":
	default:
		typ = "other"
	}
	a.byType.add(typ, 1)
	if status != "" {
		a.byStatus.add(status, 1)
	}
	a.bytesSum += int64(n)
	if int64(n) > a.bytesMax {
		a.bytesMax = int64(n)
	}
}

func (a *captionAgg) messages() int64 {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.msgs
}

func (a *captionAgg) subscribedTo(lang string, substituted bool) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.c.add("subscribed", 1)
	a.clientsLang.add(lang, 1)
	if _, ok := a.firstSub[lang]; !ok {
		a.firstSub[lang] = time.Now()
	}
	if substituted {
		a.substituted.add(lang, 1)
	}
}

// pageAgg counts the page loads a phone's browser makes after the QR
// redirect (--fetch-page). Per patron, not per client.
type pageAgg struct {
	mu     sync.Mutex
	ok     counts // page | asset | languages → 200s
	failed counts // kind:status (0 = transport error) → n
	dur    hist   // page + assets + languages, per patron
}

func newPageAgg() *pageAgg { return &pageAgg{ok: counts{}, failed: counts{}} }

func (p *pageAgg) add(kind string, status int, err error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if err == nil && status == 200 {
		p.ok.add(kind, 1)
		return
	}
	if err != nil {
		status = 0
	}
	p.failed.add(kind+":"+strconv.Itoa(status), 1)
}

func (p *pageAgg) took(d time.Duration) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.dur.add(d)
}

func utc(t time.Time) string {
	if t.IsZero() {
		return ""
	}
	return t.UTC().Format(time.RFC3339Nano)
}

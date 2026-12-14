package main

// The WebRTC audio client: one per audio patron, built the way
// internal/web/assets/patron.js and the core e2e test build theirs. It speaks
// /api/audio/ws exactly as a phone does, so the appliance runs its real
// per-client work for it: the signalling relay through core to media, ICE, a
// DTLS handshake with a fresh certificate, and one SRTP encryption and send per
// packet in pion's fan-out loop.

import (
	"context"
	"encoding/json"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/coder/websocket"
	"github.com/pion/dtls/v3"
	"github.com/pion/ice/v4"
	"github.com/pion/interceptor"
	"github.com/pion/logging"
	"github.com/pion/rtp"
	"github.com/pion/webrtc/v4"
)

// Stage budgets. Each sits above the appliance's own (core waits 5 s on its
// IPC to media, media answers within 4 s and gathers within 3 s), so the
// appliance, not this tool, decides every outcome.
const (
	dialTimeout      = 5 * time.Second
	availableTimeout = 10 * time.Second
	answerTimeout    = 8 * time.Second
	connectTimeout   = 15 * time.Second
	firstRTPTimeout  = 5 * time.Second
	rtpStallAfter    = 5 * time.Second
	writeTimeout     = 5 * time.Second
)

// newAPI builds the one pion API every audio client shares: default codecs
// and the default interceptors, so each client sends receiver reports, NACKs
// and TWCC feedback the way a browser does.
func newAPI(cfg *config, logs logging.LoggerFactory) (*webrtc.API, error) {
	m := &webrtc.MediaEngine{}
	if err := m.RegisterDefaultCodecs(); err != nil {
		return nil, err
	}
	ir := &interceptor.Registry{}
	if err := webrtc.RegisterDefaultInterceptors(m, ir); err != nil {
		return nil, err
	}
	var se webrtc.SettingEngine
	se.LoggerFactory = logs
	if err := se.SetEphemeralUDPPortRange(cfg.udpMin, cfg.udpMax); err != nil {
		return nil, err
	}
	if cfg.iface != "" {
		want := cfg.iface
		se.SetInterfaceFilter(func(name string) bool { return name == want })
	}
	// A phone on this receive-only page hides its host addresses behind
	// mDNS .local names, which media resolves per peer (webrtcpeer sets
	// MulticastDNSModeQueryOnly for exactly that). gather does the same, so
	// the appliance does the same work; off offers plain IPs (single host).
	if cfg.mdns == "gather" {
		se.SetICEMulticastDNSMode(ice.MulticastDNSModeQueryAndGather)
	} else {
		se.SetICEMulticastDNSMode(ice.MulticastDNSModeDisabled)
	}
	se.SetSRTPProtectionProfiles(srtpOffers[cfg.srtp]...)
	return webrtc.NewAPI(webrtc.WithMediaEngine(m), webrtc.WithInterceptorRegistry(ir), webrtc.WithSettingEngine(se)), nil
}

// srtpOffers are the --srtp choices: the SRTP profiles this client offers,
// in its order of preference.
//
// The order is what decides the cipher media encrypts with. This client
// offers, so media answers, and pion's answerer is the DTLS client (webrtc
// dtlsrole.go: defaultDtlsRoleAnswer); this client is therefore the DTLS
// server, and a DTLS server picks the first profile in ITS OWN list that the
// client also offers (dtls flight0handler.go, findMatchingSRTPProfile). A
// phone is in the same seat — the page offers, media answers — and Chrome and
// Safari (libwebrtc, CryptoOptions::GetSupportedDtlsSrtpCryptoSuites) list
// AES_CM_128_HMAC_SHA1_80 before the GCM suites, so a phone gets SHA1_80.
// pion's own default puts AES-256-GCM first, which is cheaper per packet:
// the default here is the phone's order, and pion is kept for comparison.
var srtpOffers = map[string][]dtls.SRTPProtectionProfile{
	"libwebrtc": {dtls.SRTP_AES128_CM_HMAC_SHA1_80, dtls.SRTP_AEAD_AES_256_GCM, dtls.SRTP_AEAD_AES_128_GCM},
	"pion":      {dtls.SRTP_AEAD_AES_256_GCM, dtls.SRTP_AEAD_AES_128_GCM, dtls.SRTP_AES128_CM_HMAC_SHA1_80},
	"gcm128":    {dtls.SRTP_AEAD_AES_128_GCM},
	"gcm256":    {dtls.SRTP_AEAD_AES_256_GCM},
	"aes128cm":  {dtls.SRTP_AES128_CM_HMAC_SHA1_80},
}

// mediaSRTPProfiles is media's list: pion's default, as
// internal/audio/webrtcpeer sets none (a test in audio_test.go holds this).
var mediaSRTPProfiles = srtpOffers["pion"]

// srtpNegotiated derives the profile a session negotiates from the DTLS role
// the answer gave media (a=setup) and the two lists: the DTLS server's order
// wins. pion does not expose the negotiated profile, so this is derived, and
// reported as derived.
func srtpNegotiated(offer []dtls.SRTPProtectionProfile, answerSDP string) string {
	server, client := offer, mediaSRTPProfiles // media active: this client is the server
	switch {
	case strings.Contains(answerSDP, "a=setup:active"):
	case strings.Contains(answerSDP, "a=setup:passive"):
		server, client = mediaSRTPProfiles, offer
	default:
		return "unknown"
	}
	for _, p := range server {
		for _, q := range client {
			if p == q {
				return srtpName(p)
			}
		}
	}
	return "none"
}

func srtpName(p dtls.SRTPProtectionProfile) string {
	switch p {
	case dtls.SRTP_AES128_CM_HMAC_SHA1_80:
		return "AES_CM_128_HMAC_SHA1_80"
	case dtls.SRTP_AEAD_AES_128_GCM:
		return "AEAD_AES_128_GCM"
	case dtls.SRTP_AEAD_AES_256_GCM:
		return "AEAD_AES_256_GCM"
	}
	return "other"
}

// pionLogCounter takes pion's own log lines and keeps only a count per scope
// and level. A hundred peers' worth of pion warnings would bury the progress
// line, and their text can carry addresses and candidates, which this tool
// never prints (the same rule internal/logging enforces for the appliance).
type pionLogCounter struct {
	mu sync.Mutex
	n  counts
}

func (p *pionLogCounter) NewLogger(scope string) logging.LeveledLogger {
	return &pionLogger{p: p, scope: scope}
}

func (p *pionLogCounter) snapshot() map[string]int64 {
	p.mu.Lock()
	defer p.mu.Unlock()
	out := make(map[string]int64, len(p.n))
	for k, v := range p.n {
		out[k] = v
	}
	return out
}

type pionLogger struct {
	p     *pionLogCounter
	scope string
}

func (l *pionLogger) count(level string) {
	l.p.mu.Lock()
	l.p.n.add(l.scope+":"+level, 1)
	l.p.mu.Unlock()
}

func (l *pionLogger) Trace(string)          {}
func (l *pionLogger) Tracef(string, ...any) {}
func (l *pionLogger) Debug(string)          {}
func (l *pionLogger) Debugf(string, ...any) {}
func (l *pionLogger) Info(string)           {}
func (l *pionLogger) Infof(string, ...any)  {}
func (l *pionLogger) Warn(string)           { l.count("warn") }
func (l *pionLogger) Warnf(string, ...any)  { l.count("warn") }
func (l *pionLogger) Error(string)          { l.count("error") }
func (l *pionLogger) Errorf(string, ...any) { l.count("error") }

// --- per-client RTP counters --------------------------------------------------

// rtpStats is one audio client's counters, kept across its reconnects. Loss is
// counted per session (the hole while a client reconnects is not packet loss)
// and folded into the totals when a session ends.
type rtpStats struct {
	mu          sync.Mutex
	seq         seqTracker
	jit         jitterEstimator
	sessStart   time.Time
	lastArrival time.Time

	accExpected, accUnique         int64
	accDups, accReordered, accLate int64
	maxRun                         int64

	packets, bytes int64
	gaps           hist
	gapPer         [nPeriods]hist
	gapsOver100    int64
	jitMaxS        float64
	jitSumS        float64
	jitN           int64

	opus       map[string]int64
	paySum     int64
	payMax     int64
	payLE3     int64
	codec      string
	listenS    float64
	crossLost  int64
	crossJitS  float64
	crossBytes uint64
}

func (s *rtpStats) begin(now time.Time) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.seq = seqTracker{}
	s.jit = jitterEstimator{clockHz: 48000}
	s.sessStart = now
	s.lastArrival = time.Time{}
}

func (s *rtpStats) end() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.foldLocked()
}

func (s *rtpStats) foldLocked() {
	s.accExpected += s.seq.expected()
	s.accUnique += s.seq.unique
	s.accDups += s.seq.dups
	s.accReordered += s.seq.reordered
	s.accLate += s.seq.tooLate
	if s.seq.maxRun > s.maxRun {
		s.maxRun = s.seq.maxRun
	}
	s.seq = seqTracker{}
}

// packet records one arrival and reports whether it was new (not a duplicate),
// which is what the cross-client table may count.
func (s *rtpStats) packet(at time.Time, p *rtp.Packet) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	dupsBefore := s.seq.dups
	s.seq.observe(p.SequenceNumber)
	fresh := s.seq.dups == dupsBefore
	s.packets++
	s.bytes += int64(p.MarshalSize())
	if !s.lastArrival.IsZero() {
		gap := at.Sub(s.lastArrival)
		s.gaps.add(gap)
		for k := range s.gapPer {
			s.gapPer[k].add(gap)
		}
		if gap > 100*time.Millisecond {
			s.gapsOver100++
		}
	}
	s.lastArrival = at
	j := s.jit.observe(at.Sub(s.sessStart).Seconds(), p.Timestamp)
	s.jitSumS += j
	s.jitN++
	if j > s.jitMaxS {
		s.jitMaxS = j
	}
	n := int64(len(p.Payload))
	s.paySum += n
	if n > s.payMax {
		s.payMax = n
	}
	if n <= 3 {
		s.payLE3++
	}
	if d, ok := opusPacketMS(p.Payload); ok {
		if s.opus == nil {
			s.opus = map[string]int64{}
		}
		s.opus[opusKey(d)]++
	}
	return fresh
}

// totals returns cumulative packets and loss, including the open session.
func (s *rtpStats) totals() (packets, lost int64) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.packets, s.accExpected + s.seq.expected() - s.accUnique - s.seq.unique
}

func (s *rtpStats) takeGaps(k int) hist {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.gapPer[k].take()
}

// crosscheck records pion's own view of the session at its end.
func (s *rtpStats) crosscheck(rep webrtc.StatsReport) {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, st := range rep {
		switch v := st.(type) {
		case webrtc.InboundRTPStreamStats:
			s.crossLost += int64(v.PacketsLost)
			if v.Jitter > s.crossJitS {
				s.crossJitS = v.Jitter
			}
		case webrtc.TransportStats:
			s.crossBytes += v.BytesReceived
		}
	}
}

// --- wire frames ----------------------------------------------------------------

// audioFrame is every server → client frame on /api/audio/ws that this tool
// reads. SDP is held only long enough to apply it; nothing here is logged.
type audioFrame struct {
	Type              string `json:"type"`
	Stream            string `json:"stream"`
	SDP               string `json:"sdp"`
	Reason            string `json:"reason"`
	PlaybackAvailable bool   `json:"playback_available"`
	PlaybackReason    string `json:"playback_reason"`
	Streams           []struct {
		Stream    string `json:"stream"`
		Available bool   `json:"available"`
		Reason    string `json:"reason"`
	} `json:"streams"`

	closed    bool // the socket ended; code is its close status (-1 = none)
	closeCode int
	at        time.Time
}

func (f *audioFrame) offered(stream string) (bool, string) {
	for _, s := range f.Streams {
		if s.Stream == stream {
			if s.Available && f.PlaybackAvailable {
				return true, ""
			}
			if s.Reason != "" {
				return false, s.Reason
			}
			return false, f.PlaybackReason
		}
	}
	if f.PlaybackReason != "" {
		return false, f.PlaybackReason
	}
	return false, "stream not listed"
}

// readFrames pumps one socket into a channel until it fails or done closes.
// The last frame it sends is a closed marker.
func readFrames(c *websocket.Conn, done <-chan struct{}) <-chan audioFrame {
	out := make(chan audioFrame, 8)
	go func() {
		for {
			_, data, err := c.Read(context.Background())
			f := audioFrame{at: time.Now()}
			if err != nil {
				f.closed, f.closeCode = true, int(websocket.CloseStatus(err))
			} else if json.Unmarshal(data, &f) != nil {
				continue
			}
			select {
			case out <- f:
			case <-done:
				return
			}
			if f.closed {
				return
			}
		}
	}()
	return out
}

// classifyRefusal buckets an `unavailable` sentence. The refusal class is not
// sent to patrons (internal/web/audio.go refusalCopy), so the fixed copy is the
// only signal; the exact sentence is always kept too, so copy drift shows up
// as refused_unclassified rather than as a wrong bucket.
func classifyRefusal(s string) string {
	switch {
	case strings.HasPrefix(s, "Too many phones are listening"):
		return "refused_at_cap"
	case strings.HasSuffix(s, "audio is not currently available. Please contact theater staff."),
		strings.HasSuffix(s, "audio signal is too low. Please contact theater staff."),
		strings.HasPrefix(s, "Listening on your phone is not available"):
		return "refused_unavailable"
	case strings.HasPrefix(s, "Listening could not be started"):
		return "refused_failed"
	}
	return "refused_unclassified"
}

// --- the client -------------------------------------------------------------------

type audioClient struct {
	r      *runner
	idx    int
	stream string
	st     *streamState
	stats  rtpStats
}

type sessionResult struct {
	opened   bool // the socket upgraded (patron.js resets its backoff on open)
	terminal bool // show_ended, or a patron that will not offer again: never reconnect
	// retryAfter, when set, replaces the reconnect backoff (--audio-retry-at-cap).
	retryAfter time.Duration
}

// afterRefusal is what the patron page does with an `unavailable` answer to its
// offer (patron.js handleAudioFrame): it shows the sentence, keeps the control
// socket open and offers nothing more until a person taps a feed again. The
// server leaves the socket open too (internal/web/audio.go). So this client
// idles on the open socket until the run ends; it never re-offers, because a
// phone does not, and each re-offer would make media build and tear down a
// peer that no phone asks for.
//
// --audio-retry-at-cap opts into re-offering instead (a person tapping again
// and again); the report labels it as not phone behaviour.
func (a *audioClient) afterRefusal(ctx context.Context, frames <-chan audioFrame, stopping *bool,
	showEnded func(), res sessionResult) sessionResult {
	agg := a.r.aAgg
	if d := a.r.cfg.audioRetryAtCap; d > 0 {
		*stopping = true
		res.retryAfter = d
		return res
	}
	agg.inc("idle_after_refusal")
	res.terminal = true
	for {
		select {
		case <-ctx.Done():
			*stopping = true
			return res
		case f := <-frames:
			switch {
			case f.closed:
				// The page would reopen an idle socket; it still would not
				// offer, so this client stops here.
				agg.inc("idle_socket_closed")
				return res
			case f.Type == "show_ended":
				showEnded()
				return res
			}
		}
	}
}

func (a *audioClient) loop(ctx context.Context, cookie string, ended *atomic.Bool) {
	a.r.runSessions(ctx, ended, a.r.aAgg.reconnect, func() sessionResult {
		return a.session(ctx, cookie, ended)
	})
}

// session is one control socket's life: join, listen, and leave.
func (a *audioClient) session(ctx context.Context, cookie string, ended *atomic.Bool) (res sessionResult) {
	agg := a.r.aAgg
	agg.inc("attempted")
	t0 := time.Now()

	dctx, cancel := context.WithTimeout(ctx, dialTimeout)
	c, resp, err := websocket.Dial(dctx, a.r.wsURL("/api/audio/ws", ""), a.r.dialOptions(cookie))
	cancel()
	if err != nil {
		if ctx.Err() == nil {
			agg.fail("ws_dial", httpStatus(resp))
		}
		return res
	}
	res.opened = true
	c.SetReadLimit(1 << 20)
	done := make(chan struct{})
	stopping := false
	defer func() {
		close(done)
		if stopping {
			_ = c.Close(websocket.StatusNormalClosure, "")
		}
		_ = c.CloseNow()
	}()
	frames := readFrames(c, done)
	send := func(v any) error {
		b, merr := json.Marshal(v)
		if merr != nil {
			return merr
		}
		wctx, wcancel := context.WithTimeout(context.Background(), writeTimeout)
		defer wcancel()
		return c.Write(wctx, websocket.MessageText, b)
	}
	showEnded := func() {
		res.terminal = true
		ended.Store(true)
		agg.drop("show_ended")
		a.r.showEnded.Store(true)
	}

	// 1. Availability: wait for an audio_state that offers this stream, as the
	//    patron page does before it draws a player.
	timer := time.NewTimer(availableTimeout)
	defer timer.Stop()
	lastReason := ""
available:
	for {
		select {
		case <-ctx.Done():
			stopping = true
			return res
		case <-timer.C:
			agg.notAvailable(lastReason)
			return res
		case f := <-frames:
			switch {
			case f.closed:
				agg.fail("ws_closed_early", f.closeCode)
				return res
			case f.Type == "show_ended":
				showEnded()
				return res
			case f.Type == "audio_state":
				ok, why := f.offered(a.stream)
				if ok {
					break available
				}
				lastReason = why
			}
		}
	}

	// 2. The peer, receive-only, no ICE servers. The counters' session ends
	//    after the peer is closed, so no late packet lands in the next one.
	a.stats.begin(time.Now())
	defer a.stats.end()
	pc, err := a.r.api.NewPeerConnection(webrtc.Configuration{ICEServers: []webrtc.ICEServer{}})
	if err != nil {
		agg.fail("generator_error", 0)
		return res
	}
	pcDone := make(chan struct{})
	defer func() {
		close(pcDone)
		_ = pc.Close()
	}()
	states := make(chan webrtc.PeerConnectionState, 16)
	pc.OnConnectionStateChange(func(s webrtc.PeerConnectionState) {
		select {
		case states <- s:
		case <-pcDone:
		}
	})
	firstRTP := make(chan struct{})
	var firstOnce sync.Once
	var lastRTP atomic.Int64
	pc.OnTrack(func(tr *webrtc.TrackRemote, rcv *webrtc.RTPReceiver) {
		a.stats.mu.Lock()
		a.stats.codec = tr.Codec().MimeType
		a.stats.mu.Unlock()
		go func() {
			for {
				if _, _, rerr := rcv.ReadRTCP(); rerr != nil {
					return
				}
			}
		}()
		for {
			p, _, rerr := tr.ReadRTP()
			if rerr != nil {
				return
			}
			now := time.Now()
			if a.stats.packet(now, p) {
				a.st.table.observe(p.SequenceNumber, p.Timestamp, now)
			}
			lastRTP.Store(now.UnixNano())
			firstOnce.Do(func() { close(firstRTP) })
		}
	})

	// Candidates found before the offer frame is written wait for it, as
	// patron.js's do: media drops a candidate for a peer it has not created.
	var cmu sync.Mutex
	offerSent := false
	var queued []webrtc.ICECandidateInit
	sendICE := func(j webrtc.ICECandidateInit) {
		mid, idx := "", 0
		if j.SDPMid != nil {
			mid = *j.SDPMid
		}
		if j.SDPMLineIndex != nil {
			idx = int(*j.SDPMLineIndex)
		}
		_ = send(map[string]any{
			"type": "ice", "stream": a.stream, "candidate": j.Candidate,
			"sdp_mid": mid, "sdp_m_line_index": idx,
		})
	}
	pc.OnICECandidate(func(cand *webrtc.ICECandidate) {
		if cand == nil {
			return
		}
		j := cand.ToJSON()
		cmu.Lock()
		if !offerSent {
			queued = append(queued, j)
			cmu.Unlock()
			return
		}
		cmu.Unlock()
		sendICE(j)
	})
	if _, err := pc.AddTransceiverFromKind(webrtc.RTPCodecTypeAudio,
		webrtc.RTPTransceiverInit{Direction: webrtc.RTPTransceiverDirectionRecvonly}); err != nil {
		agg.fail("generator_error", 0)
		return res
	}

	// 3. Select, offer, trickle.
	if err := send(map[string]string{"type": "select", "stream": a.stream}); err != nil {
		agg.fail("ws_closed_early", -1)
		return res
	}
	offer, err := pc.CreateOffer(nil)
	if err == nil {
		err = pc.SetLocalDescription(offer)
	}
	if err != nil {
		agg.fail("generator_error", 0)
		return res
	}
	tOffer := time.Now()
	if err := send(map[string]string{"type": "offer", "stream": a.stream, "sdp": offer.SDP}); err != nil {
		agg.fail("ws_closed_early", -1)
		return res
	}
	cmu.Lock()
	offerSent = true
	pending := queued
	queued = nil
	cmu.Unlock()
	for _, j := range pending {
		sendICE(j)
	}

	// 4. The answer, or a refusal.
	timer.Reset(answerTimeout)
	answer := ""
	for answer == "" {
		select {
		case <-ctx.Done():
			stopping = true
			return res
		case <-timer.C:
			agg.fail("answer_timeout", 0)
			return res
		case f := <-frames:
			switch {
			case f.closed:
				agg.fail("ws_closed_early", f.closeCode)
				return res
			case f.Type == "show_ended":
				showEnded()
				return res
			case f.Type == "unavailable":
				agg.refusal(f.Reason)
				_ = pc.Close()
				return a.afterRefusal(ctx, frames, &stopping, showEnded, res)
			case f.Type == "answer":
				answer = f.SDP
			}
		}
	}
	tAnswer := time.Now()
	negotiated := srtpNegotiated(srtpOffers[a.r.cfg.srtp], answer)
	if err := pc.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeAnswer, SDP: answer}); err != nil {
		agg.fail("set_remote_failed", 0)
		return res
	}

	// 5. ICE and DTLS.
	timer.Reset(connectTimeout)
	var tConnected time.Time
	for tConnected.IsZero() {
		select {
		case <-ctx.Done():
			stopping = true
			return res
		case <-timer.C:
			agg.fail("ice_dtls_timeout", 0)
			return res
		case s := <-states:
			switch s {
			case webrtc.PeerConnectionStateConnected:
				tConnected = time.Now()
			case webrtc.PeerConnectionStateFailed, webrtc.PeerConnectionStateClosed:
				agg.fail("ice_dtls_failed", 0)
				return res
			}
		case f := <-frames:
			switch {
			case f.closed:
				agg.fail("ws_closed_early", f.closeCode)
				return res
			case f.Type == "show_ended":
				showEnded()
				return res
			}
		}
	}

	// 6. The first packet.
	timer.Reset(firstRTPTimeout)
	select {
	case <-ctx.Done():
		stopping = true
		return res
	case <-timer.C:
		agg.fail("no_rtp", 0)
		return res
	case <-firstRTP:
	}
	tFirst := time.Now()
	agg.connectedAfter(tOffer.Sub(t0), tAnswer.Sub(tOffer), tConnected.Sub(tAnswer), tFirst.Sub(tConnected), tFirst.Sub(t0))
	agg.srtpNegotiated(negotiated)

	// 7. Listening.
	a.st.receiving.Add(1)
	a.r.receiving.Add(1)
	listenFrom := time.Now()
	defer func() {
		a.st.receiving.Add(-1)
		a.r.receiving.Add(-1)
		a.stats.mu.Lock()
		a.stats.listenS += time.Since(listenFrom).Seconds()
		a.stats.mu.Unlock()
	}()
	defer func() {
		a.stats.crosscheck(pc.GetStats())
	}()
	stall := time.NewTicker(500 * time.Millisecond)
	defer stall.Stop()
	var discSince time.Time
	for {
		select {
		case <-ctx.Done():
			stopping = true
			return res
		case now := <-stall.C:
			if now.Sub(time.Unix(0, lastRTP.Load())) > rtpStallAfter {
				agg.drop("rtp_stall")
				return res
			}
		case s := <-states:
			switch s {
			case webrtc.PeerConnectionStateDisconnected:
				// Not acted on: it may recover. Its length is recorded.
				discSince = time.Now()
				agg.disconnected(0)
			case webrtc.PeerConnectionStateConnected:
				if !discSince.IsZero() {
					agg.disconnected(time.Since(discSince))
					discSince = time.Time{}
				}
			case webrtc.PeerConnectionStateFailed:
				agg.drop("peer_failed")
				return res
			case webrtc.PeerConnectionStateClosed:
				agg.drop("peer_closed")
				return res
			}
		case f := <-frames:
			switch {
			case f.closed:
				agg.wsClosed(f.closeCode)
				return res
			case f.Type == "show_ended":
				showEnded()
				return res
			case f.Type == "audio_state":
				// The "relay error clears media state" hazard would show here:
				// a connected listener told its stream is unavailable.
				if ok, why := f.offered(a.stream); !ok {
					agg.streamUnavailable(f.at, a.stream, why)
				}
			}
		}
	}
}

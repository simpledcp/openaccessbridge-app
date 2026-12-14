package main

// The tool against the appliance's REAL patron surface, in process: the
// internal/web server (QR join, cookie, both sockets, the session gate, the
// caption hub's cap) and the internal/audio/webrtcpeer hub (pion answer, ICE,
// DTLS, SRTP fan-out, the peer cap), joined by a signaler that does what core's
// relay and media's handler do, minus the loopback socket between them. Only
// the Opus encoder is a stand-in.
//
// What this proves: the tool performs the real patron path and counts what it
// receives, and its refusal buckets match the copy the server really sends.
// What it does not: anything about load, the N100, or a network.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/pion/rtp"
	"github.com/pion/webrtc/v4"
	"github.com/simpledcp/openaccessbridge/internal/audio/encode"
	"github.com/simpledcp/openaccessbridge/internal/audio/webrtcpeer"
	"github.com/simpledcp/openaccessbridge/internal/caption/fanout"
	"github.com/simpledcp/openaccessbridge/internal/ipc"
	"github.com/simpledcp/openaccessbridge/internal/model"
	"github.com/simpledcp/openaccessbridge/internal/web"
)

// toneEncoder stands in for the gst-launch Opus encode: one 10 ms CELT
// fullband packet every 10 ms, as D25 configures opusenc.
type toneEncoder struct {
	seq    uint16
	ts     uint32
	closed chan struct{}
	once   sync.Once
}

func newToneEncoder() *toneEncoder { return &toneEncoder{closed: make(chan struct{}), seq: 65500} }

func (f *toneEncoder) WritePCM([]float64) error { return nil }

func (f *toneEncoder) ReadRTP(buf []byte) (int, error) {
	select {
	case <-f.closed:
		return 0, errors.New("closed")
	case <-time.After(10 * time.Millisecond):
	}
	f.seq++ // starts near the wrap, so a run crosses it
	f.ts += 480
	pkt := rtp.Packet{
		Header:  rtp.Header{Version: 2, PayloadType: 111, SequenceNumber: f.seq, Timestamp: f.ts, SSRC: 0x5eed},
		Payload: append([]byte{30 << 3}, bytes.Repeat([]byte{0x55}, 59)...),
	}
	b, err := pkt.Marshal()
	if err != nil {
		return 0, err
	}
	return copy(buf, b), nil
}

func (f *toneEncoder) Stats() encode.StreamStats { return encode.StreamStats{} }
func (f *toneEncoder) Err() error                { return nil }
func (f *toneEncoder) Close() error {
	f.once.Do(func() { close(f.closed) })
	return nil
}

// hubSignaler is core's mediaSignaler and media's handleSignal folded into
// one: the cap travels with the offer, and refusals come back as classes.
type hubSignaler struct {
	hub      *webrtcpeer.Hub
	maxPeers int
}

func (s *hubSignaler) Signal(ctx context.Context, peerID string, in web.SignalFrame) ([]web.SignalFrame, error) {
	switch in.Type {
	case "offer":
		actx, cancel := context.WithTimeout(ctx, 4*time.Second)
		defer cancel()
		sdp, err := s.hub.Answer(actx, peerID, in.Stream, in.SDP, s.maxPeers)
		switch {
		case errors.Is(err, webrtcpeer.ErrAtCapacity):
			return nil, web.ErrPlaybackRefused{Class: ipc.ReasonAtCapacity}
		case errors.Is(err, webrtcpeer.ErrNoSource):
			return nil, web.ErrPlaybackRefused{Class: ipc.ReasonNoEncoder}
		case err != nil:
			return nil, web.ErrPlaybackRefused{Class: ipc.ReasonNegotiationFailed}
		}
		return []web.SignalFrame{{Type: "answer", Stream: in.Stream, SDP: sdp}}, nil
	case "ice":
		mid := in.SDPMid
		idx := uint16(in.SDPMLineIndex)
		_ = s.hub.AddCandidate(peerID, webrtc.ICECandidateInit{Candidate: in.Candidate, SDPMid: &mid, SDPMLineIndex: &idx})
	case "close":
		s.hub.ClosePeer(peerID)
	}
	return nil, nil
}

// applianceStandIn is the patron surface of a Low-Cost Replacement appliance
// with the given cap, one show issued, and HI and VI-N streaming.
type applianceStandIn struct {
	srv      *web.Server
	ts       *httptest.Server
	captions *fanout.Hub
	joinURL  string
}

func newApplianceStandIn(t *testing.T, maxClients int, withAudio bool) *applianceStandIn {
	t.Helper()
	capHub := fanout.NewHub(fanout.Options{Auditorium: "Auditorium 3", MaxClients: maxClients})
	deps := web.Deps{Hub: capHub}
	if withAudio {
		peers, err := webrtcpeer.New(webrtcpeer.Options{})
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(peers.Close)
		for _, s := range []model.StreamType{model.StreamHI, model.StreamVIN} {
			if err := peers.Publish(s, newToneEncoder()); err != nil {
				t.Fatal(err)
			}
		}
		streaming := func(s model.StreamType) model.AudioStreamState {
			return model.AudioStreamState{StreamType: s, Present: true, DeviceConnected: true,
				Status: model.QualExcellent, EncoderState: model.EncoderStateStreaming}
		}
		deps.Audio = func() []model.AudioStreamState {
			return []model.AudioStreamState{streaming(model.StreamHI), streaming(model.StreamVIN)}
		}
		deps.Signaler = &hubSignaler{hub: peers, maxPeers: maxClients}
	}
	srv, err := web.NewServer(web.Config{
		Profile: model.ProfileLowCostReplacement, PatronBind: "127.0.0.1:0", AdminBind: "127.0.0.1:0",
		Auditorium: "Auditorium 3", DefaultLanguage: "en", PerShowToken: true,
	}, deps)
	if err != nil {
		t.Fatal(err)
	}
	ts := httptest.NewServer(srv.PatronHandler())
	t.Cleanup(ts.Close)
	issued, err := srv.Sessions().Issue(web.IssueOptions{})
	if err != nil {
		t.Fatal(err)
	}
	capHub.SetTrackKind("en", model.TrackClosedCaption)
	return &applianceStandIn{srv: srv, ts: ts, captions: capHub,
		joinURL: ts.URL + "/accessibility?t=" + issued.Token}
}

// publishCues drives the caption hub until ctx ends: a cue in, a cue out.
func (a *applianceStandIn) publishCues(ctx context.Context) {
	tick := time.NewTicker(150 * time.Millisecond)
	defer tick.Stop()
	visible := false
	for n := int64(0); ; n++ {
		select {
		case <-ctx.Done():
			return
		case <-tick.C:
		}
		visible = !visible
		a.captions.PublishCue("en", visible, model.Cue{ResourceID: "r", Language: "en", StartMS: n, Text: "words"})
	}
}

func runTool(t *testing.T, args ...string) *report {
	t.Helper()
	out := filepath.Join(t.TempDir(), "r.json")
	cfg, err := parseConfig(append(args, "--out", out), &bytes.Buffer{})
	if err != nil {
		t.Fatal(err)
	}
	var stderr bytes.Buffer
	rep, err := run(context.Background(), cfg, &stderr)
	if err != nil {
		t.Fatalf("run: %v\n%s", err, stderr.String())
	}
	t.Logf("tool output:\n%s", stderr.String())
	// What reaches the operator's terminal and the report carries no token.
	b, _ := json.Marshal(rep)
	tok := cfg.joinURL[strings.Index(cfg.joinURL, "t=")+2:]
	if strings.Contains(stderr.String(), tok) || strings.Contains(string(b), tok) {
		t.Fatal("the token leaked into the output")
	}
	if strings.Contains(string(b), "words") {
		t.Fatal("caption text reached the report")
	}
	if err := writeReport(out, rep); err != nil {
		t.Fatal(err)
	}
	return rep
}

func TestAgainstTheRealPatronSurface(t *testing.T) {
	requireRoutableInterface(t)
	app := newApplianceStandIn(t, 1, true)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go app.publishCues(ctx)

	// Two patrons against a cap of one, at once: one listens and reads
	// captions, the other is refused by both caps, each exactly once.
	rep := runTool(t, "--join-url", app.joinURL, "--webrtc", "2", "--captions", "2",
		"--feeds", "HI", "--ramp-per-s", "0", "--duration", "3s", "--reconnect=false",
		"--progress", "1s", "--window", "1s")

	a := rep.Audio
	if a.Joins.Connected != 1 || a.Joins.RefusedAtCap != 1 {
		t.Fatalf("audio connected %d refused_at_cap %d, want 1 and 1 (joins %+v)",
			a.Joins.Connected, a.Joins.RefusedAtCap, a.Joins)
	}
	hi := a.ByStream["HI"]
	if hi == nil || hi.Codec != "audio/opus" || hi.RTP.Packets < 50 {
		t.Fatalf("HI stream = %+v: want Opus RTP arriving", hi)
	}
	if hi.Opus.Share10ms != 1 || hi.Opus.PayloadsLE3Bytes != 0 {
		t.Errorf("opus = %+v: every packet is a 10 ms frame", hi.Opus)
	}
	if hi.RTP.LossPct > 5 {
		t.Errorf("loss %.3f%% on an in-process path", hi.RTP.LossPct)
	}
	c := rep.Captions
	if c.Joins["subscribed"] != 1 || c.Joins["refused_at_cap"] != 1 {
		t.Fatalf("captions subscribed %d refused_at_cap %d, want 1 and 1", c.Joins["subscribed"], c.Joins["refused_at_cap"])
	}
	if c.Messages.ByType["state"] < 5 {
		t.Errorf("only %d caption states arrived", c.Messages.ByType["state"])
	}
	if rep.Target.Token != "REDACTED" || rep.EndReason != "duration" {
		t.Errorf("target %+v end %s", rep.Target, rep.EndReason)
	}
	if len(rep.Windows) == 0 || !contains(rep.Flags, "SAME_HOST") || !contains(rep.Flags, "NOT_ALL_JOINED") {
		t.Errorf("windows %d flags %v: a cap-limited run never reaches its targets", len(rep.Windows), rep.Flags)
	}
	if rep.Config.MDNS != "off" || a.SRTPNegotiatedDerived["AES_CM_128_HMAC_SHA1_80"] != 1 {
		t.Errorf("mdns %q srtp %v: same host is mDNS off, and the default order is a phone's", rep.Config.MDNS, a.SRTPNegotiatedDerived)
	}
	if p := rep.PageLoads; p.OK["page"] != 2 || p.OK["asset"] != 4 || p.OK["languages"] != 2 || len(p.Failed) != 0 {
		t.Errorf("page loads %+v: each patron loads the page, its two assets and the languages", p)
	}
}

// A refused audio patron does what the page does: shows the refusal and waits
// on its open socket. It never re-offers, so media builds one refused peer for
// it, not one a second — even with reconnect on.
func TestAudioRefusalIsNotRetried(t *testing.T) {
	requireRoutableInterface(t)
	app := newApplianceStandIn(t, 1, true)
	rep := runTool(t, "--join-url", app.joinURL, "--webrtc", "2", "--captions", "0",
		"--feeds", "HI", "--ramp-per-s", "0", "--duration", "4s", "--progress", "1s")
	j := rep.Audio.Joins
	if j.Attempted != 2 || j.Connected != 1 || j.RefusedAtCap != 1 || j.IdleAfterRefusal != 1 || rep.Audio.Reconnects != 0 {
		t.Errorf("attempted %d connected %d refused %d idle %d reconnects %d; want 2, 1, 1, 1, 0",
			j.Attempted, j.Connected, j.RefusedAtCap, j.IdleAfterRefusal, rep.Audio.Reconnects)
	}
	if rep.Config.AudioRetryAtCapS != 0 {
		t.Errorf("audio_retry_at_cap_s = %v", rep.Config.AudioRetryAtCapS)
	}
}

// Re-issuing a show ends it for every patron. The tool reads that as
// show_ended on both sockets, stops reconnecting, and ends the run early.
func TestShowEndIsTerminal(t *testing.T) {
	requireRoutableInterface(t)
	app := newApplianceStandIn(t, 10, true)
	go func() {
		time.Sleep(2 * time.Second)
		app.srv.EndShow()
	}()
	rep := runTool(t, "--join-url", app.joinURL, "--webrtc", "1", "--captions", "1",
		"--feeds", "AD", "--duration", "20s", "--progress", "1s")
	if rep.EndReason != "all_patrons_finished" {
		t.Errorf("end reason %q: every patron saw the show end", rep.EndReason)
	}
	if rep.Audio.Drops["show_ended"] != int64(1) || rep.Captions.ShowEnded != 1 {
		t.Errorf("show_ended audio %v captions %d", rep.Audio.Drops["show_ended"], rep.Captions.ShowEnded)
	}
	if rep.Audio.Reconnects != 0 || rep.Captions.Reconnects != 0 || !contains(rep.Flags, "SHOW_ENDED") {
		t.Errorf("reconnects %d/%d flags %v", rep.Audio.Reconnects, rep.Captions.Reconnects, rep.Flags)
	}
	if rep.Audio.ByStream["VI-N"] == nil || rep.Audio.ByStream["VI-N"].RTP.Packets == 0 {
		t.Error("the AD alias must reach the VI-N stream")
	}
}

// Captions alone need no network interface, so this runs everywhere: the QR
// join and cookie, a refused token, and a report built from a real hub.
func TestCaptionsOnlyAgainstTheRealPatronSurface(t *testing.T) {
	app := newApplianceStandIn(t, 3, false)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go app.publishCues(ctx)
	rep := runTool(t, "--join-url", app.joinURL, "--webrtc", "0", "--captions", "3",
		"--ramp-per-s", "20", "--duration", "6500ms", "--progress", "1s", "--window", "2s")
	c := rep.Captions
	if c.Joins["subscribed"] != 3 || c.SubscribedMinDuringHold == nil || *c.SubscribedMinDuringHold != 3 {
		t.Fatalf("subscribed %d min %v, want 3 throughout", c.Joins["subscribed"], c.SubscribedMinDuringHold)
	}
	if rep.SteadyUTC == nil || contains(rep.Flags, "NOT_ALL_JOINED") {
		t.Errorf("steady %v flags %v", rep.SteadyUTC, rep.Flags)
	}
	if c.SpreadMS.N == 0 || c.ByLanguage["en"].DistinctSeq == 0 {
		t.Errorf("spread %+v by_language %+v: states reached three clients", c.SpreadMS, c.ByLanguage)
	}
	if c.Seq.SnapshotOnSubscribe != 3 {
		t.Errorf("snapshot_on_subscribe = %d, want one per subscription", c.Seq.SnapshotOnSubscribe)
	}
	if c.DeliveryMS != nil || !strings.HasPrefix(c.DeliveryNote, "not measured") {
		t.Errorf("delivery %+v %q: no core log was given", c.DeliveryMS, c.DeliveryNote)
	}
	if p := rep.PageLoads; p.OK["page"] != 3 || p.OK["asset"] != 6 || p.OK["languages"] != 3 || p.PerJoin.N != 3 {
		t.Errorf("page loads %+v: three patrons, each the page, two assets and the languages", p)
	}

	// A token that is not this show's gets no cookie, so no patron starts.
	bad := app.ts.URL + "/accessibility?t=cb1.bogus.bogus"
	rep = runTool(t, "--join-url", bad, "--webrtc", "0", "--captions", "2", "--duration", "1s")
	if rep.Captions.Joins["join_http"] != 2 || rep.Captions.Joins["subscribed"] != 0 {
		t.Errorf("bad token: joins %v", rep.Captions.Joins)
	}
	if rep.EndReason != "all_patrons_finished" {
		t.Errorf("end reason %q", rep.EndReason)
	}
}

func contains(xs []string, x string) bool {
	for _, v := range xs {
		if v == x {
			return true
		}
	}
	return false
}

// requireRoutableInterface skips without a non-loopback address: pion gathers
// host candidates on real interfaces only, so two peers on one machine have
// nothing to meet on (as webrtcpeer's own tests do).
func requireRoutableInterface(t *testing.T) {
	t.Helper()
	ifaces, err := net.Interfaces()
	if err != nil {
		t.Skipf("cannot enumerate interfaces: %v", err)
	}
	for _, i := range ifaces {
		if i.Flags&net.FlagUp == 0 || i.Flags&net.FlagLoopback != 0 {
			continue
		}
		if addrs, aerr := i.Addrs(); aerr == nil && len(addrs) > 0 {
			return
		}
	}
	t.Skip("no non-loopback interface: the tool and the peer hub have no host candidate to meet on")
}

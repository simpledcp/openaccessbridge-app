package acsp

import (
	"bufio"
	"bytes"
	"context"
	"encoding/hex"
	"net"
	"testing"
	"time"
)

func unhex(t *testing.T, s string) []byte {
	t.Helper()
	b, err := hex.DecodeString(s)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

// serverSide accepts one connection and lets the test play the cinema server.
func serverSide(t *testing.T, c TCPConnector) (net.Conn, Transport) {
	t.Helper()
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	tr, err := c.Connect(context.Background(), l.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	srv, err := l.Accept()
	if err != nil {
		t.Fatal(err)
	}
	_ = srv.SetDeadline(time.Now().Add(5 * time.Second))
	t.Cleanup(func() { srv.Close(); tr.Close() })
	return srv, tr
}

// The requests are a Christie server's own bytes (only the address in the list's
// URL is changed), and the replies are laid out as a USL caption encoder's were.
func TestTCPTransportSpeaksTheRecordedProtocol(t *testing.T) {
	const key = "060e2b340205010102070202"
	srv, tr := serverSide(t, TCPConnector{DeviceName: "USL Caption Encoder v180222"})
	br := bufio.NewReader(srv)
	url := hex.EncodeToString([]byte("http://192.0.2.5/closed_text.xml\x00"))
	const pos = "0000000000000018" + "0000000000000001" + "00000000"
	steps := []struct {
		name, send, replyStart string
		want                   Request
	}{
		{"announce", key + "00000000" + "83000018" + "00000001000000006b24129143687269737469652044435300"[:48],
			"00000001" + "000000006b241291" + "8300001c" + hex.EncodeToString([]byte("USL Caption Encoder v180222\x00")) + "00" + "83",
			Request{Type: ReqAnnounce, ServerID: "Christie DCS"}},
		{"lease", key + "02000000" + "83000008" + "0000000200000e10", "00000002" + "00" + "83",
			Request{Type: ReqGetNewLease, LeaseMS: 3600000}},
		{"status", key + "04000000" + "83000004" + "00000003", "00000003" + "00" + "83", Request{Type: ReqStatus}},
		{"rpl", key + "06000000" + "83000029" + "0000000400000002" + url, "00000004" + "0a" + "83",
			Request{Type: ReqSetRPLLocation, PlayoutID: "2", RPLLocation: "http://192.0.2.5/closed_text.xml"}},
		{"timeline before output", key + "0a000000" + "83000024" + "0000000500000002" + "000000000000054f" + pos, "00000005" + "0a" + "83",
			Request{Type: ReqUpdateTimeline, PlayoutID: "2", TimelineMS: 56625}},
		{"output on", key + "08000000" + "83000005" + "0000000701", "00000007" + "00" + "83",
			Request{Type: ReqSetOutputMode, OutputEnabled: BoolPtr(true)}},
		{"timeline playing", key + "0a000000" + "83000024" + "0000000800000002" + "000000000000058b" + pos, "00000008" + "0a" + "83",
			Request{Type: ReqUpdateTimeline, PlayoutID: "2", TimelineMS: 59125, PlayState: PlayPlaying}},
		{"terminate", key + "0c000000" + "83000004" + "00000062", "00000062" + "04" + "83", Request{Type: ReqTerminateLease}},
	}
	for _, s := range steps {
		msg := unhex(t, s.send)
		if _, err := srv.Write(msg); err != nil {
			t.Fatalf("%s: %v", s.name, err)
		}
		// The reply must come before anyone takes the request: the server waits 3 s.
		kind, body, err := readMessage(br)
		if err != nil {
			t.Fatalf("%s: no reply: %v", s.name, err)
		}
		if kind != msg[wireKindByte]+1 || !bytes.HasPrefix(body, unhex(t, s.replyStart)) {
			t.Errorf("%s: reply %02x %x, want it to start %s", s.name, kind, body, s.replyStart)
		}
		got, err := tr.Recv(context.Background())
		if err != nil {
			t.Fatalf("%s: %v", s.name, err)
		}
		if (got.OutputEnabled == nil) != (s.want.OutputEnabled == nil) || got.OutputEnabled != nil && *got.OutputEnabled != *s.want.OutputEnabled {
			t.Errorf("%s: output %v", s.name, got.OutputEnabled)
		}
		got.OutputEnabled, s.want.OutputEnabled, got.Received = nil, nil, time.Time{}
		if got.Type != s.want.Type || got.ServerID != s.want.ServerID || got.LeaseMS != s.want.LeaseMS || got.PlayoutID != s.want.PlayoutID ||
			got.RPLLocation != s.want.RPLLocation || got.TimelineMS != s.want.TimelineMS || got.PlayState != s.want.PlayState {
			t.Errorf("%s: got %+v, want %+v", s.name, got, s.want)
		}
	}
}

func TestTCPTransportEndsOnSilenceAndOnGarbage(t *testing.T) {
	_, quiet := serverSide(t, TCPConnector{IdleTimeout: 50 * time.Millisecond})
	srv, garbage := serverSide(t, TCPConnector{})
	if _, err := srv.Write(bytes.Repeat([]byte("x"), 40)); err != nil {
		t.Fatal(err)
	}
	for name, tr := range map[string]Transport{"silence": quiet, "garbage": garbage} {
		ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		if _, err := tr.Recv(ctx); err != ErrTransportClosed {
			t.Errorf("%s: Recv = %v, want the link to end", name, err)
		}
		cancel()
	}
}

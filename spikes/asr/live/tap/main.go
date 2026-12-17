// Command tap joins a running OpenAccessBridge as one more audio listener and
// writes what that listener hears to stdout as raw S16LE mono 16 kHz audio.
//
// It is a SPIKE tool (spikes/asr/live/README section): the media process holds
// the sound card, so this is how live audio reaches an engine without changing
// the appliance or interrupting anybody who is listening. It stores nothing.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"net"
	"net/url"
	"os"
	"os/exec"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/coder/websocket"
	"github.com/pion/ice/v4"
	"github.com/pion/webrtc/v4"
)

func main() {
	base := flag.String("url", "http://127.0.0.1:18080", "the patron page's address")
	stream := flag.String("stream", "HI", "HI or VI-N")
	flag.Parse()
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM, syscall.SIGPIPE)
	defer stop()
	if err := tap(ctx, *base, *stream); err != nil && ctx.Err() == nil {
		fmt.Fprintln(os.Stderr, "tap:", err)
		os.Exit(1)
	}
}

// decoder turns the Opus packets into PCM on stdout, in order, filling a lost
// packet so that the audio clock keeps running.
func decoder(ctx context.Context) (*net.UDPConn, *exec.Cmd, error) {
	probe, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		return nil, nil, err
	}
	port := probe.LocalAddr().(*net.UDPAddr).Port
	probe.Close()
	cmd := exec.CommandContext(ctx, "gst-launch-1.0", "-q", "udpsrc", "address=127.0.0.1", fmt.Sprintf("port=%d", port),
		"caps=application/x-rtp,media=audio,clock-rate=48000,encoding-name=OPUS,payload=111",
		"!", "rtpjitterbuffer", "latency=40", "do-lost=true", "!", "rtpopusdepay", "!", "opusdec", "plc=true",
		"!", "audioconvert", "!", "audioresample", "!", "audio/x-raw,format=S16LE,channels=1,rate=16000",
		"!", "fdsink", "fd=1", "sync=false")
	cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	if err := cmd.Start(); err != nil {
		return nil, nil, err
	}
	out, err := net.DialUDP("udp4", nil, &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1), Port: port})
	return out, cmd, err
}

func tap(ctx context.Context, base, stream string) error {
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	u, err := url.Parse(base)
	if err != nil {
		return err
	}
	u.Scheme = strings.Replace(u.Scheme, "http", "ws", 1)
	u.Path = "/api/audio/ws"
	c, _, err := websocket.Dial(ctx, u.String(), nil)
	if err != nil {
		return fmt.Errorf("the app does not answer at %s: %w", base, err)
	}
	defer c.CloseNow()
	c.SetReadLimit(1 << 20)
	send := func(v any) error {
		b, _ := json.Marshal(v)
		return c.Write(ctx, websocket.MessageText, b)
	}

	rtp, gst, err := decoder(ctx)
	if err != nil {
		return fmt.Errorf("start the decoder: %w", err)
	}
	defer rtp.Close()
	stopped := make(chan struct{})
	go func() { cancel(fmt.Errorf("the decoder stopped: %v", gst.Wait())); close(stopped) }()
	// It holds this process's stdout: left running, the reader never learns that
	// the audio has ended, and shows the last level for ever.
	defer func() { cancel(nil); <-stopped }()
	connected := time.AfterFunc(15*time.Second, func() { cancel(errors.New("no audio arrived within 15 s of asking")) })
	defer connected.Stop()

	var se webrtc.SettingEngine
	se.SetICEMulticastDNSMode(ice.MulticastDNSModeDisabled)
	pc, err := webrtc.NewAPI(webrtc.WithSettingEngine(se)).NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		return err
	}
	defer pc.Close()
	pc.OnConnectionStateChange(func(s webrtc.PeerConnectionState) {
		if s == webrtc.PeerConnectionStateFailed || s == webrtc.PeerConnectionStateClosed {
			cancel(errors.New("the audio connection was lost"))
		}
	})
	pc.OnTrack(func(tr *webrtc.TrackRemote, _ *webrtc.RTPReceiver) {
		connected.Stop()
		fmt.Fprintln(os.Stderr, "tap: receiving", stream)
		for {
			_ = tr.SetReadDeadline(time.Now().Add(5 * time.Second))
			p, _, err := tr.ReadRTP()
			if err != nil {
				cancel(errors.New("no audio has arrived for 5 s"))
				return
			}
			p.PayloadType = 111 // what the decoder's caps say
			p.Extension, p.Extensions = false, nil
			if b, err := p.Marshal(); err == nil {
				_, _ = rtp.Write(b)
			}
		}
	})
	if _, err := pc.AddTransceiverFromKind(webrtc.RTPCodecTypeAudio,
		webrtc.RTPTransceiverInit{Direction: webrtc.RTPTransceiverDirectionRecvonly}); err != nil {
		return err
	}
	offer, err := pc.CreateOffer(nil)
	if err != nil {
		return err
	}
	gathered := webrtc.GatheringCompletePromise(pc)
	if err := pc.SetLocalDescription(offer); err != nil {
		return err
	}
	<-gathered
	if err := send(map[string]string{"type": "select", "stream": stream}); err != nil {
		return err
	}
	if err := send(map[string]string{"type": "offer", "stream": stream, "sdp": pc.LocalDescription().SDP}); err != nil {
		return err
	}
	for {
		_, data, err := c.Read(ctx)
		if err != nil {
			if cause := context.Cause(ctx); cause != nil {
				return cause
			}
			return fmt.Errorf("the app closed the connection: %w", err)
		}
		var f struct{ Type, SDP, Reason string }
		if json.Unmarshal(data, &f) != nil {
			continue
		}
		switch f.Type {
		case "answer":
			if err := pc.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeAnswer, SDP: f.SDP}); err != nil {
				return err
			}
		case "unavailable":
			return fmt.Errorf("the app refused the stream: %s", f.Reason)
		}
	}
}

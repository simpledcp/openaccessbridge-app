package capture

import (
	"context"
	"errors"
	"io"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/simpledcp/openaccessbridge/internal/logging"
)

// fakeCatalog is a host whose inputs tests plug in and unplug.
type fakeCatalog struct {
	mu      sync.Mutex
	missing string // non-empty: why Resolve fails
	known   int
	recheck time.Duration
}

func (c *fakeCatalog) Devices() ([]Device, error) { return nil, nil }
func (c *fakeCatalog) Resolve(a Address) (OpenSpec, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.missing != "" {
		return OpenSpec{}, errors.New(c.missing)
	}
	return OpenSpec{Element: "fake", Device: a.Name, KnownChannels: c.known, Recheck: c.recheck}, nil
}
func (c *fakeCatalog) set(missing string) { c.mu.Lock(); c.missing = missing; c.mu.Unlock() }

// fakeOpener is a device of a fixed width whose channel n always reads n/100,
// and which, like a sound card, can be open only once.
type fakeOpener struct {
	t     *testing.T
	width int

	mu    sync.Mutex
	open  int
	opens int
	cur   *fakePCM
}

func (o *fakeOpener) Available() (bool, string) { return true, "" }
func (o *fakeOpener) Open(ctx context.Context, _ OpenSpec, channels int) (PCM, error) {
	o.mu.Lock()
	defer o.mu.Unlock()
	if channels != o.width {
		return nil, ErrChannelCount
	}
	if o.open > 0 {
		o.t.Error("the device was opened while it was already open")
		return nil, errors.New("busy")
	}
	o.open++
	o.opens++
	o.cur = &fakePCM{o: o, ctx: ctx, broken: make(chan struct{})}
	return o.cur, nil
}
func (o *fakeOpener) counts() (open, opens int) {
	o.mu.Lock()
	defer o.mu.Unlock()
	return o.open, o.opens
}
func (o *fakeOpener) unplug() { o.mu.Lock(); defer o.mu.Unlock(); close(o.cur.broken) }

type fakePCM struct {
	o      *fakeOpener
	ctx    context.Context
	broken chan struct{}
	once   sync.Once
}

func (p *fakePCM) ReadFrame() (Frame, error) {
	select {
	case <-p.ctx.Done():
		return Frame{}, io.EOF
	case <-p.broken:
		return Frame{}, errors.New("the input was disconnected")
	case <-time.After(time.Millisecond):
	}
	f := Frame{SampleRate: CaptureRate, Channels: p.o.width}
	for i := 0; i < 4; i++ {
		for c := 1; c <= p.o.width; c++ {
			f.Samples = append(f.Samples, float64(c)/100)
		}
	}
	return f, nil
}
func (p *fakePCM) Close() error {
	p.once.Do(func() { p.o.mu.Lock(); p.o.open--; p.o.mu.Unlock() })
	return nil
}

func newTestHub(t *testing.T, width int) (*Hub, *fakeCatalog, *fakeOpener) {
	cat, op := &fakeCatalog{}, &fakeOpener{t: t, width: width}
	h := NewHub(cat, op, logging.Nop())
	h.retry = 5 * time.Millisecond
	return h, cat, op
}

func start(t *testing.T, h *Hub, address string, want int) (*HubSource, <-chan Frame) {
	t.Helper()
	s, err := h.Source(address, want)
	if err != nil {
		t.Fatal(err)
	}
	ch, err := s.Start(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { s.Close() })
	return s, ch
}

func next(t *testing.T, ch <-chan Frame) Frame {
	t.Helper()
	select {
	case f, ok := <-ch:
		if !ok {
			t.Fatal("the frame channel closed")
		}
		return f
	case <-time.After(3 * time.Second):
		t.Fatal("no audio arrived")
	}
	return Frame{}
}

func eventually(t *testing.T, what string, ok func() bool) {
	t.Helper()
	for end := time.Now().Add(3 * time.Second); time.Now().Before(end); time.Sleep(2 * time.Millisecond) {
		if ok() {
			return
		}
	}
	t.Fatalf("timed out waiting for: %s", what)
}

func lanes(f Frame) []float64 { return f.Samples[:f.Channels] }

// HI and VI-N are two chains on the two channels of one card, and a card opens
// once. Before the hub each chain opened its own source.
func TestTwoChainsShareOneOpenDevice(t *testing.T) {
	h, _, op := newTestHub(t, 2)
	a, ca := start(t, h, "alsa:card", 2)
	b, cb := start(t, h, "alsa:card", 2)
	if fa, fb := next(t, ca), next(t, cb); fa.Channels != 2 || fb.Channels != 2 {
		t.Fatalf("widths %d and %d, want 2 and 2", fa.Channels, fb.Channels)
	}
	if _, opens := op.counts(); opens != 1 {
		t.Fatalf("the device was opened %d times for two chains", opens)
	}
	// One chain leaving must not take the other off the air.
	a.Close()
	for i := 0; i < 5; i++ {
		next(t, cb)
	}
	b.Close()
	eventually(t, "the device to be released", func() bool { open, _ := op.counts(); return open == 0 })
}

// A reconfigure stops a stream and starts another on the same card straight
// away. The new reader has to wait for the old one: fakeOpener fails the test
// if the device is ever opened twice at once.
func TestRestartWaitsForTheDeviceToBeReleased(t *testing.T) {
	h, _, _ := newTestHub(t, 2)
	for i := 0; i < 20; i++ {
		s, ch := start(t, h, "alsa:card", 2)
		next(t, ch)
		s.Close()
	}
}

func TestChannelSelection(t *testing.T) {
	for _, tc := range []struct {
		address string
		want    int
		width   int
		lanes   []float64
	}{
		{"alsa:card", 2, 8, []float64{0.01, 0.02}},
		{"alsa:card", 1, 2, []float64{0.01}},
		{"alsa:card", 2, 1, []float64{0.01}}, // too narrow: passed on for the mapper to refuse
		{"alsa:card[7,8]", 2, 8, []float64{0.07, 0.08}},
		{"alsa:card[8,7]", 2, 8, []float64{0.08, 0.07}},
		{"alsa:card[2]", 1, 2, []float64{0.02}},
	} {
		h, _, _ := newTestHub(t, tc.width)
		_, ch := start(t, h, tc.address, tc.want)
		f := next(t, ch)
		got := lanes(f)
		if len(got) != len(tc.lanes) || len(f.Samples) != 4*len(tc.lanes) {
			t.Errorf("%s on %d channels: %d lanes, %d samples", tc.address, tc.width, f.Channels, len(f.Samples))
			continue
		}
		for i := range got {
			if got[i] != tc.lanes[i] {
				t.Errorf("%s on %d channels gave %v, want %v", tc.address, tc.width, got, tc.lanes)
			}
		}
	}
}

func TestSelectingAChannelTheInputLacksIsExplained(t *testing.T) {
	h, _, _ := newTestHub(t, 2)
	s, ch := start(t, h, "alsa:card[4]", 1)
	eventually(t, "the problem to be reported", func() bool { return strings.Contains(s.Health().Detail, "channel 4") })
	if hl := s.Health(); hl.Connected || !hl.Present {
		t.Errorf("health = %+v, want present but not connected", hl)
	}
	select {
	case f := <-ch:
		t.Errorf("audio was delivered for a channel that does not exist: %v", lanes(f))
	case <-time.After(20 * time.Millisecond):
	}
}

// §6.1: "USB dongles get bumped in booths". The input comes back by itself, and
// in between the reason is reported.
func TestInputRecoversAfterBeingUnplugged(t *testing.T) {
	h, cat, op := newTestHub(t, 2)
	cat.set("the input device is not connected")
	s, ch := start(t, h, "by-id:usb-X,0", 2)
	eventually(t, "absence to be reported", func() bool {
		return s.Health() == Health{Detail: "the input device is not connected"}
	})
	cat.set("")
	next(t, ch)
	if hl := s.Health(); !hl.Connected || !hl.Present {
		t.Fatalf("health while delivering = %+v", hl)
	}

	cat.set("the input device is not connected")
	op.unplug()
	eventually(t, "the unplug to be reported", func() bool { return !s.Health().Connected })
	cat.set("")
	eventually(t, "the input to come back", func() bool { return s.Health().Connected })
	for len(ch) > 0 {
		<-ch
	}
	next(t, ch)
}

// A sound server moves a stream to another source when its own disappears, and
// the audio keeps flowing. It must stop being reported as the vanished input.
func TestAnInputThatVanishesWhileOpenStopsBeingServed(t *testing.T) {
	h, cat, _ := newTestHub(t, 2)
	cat.recheck = 5 * time.Millisecond
	s, ch := start(t, h, "pulse:mic", 2)
	next(t, ch)
	cat.set("the PulseAudio/PipeWire server has no source of that name")
	eventually(t, "the loss to be reported", func() bool {
		hl := s.Health()
		return !hl.Connected && !hl.Present && strings.Contains(hl.Detail, "no source of that name")
	})
}

// An input that does not say how wide it is may be opened too narrow for a
// chain that joins later.
func TestAWiderNeedReopensTheInput(t *testing.T) {
	cat, op := &fakeCatalog{}, &flexOpener{}
	h := NewHub(cat, op, nil)
	h.retry = 5 * time.Millisecond
	_, c1 := start(t, h, "alsa:any", 2)
	next(t, c1)
	_, c2 := start(t, h, "alsa:any[3,4]", 2)
	if got := lanes(next(t, c2)); got[0] != 0.03 || got[1] != 0.04 {
		t.Errorf("channels 3,4 gave %v", got)
	}
	next(t, c1)
}

// flexOpener accepts any channel count, as ALSA's converting PCMs do.
type flexOpener struct{}

func (flexOpener) Available() (bool, string) { return true, "" }
func (flexOpener) Open(ctx context.Context, _ OpenSpec, n int) (PCM, error) {
	return &fakePCM{o: &fakeOpener{width: n}, ctx: ctx, broken: make(chan struct{})}, nil
}

func TestAChainThatStopsReadingLosesOldAudioOnly(t *testing.T) {
	h, _, _ := newTestHub(t, 2)
	slow, sch := start(t, h, "alsa:card", 2)
	_, fast := start(t, h, "alsa:card", 2)
	for i := 0; i < subscriberQueue+30; i++ {
		next(t, fast)
	}
	slow.mu.Lock()
	dropped := slow.dropped
	slow.mu.Unlock()
	if dropped == 0 || len(sch) > subscriberQueue {
		t.Errorf("dropped=%d queued=%d: a stalled chain must shed audio, and be seen to", dropped, len(sch))
	}
}

func TestChannelCandidates(t *testing.T) {
	if got := channelCandidates(18, 2); got[0] != 18 || got[1] != 2 {
		t.Errorf("a known width must be tried first: %v", got)
	}
	if got := channelCandidates(0, 2); got[0] != 2 || got[1] != 1 {
		t.Errorf("an unknown input starts at stereo: %v", got)
	}
	if got := channelCandidates(0, 5); got[0] != 5 || got[1] != 6 {
		t.Errorf("a selection of channel 5 must start at 5 and go wider: %v", got)
	}
}

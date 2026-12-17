package main

import (
	"context"
	"errors"
	"io"
	"math"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/simpledcp/openaccessbridge/internal/audio/calibration"
	"github.com/simpledcp/openaccessbridge/internal/audio/capture"
	"github.com/simpledcp/openaccessbridge/internal/audio/encode"
	"github.com/simpledcp/openaccessbridge/internal/audio/mapper"
	"github.com/simpledcp/openaccessbridge/internal/logging"
	"github.com/simpledcp/openaccessbridge/internal/model"
)

// testHost stands in for a machine's audio inputs. Every input it has is stereo
// with a loud left channel and a quieter right one.
type testHost struct {
	unavailable string // non-empty: this host cannot open inputs at all

	mu      sync.Mutex
	present map[string]bool
	open    int
	maxOpen int
	opens   int
	level   float64 // the input level control, in dB
}

func (h *testHost) ReadControls(capture.Address) (capture.Controls, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	v := h.level
	return capture.Controls{Level: &v, LevelMax: 60, LevelStep: 1, LevelUnit: "dB"}, nil
}

func (h *testHost) ApplyControls(_ capture.Address, s model.InputSetting) (bool, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if s.Level == nil || *s.Level == h.level {
		return false, nil
	}
	h.level = *s.Level
	return true, nil
}

func (h *testHost) Available() (bool, string) { return h.unavailable == "", h.unavailable }

func (h *testHost) Devices() ([]capture.Device, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	var out []capture.Device
	for id := range h.present {
		out = append(out, capture.Device{ID: id, FriendlyName: id, Channels: 2, Stable: true})
	}
	return out, nil
}

func (h *testHost) Resolve(a capture.Address) (capture.OpenSpec, error) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if !h.present[a.Base] {
		return capture.OpenSpec{}, errors.New("the input device is not connected")
	}
	return capture.OpenSpec{Element: "test", Device: a.Base, KnownChannels: 2}, nil
}

func (h *testHost) Open(ctx context.Context, _ capture.OpenSpec, n int) (capture.PCM, error) {
	if n != 2 {
		return nil, capture.ErrChannelCount
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	h.open++
	h.opens++
	h.maxOpen = max(h.maxOpen, h.open)
	return &testPCM{h: h, ctx: ctx, next: time.Now()}, nil
}

type testPCM struct {
	h    *testHost
	ctx  context.Context
	next time.Time
	n    int
	once sync.Once
}

func (p *testPCM) ReadFrame() (capture.Frame, error) {
	p.next = p.next.Add(10 * time.Millisecond)
	select {
	case <-p.ctx.Done():
		return capture.Frame{}, io.EOF
	case <-time.After(time.Until(p.next)):
	}
	f := capture.Frame{SampleRate: 48000, Channels: 2, Samples: make([]float64, 960)}
	for i := 0; i < 480; i++ {
		v := math.Sin(2 * math.Pi * 440 * float64(p.n) / 48000)
		p.n++
		f.Samples[2*i], f.Samples[2*i+1] = 0.3*v, 0.03*v
	}
	return f, nil
}

func (p *testPCM) Close() error {
	p.once.Do(func() { p.h.mu.Lock(); p.h.open--; p.h.mu.Unlock() })
	return nil
}

func newManagerOn(t *testing.T, h *testHost, synthetic bool) *manager {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	m := newManagerFor(ctx, logging.Nop(), encode.NullBackend{}, capture.NewHub(h, h, nil), "", synthetic)
	t.Cleanup(func() { m.stopAll(); cancel() })
	return m
}

// noInputs is a host without GStreamer's ALSA plugin.
func noInputs() *capture.Hub {
	h := &testHost{unavailable: "audio inputs cannot be opened: test host"}
	return capture.NewHub(h, h, nil)
}

func waitFor(t *testing.T, what string, ok func() bool) {
	t.Helper()
	for end := time.Now().Add(5 * time.Second); time.Now().Before(end); time.Sleep(10 * time.Millisecond) {
		if ok() {
			return
		}
	}
	t.Fatalf("timed out waiting for: %s", what)
}

func levels(m *manager) map[model.StreamType]model.AudioStreamState {
	out := map[model.StreamType]model.AudioStreamState{}
	for _, s := range m.states() {
		out[s.StreamType] = s
	}
	return out
}

const card = "by-path:pci-0000:00:1b.0,0"

// One stereo input, left to HI and right to VI-N: the two streams measure
// DIFFERENT audio, under the input's own name, from a device opened once.
func TestARealStereoInputFeedsBothStreams(t *testing.T) {
	h := &testHost{present: map[string]bool{card: true}}
	m := newManagerOn(t, h, true)
	if res := m.configure(model.AuditoriumProfile{InputDeviceID: card, ChannelMapping: "stereo:L=HI,R=VI-N"}); !res.OK {
		t.Fatal(res.Error)
	}
	waitFor(t, "both streams to be measured", func() bool {
		l := levels(m)
		return l[model.StreamHI].DeviceConnected && l[model.StreamVIN].DeviceConnected
	})
	l := levels(m)
	if d := l[model.StreamHI].LevelDBFS - l[model.StreamVIN].LevelDBFS; d < 18 || d > 22 {
		t.Errorf("HI %.1f and VI-N %.1f dBFS; left is 20 dB above right, so the channels are mixed or swapped",
			l[model.StreamHI].LevelDBFS, l[model.StreamVIN].LevelDBFS)
	}
	for _, s := range l {
		if s.InputDeviceID != card {
			t.Errorf("%s is attributed to %q", s.StreamType, s.InputDeviceID)
		}
	}

	// The wizard can measure the same input while the show uses it.
	rep := m.cal.measure(calibration.Request{DeviceID: card, Mode: mapper.StereoLeftHIRightVIN})
	waitFor(t, "a settled calibration", func() bool { rep = m.cal.report(); return rep.Settled() })
	if !rep.Qualified() || rep.SourceKind != calibration.SourceHardware || len(rep.Streams) != 2 {
		t.Errorf("calibration beside a running show: %+v", rep)
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.maxOpen != 1 {
		t.Errorf("the input was open %d times at once", h.maxOpen)
	}
}

// Two mono feeds wired to the two sides of one card, named separately.
func TestAPairingCanUseTwoChannelsOfOneInput(t *testing.T) {
	m := newManagerOn(t, &testHost{present: map[string]bool{card: true}}, true)
	res := m.configure(model.AuditoriumProfile{ChannelMapping: "multi-device", StreamDevices: map[model.StreamType]string{
		model.StreamHI: card + "[2]", model.StreamVIN: card + "[1]",
	}})
	if !res.OK {
		t.Fatal(res.Error)
	}
	waitFor(t, "both streams to be measured", func() bool {
		l := levels(m)
		return l[model.StreamHI].DeviceConnected && l[model.StreamVIN].DeviceConnected
	})
	if l := levels(m); l[model.StreamHI].LevelDBFS > l[model.StreamVIN].LevelDBFS {
		t.Error("HI was assigned the quieter right channel and is measuring the left")
	}
	res = m.configure(model.AuditoriumProfile{ChannelMapping: "multi-device", StreamDevices: map[model.StreamType]string{
		model.StreamHI: card, model.StreamVIN: card + "[1]",
	}})
	if res.OK {
		t.Error("one channel was accepted as both HI and VI-N")
	}
}

// An input that is not plugged in is a loud Failed stream that says so, not a
// refusal and not a tone. It starts by itself when it appears (§6.1).
func TestAnAbsentInputIsReportedAndThenPickedUp(t *testing.T) {
	h := &testHost{present: map[string]bool{}}
	m := newManagerOn(t, h, true)
	if res := m.configure(model.AuditoriumProfile{InputDeviceID: card, ChannelMapping: "mono:HI"}); !res.OK {
		t.Fatal(res.Error)
	}
	waitFor(t, "the absence to be reported", func() bool {
		return strings.Contains(strings.Join(levels(m)[model.StreamHI].Reasons, " "), "not connected")
	})
	if s := levels(m)[model.StreamHI]; s.Status != model.QualFailed || s.Present || s.DeviceConnected {
		t.Errorf("an absent input reads as %+v", s)
	}
	rep := m.cal.measure(calibration.Request{DeviceID: card, Mode: mapper.MonoHI})
	time.Sleep(2 * calibrateStartupGrace)
	if rep = m.cal.report(); rep.Qualified() || len(rep.Streams) != 0 || !strings.Contains(rep.Error, "not connected") {
		t.Errorf("calibrating an absent input reported %+v", rep)
	}
	h.mu.Lock()
	h.present[card] = true
	h.mu.Unlock()
	waitFor(t, "the input to be picked up", func() bool { return levels(m)[model.StreamHI].DeviceConnected })
	if s := levels(m)[model.StreamHI]; s.Dropouts > 5 {
		t.Errorf("time spent unplugged was counted as %d dropouts", s.Dropouts)
	}
}

func TestInputsThatCannotWorkAreRefused(t *testing.T) {
	m := newManagerOn(t, &testHost{present: map[string]bool{card: true}}, false)
	for _, tc := range []struct{ device, mapping, want string }{
		{"usb-Focusrite_Scarlett_2i2-00", "mono:HI", "not an audio input address"},
		{"alsa:hw:0,0 ! filesink location=x", "mono:HI", "not a usable ALSA device name"},
		{card + "[1]", "stereo:L=HI,R=VI-N", "selects 1 channel(s)"},
		{card + "[1,2]", "mono:HI", "selects 2 channel(s)"},
		{"", "mono:HI", "no audio input is selected"},
	} {
		res := m.configure(model.AuditoriumProfile{InputDeviceID: tc.device, ChannelMapping: tc.mapping})
		if res.OK || !strings.Contains(res.Error, tc.want) {
			t.Errorf("%q with %s: OK=%v %q, want %q", tc.device, tc.mapping, res.OK, res.Error, tc.want)
		}
	}
}

func (h *testHost) state() (level float64, opens int) {
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.level, h.opens
}

// The room's saved level is on the card before anyone hears it, and changing
// only the level moves it without taking the room off the air.
func TestASavedLevelIsAppliedWithoutAGap(t *testing.T) {
	h := &testHost{present: map[string]bool{card: true}, level: 60}
	m := newManagerOn(t, h, false)
	prof := func(level float64, tier string) model.AuditoriumProfile {
		return model.AuditoriumProfile{InputDeviceID: card, ChannelMapping: "stereo:L=HI,R=VI-N",
			InputSettings: map[string]model.InputSetting{card: {Level: &level, LevelUnit: "dB", Tier: tier}}}
	}
	if res := m.configure(prof(21, "tier1_usb_dongle")); !res.OK {
		t.Fatal(res.Error)
	}
	waitFor(t, "audio", func() bool { return levels(m)[model.StreamHI].DeviceConnected })
	if l, _ := h.state(); l != 21 {
		t.Fatalf("serving at %g dB, want 21", l)
	}
	if got := m.slots[model.StreamHI].cfg.Tier; got != "tier1_usb_dongle" {
		t.Errorf("the saved input tier is not what the input is judged by: %q", got)
	}
	before := m.slots[model.StreamHI].stream
	if res := m.configure(prof(15, "tier1_usb_dongle")); !res.OK {
		t.Fatal(res.Error)
	}
	if l, opens := h.state(); l != 15 || opens != 1 || m.slots[model.StreamHI].stream != before {
		t.Errorf("level %g, opened %d time(s): the level change restarted the room", l, opens)
	}
	if res := m.configure(prof(15, "tier9")); res.OK {
		t.Error("an unknown tier was accepted")
	}
}

func TestALevelIsTriedOnlyOnTheInputBeingMeasured(t *testing.T) {
	h := &testHost{present: map[string]bool{card: true}, level: 40}
	m := newManagerOn(t, h, true)
	v := 20.0
	try := calibration.LevelRequest{DeviceID: card, Level: &v}
	if rep := m.cal.level(try); rep.Error == "" {
		t.Error("a level was changed with no meter running")
	}
	if rep := m.cal.level(calibration.LevelRequest{DeviceID: card}); rep.Error != "" || *rep.Level != 40 {
		t.Errorf("reading: %+v", rep)
	}
	req := calibration.Request{DeviceID: card, Mode: mapper.MonoHI}
	m.cal.measure(req)
	if rep := m.cal.level(try); rep.Error != "" || *rep.Level != 20 {
		t.Fatalf("trying: %+v", rep)
	}
	// Another mapping on the same input is the same calibration.
	req.Mode = mapper.MonoVIN
	m.cal.measure(req)
	if l, _ := h.state(); l != 20 {
		t.Errorf("choosing a mapping moved the level to %g", l)
	}
	m.cal.stop()
	if l, _ := h.state(); l != 40 {
		t.Errorf("the unsaved level was left at %g", l)
	}
	if rep := m.cal.level(calibration.LevelRequest{DeviceID: "synthetic-tone"}); rep.Error == "" {
		t.Error("the test tone has a level control")
	}
}

package capture

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// fakeGst installs a gst-launch stand-in, and the gst-inspect beside it that
// says every element exists. ARGS holds the arguments it was given.
func fakeGst(t *testing.T, script string) *GStreamerOpener {
	t.Helper()
	dir := t.TempDir()
	for name, body := range map[string]string{
		"gst-launch-1.0":  "#!/bin/sh\necho \"$@\" > " + dir + "/ARGS\n" + script,
		"gst-inspect-1.0": "#!/bin/sh\nexit 0\n",
	} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(body), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	return &GStreamerOpener{Bin: filepath.Join(dir, "gst-launch-1.0")}
}

func TestOpenReadsTheChildsAudio(t *testing.T) {
	// 0x3f000000 is 0.5 as a little-endian float32.
	g := fakeGst(t, `i=0; while [ $i -lt 960 ]; do printf '\000\000\000\077'; i=$((i+1)); done >&3; echo noise; exec sleep 30`)
	p, err := g.Open(context.Background(), OpenSpec{Element: "alsasrc", Device: "hw:0,0"}, 2)
	if err != nil {
		t.Fatal(err)
	}
	f, err := p.ReadFrame()
	if err != nil {
		t.Fatal(err)
	}
	if f.Channels != 2 || f.SampleRate != CaptureRate || len(f.Samples) != 960 || f.Samples[0] != 0.5 || f.Samples[959] != 0.5 {
		t.Errorf("frame: %d ch, %d Hz, %d samples, first %v", f.Channels, f.SampleRate, len(f.Samples), f.Samples[0])
	}
	start := time.Now()
	if err := p.Close(); err != nil {
		t.Error(err)
	}
	if d := time.Since(start); d > time.Second {
		t.Errorf("closing took %s; the child must be killed, not waited out", d)
	}
	args, _ := os.ReadFile(filepath.Join(filepath.Dir(g.Bin), "ARGS"))
	// The count must be pinned BEFORE audioconvert, which would otherwise mix.
	if s := string(args); !strings.Contains(s, "channels=2 ! audioconvert") || !strings.Contains(s, "alsasrc device=hw:0,0 ") {
		t.Errorf("pipeline: %s", s)
	}
}

func TestOpenFailuresSayWhatToDo(t *testing.T) {
	for _, tc := range []struct{ stderr, want string }{
		{"Could not open audio device for recording. Device is being used by another application.", "in use by another program"},
		{"Recording open error on device 'hw:0,0': No such file or directory", "audio\\\" group"},
		{"Failed to connect: Connection refused", "no PulseAudio/PipeWire server"},
		{"something nobody has seen before", "something nobody has seen before"},
	} {
		g := fakeGst(t, "echo \""+tc.stderr+"\" >&2; exit 1\n")
		_, err := g.Open(context.Background(), OpenSpec{Element: "alsasrc"}, 2)
		if err == nil || !strings.Contains(err.Error(), strings.ReplaceAll(tc.want, `\`, "")) {
			t.Errorf("%q became %v, want something containing %q", tc.stderr, err, tc.want)
		}
		if errors.Is(err, ErrChannelCount) {
			t.Errorf("%q would be retried with every channel count", tc.stderr)
		}
	}
	g := fakeGst(t, "echo 'streaming stopped, reason not-negotiated (-4)' >&2; exit 1\n")
	if _, err := g.Open(context.Background(), OpenSpec{Element: "alsasrc"}, 4); !errors.Is(err, ErrChannelCount) {
		t.Errorf("a refused channel count became %v", err)
	}
}

// The real tool, with a real missing device: its messages are what the
// classification above depends on.
func TestRealGStreamerReportsAMissingDevice(t *testing.T) {
	g := &GStreamerOpener{}
	if ok, why := g.Available(); !ok {
		t.Skip(why)
	}
	if _, err := exec.LookPath("gst-launch-1.0"); err != nil {
		t.Skip(err)
	}
	_, err := g.Open(context.Background(), OpenSpec{Element: "alsasrc", Device: "hw:CARD=NoSuchCard,DEV=0"}, 2)
	if err == nil || !strings.Contains(err.Error(), "could not be found") {
		t.Errorf("opening a card that does not exist: %v", err)
	}
}

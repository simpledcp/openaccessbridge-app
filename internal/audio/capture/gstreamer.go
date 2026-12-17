package capture

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"os/exec"
	"strings"
	"sync"
	"time"
)

// CaptureRate is the §6.1 fixed internal capture format. An input that cannot
// run at this rate is converted to it as it is read.
const CaptureRate = 48000

// captureBlock is the audio handed on at once: 10 ms, one §6.7 Opus frame.
const captureBlock = CaptureRate / 100

const (
	// openDeadline is how long an input has to deliver its first audio.
	openDeadline = 3 * time.Second
	// stallDeadline is how long an open input may deliver nothing before it is
	// closed and reopened.
	stallDeadline = 2 * time.Second
)

// ErrChannelCount reports that the input exists but cannot be opened with the
// requested number of channels. It is the one failure worth retrying at once
// with another count.
var ErrChannelCount = errors.New("the input does not offer that number of channels")

// PCM is one open input. ReadFrame blocks for the next block of audio.
type PCM interface {
	ReadFrame() (Frame, error)
	Close() error
}

// Opener opens an input with an exact channel count. A nil error means audio
// has actually arrived, not that a process was started.
type Opener interface {
	Open(ctx context.Context, spec OpenSpec, channels int) (PCM, error)
	// Available reports whether inputs can be opened on this host at all, and
	// if not, why.
	Available() (bool, string)
}

// GStreamerOpener reads inputs through a gst-launch-1.0 child process, the same
// dependency the Opus encoder already has (DECISIONS D20). One element per
// subsystem covers everything the OS can record from: alsasrc opens any ALSA
// PCM, pulsesrc any PulseAudio or PipeWire source.
type GStreamerOpener struct {
	// Bin is the gst-launch binary (default "gst-launch-1.0").
	Bin string

	once   sync.Once
	ok     bool
	detail string
}

func (g *GStreamerOpener) bin() string {
	if g.Bin == "" {
		return "gst-launch-1.0"
	}
	return g.Bin
}

// Available is answered once: packages do not appear under a running process,
// and the wizard's meter asks twice a second.
func (g *GStreamerOpener) Available() (bool, string) {
	g.once.Do(func() {
		inspect := strings.Replace(g.bin(), "gst-launch", "gst-inspect", 1)
		if _, err := exec.LookPath(g.bin()); err != nil {
			g.detail = "audio inputs cannot be opened: GStreamer (gst-launch-1.0) is not installed"
			return
		}
		if err := exec.Command(inspect, "--exists", "alsasrc").Run(); err != nil {
			g.detail = "audio inputs cannot be opened: GStreamer's ALSA plugin is not installed (package gstreamer1.0-alsa)"
			return
		}
		g.ok = true
	})
	return g.ok, g.detail
}

// captureArgs builds the pipeline. The channel count is stated on the DEVICE
// side of audioconvert: left open, audioconvert would mix a wide input down to
// what was asked for, and HI and VI-N would come out blended into one another.
func captureArgs(spec OpenSpec, channels int) []string {
	args := []string{"-q", spec.Element}
	if spec.Device != "" {
		args = append(args, "device="+spec.Device)
	}
	return append(args,
		// 10 ms periods keep §6.7's capture term at its floor. The 200 ms buffer
		// is slack against scheduling, not delay: it is drained every period.
		"latency-time=10000", "buffer-time=200000", "provide-clock=false", "!",
		fmt.Sprintf("audio/x-raw,channels=%d", channels), "!",
		"audioconvert", "!", "audioresample", "!",
		fmt.Sprintf("audio/x-raw,format=F32LE,rate=%d,layout=interleaved", CaptureRate), "!",
		"fdsink", "fd=3", "sync=false")
}

// cLocaleEnv is this process's environment with untranslated messages, because
// failures are classified by reading them.
func cLocaleEnv() []string { return append(os.Environ(), "LC_ALL=C", "LANGUAGE=C") }

// Open implements Opener.
func (g *GStreamerOpener) Open(ctx context.Context, spec OpenSpec, channels int) (PCM, error) {
	if ok, why := g.Available(); !ok {
		return nil, errors.New(why)
	}
	pr, pw, err := os.Pipe()
	if err != nil {
		return nil, fmt.Errorf("capture: pipe: %w", err)
	}
	ctx, cancel := context.WithCancel(ctx)
	cmd := exec.CommandContext(ctx, g.bin(), captureArgs(spec, channels)...)
	cmd.Env = cLocaleEnv()
	// The audio has a descriptor of its own, so nothing the tool prints can be
	// mistaken for samples.
	cmd.ExtraFiles = []*os.File{pw}
	tail := &stderrTail{max: 2048}
	cmd.Stderr = tail
	if err := cmd.Start(); err != nil {
		cancel()
		pr.Close()
		pw.Close()
		return nil, errors.New("the audio capture process could not be started")
	}
	pw.Close()
	p := &gstPCM{
		pipe: pr, channels: channels, tail: tail, cancel: cancel,
		buf:    make([]byte, captureBlock*channels*4),
		exited: make(chan struct{}),
	}
	go func() {
		_ = cmd.Wait()
		close(p.exited)
	}()
	first, err := p.read(openDeadline)
	if err != nil {
		_ = p.Close() // reaps the child, so its stderr is complete
		return nil, classifyOpenFailure(tail.String(), err)
	}
	p.first = &first
	return p, nil
}

type gstPCM struct {
	pipe     *os.File
	channels int
	buf      []byte
	tail     *stderrTail
	cancel   context.CancelFunc
	exited   chan struct{}
	first    *Frame
}

func (p *gstPCM) ReadFrame() (Frame, error) {
	if f := p.first; f != nil {
		p.first = nil
		return *f, nil
	}
	f, err := p.read(stallDeadline)
	if err != nil {
		_ = p.Close()
		return Frame{}, classifyReadFailure(p.tail.String(), err)
	}
	return f, nil
}

func (p *gstPCM) read(within time.Duration) (Frame, error) {
	if err := p.pipe.SetReadDeadline(time.Now().Add(within)); err != nil {
		return Frame{}, err
	}
	if _, err := io.ReadFull(p.pipe, p.buf); err != nil {
		return Frame{}, err
	}
	samples := make([]float64, len(p.buf)/4)
	for i := range samples {
		samples[i] = float64(math.Float32frombits(binary.LittleEndian.Uint32(p.buf[i*4:])))
	}
	return Frame{Samples: samples, SampleRate: CaptureRate, Channels: p.channels}, nil
}

// Close stops the child and waits for it, so the device is free on return.
func (p *gstPCM) Close() error {
	p.cancel()
	<-p.exited
	return p.pipe.Close()
}

// classifyOpenFailure turns GStreamer's message into a sentence staff can act
// on. Text it does not recognize is passed on rather than replaced by a guess.
func classifyOpenFailure(stderr string, cause error) error {
	low := strings.ToLower(stderr)
	switch {
	case strings.Contains(low, "being used by another application"), strings.Contains(low, "is busy"):
		return errors.New("the input is in use by another program on this machine")
	case strings.Contains(low, "permission"):
		return errors.New("this process may not open the input: its account must be in the \"audio\" group")
	case strings.Contains(low, "no such file"), strings.Contains(low, "no such device"):
		return errors.New("the input could not be found (ALSA also says this when the account is not in the \"audio\" group)")
	case strings.Contains(low, "connection refused"), strings.Contains(low, "failed to connect"):
		return errors.New("no PulseAudio/PipeWire server is reachable from this process")
	case strings.Contains(low, "not-negotiated"), strings.Contains(low, "could not link"):
		return ErrChannelCount
	case errors.Is(cause, os.ErrDeadlineExceeded):
		return errors.New("the input opened but delivered no audio")
	}
	if line := firstLine(stderr); line != "" {
		return errors.New("the input could not be opened: " + line)
	}
	return errors.New("the input could not be opened")
}

func classifyReadFailure(stderr string, cause error) error {
	if errors.Is(cause, os.ErrDeadlineExceeded) {
		return errors.New("the input stopped delivering audio")
	}
	if line := firstLine(stderr); line != "" {
		return errors.New("the input stopped: " + line)
	}
	return errors.New("the input was disconnected")
}

func firstLine(s string) string {
	line, _, _ := strings.Cut(strings.TrimSpace(s), "\n")
	if len(line) > 200 {
		line = line[:200]
	}
	return strings.TrimSpace(line)
}

// stderrTail keeps the first max bytes of the child's diagnostics: the first
// error is the cause, what follows is its consequences.
type stderrTail struct {
	mu  sync.Mutex
	buf []byte
	max int
}

func (t *stderrTail) Write(b []byte) (int, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if room := t.max - len(t.buf); room > 0 {
		t.buf = append(t.buf, b[:min(room, len(b))]...)
	}
	return len(b), nil
}

func (t *stderrTail) String() string {
	t.mu.Lock()
	defer t.mu.Unlock()
	return string(t.buf)
}

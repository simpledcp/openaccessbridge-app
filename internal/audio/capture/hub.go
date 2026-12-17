package capture

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"time"

	"github.com/simpledcp/openaccessbridge/internal/logging"
)

// Hub shares real inputs between the chains that listen to them.
//
// A sound card opens once. HI and VI-N are two independent chains (§6.1) that
// are usually the left and right of ONE input, and the §6.4 wizard measures an
// input a show may already be using. So each physical input is opened by one
// reader, and every chain gets its own copy of the channels it asked for.
//
// The reader also owns recovery (§6.1 hot-plug). An input that is missing,
// busy or unplugged is retried until it comes back, with its stable address
// resolved afresh each time, and meanwhile reports through Health why there is
// no audio. A chain's frame channel closes only when the chain stops.
type Hub struct {
	catalog Catalog
	opener  Opener
	log     *logging.Logger
	// retry is the pause between attempts to open an input that is not there.
	retry time.Duration

	mu     sync.Mutex
	inputs map[string]*input
	// closing holds the done channel of a reader that is letting its device go,
	// so its successor waits instead of finding the device busy.
	closing map[string]chan struct{}

	levels levels
}

// subscriberQueue bounds what a chain may fall behind by: half a second.
const subscriberQueue = 50

// NewHub builds a Hub. nil catalog and opener mean this host's.
func NewHub(catalog Catalog, opener Opener, log *logging.Logger) *Hub {
	if catalog == nil {
		catalog = &SystemCatalog{}
	}
	if opener == nil {
		opener = &GStreamerOpener{}
	}
	if log == nil {
		log = logging.Nop()
	}
	return &Hub{
		catalog: catalog, opener: opener, log: log, retry: 2 * time.Second,
		inputs: map[string]*input{}, closing: map[string]chan struct{}{},
		levels: levels{recheck: 5 * time.Second},
	}
}

// Available reports whether real inputs can be opened on this host.
func (h *Hub) Available() (bool, string) { return h.opener.Available() }

// Devices lists the inputs the installer can pick from.
func (h *Hub) Devices() ([]Device, error) { return h.catalog.Devices() }

// Source returns a Source for an input address. want is how many channels the
// mapping needs when the address does not select any: the first `want` of them
// are delivered, so a mono mapping on a stereo card takes channel 1. An input
// with fewer channels is delivered as it is, for the mapper to refuse.
//
// Only an address that can never work is an error here. An input that is merely
// absent is a Source that reports itself disconnected.
func (h *Hub) Source(address string, want int) (*HubSource, error) {
	a, err := ParseAddress(address)
	if err != nil {
		return nil, err
	}
	if want < 1 {
		want = 1
	}
	return &HubSource{hub: h, addr: a, want: want}, nil
}

// HubSource is one chain's view of a shared input.
type HubSource struct {
	hub  *Hub
	addr Address
	want int

	mu      sync.Mutex
	in      *input
	out     chan Frame
	cancel  context.CancelFunc
	closed  bool
	problem string // a selection the open input cannot satisfy
	dropped int
}

// Describe names the input and the channels taken from it.
func (s *HubSource) Describe() string {
	if len(s.addr.Channels) > 0 {
		return "audio input " + s.addr.String()
	}
	if s.want == 1 {
		return "audio input " + s.addr.Base + ", channel 1"
	}
	return fmt.Sprintf("audio input %s, channels 1-%d", s.addr.Base, s.want)
}

// Start joins the shared input, opening it if this is the first chain on it.
func (s *HubSource) Start(ctx context.Context) (<-chan Frame, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.closed || s.out != nil {
		return nil, errors.New("capture: source already used")
	}
	ctx, s.cancel = context.WithCancel(ctx)
	s.out = make(chan Frame, subscriberQueue)
	s.in = s.hub.join(s)
	go func() {
		<-ctx.Done()
		s.leave()
	}()
	return s.out, nil
}

// Close leaves the shared input.
func (s *HubSource) Close() error {
	s.leave()
	return nil
}

func (s *HubSource) leave() {
	s.mu.Lock()
	if s.closed {
		s.mu.Unlock()
		return
	}
	s.closed = true
	in, dropped := s.in, s.dropped
	if s.out != nil {
		close(s.out)
	}
	if s.cancel != nil {
		s.cancel()
	}
	s.mu.Unlock()
	if in != nil {
		s.hub.leave(in, s)
	}
	if dropped > 0 {
		s.hub.log.Warn(logging.EvAudioEncoderDropped,
			logging.Field("device_id", s.addr.String()),
			logging.Field("reason", "capture_consumer_behind"),
			logging.Field("dropped_blocks", dropped))
	}
}

// Health implements HealthReporter.
func (s *HubSource) Health() Health {
	s.mu.Lock()
	in, closed, problem := s.in, s.closed, s.problem
	s.mu.Unlock()
	switch {
	case closed:
		return Health{Detail: "the input was released"}
	case in == nil:
		return Health{Detail: "the input has not been opened yet"}
	}
	st := in.health()
	if st.Connected && problem != "" {
		return Health{Present: true, Detail: problem}
	}
	if st.Connected {
		st.Warning = s.hub.settingProblem(s.addr.Base)
	}
	return st
}

// deliver hands one block to the chain. It never blocks: a chain that has
// fallen behind loses its OLDEST audio, because late audio is worth less to a
// listener than current audio (§6.7).
func (s *HubSource) deliver(f Frame) {
	view, problem := s.view(f)
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.closed {
		return
	}
	s.problem = problem
	if problem != "" {
		return
	}
	for {
		select {
		case s.out <- view:
			return
		default:
		}
		select {
		case <-s.out:
			s.dropped++
		default:
		}
	}
}

// view extracts this chain's channels. Samples are copied only when the shape
// changes: consumers read frames, they never write them.
func (s *HubSource) view(f Frame) (Frame, string) {
	var pick []int
	switch {
	case len(s.addr.Channels) > 0:
		if w := s.addr.widest(0); w > f.Channels {
			return Frame{}, fmt.Sprintf("channel %d of this input was selected, but it delivers %d channel(s)", w, f.Channels)
		}
		pick = s.addr.Channels
	case f.Channels <= s.want:
		return f, ""
	default:
		for c := 1; c <= s.want; c++ {
			pick = append(pick, c)
		}
	}
	n := len(f.Samples) / f.Channels
	out := make([]float64, 0, n*len(pick))
	for i := 0; i < n; i++ {
		for _, c := range pick {
			out = append(out, f.Samples[i*f.Channels+c-1])
		}
	}
	return Frame{Samples: out, SampleRate: f.SampleRate, Channels: len(pick)}, ""
}

// input is one physical input and its reader.
type input struct {
	addr Address
	done chan struct{}
	stop context.CancelFunc

	mu    sync.Mutex
	subs  map[*HubSource]struct{}
	need  int // the highest channel number any chain wants
	width int // channels delivered now; 0 while closed
	state Health
	// reopen interrupts the current read so the input is opened again wider.
	reopen context.CancelFunc
}

func (in *input) health() Health {
	in.mu.Lock()
	defer in.mu.Unlock()
	return in.state
}

func (h *Hub) join(s *HubSource) *input {
	h.mu.Lock()
	defer h.mu.Unlock()
	need := s.addr.widest(s.want)
	if in := h.inputs[s.addr.Base]; in != nil {
		in.mu.Lock()
		in.subs[s] = struct{}{}
		if need > in.need {
			in.need = need
			// An input that does not say how wide it is may have been opened
			// narrower than this chain needs. Opening it again costs the other
			// chains a short gap, once.
			if in.width > 0 && in.width < need && in.reopen != nil {
				in.reopen()
			}
		}
		in.mu.Unlock()
		return in
	}
	ctx, cancel := context.WithCancel(context.Background())
	in := &input{
		addr: s.addr, stop: cancel, done: make(chan struct{}), need: need,
		subs:  map[*HubSource]struct{}{s: {}},
		state: Health{Detail: "the input is being opened"},
	}
	h.inputs[s.addr.Base] = in
	go h.run(ctx, in, h.closing[s.addr.Base])
	return in
}

func (h *Hub) leave(in *input, s *HubSource) {
	h.mu.Lock()
	defer h.mu.Unlock()
	in.mu.Lock()
	delete(in.subs, s)
	empty := len(in.subs) == 0
	in.mu.Unlock()
	if !empty || h.inputs[in.addr.Base] != in {
		return
	}
	delete(h.inputs, in.addr.Base)
	h.closing[in.addr.Base] = in.done
	in.stop()
}

// run is the reader: open, read until it fails, report, try again.
func (h *Hub) run(ctx context.Context, in *input, predecessor chan struct{}) {
	defer func() {
		close(in.done)
		h.mu.Lock()
		if h.closing[in.addr.Base] == in.done {
			delete(h.closing, in.addr.Base)
		}
		h.mu.Unlock()
	}()
	if predecessor != nil {
		<-predecessor
	}
	reported := ""
	for ctx.Err() == nil {
		present, opened, err := h.capture(ctx, in)
		if ctx.Err() != nil {
			return
		}
		if opened {
			reported = "" // a new fault, even if it reads like the last one
		}
		if err == nil {
			continue // opened again, wider
		}
		in.mu.Lock()
		in.width = 0
		in.state = Health{Present: present, Detail: err.Error()}
		in.mu.Unlock()
		if err.Error() != reported {
			reported = err.Error()
			h.log.Warn(logging.EvAudioInputDisconnected,
				logging.Field("device_id", in.addr.Base),
				logging.Field("detail", reported))
		}
		select {
		case <-ctx.Done():
		case <-time.After(h.retry):
		}
	}
}

// capture opens the input once and reads it until something ends it. opened
// says whether it ever delivered audio; a nil error means it was interrupted to
// be opened again.
func (h *Hub) capture(ctx context.Context, in *input) (present, opened bool, err error) {
	spec, err := h.catalog.Resolve(in.addr)
	if err != nil {
		return false, false, err
	}
	// Before the first sample: a room must not open at whatever level the card
	// powered up with.
	h.assertSetting(in.addr)
	in.mu.Lock()
	need := in.need
	in.mu.Unlock()

	runCtx, cancel := context.WithCancel(ctx)
	defer cancel()
	pcm, width, err := h.openWidest(runCtx, spec, need)
	if err != nil {
		return true, false, err
	}
	defer pcm.Close()

	in.mu.Lock()
	in.width, in.reopen = width, cancel
	in.state = Health{Present: true, Connected: true}
	wider := in.need > need && width < in.need
	in.mu.Unlock()
	if wider {
		return true, true, nil
	}
	h.log.Info(logging.EvStateTransition,
		logging.Field("phase", "capture_opened"),
		logging.Field("device_id", in.addr.Base),
		logging.Field("channels", width))

	go h.holdSetting(runCtx, in.addr)

	var gone error
	if spec.Recheck > 0 {
		lost := make(chan struct{})
		go func() {
			t := time.NewTicker(spec.Recheck)
			defer t.Stop()
			for {
				select {
				case <-runCtx.Done():
					return
				case <-t.C:
					if _, err := h.catalog.Resolve(in.addr); err != nil {
						gone = err
						close(lost)
						cancel()
						return
					}
				}
			}
		}()
		defer func() {
			select {
			case <-lost:
				present, err = false, gone
			default:
			}
		}()
	}
	for {
		f, rerr := pcm.ReadFrame()
		if runCtx.Err() != nil {
			return true, true, nil
		}
		if rerr != nil {
			return true, true, rerr
		}
		in.mu.Lock()
		subs := make([]*HubSource, 0, len(in.subs))
		for s := range in.subs {
			subs = append(subs, s)
		}
		in.mu.Unlock()
		for _, s := range subs {
			s.deliver(f)
		}
	}
}

// openWidest opens the input with its own channel count where that is known,
// and otherwise finds a count it accepts, starting from what is needed.
func (h *Hub) openWidest(ctx context.Context, spec OpenSpec, need int) (PCM, int, error) {
	for _, n := range channelCandidates(spec.KnownChannels, need) {
		pcm, err := h.opener.Open(ctx, spec, n)
		if err == nil {
			return pcm, n, nil
		}
		if !errors.Is(err, ErrChannelCount) || ctx.Err() != nil {
			return nil, 0, err
		}
	}
	return nil, 0, errors.New("the input does not offer a channel count this appliance can read")
}

// channelCandidates orders the counts to try. Stereo comes before mono because
// a stereo input opened as mono would lose the right channel, which is where
// VI-N usually is. Interfaces that only open at their full width are covered by
// the wider counts.
func channelCandidates(known, need int) []int {
	common := []int{2, 1, 4, 6, 8, 10, 12, 16, 18, 20, 24, 26, 32, 64}
	var out []int
	add := func(n int) {
		if n < 1 {
			return
		}
		for _, have := range out {
			if have == n {
				return
			}
		}
		out = append(out, n)
	}
	add(known)
	if need > 2 {
		add(need)
		for _, n := range common {
			if n > need {
				add(n)
			}
		}
	}
	for _, n := range common {
		add(n)
	}
	return out
}

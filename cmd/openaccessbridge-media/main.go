// Command openaccessbridge-media is the supervised media process (§3.5). It runs the
// audio pipeline (capture → four-state qualifier → channel mapper → Opus encode →
// WebRTC) in isolation, so a media crash cannot drop the caption lease or the
// admin surface. It answers core over a loopback Unix socket with per-stream
// AudioStreamState — never audio samples (guardrail #5, §9.4).
//
// Core drives it with the §10.5 auditorium input profile over media.configure /
// media.start / media.stop: the persisted input_device_id and channel_mapping are
// configuration this process CONSUMES, not decoration on a settings page.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"sync"
	"syscall"

	"github.com/simpledcp/openaccessbridge/internal/audio/calibration"
	"github.com/simpledcp/openaccessbridge/internal/audio/capture"
	"github.com/simpledcp/openaccessbridge/internal/audio/encode"
	"github.com/simpledcp/openaccessbridge/internal/audio/mapper"
	"github.com/simpledcp/openaccessbridge/internal/audio/pipeline"
	"github.com/simpledcp/openaccessbridge/internal/audio/qualifier"
	"github.com/simpledcp/openaccessbridge/internal/audio/webrtcpeer"
	"github.com/simpledcp/openaccessbridge/internal/buildinfo"
	"github.com/simpledcp/openaccessbridge/internal/ipc"
	"github.com/simpledcp/openaccessbridge/internal/logging"
	"github.com/simpledcp/openaccessbridge/internal/model"
)

func main() {
	sockDir := flag.String("socket-dir", ipc.DefaultSocketDir(), "loopback socket directory")
	synthetic := flag.Bool("synthetic", true, "serve a synthetic test tone until an audio input is configured, so the path can be exercised without one")
	listDevices := flag.Bool("list-devices", false, "print the detected audio capture devices (§6.4 step 1) and exit")
	tierFlag := flag.String("input-tier", "", "§6.2 input tier of the connected hardware: tier0_builtin_jack|tier1_usb_dongle|tier2_usb_interface|tier3_balanced (default tier2)")
	flag.Parse()

	log := logging.New(logging.Options{Component: buildinfo.ComponentMedia, JSON: true})

	// An unrecognized tier is fatal, not silently coerced to the default: the
	// tier decides how harshly every input is judged (§6.2).
	tier, err := qualifier.ParseTier(*tierFlag)
	if err != nil {
		log.Error(logging.EvProcessUnhealthy, logging.Field("error", err.Error()))
		os.Exit(2)
	}
	if *listDevices {
		os.Exit(printDevices(os.Stdout))
	}

	backend := encode.Select()
	log.Info(logging.EvProcessStarted,
		logging.Field("version", buildinfo.Version),
		logging.Field("backend", backend.Name()),
		logging.Field("input_tier", tier.String()))

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	hub := capture.NewHub(nil, nil, log)
	if ok, why := hub.Available(); !ok {
		log.Warn(logging.EvProcessUnhealthy,
			logging.Field("phase", "audio_capture_unavailable"),
			logging.Field("detail", why))
	}
	mgr := newManagerFor(ctx, log, backend, hub, tier, *synthetic)
	if *synthetic {
		// Until core pushes an auditorium profile, run the two independent
		// synthetic streams: they prove HI and VI-N run independently (§6.1) and
		// let the dashboard show audio readiness with no hardware. A
		// media.configure replaces them wholesale.
		mgr.applyDefaultSynthetic()
	}

	sockPath := filepath.Join(*sockDir, ipc.SocketMedia)
	srv, err := ipc.Listen(sockPath, mgr.handle)
	if err != nil {
		log.Error(logging.EvProcessUnhealthy, logging.Field("error", err.Error()))
		os.Exit(1)
	}
	defer srv.Close()

	sig := make(chan os.Signal, 1)
	signal.Notify(sig, syscall.SIGINT, syscall.SIGTERM)
	<-sig
	cancel()
	mgr.stopAll()
}

// slot is one named stream in the current plan: how to build its source, and the
// running pipeline when it is started. A slot with a nil stream is configured but
// not running.
type slot struct {
	cfg      pipeline.StreamConfig
	channels int     // input channels the source must present for the mapping
	freqHz   float64 // synthetic stand-in only
	amp      float64

	stream *pipeline.Stream
	cancel context.CancelFunc
	src    capture.Source
}

// manager owns the streams and applies the §10.5 auditorium input profile core
// pushes over the loopback socket. Every mutation goes through its mutex: the IPC
// server handles each connection on its own goroutine.
type manager struct {
	mu        sync.Mutex
	log       *logging.Logger
	backend   encode.Backend
	tier      qualifier.Tier
	synthetic bool
	parent    context.Context
	// inputs opens real audio inputs and shares each one between the streams
	// and the calibration run that listen to it.
	inputs *capture.Hub

	deviceID string
	mapping  mapper.Mode
	order    []model.StreamType // stable report order
	slots    map[model.StreamType]*slot

	// peers is the §6.7 WebRTC fan-out: one peer connection per browser
	// subscriber, all fed from the one encoder each named stream publishes to
	// it. Nil when this process could not build a peer (then an offer is
	// refused rather than answered by something that cannot carry audio).
	peers *webrtcpeer.Hub

	// cal is the §6.4 calibration wizard's live measurement run (calibration.go).
	// It is a SEPARATE set of streams from slots: calibrating an input must never
	// take down the audio a room is already serving.
	cal *calibrator
}

// newManager builds the stream manager, its WebRTC fan-out and its calibration
// run. A hub that cannot be built is a loud startup warning and a nil hub: the
// streams still qualify and the dashboard still reports them, but every patron
// offer is refused rather than answered by a peer that does not exist.
func newManagerFor(ctx context.Context, log *logging.Logger, backend encode.Backend, inputs *capture.Hub, tier qualifier.Tier, synthetic bool) *manager {
	m := &manager{log: log, backend: backend, inputs: inputs, tier: tier, synthetic: synthetic, parent: ctx}
	hub, err := webrtcpeer.New(webrtcpeer.Options{Log: log})
	if err != nil {
		log.Error(logging.EvProcessUnhealthy,
			logging.Field("phase", "webrtc_hub_unavailable"),
			logging.Field("error", err.Error()))
	} else {
		m.peers = hub
	}
	m.cal = &calibrator{log: log, parent: ctx, backend: backend, inputs: inputs, synthetic: synthetic}
	return m
}

// delivery is the fan-out a started stream publishes its encoder to, or nil
// when there is no hub — pipeline.StreamConfig.Delivery being nil is what makes
// a stream report "no subscriber transport" instead of inventing one.
func (m *manager) delivery() pipeline.DeliverySink {
	if m.peers == nil {
		return nil
	}
	return m.peers
}

func (m *manager) handle(msg ipc.Message) *ipc.Message {
	switch msg.Type {
	case ipc.TypePing:
		return &ipc.Message{Type: ipc.TypePong, ID: msg.ID}
	case ipc.TypeMediaStatus:
		payload, _ := json.Marshal(m.states())
		return &ipc.Message{Type: ipc.TypeMediaStatus, ID: msg.ID, Payload: payload}
	case ipc.TypeMediaConfigure:
		var prof model.AuditoriumProfile
		if err := json.Unmarshal(msg.Payload, &prof); err != nil {
			return result(msg, model.MediaCommandResult{Error: "malformed auditorium profile"})
		}
		return result(msg, m.configure(prof))
	case ipc.TypeMediaStart:
		stream, err := decodeStream(msg.Payload)
		if err != nil {
			return result(msg, model.MediaCommandResult{Error: err.Error()})
		}
		return result(msg, m.start(stream))
	case ipc.TypeMediaStop:
		stream, err := decodeStream(msg.Payload)
		if err != nil {
			return result(msg, model.MediaCommandResult{Error: err.Error()})
		}
		return result(msg, m.stop(stream))
	case ipc.TypeMediaSignal:
		// §6.7 signaling: core relays the patron's offer/ICE here, where the
		// encoders and the peers live (signal.go).
		return m.handleSignal(msg)
	case ipc.TypeMediaDevices, ipc.TypeMediaCalibrate, ipc.TypeMediaCalibrateStop, ipc.TypeMediaInputLevel:
		// §6.4 calibration wizard (calibration.go).
		return m.handleCalibration(msg)
	case ipc.TypeMediaNetwork:
		// §9.1 / D27: confine ICE gathering to the patron interface core has on
		// file. Deliberately NOT part of media.configure — see internal/ipc/network.go.
		return m.handleNetwork(msg)
	default:
		return &ipc.Message{Type: "unsupported", ID: msg.ID}
	}
}

// servedStreams is the named streams a mapping mode feeds. Multi-device serves
// both; every other mode's streams come out of the plan, but the plan needs a
// channel count that multi-device does not constrain, so the two streams are
// named directly here.
func servedStreams(mode mapper.Mode) []model.StreamType {
	if mode == mapper.MultiDevice {
		return []model.StreamType{model.StreamHI, model.StreamVIN}
	}
	if plan, err := mapper.PlanFor(mode, 1); err == nil {
		return streamsOf(plan)
	}
	if plan, err := mapper.PlanFor(mode, 2); err == nil {
		return streamsOf(plan)
	}
	return nil
}

func streamsOf(plan mapper.Plan) []model.StreamType {
	var out []model.StreamType
	for _, sm := range plan.Maps {
		out = append(out, sm.Stream)
	}
	return out
}

// configure applies an auditorium input profile (§10.5): it parses the stored
// channel_mapping into the per-stream source channels (§6.5) and rebuilds the
// streams around them.
//
// A mapping this process cannot honor is REFUSED with a named reason rather than
// quietly left running the old plan — core turns the refusal into a loud
// dashboard warning (guardrail #7). An input that is merely not there right now
// is not a refusal: its streams start, report Failed with the reason, and come
// up by themselves when it is plugged in (§6.1 hot-plug).
func (m *manager) configure(prof model.AuditoriumProfile) model.MediaCommandResult {
	mode, err := mapper.ParseMode(prof.ChannelMapping)
	if err != nil {
		return model.MediaCommandResult{Error: "channel mapping not recognized (§6.5): " + prof.ChannelMapping}
	}
	// §6.5's device assignment has to be COHERENT before anything is started. A
	// stream with no device feeds nothing (a patron selecting that feed hears
	// silence), and two streams sharing one device is a channel mapping recorded
	// as a pairing, which hides which channel each stream really takes. Both are
	// configuration faults, and §6.5 says a mapping the hardware cannot satisfy
	// is surfaced BEFORE a show rather than as a silent fault during one.
	multi := mode == mapper.MultiDevice
	if err := prof.ValidateInputs(multi, servedStreams(mode)); err != nil {
		return model.MediaCommandResult{Error: err.Error()}
	}
	// Every input is checked before anything is stopped, so a refusal leaves the
	// room as it was. The mapper decides whether the channels an address selects
	// can satisfy the mode (§6.5) — never an assumption here.
	lanes := map[model.StreamType]int{}
	tiers := map[model.StreamType]qualifier.Tier{}
	var plan mapper.Plan
	for _, st := range servedStreams(mode) {
		dev, _ := prof.InputDeviceFor(st)
		n, p, err := m.admit(dev, mode)
		if err != nil {
			return model.MediaCommandResult{Error: "input device for " + string(st) + ": " + err.Error()}
		}
		lanes[st], plan = n, p
		if tiers[st], err = m.tierFor(prof, dev); err != nil {
			return model.MediaCommandResult{Error: "input device for " + string(st) + ": " + err.Error()}
		}
	}
	if err := m.distinctFeeds(prof, servedStreams(mode), multi); err != nil {
		return model.MediaCommandResult{Error: err.Error()}
	}

	m.mu.Lock()
	defer m.mu.Unlock()
	m.inputs.SetSettings(prof.InputSettings)
	if m.alreadyRunningLocked(prof, mode, tiers) {
		// Only the input's level changed, and that is on the card already. The
		// streams stay up: listeners should hear the level move, not a gap.
		return model.MediaCommandResult{OK: true, Streams: m.statesLocked()}
	}
	m.stopAllLocked()
	m.deviceID, m.mapping = prof.InputDeviceID, mode
	m.order = nil
	m.slots = map[model.StreamType]*slot{}
	// Distinct stand-in tones per stream so the two are distinguishable end to
	// end. They stand in for the booth's feed; nothing here claims to have
	// measured real hardware.
	tones := map[model.StreamType][2]float64{
		model.StreamHI:  {440, 0.3},
		model.StreamVIN: {660, 0.25},
	}
	for _, sm := range plan.Maps {
		tone := tones[sm.Stream]
		// Per stream (§6.5): a multi-device room has a different capture device
		// behind each named stream, and the qualifier's verdict must be attributed
		// to the device it was actually measured from.
		deviceID, ok := prof.InputDeviceFor(sm.Stream)
		if !ok {
			deviceID = syntheticDevicePrefix + string(sm.Stream)
		}
		m.order = append(m.order, sm.Stream)
		m.slots[sm.Stream] = &slot{
			cfg: pipeline.StreamConfig{
				DeviceID: deviceID, Stream: sm.Stream, Source: sm.Source,
				RequiredChannels: lanes[sm.Stream], Tier: tiers[sm.Stream], Logger: m.log,
				Delivery: m.delivery(),
			},
			channels: lanes[sm.Stream], freqHz: tone[0], amp: tone[1],
		}
	}
	m.log.Info(logging.EvStateTransition,
		logging.Field("phase", "media_configured"),
		logging.Field("device_id", m.deviceID),
		logging.Field("mapping", mode.String()),
		logging.Field("streams", len(m.slots)))
	for _, st := range m.order {
		m.startLocked(st)
	}
	return model.MediaCommandResult{OK: true, Streams: m.statesLocked()}
}

// tierFor is the §6.2 tier an input is judged by: the one the installer chose
// for it on the calibration page, or this process's default.
func (m *manager) tierFor(prof model.AuditoriumProfile, device string) (qualifier.Tier, error) {
	if a, err := capture.ParseAddress(device); err == nil {
		if t := prof.InputSettings[a.Base].Tier; t != "" {
			return qualifier.ParseTier(t)
		}
	}
	return m.tier, nil
}

// alreadyRunningLocked reports whether the running streams are exactly what
// this profile asks for.
func (m *manager) alreadyRunningLocked(prof model.AuditoriumProfile, mode mapper.Mode, tiers map[model.StreamType]qualifier.Tier) bool {
	if m.mapping != mode || len(m.slots) != len(tiers) {
		return false
	}
	for st, tier := range tiers {
		dev, _ := prof.InputDeviceFor(st)
		s := m.slots[st]
		if s == nil || s.stream == nil || isSyntheticDeviceID(dev) ||
			s.cfg.DeviceID != dev || s.cfg.Tier.Resolved() != tier.Resolved() {
			return false
		}
	}
	return true
}

// admit checks that one input can be asked to serve a mapping, and returns how
// many channels it presents to the mapper and the plan that follows. It is the
// single gate for the show (configure) and for the wizard (calibration.go), so
// the two cannot disagree about what is acceptable.
func (m *manager) admit(device string, mode mapper.Mode) (int, mapper.Plan, error) {
	return admitInput(m.inputs, m.synthetic, device, mode)
}

func admitInput(inputs *capture.Hub, synthetic bool, device string, mode mapper.Mode) (int, mapper.Plan, error) {
	want := calibration.RequiredChannels(mode)
	if isSyntheticDeviceID(device) {
		if !synthetic {
			return 0, mapper.Plan{}, errors.New("no audio input is selected, and the synthetic test tone is switched off (--synthetic=false)")
		}
		plan, err := mapper.PlanFor(mode, want)
		return want, plan, err
	}
	addr, err := capture.ParseAddress(device)
	if err != nil {
		return 0, mapper.Plan{}, err
	}
	if ok, why := inputs.Available(); !ok {
		// Never a tone in its place: a verdict on a generated signal, filed under
		// a real device's name, reads as "how the booth's input measured".
		return 0, mapper.Plan{}, fmt.Errorf("%s cannot be used. %s", device, why)
	}
	n := addr.Lanes(want)
	if n != want {
		return 0, mapper.Plan{}, fmt.Errorf("%s selects %d channel(s), and the mapping %q needs %d per input (§6.5)", device, n, mode, want)
	}
	plan, err := mapper.PlanFor(mode, n)
	return n, plan, err
}

// distinctFeeds refuses a two-input pairing whose addresses differ in text but
// take the same channel of the same input: an address with no selection takes
// channel 1, so "X" and "X[1]" would serve one feed under both names.
func (m *manager) distinctFeeds(prof model.AuditoriumProfile, streams []model.StreamType, multi bool) error {
	if !multi {
		return nil
	}
	seen := map[string]model.StreamType{}
	for _, st := range streams {
		dev, _ := prof.InputDeviceFor(st)
		a, err := capture.ParseAddress(dev)
		if err != nil {
			continue // a synthetic stand-in; ValidateInputs compared those
		}
		if len(a.Channels) == 0 {
			a.Channels = []int{1}
		}
		if other, dup := seen[a.String()]; dup {
			return fmt.Errorf("%s and %s would both take %s (§6.5)", other, st, a)
		}
		seen[a.String()] = st
	}
	return nil
}

// applyDefaultSynthetic installs the pre-configuration synthetic plan.
func (m *manager) applyDefaultSynthetic() {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.slots = map[model.StreamType]*slot{}
	m.order = nil
	for _, s := range []struct {
		stream model.StreamType
		freq   float64
		amp    float64
	}{{model.StreamHI, 440, 0.3}, {model.StreamVIN, 660, 0.25}} {
		m.order = append(m.order, s.stream)
		m.slots[s.stream] = &slot{
			cfg: pipeline.StreamConfig{
				DeviceID: syntheticDevicePrefix + string(s.stream), Stream: s.stream,
				Source: model.ChannelMono, Tier: m.tier, Logger: m.log,
				Delivery: m.delivery(),
			},
			channels: 1, freqHz: s.freq, amp: s.amp,
		}
		m.startLocked(s.stream)
	}
}

// start runs a configured stream that is not currently running.
func (m *manager) start(stream model.StreamType) model.MediaCommandResult {
	m.mu.Lock()
	defer m.mu.Unlock()
	s, ok := m.slots[stream]
	if !ok {
		return model.MediaCommandResult{Error: "stream " + string(stream) + " is not in the configured channel mapping"}
	}
	if s.stream == nil {
		m.startLocked(stream)
	}
	return model.MediaCommandResult{OK: true, Streams: m.statesLocked()}
}

// stop stops a running stream, leaving it in the plan so it can be started again.
func (m *manager) stop(stream model.StreamType) model.MediaCommandResult {
	m.mu.Lock()
	defer m.mu.Unlock()
	s, ok := m.slots[stream]
	if !ok {
		return model.MediaCommandResult{Error: "stream " + string(stream) + " is not in the configured channel mapping"}
	}
	m.stopSlotLocked(s)
	m.log.Info(logging.EvStateTransition,
		logging.Field("phase", "media_stream_stopped"),
		logging.Field("stream", string(stream)))
	return model.MediaCommandResult{OK: true, Streams: m.statesLocked()}
}

// startLocked builds the source and runs the pipeline for one slot.
func (m *manager) startLocked(stream model.StreamType) {
	s := m.slots[stream]
	if s == nil || s.stream != nil {
		return
	}
	src, err := m.sourceFor(s)
	if err != nil {
		// configure admitted this address, so this is a fault of ours, not the
		// room's. It is logged and the stream stays visibly absent.
		m.log.Error(logging.EvProcessUnhealthy, logging.Field("stream", string(stream)), logging.Field("error", err.Error()))
		return
	}
	ctx, cancel := context.WithCancel(m.parent)
	st := pipeline.NewStream(src, m.backend, s.cfg)
	s.stream, s.cancel, s.src = st, cancel, src
	go func() {
		if err := st.Run(ctx, true); err != nil && ctx.Err() == nil {
			m.log.Warn(logging.EvAudioInputDisconnected, logging.Field("stream", string(stream)))
		}
	}()
}

// sourceFor builds the capture source behind one slot: the real input the
// profile names, or the tone when it names none.
//
// Realtime: the tone feeds a live Opus encode a patron listens to, so it must
// run at 1x. An unpaced generator would hand the encoder audio far faster than
// real time and the phone would play a chipmunk tone — and every wall-clock
// figure measured around it (capture gaps, dropouts) would describe the
// generator instead of a booth feed.
func (m *manager) sourceFor(s *slot) (capture.Source, error) {
	if isSyntheticDeviceID(s.cfg.DeviceID) {
		return &capture.SyntheticTone{
			FreqHz: s.freqHz, Amplitude: s.amp, SampleRate: pipeline.DefaultSampleRate,
			Channels: s.channels, FrameSize: 480, Realtime: true,
		}, nil
	}
	return m.inputs.Source(s.cfg.DeviceID, s.channels)
}

func (m *manager) stopSlotLocked(s *slot) {
	if s == nil || s.stream == nil {
		return
	}
	if s.cancel != nil {
		s.cancel()
	}
	_ = s.stream.Stop()
	s.stream, s.cancel, s.src = nil, nil, nil
}

func (m *manager) stopAllLocked() {
	for _, s := range m.slots {
		m.stopSlotLocked(s)
	}
}

func (m *manager) stopAll() {
	if m.peers != nil {
		// Drop every subscriber and every published source before the streams go:
		// a peer left holding a track whose encoder has exited is exactly the
		// dangling state §7.2's show-end behaviour forbids.
		m.peers.Close()
	}
	if m.cal != nil {
		// The calibration run holds its own input; shutting the process down must
		// release it too (§6.1 hot-plug/device hygiene).
		m.cal.stop()
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.stopAllLocked()
}

// states returns the per-stream state of the RUNNING streams. A stream that is
// stopped is not reported at all: §10.2 states describe a live input, and
// inventing one for a stopped stream would be a measurement nobody took.
func (m *manager) states() []model.AudioStreamState {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.statesLocked()
}

func (m *manager) statesLocked() []model.AudioStreamState {
	out := make([]model.AudioStreamState, 0, len(m.slots))
	for _, name := range m.order {
		if s := m.slots[name]; s != nil && s.stream != nil {
			out = append(out, s.stream.Status())
		}
	}
	return out
}

// syntheticDevicePrefix marks the stand-in device identities this process makes
// up for itself. §10.5's input_device_id is otherwise the address of a real
// input (capture.Address).
const syntheticDevicePrefix = "synthetic-"

// isSyntheticDeviceID reports whether an auditorium profile's input_device_id can
// be honored by the synthetic stand-in. An empty id means the installer has not
// chosen a device yet (§6.4 step 1), which the stand-in may serve under its own
// name; anything else names hardware.
func isSyntheticDeviceID(id string) bool {
	return id == "" || strings.HasPrefix(id, syntheticDevicePrefix)
}

// decodeStream reads a stream name payload ("HI" / "VI-N").
func decodeStream(payload []byte) (model.StreamType, error) {
	var s model.StreamType
	if err := json.Unmarshal(payload, &s); err != nil {
		return "", errors.New("malformed stream name")
	}
	switch s {
	case model.StreamHI, model.StreamVIN:
		return s, nil
	default:
		return "", errors.New("unknown stream name")
	}
}

func result(m ipc.Message, r model.MediaCommandResult) *ipc.Message {
	payload, _ := json.Marshal(r)
	return &ipc.Message{Type: m.Type, ID: m.ID, Payload: payload}
}

// printDevices lists the detected capture devices for the installer and for the
// §6.4 step-1 device picker. It prints the STABLE identifier (§6.1 by-id /
// by-path, never a card index) and says plainly when only a weak one is
// available or when the channel count cannot be read without opening the device.
func printDevices(w io.Writer) int {
	devs, err := (&capture.SystemCatalog{}).Devices()
	if err != nil {
		fmt.Fprintf(w, "no audio capture devices could be enumerated: %v\n", err)
		return 1
	}
	if len(devs) == 0 {
		fmt.Fprintln(w, "no audio capture devices detected")
		return 1
	}
	for _, d := range devs {
		channels := "unknown (not readable without opening the device)"
		if d.Channels > 0 {
			channels = fmt.Sprintf("%d", d.Channels)
		}
		stable := "stable across reboots"
		if !d.Stable {
			stable = "NOT reboot-stable — no by-id/by-path link for this device"
		}
		fmt.Fprintf(w, "%s\n  name:     %s\n  id kind:  %s (%s)\n  channels: %s\n",
			d.ID, d.FriendlyName, d.IDKind, stable, channels)
		if d.ALSAName != "" {
			fmt.Fprintf(w, "  alsa:     %s\n", d.ALSAName)
		}
	}
	fmt.Fprint(w, "\nAn input can also be given as alsa:<ALSA device name> or pulse:<source name>.\n"+
		"Add [3] or [3,4] to any of these to use those channels of it.\n")
	return 0
}

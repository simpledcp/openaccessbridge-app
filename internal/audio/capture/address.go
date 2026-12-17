package capture

import (
	"fmt"
	"regexp"
	"strconv"
	"strings"
)

// Scheme says which part of the operating system an input address names.
type Scheme string

const (
	// SchemeDetected is one of the stable hardware identifiers ALSAEnumerator
	// produces (by-id:, by-path:, card-id:). It is resolved to the CURRENT
	// hw:card,device at every open, never stored as one (§6.1).
	SchemeDetected Scheme = "detected"
	// SchemeALSA names any ALSA PCM by the name ALSA itself knows it by:
	// "alsa:default", "alsa:hw:CARD=USB,DEV=0", "alsa:booth" for a PCM defined
	// in asound.conf. This is how an input reaches the appliance when the
	// kernel's own device list does not describe it.
	SchemeALSA Scheme = "alsa"
	// SchemePulse names a PulseAudio or PipeWire source: "pulse:<source name>",
	// or "pulse:default" for whatever that sound server calls its default.
	SchemePulse Scheme = "pulse"
)

// PulseDefault is the explicit request for the sound server's default source.
const PulseDefault = "default"

// maxAddressChannel bounds a channel selector. It is the widest input ALSA and
// GStreamer both describe.
const maxAddressChannel = 64

// Address is a parsed §10.5 input_device_id: which input, and optionally which
// of its channels. The text form is
//
//	<input>            by-id:usb-Focusrite_Scarlett_2i2-00,0
//	<input>[n]         one channel of it, counted from 1
//	<input>[n,m]       two channels of it, taken as left and right
//
// The selector is what lets a multi-channel interface serve any pair of its
// inputs, and what lets two mono feeds on one stereo card be named separately.
type Address struct {
	Scheme Scheme
	// Base is the address without its channel selector. Two addresses with the
	// same Base are the same physical input and share one capture.
	Base string
	// Name is what the scheme's own subsystem calls the input: the PCM or source
	// name. For SchemeDetected it equals Base.
	Name string
	// Channels is the 1-based selection, or nil when the address names none.
	Channels []int
}

var (
	selectorRE = regexp.MustCompile(`^(.*)\[([0-9 ,]*)\]$`)
	// The name of an ALSA PCM or a Pulse source becomes part of a gst-launch
	// pipeline, which is a small language: "!" and whitespace would let a stored
	// device id add elements of its own, a filesink included. Only characters
	// real names use are admitted. "{" is excluded on purpose, because ALSA
	// accepts a whole inline configuration there.
	inputNameRE = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9_.:,=+@-]{0,199}$`)
	// ALSA plugins that write what they capture to a file or a second device.
	// Captured audio must never be persisted (guardrail #5, §9.4).
	recordingPCMRE = regexp.MustCompile(`^(file|tee)(:|$)`)
)

// ParseAddress parses an input address. Anything it does not recognize is an
// error, never a guess at what was meant.
func ParseAddress(id string) (Address, error) {
	id = strings.TrimSpace(id)
	var a Address
	a.Base = id
	if strings.HasSuffix(id, "]") {
		m := selectorRE.FindStringSubmatch(id)
		if m == nil {
			return Address{}, fmt.Errorf("the channel selection in %q is not understood: write [1] or [3,4]", id)
		}
		a.Base = strings.TrimSpace(m[1])
		sel, err := parseSelector(m[2])
		if err != nil {
			return Address{}, err
		}
		a.Channels = sel
	}
	scheme, name, ok := strings.Cut(a.Base, ":")
	if !ok || name == "" {
		return Address{}, addressError(id)
	}
	switch {
	case scheme == string(DeviceIDByID), scheme == string(DeviceIDByPath), scheme == string(DeviceIDCardID):
		a.Scheme, a.Name = SchemeDetected, a.Base
	case scheme == string(SchemeALSA):
		a.Scheme, a.Name = SchemeALSA, name
		if !inputNameRE.MatchString(name) {
			return Address{}, fmt.Errorf("%q is not a usable ALSA device name", name)
		}
		if recordingPCMRE.MatchString(name) {
			return Address{}, fmt.Errorf("the ALSA device %q would record captured audio, which this appliance never does", name)
		}
	case scheme == string(SchemePulse):
		a.Scheme, a.Name = SchemePulse, name
		if !inputNameRE.MatchString(name) {
			return Address{}, fmt.Errorf("%q is not a usable PulseAudio/PipeWire source name", name)
		}
	default:
		return Address{}, addressError(id)
	}
	return a, nil
}

func addressError(id string) error {
	return fmt.Errorf("%q is not an audio input address: use a detected device's identifier, "+
		"alsa:<ALSA device name>, or pulse:<source name>", id)
}

func parseSelector(s string) ([]int, error) {
	var out []int
	for _, part := range strings.Split(s, ",") {
		n, err := strconv.Atoi(strings.TrimSpace(part))
		if err != nil || n < 1 || n > maxAddressChannel {
			return nil, fmt.Errorf("the channel selection [%s] is not understood: channels are numbered from 1 to %d", s, maxAddressChannel)
		}
		out = append(out, n)
	}
	if len(out) > 2 {
		return nil, fmt.Errorf("the channel selection [%s] names %d channels: an input feeds one or two", s, len(out))
	}
	if len(out) == 2 && out[0] == out[1] {
		return nil, fmt.Errorf("the channel selection [%s] names the same channel twice", s)
	}
	return out, nil
}

// String is the canonical text form.
func (a Address) String() string {
	if len(a.Channels) == 0 {
		return a.Base
	}
	parts := make([]string, len(a.Channels))
	for i, c := range a.Channels {
		parts[i] = strconv.Itoa(c)
	}
	return a.Base + "[" + strings.Join(parts, ",") + "]"
}

// Lanes is how many channels the stream mapper sees from this address when the
// mapping wants `want` of them: the selection's width if there is one.
func (a Address) Lanes(want int) int {
	if len(a.Channels) > 0 {
		return len(a.Channels)
	}
	return want
}

// widest is the highest channel number the input must offer.
func (a Address) widest(want int) int {
	if len(a.Channels) == 0 {
		return want
	}
	w := 0
	for _, c := range a.Channels {
		if c > w {
			w = c
		}
	}
	return w
}

// Describe returns the picker's record for an address, given the detected
// devices: the detected device itself, narrowed to the selected channels, or a
// plain description of a named input the detection does not list. ok is false
// when the address cannot be parsed.
func Describe(id string, detected []Device) (Device, bool) {
	a, err := ParseAddress(id)
	if err != nil {
		return Device{}, false
	}
	d := Device{ID: a.Base, FriendlyName: a.Base}
	switch a.Scheme {
	case SchemeALSA:
		d.IDKind, d.ALSAName, d.FriendlyName = DeviceIDALSAName, a.Name, "ALSA device "+a.Name
		// hw:1,0 and hw:CARD=Device,DEV=0 carry a card index or a card id; both
		// can name another card after a reboot (§6.1).
		d.Stable = !strings.Contains(a.Name, ":")
	case SchemePulse:
		d.IDKind, d.FriendlyName = DeviceIDPulseName, "PulseAudio/PipeWire source "+a.Name
		d.Stable = a.Name != PulseDefault
	}
	for _, c := range detected {
		if c.ID == a.Base {
			d = c
			break
		}
	}
	if n := len(a.Channels); n > 0 {
		d.ID = a.String()
		if d.Channels == 0 || a.widest(0) <= d.Channels {
			// The selection is what the mapping gets. When the input is known to
			// be narrower than the selection the real count stays, so the mapping
			// is not declared possible on channels that do not exist.
			d.Channels = n
		}
	}
	return d, true
}

package capture

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os/exec"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// Catalog answers two questions about the host: which inputs are there, and how
// is this address opened right now. It is an interface so the hub, the manager
// and the wizard are testable without a sound card.
type Catalog interface {
	Enumerator
	// Resolve turns an address into what the opener needs. An error means the
	// input is not there or not accessible at this moment; its text is shown to
	// staff, so it says which.
	Resolve(a Address) (OpenSpec, error)
}

// OpenSpec is one input, named the way GStreamer opens it.
type OpenSpec struct {
	// Element is the GStreamer source element (alsasrc or pulsesrc).
	Element string
	// Device is the element's device property; empty means its default.
	Device string
	// KnownChannels is the input's own channel count, 0 when not known.
	KnownChannels int
	// Recheck is how often the input's existence must be confirmed while it is
	// open. 0 means the open itself fails when the device goes away. A sound
	// server does not fail: it moves the stream to another source.
	Recheck time.Duration
}

// SystemCatalog is this host's inputs: ALSA hardware from the kernel, plus the
// sources of a PulseAudio or PipeWire server when one is reachable.
type SystemCatalog struct {
	ALSA ALSAEnumerator
	// listPulse is replaced in tests.
	listPulse func() ([]Device, error)
}

var errNoPulse = errors.New("no PulseAudio/PipeWire sources can be listed from this process")

// Devices lists the ALSA hardware and then the sound server's sources. A sound
// server is optional, so its absence is not an error. ALSA's absence is one
// only when nothing else was found.
func (c *SystemCatalog) Devices() ([]Device, error) {
	hw, err := c.ALSA.Devices()
	pulse, _ := c.pulse()
	if err != nil && len(pulse) == 0 {
		return nil, err
	}
	return append(hw, pulse...), nil
}

func (c *SystemCatalog) pulse() ([]Device, error) {
	if c.listPulse != nil {
		return c.listPulse()
	}
	return pulseSources()
}

// Resolve implements Catalog.
func (c *SystemCatalog) Resolve(a Address) (OpenSpec, error) {
	switch a.Scheme {
	case SchemeDetected:
		devs, err := c.ALSA.Devices()
		if err != nil {
			return OpenSpec{}, errors.New("this host's sound devices cannot be listed")
		}
		for _, d := range devs {
			if d.ID != a.Base {
				continue
			}
			node := fmt.Sprintf("%s/pcmC%dD%dc", c.ALSA.devRoot(), d.CardIndex, d.DeviceIndex)
			// ALSA reports a device this account may not open as "No such file
			// or directory", which sends an installer looking for a loose cable.
			if err := syscall.Access(node, 4|2); errors.Is(err, syscall.EACCES) {
				return OpenSpec{}, errors.New("the input is connected, but this process may not open it: " +
					"its account must be in the \"audio\" group")
			}
			return OpenSpec{Element: "alsasrc", Device: d.ALSAName, KnownChannels: d.Channels}, nil
		}
		return OpenSpec{}, errors.New("the input device is not connected")
	case SchemeALSA:
		return OpenSpec{Element: "alsasrc", Device: a.Name}, nil
	case SchemePulse:
		if a.Name == PulseDefault {
			return OpenSpec{Element: "pulsesrc"}, nil
		}
		// Asked for a source that does not exist, a sound server hands over a
		// different one (measured with PipeWire 1.0). Reporting that under this
		// name would be a measurement of the wrong input, so existence is
		// established first and re-established while the input is open.
		devs, err := c.pulse()
		if err != nil {
			return OpenSpec{}, err
		}
		for _, d := range devs {
			if d.ID == a.Base {
				return OpenSpec{Element: "pulsesrc", Device: a.Name, KnownChannels: d.Channels, Recheck: 5 * time.Second}, nil
			}
		}
		return OpenSpec{}, errors.New("the PulseAudio/PipeWire server has no source of that name")
	}
	return OpenSpec{}, errors.New("unknown kind of input address")
}

// pulseSources lists the sound server's sources with gst-device-monitor, which
// ships with the GStreamer tools. It opens no source.
func pulseSources() ([]Device, error) {
	const bin = "gst-device-monitor-1.0"
	if _, err := exec.LookPath(bin); err != nil {
		return nil, errNoPulse
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, bin, "Audio/Source")
	cmd.Env = cLocaleEnv()
	out, err := cmd.Output()
	if err != nil {
		return nil, errNoPulse
	}
	return parseDeviceMonitor(out), nil
}

// parseDeviceMonitor reads gst-device-monitor's report, keeping the entries a
// pulsesrc opens. ALSA entries are dropped: ALSAEnumerator describes the same
// hardware by its stable identifier.
func parseDeviceMonitor(out []byte) []Device {
	var devs []Device
	for _, block := range bytes.Split(out, []byte("Device found:")) {
		d := Device{IDKind: DeviceIDPulseName, Stable: true}
		for _, line := range strings.Split(string(block), "\n") {
			line = strings.TrimSpace(line)
			if k, v, ok := strings.Cut(line, ":"); ok && strings.TrimSpace(k) == "name" && d.FriendlyName == "" {
				d.FriendlyName = strings.TrimSpace(v)
			}
			if k, v, ok := strings.Cut(line, " = "); ok && strings.TrimSpace(k) == "audio.channels" {
				d.Channels, _ = strconv.Atoi(strings.Trim(strings.TrimSpace(v), `"`))
			}
			if rest, ok := strings.CutPrefix(line, "gst-launch-1.0 pulsesrc device="); ok {
				d.ID = string(SchemePulse) + ":" + strings.Trim(strings.Fields(rest + " ")[0], `"'`)
			}
		}
		if _, err := ParseAddress(d.ID); err != nil {
			continue
		}
		d.FriendlyName = firstNonEmpty(d.FriendlyName, d.ID) + " (PulseAudio/PipeWire)"
		devs = append(devs, d)
	}
	sort.Slice(devs, func(i, j int) bool { return devs[i].ID < devs[j].ID })
	return devs
}

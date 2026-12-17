package capture

import (
	"reflect"
	"strings"
	"testing"
)

func TestParseAddressForms(t *testing.T) {
	for _, tc := range []struct {
		in     string
		scheme Scheme
		base   string
		name   string
		ch     []int
	}{
		{"by-path:pci-0000:00:1b.0,0", SchemeDetected, "by-path:pci-0000:00:1b.0,0", "by-path:pci-0000:00:1b.0,0", nil},
		{"by-id:usb-Focusrite_Scarlett_18i20-00,0[3,4]", SchemeDetected, "by-id:usb-Focusrite_Scarlett_18i20-00,0", "by-id:usb-Focusrite_Scarlett_18i20-00,0", []int{3, 4}},
		{"card-id:PCH,0[2]", SchemeDetected, "card-id:PCH,0", "card-id:PCH,0", []int{2}},
		{"alsa:hw:CARD=USB,DEV=0", SchemeALSA, "alsa:hw:CARD=USB,DEV=0", "hw:CARD=USB,DEV=0", nil},
		{"alsa:booth[ 4, 3 ]", SchemeALSA, "alsa:booth", "booth", []int{4, 3}},
		{" pulse:alsa_input.usb-C-Media_Device-00.analog-stereo ", SchemePulse, "pulse:alsa_input.usb-C-Media_Device-00.analog-stereo", "alsa_input.usb-C-Media_Device-00.analog-stereo", nil},
		{"pulse:bluez_input.AA:BB:CC:DD:EE:FF.0", SchemePulse, "pulse:bluez_input.AA:BB:CC:DD:EE:FF.0", "bluez_input.AA:BB:CC:DD:EE:FF.0", nil},
	} {
		a, err := ParseAddress(tc.in)
		if err != nil {
			t.Errorf("%q: %v", tc.in, err)
			continue
		}
		if a.Scheme != tc.scheme || a.Base != tc.base || a.Name != tc.name || !reflect.DeepEqual(a.Channels, tc.ch) {
			t.Errorf("%q parsed as %+v", tc.in, a)
		}
		if b, err := ParseAddress(a.String()); err != nil || !reflect.DeepEqual(a, b) {
			t.Errorf("%q does not round-trip: %+v, %v", tc.in, b, err)
		}
	}
}

// A device id is stored configuration that ends up in a gst-launch pipeline,
// where "!" starts another element. One that could add a filesink would let a
// stored string record a room's audio to disk (guardrail #5).
func TestParseAddressRefusesWhatItCannotVouchFor(t *testing.T) {
	for _, in := range []string{
		"", "  ", "hw:0,0", "usb-Focusrite_Scarlett_2i2-00", "synthetic-HI", "alsa:", "pulse:", "by-id:",
		"file:/etc/passwd", "alsa:hw:0,0 ! filesink location=/tmp/x", "alsa:hw:0,0!filesink",
		"alsa:{type hw card 0}", "alsa:\"x\"", "alsa:/etc/x", "pulse:a b", "pulse:a\nb",
		"alsa:file:out.raw,raw", "alsa:tee:hw,out,raw", "alsa:file", "alsa:-x",
		"alsa:default[]", "alsa:default[0]", "alsa:default[65]", "alsa:default[1,2,3]",
		"alsa:default[2,2]", "alsa:default[a]", "alsa:default[-1]", "[1]",
		"alsa:" + strings.Repeat("x", 300),
	} {
		if a, err := ParseAddress(in); err == nil {
			t.Errorf("%q was accepted as %+v", in, a)
		}
	}
}

func TestDescribeNarrowsToTheSelectedChannels(t *testing.T) {
	detected := []Device{{ID: "by-id:usb-X,0", FriendlyName: "X", Stable: true, IDKind: DeviceIDByID, Channels: 8}}
	for _, tc := range []struct {
		id       string
		channels int
		stable   bool
	}{
		{"by-id:usb-X,0", 8, true},
		{"by-id:usb-X,0[7,8]", 2, true},
		{"by-id:usb-X,0[3]", 1, true},
		{"by-id:usb-gone,0[3]", 1, false},
		{"alsa:booth", 0, true},
		{"alsa:hw:1,0", 0, false},
		{"pulse:default", 0, false},
	} {
		d, ok := Describe(tc.id, detected)
		if !ok || d.ID != tc.id || d.Channels != tc.channels || d.Stable != tc.stable {
			t.Errorf("%s described as %+v (ok=%v)", tc.id, d, ok)
		}
	}
	narrow := []Device{{ID: "by-id:usb-M,0", Channels: 1}}
	if d, _ := Describe("by-id:usb-M,0[1,2]", narrow); d.Channels != 1 {
		t.Errorf("a 1-channel input was described as having the %d channels somebody asked for", d.Channels)
	}
}

func TestParseDeviceMonitorKeepsOnlySoundServerSources(t *testing.T) {
	const report = `Probing devices...


Device found:

	name  : Monitor of Dummy Output
	class : Audio/Source
	properties:
		device.description = Dummy Output
		audio.channels = 2
	gst-launch-1.0 pulsesrc device=auto_null.monitor ! ...


Device found:

	name  : HDA Intel PCH
	class : Audio/Source
	gst-launch-1.0 alsasrc device=hw:0,0 ! ...

`
	devs := parseDeviceMonitor([]byte(report))
	if len(devs) != 1 {
		t.Fatalf("got %d devices, want the one pulsesrc entry: %+v", len(devs), devs)
	}
	d := devs[0]
	if d.ID != "pulse:auto_null.monitor" || d.Channels != 2 || !strings.Contains(d.FriendlyName, "Monitor of Dummy Output") {
		t.Errorf("parsed as %+v", d)
	}
}

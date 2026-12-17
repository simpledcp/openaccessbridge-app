package capture

import (
	"errors"
	"math"
	"sync"
	"testing"
	"time"

	"github.com/simpledcp/openaccessbridge/internal/model"
)

// fakeCard is a sound card's controls, with every write recorded.
type fakeCard struct {
	els    []element
	vals   map[string][]int64
	writes []string
	peak   float64 // the loudest total level passed through
	chain  *inputChain
}

func (f *fakeCard) key(e element) string { return e.name + string(rune('0'+e.index)) }
func (f *fakeCard) elements() ([]element, error) {
	return f.els, nil
}
func (f *fakeCard) read(e element) ([]int64, error) {
	return append([]int64(nil), f.vals[f.key(e)]...), nil
}
func (f *fakeCard) write(e element, v []int64) error {
	f.vals[f.key(e)] = append([]int64(nil), v...)
	f.writes = append(f.writes, e.name)
	if f.chain != nil {
		if l, _, err := f.chain.level(); err == nil {
			f.peak = math.Max(f.peak, l)
		}
	}
	return nil
}
func (f *fakeCard) Close() error { return nil }

func (f *fakeCard) add(e element, vals ...int64) {
	e.iface, e.writable, e.count = ifaceMixer, true, len(vals)
	f.els = append(f.els, e)
	f.vals[f.key(e)] = vals
}

// onBoard is the ALC1150 of the development host: two capture devices, each
// with its own socket choice and level, and a boost per socket.
func onBoard() *fakeCard {
	f := &fakeCard{vals: map[string][]int64{}}
	sockets := []string{"Rear Mic", "Front Mic", "Line"}
	for i := uint32(0); i < 2; i++ {
		f.add(element{name: "Input Source", index: i, kind: kindEnum, items: sockets}, 0)
		f.add(element{name: "Capture Volume", index: i, kind: kindInteger, max: 63, lo: -17.25, step: 0.75, hasDB: true}, 0, 0)
		f.add(element{name: "Capture Switch", index: i, kind: kindBool}, 0, 0)
	}
	for _, s := range sockets {
		f.add(element{name: s + " Boost Volume", kind: kindInteger, max: 3, step: 10, hasDB: true}, 0, 0)
	}
	f.add(element{name: "Line Jack", kind: kindBool}, 1)
	f.add(element{name: "Master Playback Volume", kind: kindInteger, max: 87}, 40)
	return f
}

func chain(t *testing.T, f *fakeCard, pos int, connector string) *inputChain {
	t.Helper()
	c, err := chainFor(f, pos, connector)
	if err != nil {
		t.Fatal(err)
	}
	f.chain = c
	return c
}

func level(v float64) *float64 { return &v }

// A card fresh out of the box records from a microphone socket, muted, at its
// lowest level. One saved setting has to undo all three.
func TestASavedSettingSetsUpAFreshCard(t *testing.T) {
	f := onBoard()
	set := model.InputSetting{Connector: "Line", Level: level(21), LevelUnit: "dB"}
	if changed, err := chain(t, f, 0, "Line").apply(set); err != nil || !changed {
		t.Fatalf("apply: changed=%v err=%v", changed, err)
	}
	got, err := chain(t, f, 0, "").controls()
	if err != nil {
		t.Fatal(err)
	}
	if got.Connector != "Line" || *got.Level != 21 || got.LevelUnit != "dB" || got.LevelMin != -17.25 || got.LevelMax != 60 {
		t.Errorf("controls = %+v level %v", got, *got.Level)
	}
	if f.vals["Capture Switch0"][1] != 1 {
		t.Error("the input is still muted")
	}
	if f.vals["Line Boost Volume0"][0] != 0 {
		t.Error("boost was used for a level the card reaches without it")
	}
	if f.vals["Capture Volume1"][0] != 0 || f.vals["Input Source1"][0] != 0 || f.vals["Master Playback Volume0"][0] != 40 {
		t.Error("controls of another input were changed")
	}
	if got.Connectors[2].Plugged == nil || !*got.Connectors[2].Plugged || got.Connectors[0].Plugged != nil {
		t.Errorf("jack sensing: %+v", got.Connectors)
	}
	// Asserted again every few seconds, it must leave a right card alone.
	f.writes = nil
	if changed, err := chain(t, f, 0, "Line").apply(set); changed || err != nil || len(f.writes) > 0 {
		t.Errorf("a card already set was written to: %v %v", f.writes, err)
	}
}

func TestLevelsUseBoostOnlyWhenNeededAndNeverOvershoot(t *testing.T) {
	f := onBoard()
	f.vals["Input Source0"] = []int64{2}
	for _, tc := range []struct{ want, boost float64 }{{45, 2}, {-30, 0}, {60, 3}, {30, 0}, {31, 1}, {99, 3}} {
		c := chain(t, f, 0, "")
		before, _, _ := c.level()
		f.peak = math.Inf(-1)
		if _, err := c.apply(model.InputSetting{Level: level(tc.want), LevelUnit: "dB"}); err != nil {
			t.Fatal(err)
		}
		got, even, _ := c.level()
		want := math.Min(math.Max(tc.want, -17.25), 60)
		if math.Abs(got-want) > 0.375 || !even {
			t.Errorf("asked for %g dB, got %g (even=%v)", tc.want, got, even)
		}
		if b := float64(f.vals["Line Boost Volume0"][0]); b != tc.boost {
			t.Errorf("%g dB used boost step %g, want %g", tc.want, b, tc.boost)
		}
		if f.peak > math.Max(before, got)+0.01 {
			t.Errorf("going from %g to %g dB passed through %g", before, got, f.peak)
		}
	}
}

// A reading of unequal channels is not "already right": VI-N may be the one
// that is off.
func TestUnequalChannelsAreEvenedOut(t *testing.T) {
	f := onBoard()
	f.vals["Capture Volume0"] = []int64{40, 10}
	f.vals["Capture Switch0"] = []int64{1, 1}
	c := chain(t, f, 0, "")
	if _, err := c.apply(model.InputSetting{Level: level(c.volume.level(40)), LevelUnit: "dB"}); err != nil {
		t.Fatal(err)
	}
	if v := f.vals["Capture Volume0"]; v[0] != 40 || v[1] != 40 {
		t.Errorf("levels are %v", v)
	}
}

func TestCardsThatAreShapedDifferently(t *testing.T) {
	// A USB dongle: one level under its socket's name, no choice of socket.
	dongle := &fakeCard{vals: map[string][]int64{}}
	dongle.add(element{name: "Mic Capture Volume", kind: kindInteger, max: 35, lo: -12, step: 1, hasDB: true}, 10)
	dongle.add(element{name: "Mic Capture Switch", kind: kindBool}, 0)
	dongle.add(element{name: "Mic Playback Volume", kind: kindInteger, max: 31}, 3)
	if _, err := chain(t, dongle, 0, "").apply(model.InputSetting{Level: level(5), LevelUnit: "dB"}); err != nil {
		t.Fatal(err)
	}
	if dongle.vals["Mic Capture Volume0"][0] != 17 || dongle.vals["Mic Capture Switch0"][0] != 1 || dongle.vals["Mic Playback Volume0"][0] != 3 {
		t.Errorf("dongle: %v", dongle.vals)
	}

	// No stated scale: a percentage of the range.
	plain := &fakeCard{vals: map[string][]int64{}}
	plain.add(element{name: "Capture Volume", kind: kindInteger, max: 200}, 50)
	c, err := chain(t, plain, 0, "").controls()
	if err != nil || *c.Level != 25 || c.LevelUnit != "%" || c.LevelMax != 100 {
		t.Errorf("plain: %+v %v", c, err)
	}
	if _, err := chain(t, plain, 0, "").apply(model.InputSetting{Level: level(21), LevelUnit: "dB"}); err == nil {
		t.Error("21 dB was applied as 21%")
	}

	// An interface with its levels on the front panel, and one with several
	// levels nothing tells apart: no slider rather than the wrong one.
	several := &fakeCard{vals: map[string][]int64{}}
	several.add(element{name: "Line A Capture Volume", kind: kindInteger, max: 9}, 1)
	several.add(element{name: "Line B Capture Volume", kind: kindInteger, max: 9}, 1)
	for _, f := range []*fakeCard{{}, several} {
		c, err := chain(t, f, 0, "").controls()
		if err != nil || c.Level != nil || c.Detail == "" {
			t.Errorf("%+v %v", c, err)
		}
	}
	if _, err := chainFor(onBoard(), 0, "Aux"); err == nil {
		t.Error("a socket the card does not have was accepted")
	}
}

func TestParseDBScale(t *testing.T) {
	neg := func(v int32) uint32 { return uint32(v) }
	for _, tc := range []struct {
		words    []uint32
		lo, step float64
		ok       bool
	}{
		{[]uint32{1, 8, neg(-1725), 75 | 0x10000}, -17.25, 0.75, true},
		{[]uint32{4, 8, neg(-1200), 2300}, -12, 1, true},
		{[]uint32{3, 8, 0, 100}, 0, 0, false},
		{nil, 0, 0, false},
	} {
		if lo, step, ok := parseDBScale(tc.words, 0, 35); ok != tc.ok || ok && (lo != tc.lo || math.Abs(step-tc.step) > 1e-9) {
			t.Errorf("%v: %g %g %v", tc.words, lo, step, ok)
		}
	}
}

func TestHardwareNames(t *testing.T) {
	for name, want := range map[string]string{"hw:1,2": "1/2", "plughw:CARD=USB,DEV=1": "USB/1", "hw:PCH": "PCH/0", "default": "", "booth:1,0": ""} {
		card, dev, ok := hardwareName(name)
		got := ""
		if ok {
			got = card + "/" + string(rune('0'+dev))
		}
		if got != want {
			t.Errorf("%s: %q, want %q", name, got, want)
		}
	}
}

// --- the hub keeping an input's setting -----------------------------------

type mixerCatalog struct {
	fakeCatalog
	mu  sync.Mutex
	now float64
	err error
}

func (m *mixerCatalog) ReadControls(Address) (Controls, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	return Controls{Level: level(m.now), LevelUnit: "dB", LevelMax: 60, LevelStep: 1}, m.err
}
func (m *mixerCatalog) ApplyControls(_ Address, s model.InputSetting) (bool, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.err != nil || s.Level == nil || *s.Level == m.now {
		return false, m.err
	}
	m.now = *s.Level
	return true, nil
}
func (m *mixerCatalog) set(v float64, err error) { m.mu.Lock(); m.now, m.err = v, err; m.mu.Unlock() }
func (m *mixerCatalog) at() float64              { m.mu.Lock(); defer m.mu.Unlock(); return m.now }

func TestTheHubKeepsASavedLevel(t *testing.T) {
	cat := &mixerCatalog{now: 60}
	h := NewHub(cat, &fakeOpener{t: t, width: 2}, nil)
	h.levels.recheck = 5 * time.Millisecond
	h.SetSettings(map[string]model.InputSetting{"alsa:card": {Level: level(21), LevelUnit: "dB"}})
	s, ch := start(t, h, "alsa:card[2]", 1)
	next(t, ch)
	if got := cat.at(); got != 21 {
		t.Fatalf("audio started at %g dB, not the saved 21", got)
	}
	// Something else on the machine moves it.
	cat.set(3, nil)
	eventually(t, "the saved level to come back", func() bool { return cat.at() == 21 })

	// A level that cannot be set is said on the stream, while it keeps serving.
	cat.set(3, errors.New("no access"))
	eventually(t, "the problem to be reported", func() bool { return s.Health().Connected && s.Health().Warning != "" })
	cat.set(3, nil)
	eventually(t, "the problem to clear", func() bool { return s.Health().Warning == "" && cat.at() == 21 })
}

func TestATrialLevelIsUndoneUnlessSaved(t *testing.T) {
	a, _ := ParseAddress("alsa:card")
	for _, saved := range []bool{false, true} {
		cat := &mixerCatalog{now: 40}
		h := NewHub(cat, &fakeOpener{t: t, width: 2}, nil)
		h.levels.recheck = 5 * time.Millisecond
		_, ch := start(t, h, "alsa:card", 2)
		next(t, ch)
		for _, v := range []float64{10, 12} {
			if c, err := h.TrySetting(a, model.InputSetting{Level: level(v)}); err != nil || *c.Level != v {
				t.Fatalf("trial: %+v %v", c, err)
			}
		}
		time.Sleep(20 * time.Millisecond) // the periodic check must not undo a trial
		if cat.at() != 12 {
			t.Fatalf("the trial level became %g", cat.at())
		}
		want := 40.0
		if saved {
			want = 12
			h.SetSettings(map[string]model.InputSetting{"alsa:card": {Level: level(12), LevelUnit: "dB"}})
		}
		h.EndTrial(a)
		if cat.at() != want {
			t.Errorf("saved=%v: after the trial the level is %g, want %g", saved, cat.at(), want)
		}
	}
}

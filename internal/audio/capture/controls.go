package capture

import (
	"errors"
	"fmt"
	"math"
	"sort"
	"strings"

	"github.com/simpledcp/openaccessbridge/internal/model"
)

// Controls is what a sound card lets this appliance set on one input, and how
// it is set now. The calibration page draws its level slider from it.
type Controls struct {
	// Connectors are the sockets the input can record from; empty when the card
	// has no choice to make.
	Connectors []Connector `json:"connectors,omitempty"`
	Connector  string      `json:"connector,omitempty"`
	// Level is nil when the input has no level this appliance can set.
	Level     *float64 `json:"level,omitempty"`
	LevelMin  float64  `json:"level_min"`
	LevelMax  float64  `json:"level_max"`
	LevelStep float64  `json:"level_step"`
	LevelUnit string   `json:"level_unit,omitempty"`
	// Detail says why something cannot be set, for staff.
	Detail string `json:"detail,omitempty"`
}

// Connector is one socket. Plugged is nil when the card does not sense it.
type Connector struct {
	Name    string `json:"name"`
	Plugged *bool  `json:"plugged,omitempty"`
}

// Setting is the part of Controls that is worth keeping.
func (c Controls) Setting() model.InputSetting {
	return model.InputSetting{Connector: c.Connector, Level: c.Level, LevelUnit: c.LevelUnit}
}

// Mixer is an OPTIONAL capability of a Catalog: reading and setting the
// controls behind an input. ApplyControls changes only what differs from the
// card's present state, and reports whether it changed anything.
type Mixer interface {
	ReadControls(a Address) (Controls, error)
	ApplyControls(a Address, set model.InputSetting) (changed bool, err error)
}

const (
	unitDB      = "dB"
	unitPercent = "%"
)

// element is one control of a sound card, as ALSA describes it.
type element struct {
	numid    uint32
	iface    int32
	name     string
	index    uint32
	kind     int32
	writable bool
	count    int
	min, max int64
	items    []string
	// lo and step give the level of a raw value in dB; hasDB is false when the
	// card does not state a scale.
	lo, step float64
	hasDB    bool
}

// cardControls is one sound card's control interface.
type cardControls interface {
	elements() ([]element, error)
	read(e element) ([]int64, error)
	write(e element, values []int64) error
	Close() error
}

// inputChain is the controls that shape one capture input, in signal order:
// which socket, its boost amplifier, the capture level, the mute switch.
type inputChain struct {
	card       cardControls
	source     *element
	boost      *element
	volume     *element
	mute       *element
	connectors []Connector
	connector  string
}

// chainFor picks the controls of the pos-th capture input of a card, as they
// apply when it records from connector ("" = the socket selected now).
//
// ALSA has no explicit link between a capture device and its controls. The
// names are a convention the kernel documents (ControlNames.rst), and repeated
// names are numbered in the order of the card's capture devices.
func chainFor(card cardControls, pos int, connector string) (*inputChain, error) {
	els, err := card.elements()
	if err != nil {
		return nil, err
	}
	find := func(kind int32, match func(string) bool) []*element {
		var out []*element
		for i := range els {
			e := &els[i]
			if e.iface == ifaceMixer && e.kind == kind && e.writable && match(e.name) {
				out = append(out, e)
			}
		}
		return out
	}
	named := func(want string) func(string) bool { return func(n string) bool { return n == want } }
	at := func(list []*element, index int) *element {
		for _, e := range list {
			if int(e.index) == index {
				return e
			}
		}
		return nil
	}

	c := &inputChain{card: card}
	c.source = at(find(kindEnum, func(n string) bool {
		return n == "Input Source" || strings.HasSuffix(n, "Capture Source")
	}), pos)
	if c.source != nil {
		cur, err := card.read(*c.source)
		if err != nil {
			return nil, err
		}
		for i, name := range c.source.items {
			c.connectors = append(c.connectors, Connector{Name: name, Plugged: plugged(card, els, name)})
			if len(cur) > 0 && cur[0] == int64(i) {
				c.connector = name
			}
		}
		if connector != "" {
			known := false
			for _, k := range c.connectors {
				known = known || k.Name == connector
			}
			if !known {
				return nil, fmt.Errorf("this sound card has no input socket named %q", connector)
			}
			c.connector = connector
		}
	} else if connector != "" {
		return nil, errors.New("this sound card has no choice of input socket")
	}

	// The level: the card's general one, else the socket's own, else the only
	// one there is. With several and nothing to tell them apart, none: moving the
	// wrong input's level would be worse than not offering it.
	const volume, boost = "Capture Volume", "Boost Volume"
	prefix := ""
	if c.volume = at(find(kindInteger, named(volume)), pos); c.volume == nil {
		all := find(kindInteger, func(n string) bool { return strings.HasSuffix(n, " "+volume) })
		if c.connector != "" {
			c.volume = at(find(kindInteger, named(c.connector+" "+volume)), 0)
		}
		if c.volume == nil && len(all) == 1 && pos == 0 {
			c.volume = all[0]
		}
		if c.volume != nil {
			prefix = strings.TrimSuffix(c.volume.name, volume)
		}
	}
	if c.volume != nil {
		c.mute = at(find(kindBool, named(prefix+"Capture Switch")), int(c.volume.index))
		if c.volume.hasDB {
			if c.connector != "" {
				c.boost = at(find(kindInteger, named(c.connector+" "+boost)), 0)
			} else if all := find(kindInteger, func(n string) bool { return strings.HasSuffix(n, boost) }); len(all) == 1 {
				c.boost = all[0]
			}
			if c.boost != nil && !c.boost.hasDB {
				c.boost = nil
			}
		}
	}
	return c, nil
}

// plugged reads the card's jack sensor for a socket, if it has one.
func plugged(card cardControls, els []element, connector string) *bool {
	for _, e := range els {
		if e.kind == kindBool && e.name == connector+" Jack" {
			if v, err := card.read(e); err == nil && len(v) > 0 {
				in := v[0] != 0
				return &in
			}
		}
	}
	return nil
}

// scale returns the level of the lowest raw value and of one raw step.
func (e *element) scale() (lo, step float64) {
	if e.hasDB {
		return e.lo, e.step
	}
	return 0, 100 / float64(e.max-e.min)
}

func (e *element) level(raw int64) float64 {
	lo, step := e.scale()
	return lo + step*float64(raw-e.min)
}

func (c *inputChain) bounds() (lo, hi, step float64) {
	_, step = c.volume.scale()
	lo, hi = c.volume.level(c.volume.min), c.volume.level(c.volume.max)
	if c.boost != nil {
		lo, hi = lo+c.boost.level(c.boost.min), hi+c.boost.level(c.boost.max)
	}
	return lo, hi, step
}

// level reads the total level now. even is false when the channels differ.
func (c *inputChain) level() (total float64, even bool, err error) {
	even = true
	for _, e := range []*element{c.volume, c.boost} {
		if e == nil {
			continue
		}
		v, err := c.card.read(*e)
		if err != nil {
			return 0, false, err
		}
		if len(v) == 0 {
			return 0, false, errors.New("the sound card did not report its level")
		}
		for _, x := range v {
			even = even && x == v[0]
		}
		total += e.level(v[0])
	}
	return total, even, nil
}

func (c *inputChain) controls() (Controls, error) {
	out := Controls{Connectors: c.connectors, Connector: c.connector}
	if c.volume == nil || c.volume.max <= c.volume.min {
		out.Detail = "this input has no level this appliance can set; adjust it at the source, or on the interface itself"
		return out, nil
	}
	total, _, err := c.level()
	if err != nil {
		return out, err
	}
	lo, hi, step := c.bounds()
	total = round2(total)
	out.Level, out.LevelMin, out.LevelMax, out.LevelStep = &total, round2(lo), round2(hi), round2(step)
	if out.LevelUnit = unitPercent; c.volume.hasDB {
		out.LevelUnit = unitDB
	}
	return out, nil
}

// apply puts a setting on the card, writing only what differs.
func (c *inputChain) apply(set model.InputSetting) (changed bool, err error) {
	write := func(e *element, raw int64) error {
		cur, err := c.card.read(*e)
		if err != nil {
			return err
		}
		same := len(cur) > 0
		for _, v := range cur {
			same = same && v == raw
		}
		if same {
			return nil
		}
		vals := make([]int64, e.count)
		for i := range vals {
			vals[i] = raw
		}
		changed = true
		return c.card.write(*e, vals)
	}

	if set.Connector != "" {
		for i, name := range c.source.items {
			if name == set.Connector {
				if err := write(c.source, int64(i)); err != nil {
					return changed, err
				}
			}
		}
	}
	if set.Level == nil {
		return changed, nil
	}
	if c.volume == nil || c.volume.max <= c.volume.min {
		return changed, errors.New("this input has no level this appliance can set")
	}
	if c.volume.hasDB != (set.LevelUnit == unitDB) {
		return changed, errors.New("the saved level is on a different scale than this sound card uses; set it again")
	}
	if c.mute != nil {
		if err := write(c.mute, 1); err != nil {
			return changed, err
		}
	}
	lo, hi, step := c.bounds()
	want := math.Min(math.Max(*set.Level, lo), hi)
	// The same total can be reached with more or less boost. One that is already
	// right is left as it is.
	if now, even, err := c.level(); err != nil {
		return changed, err
	} else if even && math.Abs(now-want) <= step/2 {
		return changed, nil
	}
	type move struct {
		e   *element
		raw int64
		by  float64
	}
	var moves []move
	plan := func(e *element, raw int64) error {
		cur, err := c.card.read(*e)
		if err != nil {
			return err
		}
		if len(cur) > 0 {
			moves = append(moves, move{e, raw, e.level(raw) - e.level(cur[0])})
		}
		return nil
	}
	// The least boost that reaches the level: boost is the part that overloads on
	// a line-level feed.
	rest := want
	if c.boost != nil {
		b := c.boost.min
		for b < c.boost.max && want-c.boost.level(b) > c.volume.level(c.volume.max)+step/2 {
			b++
		}
		rest -= c.boost.level(b)
		if err := plan(c.boost, b); err != nil {
			return changed, err
		}
	}
	vlo, vstep := c.volume.scale()
	raw := c.volume.min + int64(math.Round((rest-vlo)/vstep))
	if err := plan(c.volume, min(max(raw, c.volume.min), c.volume.max)); err != nil {
		return changed, err
	}
	// Down before up, so a change never passes through a louder level than both
	// ends of it: people are listening.
	sort.SliceStable(moves, func(i, j int) bool { return moves[i].by < moves[j].by })
	for _, m := range moves {
		if err := write(m.e, m.raw); err != nil {
			return changed, err
		}
	}
	return changed, nil
}

func round2(v float64) float64 { return math.Round(v*100) / 100 }

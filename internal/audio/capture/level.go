package capture

import (
	"context"
	"errors"
	"sync"
	"time"

	"github.com/simpledcp/openaccessbridge/internal/logging"
	"github.com/simpledcp/openaccessbridge/internal/model"
)

// levels is the Hub's record of how each input should be set up.
//
// A saved setting belongs to the room and is put on the sound card whenever the
// input opens. It is also checked while the input is in use, because other
// software sets mixers too: the boot scripts restore an old state when a card
// appears, and a desktop sound server moves levels as it likes.
//
// A trial is a setting the calibration page is trying out. It is on the card,
// and heard, but it is undone unless the room is saved with it.
type levels struct {
	recheck time.Duration

	// apply serialises work on the sound card; mu guards the maps.
	apply sync.Mutex
	mu    sync.Mutex
	saved map[string]model.InputSetting
	trial map[string]trialSetting
	// problem is why an input's setting is not in force.
	problem map[string]string
}

type trialSetting struct {
	set    model.InputSetting
	before model.InputSetting // what the card had when the trial began
}

var errNoMixer = errors.New("the level of this input cannot be set from here")

func (h *Hub) mixer() (Mixer, error) {
	if m, ok := h.catalog.(Mixer); ok {
		return m, nil
	}
	return nil, errNoMixer
}

func isSet(s model.InputSetting) bool { return s.Connector != "" || s.Level != nil }

// SetSettings replaces the saved settings, keyed by address without channels,
// and puts them into effect on the inputs in use.
func (h *Hub) SetSettings(saved map[string]model.InputSetting) {
	h.levels.mu.Lock()
	h.levels.saved = saved
	h.levels.mu.Unlock()
	h.mu.Lock()
	var open []Address
	for _, in := range h.inputs {
		open = append(open, in.addr)
	}
	h.mu.Unlock()
	for _, a := range open {
		h.assertSetting(a)
	}
}

// Controls reads how an input is set up now.
func (h *Hub) Controls(a Address) (Controls, error) {
	m, err := h.mixer()
	if err != nil {
		return Controls{}, err
	}
	h.levels.apply.Lock()
	defer h.levels.apply.Unlock()
	return m.ReadControls(a)
}

// TrySetting puts a setting on the card for as long as the calibration lasts.
// A field left empty keeps its present value.
func (h *Hub) TrySetting(a Address, set model.InputSetting) (Controls, error) {
	m, err := h.mixer()
	if err != nil {
		return Controls{}, err
	}
	h.levels.apply.Lock()
	defer h.levels.apply.Unlock()
	now, err := m.ReadControls(a)
	if err != nil {
		return Controls{}, err
	}
	if set.Level != nil {
		set.LevelUnit = now.LevelUnit
	}
	_, err = m.ApplyControls(a, set)
	after, rerr := m.ReadControls(a)
	if err == nil {
		err = rerr
	}
	if rerr != nil {
		after = now
	}
	h.levels.mu.Lock()
	defer h.levels.mu.Unlock()
	if h.levels.trial == nil {
		h.levels.trial = map[string]trialSetting{}
	}
	t, running := h.levels.trial[a.Base]
	if !running {
		t.before = now.Setting()
	}
	// What the card took, not what was asked: a setting it refused must not be
	// asserted again every few seconds.
	t.set = after.Setting()
	h.levels.trial[a.Base] = t
	return after, err
}

// EndTrial returns an input to its saved setting, or to what the card had
// before the trial when nothing is saved for it.
func (h *Hub) EndTrial(a Address) {
	h.levels.mu.Lock()
	t, running := h.levels.trial[a.Base]
	delete(h.levels.trial, a.Base)
	saved := h.levels.saved[a.Base]
	h.levels.mu.Unlock()
	if !running {
		return
	}
	if isSet(saved) {
		h.assertSetting(a)
		return
	}
	if m, err := h.mixer(); err == nil {
		h.levels.apply.Lock()
		defer h.levels.apply.Unlock()
		_, _ = m.ApplyControls(a, t.before)
	}
}

// assertSetting makes the card match the setting in force, if there is one.
func (h *Hub) assertSetting(a Address) {
	h.levels.apply.Lock()
	defer h.levels.apply.Unlock()
	h.levels.mu.Lock()
	set := h.levels.saved[a.Base]
	if t, ok := h.levels.trial[a.Base]; ok {
		set = t.set
	}
	h.levels.mu.Unlock()

	problem, changed := "", false
	if isSet(set) {
		m, err := h.mixer()
		if err == nil {
			changed, err = m.ApplyControls(a, set)
		}
		if err != nil {
			problem = "the saved input level is not in effect: " + err.Error()
		}
	}
	h.levels.mu.Lock()
	was := h.levels.problem[a.Base]
	if h.levels.problem == nil {
		h.levels.problem = map[string]string{}
	}
	h.levels.problem[a.Base] = problem
	h.levels.mu.Unlock()
	switch {
	case problem != "" && problem != was:
		h.log.Warn(logging.EvProcessUnhealthy,
			logging.Field("phase", "input_level_not_set"),
			logging.Field("device_id", a.Base),
			logging.Field("detail", problem))
	case changed:
		h.log.Info(logging.EvStateTransition,
			logging.Field("phase", "input_level_set"),
			logging.Field("device_id", a.Base))
	}
}

func (h *Hub) holdSetting(ctx context.Context, a Address) {
	t := time.NewTicker(h.levels.recheck)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			h.assertSetting(a)
		}
	}
}

func (h *Hub) settingProblem(base string) string {
	h.levels.mu.Lock()
	defer h.levels.mu.Unlock()
	return h.levels.problem[base]
}

package main

import (
	"context"
	"sync"
	"time"

	"github.com/simpledcp/openaccessbridge/internal/caption/acsp"
	"github.com/simpledcp/openaccessbridge/internal/caption/fanout"
	"github.com/simpledcp/openaccessbridge/internal/model"
	"github.com/simpledcp/openaccessbridge/internal/sim"
	"github.com/simpledcp/openaccessbridge/internal/web"
)

const (
	// welcomeAfter is how long nothing captioned must have played first, so the gap
	// between two films in a playlist stays blank.
	welcomeAfter = 10 * time.Second
	welcomeTick  = 250 * time.Millisecond
)

// demoCaptions are shown in full while no cinema server is set up. With one, only
// the first line is: a film without captions may be playing, and the others would
// then say things about it that are not true.
var demoCaptions = []struct {
	language string
	cues     []sim.CueSpec
}{
	{"en", []sim.CueSpec{
		{StartMS: 1000, EndMS: 4000, Text: "Welcome to OpenAccessBridge."},
		{StartMS: 6000, EndMS: 10000, Text: "Captions are served locally to your phone."},
		{StartMS: 12000, EndMS: 16000, Text: "[MUSIC PLAYING]"},
	}},
	{"es-419", []sim.CueSpec{
		{StartMS: 1000, EndMS: 4000, Text: "Bienvenido a OpenAccessBridge."},
		{StartMS: 6000, EndMS: 10000, Text: "Los subtítulos se sirven localmente."},
		{StartMS: 12000, EndMS: 16000, Text: "[MÚSICA]"},
	}},
}

// welcome shows the welcome line while the cinema server plays nothing captioned.
// It writes to the phones directly and leaves the ACSP machine, and so the
// dashboard, reporting the real link.
type welcome struct {
	hub *fanout.Hub
	// uncaptioned reports a film whose caption list arrived and is empty.
	uncaptioned func() bool
	// paused reports a film standing partway through: phones say so instead (D54).
	paused func() bool
	now    func() time.Time

	mu sync.Mutex
	// playing is the server's last word. Losing the link does not change it: with a
	// film possibly still running, a welcome would hide that its captions stopped.
	playing bool
	quiet   time.Time // when the server last did something that rules the welcome out
	showing bool
}

func newWelcome(hub *fanout.Hub, uncaptioned, paused func() bool) *welcome {
	return &welcome{hub: hub, uncaptioned: uncaptioned, paused: paused, now: time.Now, quiet: time.Now()}
}

func (w *welcome) run(ctx context.Context) {
	tick := time.NewTicker(welcomeTick)
	defer tick.Stop()
	for {
		select {
		case <-ctx.Done():
			w.mu.Lock()
			w.stopLocked()
			w.mu.Unlock()
			return
		case <-tick.C:
			w.step()
		}
	}
}

func (w *welcome) step() {
	none, paused := w.uncaptioned(), w.paused()
	w.mu.Lock()
	defer w.mu.Unlock()
	if paused && !none {
		w.quiet = w.now()
		if w.showing {
			w.stopLocked()
			w.hub.PublishStatus(model.PatronCaptionPaused)
		}
		return
	}
	if !w.showing && (w.playing && !none || w.now().Sub(w.quiet) < welcomeAfter) {
		return
	}
	// Checked every time because a reconnect to the server resets what phones are told.
	first := !w.showing
	w.showing = true
	if w.hub.Status() != model.PatronCaptionActive {
		w.hub.PublishStatus(model.PatronCaptionActive)
	}
	for _, d := range demoCaptions {
		if first || !w.hub.HasLanguage(d.language) {
			w.hub.PublishCue(d.language, true, model.Cue{ResourceID: "welcome", Text: d.cues[0].Text,
				Kind: model.TrackClosedCaption})
		}
	}
}

func (w *welcome) stopLocked() {
	if !w.showing {
		return
	}
	w.showing = false
	for _, d := range demoCaptions {
		w.hub.ClearLanguage(d.language)
	}
	w.hub.PublishStatus(model.PatronCaptionWaiting)
}

// languages is what to offer in place of the film's languages, nil while the
// welcome is not showing.
func (w *welcome) languages() []web.LangOption {
	w.mu.Lock()
	defer w.mu.Unlock()
	if !w.showing {
		return nil
	}
	out := make([]web.LangOption, len(demoCaptions))
	for i, d := range demoCaptions {
		out[i] = web.LangOption{Code: d.language, Label: d.language}
	}
	return out
}

// observe sees each request before the ACSP machine does, so the welcome is off the
// phones before the machine puts a film's captions on them.
func (w *welcome) observe(r acsp.Request) {
	w.mu.Lock()
	defer w.mu.Unlock()
	switch r.Type {
	case acsp.ReqSetRPLLocation:
		w.quiet = w.now()
		w.stopLocked()
	case acsp.ReqSetOutputMode:
		playing := r.OutputEnabled != nil && *r.OutputEnabled
		if playing || w.playing {
			w.quiet = w.now()
		}
		w.playing = playing
		if playing {
			w.stopLocked()
		}
	case acsp.ReqTerminateLease:
		if w.playing {
			w.quiet = w.now()
		}
		w.playing = false
	}
}

// watched passes a link's requests to observe on their way to the machine.
type watched struct {
	acsp.Transport
	observe func(acsp.Request)
}

func (t watched) Recv(ctx context.Context) (acsp.Request, error) {
	r, err := t.Transport.Recv(ctx)
	if err == nil {
		t.observe(r)
	}
	return r, err
}

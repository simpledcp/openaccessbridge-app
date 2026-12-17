package main

import (
	"testing"
	"time"

	"github.com/simpledcp/openaccessbridge/internal/caption/acsp"
	"github.com/simpledcp/openaccessbridge/internal/caption/fanout"
	"github.com/simpledcp/openaccessbridge/internal/model"
)

func TestWelcomeShowsOnlyWhileNothingCaptionedPlays(t *testing.T) {
	hub := fanout.NewHub(fanout.Options{})
	phone, err := hub.Subscribe("en")
	if err != nil {
		t.Fatal(err)
	}
	now, empty, paused := time.Unix(1000, 0), false, false
	w := newWelcome(hub, func() bool { return empty }, func() bool { return paused })
	w.now, w.quiet = func() time.Time { return now }, now
	after := func(d time.Duration) string {
		now = now.Add(d)
		w.step()
		return phone.Peek().Text
	}
	output := func(on bool) { w.observe(acsp.Request{Type: acsp.ReqSetOutputMode, OutputEnabled: acsp.BoolPtr(on)}) }
	const hello = "Welcome to OpenAccessBridge."

	if got := after(5 * time.Second); got != "" {
		t.Fatalf("shown too early: %q", got)
	}
	if got := after(welcomeAfter); got != hello || len(w.languages()) != 2 || phone.Peek().Status != string(model.PatronCaptionActive) {
		t.Fatalf("no server: showing %q, languages %v, status %q", got, w.languages(), phone.Peek().Status)
	}
	// A film starts: the welcome goes at once, and stays away even if the link drops.
	output(true)
	if phone.Peek().Text != "" || hub.HasLanguage("en") || hub.HasLanguage("es-419") || w.languages() != nil {
		t.Fatal("welcome still on the phones after a film started")
	}
	if got := after(time.Hour); got != "" {
		t.Fatalf("shown over a film: %q", got)
	}
	// It stops, and the next film's list arrives within the pause.
	output(false)
	if got := after(welcomeAfter / 2); got != "" {
		t.Fatalf("shown between two films: %q", got)
	}
	w.observe(acsp.Request{Type: acsp.ReqSetRPLLocation})
	if got := after(welcomeAfter / 2); got != "" {
		t.Fatalf("shown over a list that just arrived: %q", got)
	}
	if got := after(welcomeAfter); got != hello {
		t.Fatalf("after the film: showing %q", got)
	}
	// Paused partway, however long. Unloading it starts the wait over.
	output(true)
	output(false)
	paused = true
	if got := after(time.Hour); got != "" {
		t.Fatalf("shown over a paused film: %q", got)
	}
	paused = false
	if got := after(welcomeAfter / 2); got != "" {
		t.Fatalf("shown right after a paused film: %q", got)
	}
	if got := after(welcomeAfter); got != hello {
		t.Fatalf("after the paused film was unloaded: showing %q", got)
	}
	// A film that plays with an empty caption list has no caption track either.
	output(true)
	empty = true
	if got := after(welcomeAfter); got != hello {
		t.Fatalf("film without captions: showing %q", got)
	}
	// A reconnect resets what phones are told; the welcome puts it back.
	hub.PublishStatus(model.PatronCaptionWaiting)
	hub.ClearLanguage("en")
	if got := after(time.Minute); got != hello || phone.Peek().Status != string(model.PatronCaptionActive) {
		t.Errorf("after a reconnect: showing %q, status %q", got, phone.Peek().Status)
	}
}

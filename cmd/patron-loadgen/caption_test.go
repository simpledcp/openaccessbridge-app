package main

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
)

// fakeCaptionServer answers /api/caption/ws according to the requested
// language, so one server covers every outcome a caption client can meet.
func fakeCaptionServer(t *testing.T) *httptest.Server {
	t.Helper()
	var resubscribes atomic.Int64
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mode := r.URL.Query().Get("lang")
		switch mode {
		case "401":
			http.Error(w, `{"error":"no"}`, http.StatusUnauthorized)
			return
		case "403":
			http.Error(w, `{"error":"no"}`, http.StatusForbidden)
			return
		}
		c, err := websocket.Accept(w, r, nil)
		if err != nil {
			return
		}
		defer c.CloseNow()
		ctx := r.Context()
		write := func(s string) { _ = c.Write(ctx, websocket.MessageText, []byte(s)) }
		switch mode {
		case "cap":
			// internal/web/patron.go: upgraded, then refused at the hub's cap.
			_ = c.Close(websocket.StatusTryAgainLater, "caption stream at capacity")
		case "ended":
			write(`{"type":"language","serving":"en","available":["en"]}`)
			write(`{"type":"state","visible":false,"status":"active","language":"en","seq":4,"caption_grade":false,"language_available":true}`)
			write(`{"type":"state","visible":true,"text":"not kept","status":"active","language":"en","seq":5,"caption_grade":false,"language_available":true}`)
			write(`{"type":"state","visible":true,"text":"again","status":"active","language":"en","seq":5,"caption_grade":false,"language_available":true}`)
			write(`{"type":"show_ended"}`)
			_ = c.Close(websocket.StatusNormalClosure, "show ended")
		case "resubscribe":
			// fanout.Hub.Subscribe re-sends the current state on every
			// subscribe. Nothing is published between the two sockets, so the
			// second snapshot carries the seq the client already has.
			write(`{"type":"language","serving":"en","available":["en"]}`)
			write(`{"type":"state","visible":false,"status":"active","language":"en","seq":9,"caption_grade":false,"language_available":true}`)
			if resubscribes.Add(1) == 1 {
				_ = c.Close(websocket.StatusGoingAway, "restart")
				return
			}
			write(`{"type":"show_ended"}`)
			_ = c.Close(websocket.StatusNormalClosure, "show ended")
		}
	}))
	t.Cleanup(ts.Close)
	return ts
}

func captionRunner(t *testing.T, base string, reconnect bool, lang string) *runner {
	t.Helper()
	args := []string{"--target", base, "--webrtc", "0", "--captions", "1", "--langs", lang,
		"--out", t.TempDir() + "/r.json"}
	if !reconnect {
		args = append(args, "--reconnect=false")
	}
	cfg, err := parseConfig(args, io.Discard)
	if err != nil {
		t.Fatal(err)
	}
	r, err := newRunner(cfg, io.Discard)
	if err != nil {
		t.Fatal(err)
	}
	return r
}

func TestCaptionClientOutcomes(t *testing.T) {
	ts := fakeCaptionServer(t)
	for _, c := range []struct {
		lang   string
		bucket string
	}{
		{"401", "http_401"},
		{"403", "http_403"},
		{"cap", "refused_at_cap"},
	} {
		t.Run(c.lang, func(t *testing.T) {
			r := captionRunner(t, ts.URL, false, c.lang)
			var ended atomic.Bool
			ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
			defer cancel()
			r.caps[0].loop(ctx, "", &ended)
			if got := r.cAgg.c[c.bucket]; got != 1 {
				t.Errorf("%s = %d, want 1 (counts %v)", c.bucket, got, r.cAgg.c)
			}
			if r.cAgg.c["subscribed"] != 0 {
				t.Error("a refused client must never count as subscribed")
			}
		})
	}
}

// show_ended is terminal: the patron page stops reconnecting, and so must this.
func TestCaptionShowEndedStopsReconnection(t *testing.T) {
	ts := fakeCaptionServer(t)
	r := captionRunner(t, ts.URL, true, "ended")
	var ended atomic.Bool
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	start := time.Now()
	r.caps[0].loop(ctx, "", &ended)
	if time.Since(start) > 2*time.Second {
		t.Fatal("the client kept going after show_ended")
	}
	a := r.cAgg
	if a.c["attempted"] != 1 || a.c["reconnects"] != 0 {
		t.Errorf("attempted %d reconnects %d, want 1 and 0", a.c["attempted"], a.c["reconnects"])
	}
	if a.c["subscribed"] != 1 || a.c["show_ended"] != 1 || !ended.Load() || !r.showEnded.Load() {
		t.Errorf("subscribed %d show_ended %d ended %v", a.c["subscribed"], a.c["show_ended"], ended.Load())
	}
	// The first state is the subscribe snapshot; the repeated seq 5 is a duplicate.
	if a.c["snapshot_on_subscribe"] != 1 || a.c["seq_duplicates"] != 1 {
		t.Errorf("snapshot %d duplicates %d, want 1 and 1", a.c["snapshot_on_subscribe"], a.c["seq_duplicates"])
	}
	if a.byType["state"] != 3 || a.byType["language"] != 1 || a.byType["show_ended"] != 1 {
		t.Errorf("by type = %v", a.byType)
	}
	if r.subscribed.Load() != 0 {
		t.Error("the subscribed gauge must return to zero when the socket goes")
	}
}

// At the cap a browser's socket "opened", so patron.js retries about once a
// second; the tool does the same and counts the retries apart.
func TestCaptionRetriesAtCapLikeThePatronPage(t *testing.T) {
	ts := fakeCaptionServer(t)
	r := captionRunner(t, ts.URL, true, "cap")
	var ended atomic.Bool
	ctx, cancel := context.WithTimeout(context.Background(), 2500*time.Millisecond)
	defer cancel()
	r.caps[0].loop(ctx, "", &ended)
	a := r.cAgg
	if a.c["refused_at_cap"] < 2 || a.c["retries_at_cap"] != a.c["refused_at_cap"]-1 {
		t.Errorf("refused %d retries %d: want at least two refusals, all but the first counted as retries",
			a.c["refused_at_cap"], a.c["retries_at_cap"])
	}
	if a.c["reconnects"] != a.c["attempted"]-1 {
		t.Errorf("reconnects %d attempted %d", a.c["reconnects"], a.c["attempted"])
	}
}

// The snapshot a reconnect brings is the hub's design, not a re-sent state:
// it is counted once, as a snapshot, never also as a duplicate.
func TestCaptionResubscribeSnapshotIsNotADuplicate(t *testing.T) {
	ts := fakeCaptionServer(t)
	r := captionRunner(t, ts.URL, true, "resubscribe")
	var ended atomic.Bool
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	r.caps[0].loop(ctx, "", &ended)
	a := r.cAgg
	if a.c["subscribed"] != 2 || a.c["reconnects"] != 1 {
		t.Fatalf("subscribed %d reconnects %d, want 2 and 1", a.c["subscribed"], a.c["reconnects"])
	}
	if a.c["snapshot_on_subscribe"] != 2 || a.c["seq_duplicates"] != 0 {
		t.Errorf("snapshot %d duplicates %d, want 2 and 0", a.c["snapshot_on_subscribe"], a.c["seq_duplicates"])
	}
}

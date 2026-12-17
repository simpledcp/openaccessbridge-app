package web

import (
	"net"
	"net/http"
	"sync"
	"time"
)

// Wrong passwords allowed from one address before it has to wait. With the admin
// pages on a network, guessing is possible, and each guess also costs the
// appliance a deliberately slow hash during a show.
const (
	maxWrongPasswords = 10
	wrongPasswordWait = time.Minute
	// maxChecksAtOnce bounds a burst of parallel guesses, which would otherwise
	// all be under way before the first one counted. A dashboard makes about six
	// requests together.
	maxChecksAtOnce = 20
)

// signInLimiter counts wrong passwords per client address. It is per address so
// that a guesser on the staff network cannot lock out the person at the box.
type signInLimiter struct {
	mu    sync.Mutex
	wrong map[string]*wrongPasswords
	now   func() time.Time
}

type wrongPasswords struct {
	count    int
	checking int
	last     time.Time
}

func newSignInLimiter() *signInLimiter {
	return &signInLimiter{wrong: map[string]*wrongPasswords{}, now: time.Now}
}

func clientAddr(r *http.Request) string {
	if h, _, err := net.SplitHostPort(r.RemoteAddr); err == nil {
		return h
	}
	return r.RemoteAddr
}

// begin reports whether this address may have a password checked now. Every
// begin that returns true needs an end.
func (l *signInLimiter) begin(r *http.Request) bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	for addr, w := range l.wrong {
		if w.checking == 0 && l.now().Sub(w.last) >= wrongPasswordWait {
			delete(l.wrong, addr)
		}
	}
	w := l.wrong[clientAddr(r)]
	if w == nil {
		w = &wrongPasswords{last: l.now()}
		l.wrong[clientAddr(r)] = w
	}
	if w.count >= maxWrongPasswords || w.checking >= maxChecksAtOnce {
		return false
	}
	w.checking++
	return true
}

func (l *signInLimiter) end(r *http.Request, correct bool) {
	l.mu.Lock()
	defer l.mu.Unlock()
	w := l.wrong[clientAddr(r)]
	w.checking--
	if correct {
		w.count = 0
		return
	}
	w.count++
	w.last = l.now()
}

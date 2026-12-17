package acsp

import (
	"bufio"
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"strconv"
	"sync"
	"sync/atomic"
	"time"
)

// The ACSP wire format, as recorded on 2026-12-17 between a Christie server and a
// USL caption encoder (BLOCKERS.md B1 has the table).
//
// A message is a 16-byte key, a BER length and a body. Key byte 12 is the message
// number: even for the server's request, the next odd number for our reply. Every
// integer is big-endian and every body starts with the request id. The server
// speaks first, and hangs up when a reply takes longer than about 3 seconds.
var wireKey = [16]byte{0x06, 0x0e, 0x2b, 0x34, 0x02, 0x05, 0x01, 0x01, 0x02, 0x07, 0x02, 0x02}

const (
	wireKindByte = 12

	wireAnnounce       = 0x00
	wireGetNewLease    = 0x02
	wireGetStatus      = 0x04
	wireSetRPLLocation = 0x06
	wireSetOutputMode  = 0x08
	wireUpdateTimeline = 0x0a
	wireTerminateLease = 0x0c

	statusOK         = 0x00
	statusFailed     = 0x01
	statusTerminated = 0x04 // what the recorded device answered to Terminate Lease
	statusProcessing = 0x0a

	// maxWireBody is far above any message seen (the longest is a URL).
	maxWireBody = 64 << 10

	// DefaultIdleTimeout is how long the server may be silent before the link is
	// taken for dead. It polls every 30 to 60 s. A server that restarts can leave
	// the connection looking open for good: that happened during the recording.
	DefaultIdleTimeout = 150 * time.Second
	defaultDialTimeout = 5 * time.Second
	writeTimeout       = 3 * time.Second
)

// TCPConnector dials the cinema server (Variant A) and speaks ACSP over TCP.
type TCPConnector struct {
	// DeviceName is how this appliance introduces itself to the server.
	DeviceName  string
	IdleTimeout time.Duration
}

// Connect implements Connector.
func (c TCPConnector) Connect(ctx context.Context, addr string) (Transport, error) {
	d := net.Dialer{Timeout: defaultDialTimeout}
	conn, err := d.DialContext(ctx, "tcp", addr)
	if err != nil {
		return nil, err
	}
	idle := c.IdleTimeout
	if idle <= 0 {
		idle = DefaultIdleTimeout
	}
	name := c.DeviceName
	if name == "" {
		name = "OpenAccessBridge"
	}
	t := &tcpTransport{conn: conn, name: name, idle: idle,
		in: make(chan Request, 16), done: make(chan struct{})}
	go t.read()
	return t, nil
}

// tcpTransport answers each request as soon as it is read and then hands it to the
// Machine. The answer cannot wait for the Machine: Set RPL Location makes it
// download the captions, which may take longer than the server's 3 seconds.
type tcpTransport struct {
	conn net.Conn
	name string
	idle time.Duration
	in   chan Request
	done chan struct{}
	once sync.Once

	rplLoaded atomic.Bool
	// output is the last Set Output Mode. The protocol has no play state of its
	// own: the server turns output on when a captioned film plays.
	output bool
}

func (t *tcpTransport) Recv(ctx context.Context) (Request, error) {
	select {
	case r, ok := <-t.in:
		if !ok {
			return Request{}, ErrTransportClosed
		}
		return r, nil
	case <-ctx.Done():
		return Request{}, ctx.Err()
	}
}

// Send takes the Machine's result. The server already has its answer, so only
// whether the captions loaded is kept, for the replies that follow.
func (t *tcpTransport) Send(_ context.Context, r Response) error {
	switch r.Type {
	case ReqSetRPLLocation:
		t.rplLoaded.Store(r.OK)
	case ReqTerminateLease:
		t.rplLoaded.Store(false)
	}
	return nil
}

func (t *tcpTransport) Close() error {
	t.once.Do(func() { close(t.done) })
	return t.conn.Close()
}

func (t *tcpTransport) read() {
	defer close(t.in)
	defer t.conn.Close()
	br := bufio.NewReader(t.conn)
	for {
		_ = t.conn.SetReadDeadline(time.Now().Add(t.idle))
		kind, body, err := readMessage(br)
		if err != nil {
			return
		}
		req, reply, known, err := t.decode(kind, body)
		if err != nil {
			return
		}
		_ = t.conn.SetWriteDeadline(time.Now().Add(writeTimeout))
		if _, err := t.conn.Write(encodeMessage(kind+1, reply)); err != nil {
			return
		}
		if !known {
			continue
		}
		select {
		case t.in <- req:
		case <-t.done:
			return
		}
	}
}

// decode turns one request body into a Request and the body of its reply.
func (t *tcpTransport) decode(kind byte, body []byte) (req Request, reply []byte, known bool, err error) {
	short := func() (Request, []byte, bool, error) {
		return Request{}, nil, false, fmt.Errorf("acsp: message %02x has only %d bytes", kind, len(body))
	}
	if len(body) < 4 {
		return short()
	}
	id, rest := body[:4], body[4:]
	req.Received = time.Now()
	answer := func(status byte, text string) []byte {
		return appendText(append(append([]byte(nil), id...), status), text)
	}
	switch kind {
	case wireAnnounce:
		if len(rest) < 8 {
			return short()
		}
		req.Type = ReqAnnounce
		req.ServerID = cString(rest[8:])
		reply = append(append([]byte(nil), id...), rest[:8]...) // the server's own clock, echoed
		reply = append(appendText(reply, t.name+"\x00"), statusOK)
		reply = appendText(reply, "Announce request accepted")
	case wireGetNewLease:
		if len(rest) < 4 {
			return short()
		}
		req.Type = ReqGetNewLease
		req.LeaseMS = int64(binary.BigEndian.Uint32(rest)) * 1000
		reply = answer(statusOK, "Lease request accepted")
	case wireGetStatus:
		req.Type = ReqStatus
		text := "Waiting for RPL"
		if t.rplLoaded.Load() {
			text = "Captions ready"
		}
		reply = answer(statusOK, text)
	case wireSetRPLLocation:
		if len(rest) < 4 {
			return short()
		}
		req.Type = ReqSetRPLLocation
		req.PlayoutID = playoutID(rest)
		req.RPLLocation = cString(rest[4:])
		t.rplLoaded.Store(false)
		reply = answer(statusProcessing, "Received RPL")
	case wireSetOutputMode:
		if len(rest) < 1 {
			return short()
		}
		req.Type = ReqSetOutputMode
		req.OutputIsTransport = true
		t.output = rest[0] != 0
		req.OutputEnabled = BoolPtr(t.output)
		text := "Output mode disabled"
		if t.output {
			text = "Output mode enabled"
		}
		reply = answer(statusOK, text)
	case wireUpdateTimeline:
		if len(rest) < 28 {
			return short()
		}
		req.Type = ReqUpdateTimeline
		req.OutputIsTransport = true
		req.PlayoutID = playoutID(rest)
		req.TimelineMS, err = unitsMS(rest[4:28])
		if err != nil {
			return Request{}, nil, false, err
		}
		if t.output {
			req.PlayState = PlayPlaying
		}
		if t.rplLoaded.Load() {
			reply = answer(statusOK, "Captions ready")
		} else {
			reply = answer(statusProcessing, "Processing")
		}
	case wireTerminateLease:
		req.Type = ReqTerminateLease
		t.output = false
		reply = answer(statusTerminated, "Lease terminated")
	default:
		return Request{}, answer(statusFailed, "Request not supported"), false, nil
	}
	return req, reply, true, nil
}

// unitsMS reads a position in frames followed by the edit rate as a fraction.
func unitsMS(b []byte) (int64, error) {
	pos := int64(binary.BigEndian.Uint64(b))
	num := int64(binary.BigEndian.Uint64(b[8:]))
	den := int64(binary.BigEndian.Uint64(b[16:]))
	if pos < 0 || num <= 0 || den <= 0 {
		return 0, errors.New("acsp: unusable timeline position or rate")
	}
	return int64(float64(pos)*1000*float64(den)/float64(num) + 0.5), nil
}

func playoutID(b []byte) string {
	return strconv.FormatUint(uint64(binary.BigEndian.Uint32(b)), 10)
}

func cString(b []byte) string {
	if i := bytes.IndexByte(b, 0); i >= 0 {
		b = b[:i]
	}
	return string(b)
}

func appendLength(b []byte, n int) []byte {
	return append(b, 0x83, byte(n>>16), byte(n>>8), byte(n))
}

func appendText(b []byte, s string) []byte { return append(appendLength(b, len(s)), s...) }

func encodeMessage(kind byte, body []byte) []byte {
	key := wireKey
	key[wireKindByte] = kind
	return append(appendLength(append([]byte(nil), key[:]...), len(body)), body...)
}

func readMessage(r io.Reader) (kind byte, body []byte, err error) {
	var h [17]byte // key and first length byte
	if _, err = io.ReadFull(r, h[:]); err != nil {
		return 0, nil, err
	}
	kind = h[wireKindByte]
	key := wireKey
	key[wireKindByte] = kind
	if !bytes.Equal(h[:16], key[:]) {
		return 0, nil, errors.New("acsp: not an ACSP message")
	}
	n := int(h[16])
	if n >= 0x80 {
		size := n & 0x7f
		if size < 1 || size > 4 {
			return 0, nil, errors.New("acsp: unusable message length")
		}
		var lb [4]byte
		if _, err = io.ReadFull(r, lb[4-size:]); err != nil {
			return 0, nil, err
		}
		n = int(binary.BigEndian.Uint32(lb[:]))
	}
	if n > maxWireBody {
		return 0, nil, errors.New("acsp: message too long")
	}
	body = make([]byte, n)
	_, err = io.ReadFull(r, body)
	return kind, body, err
}

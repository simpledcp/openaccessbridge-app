package main

import (
	"context"
	"encoding/binary"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/simpledcp/openaccessbridge/internal/model"
)

const linkCaptions = `<SubtitleReel xmlns="http://www.smpte-ra.org/schemas/428-7/2014/DCST"><Id>urn:uuid:1</Id><Language>en</Language><EditRate>24 1</EditRate><TimeCodeRate>24</TimeCodeRate>
<SubtitleList><Font><Subtitle SpotNumber="1" TimeIn="00:00:01:00" TimeOut="00:05:00:00"><Text>%s</Text></Subtitle></Font></SubtitleList></SubtitleReel>`

// fakeServer plays the cinema server's side of the recorded exchange.
type fakeServer struct {
	t    *testing.T
	conn net.Conn
	id   uint32
}

func (f *fakeServer) ask(kind byte, body ...[]byte) {
	f.t.Helper()
	f.id++
	b := binary.BigEndian.AppendUint32(nil, f.id)
	for _, x := range body {
		b = append(b, x...)
	}
	msg := append([]byte{0x06, 0x0e, 0x2b, 0x34, 2, 5, 1, 1, 2, 7, 2, 2, kind, 0, 0, 0, 0x83, 0, byte(len(b) >> 8), byte(len(b))}, b...)
	_ = f.conn.SetDeadline(time.Now().Add(5 * time.Second))
	if _, err := f.conn.Write(msg); err != nil {
		f.t.Fatal(err)
	}
	head := make([]byte, 20)
	if _, err := io.ReadFull(f.conn, head); err != nil {
		f.t.Fatalf("no reply to %02x: %v", kind, err)
	}
	rest := make([]byte, binary.BigEndian.Uint32(head[16:])&0xffffff)
	if _, err := io.ReadFull(f.conn, rest); err != nil || head[12] != kind+1 || binary.BigEndian.Uint32(rest) != f.id {
		f.t.Fatalf("reply to %02x: % x % x, %v", kind, head, rest, err)
	}
}

func be32(n uint32) []byte { return binary.BigEndian.AppendUint32(nil, n) }

func (f *fakeServer) play(playout uint32, list string, frame uint64) {
	f.t.Helper()
	f.ask(0x06, be32(playout), []byte(list+"\x00"))
	pos := binary.BigEndian.AppendUint64(be32(playout), frame)
	pos = binary.BigEndian.AppendUint64(pos, 24)
	pos = append(binary.BigEndian.AppendUint64(pos, 1), 0, 0, 0, 0)
	f.ask(0x08, []byte{1})
	f.ask(0x0a, pos)
}

func TestCaptionLinkFollowsTheSavedServer(t *testing.T) {
	sup := newSupervisor(t, testStore(t, model.AuditoriumProfile{}), t.TempDir())
	var web *httptest.Server
	web = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		film := strings.TrimSuffix(strings.TrimPrefix(r.URL.Path, "/"), ".list")
		if film != strings.TrimPrefix(r.URL.Path, "/") {
			fmt.Fprintf(w, `<r:ResourcePresentationList xmlns:r="x" PlayoutID="%s"><r:ReelResources EditRate="24 1" TimelineOffset="0"><r:ReelResource Id="urn:uuid:%s" ResourceType="ClosedCaption" Language="en" EntryPoint="0" Duration="7200" IntrinsicDuration="7200"><r:ResourceFile>%s/%s</r:ResourceFile></r:ReelResource></r:ReelResources></r:ResourcePresentationList>`, film, film, web.URL, film)
			return
		}
		fmt.Fprintf(w, linkCaptions, "film "+film)
	}))
	defer web.Close()
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()

	ctx, cancel := context.WithCancel(context.Background())
	demoRunning := make(chan bool, 2)
	ended := make(chan struct{})
	go func() {
		defer close(ended)
		sup.runCaptionLink(ctx, func(ctx context.Context) { demoRunning <- true; <-ctx.Done(); demoRunning <- false })
	}()
	defer func() { cancel(); <-ended }()
	if !<-demoRunning {
		t.Fatal("demo did not start without a server")
	}

	port, _ := strconv.Atoi(strings.Split(l.Addr().String(), ":")[1])
	if err := sup.store.PutAuditoriumProfile(model.AuditoriumProfile{AuditoriumID: "a", CinemaServerIP: "127.0.0.1", ACSPPort: port,
		ACSPInitiation: model.ACSInitiated}); err != nil {
		t.Fatal(err)
	}
	conn, err := l.Accept()
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	if <-demoRunning {
		t.Fatal("demo still running beside the real server")
	}
	srv := &fakeServer{t: t, conn: conn}
	srv.ask(0x00, make([]byte, 8), []byte("Test DCS"))
	srv.ask(0x02, be32(3600))

	phone, err := sup.hub.Subscribe("en")
	if err != nil {
		t.Fatal(err)
	}
	showing := func() string { return phone.Peek().Text }
	waitFor := func(want string) {
		t.Helper()
		deadline := time.Now().Add(3 * time.Second)
		for showing() != want {
			if time.Now().After(deadline) {
				t.Fatalf("showing %q, want %q", showing(), want)
			}
			time.Sleep(10 * time.Millisecond)
		}
	}
	srv.play(2, web.URL+"/2.list", 240)
	waitFor("film 2")
	// The next film restarts its own clock and is told apart by its playout id.
	srv.play(3, web.URL+"/3.list", 240)
	waitFor("film 3")
	srv.ask(0x08, []byte{0})
	waitFor("")
}

func TestCaptionDownloadsOnlyFromTheServer(t *testing.T) {
	sup := newSupervisor(t, testStore(t, model.AuditoriumProfile{}), t.TempDir())
	web := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) { t.Error("another machine was contacted") }))
	defer web.Close()
	for _, host := range []*string{nil, new(string)} {
		if host != nil {
			*host = "192.0.2.5"
		}
		sup.captionHost.Store(host)
		if _, err := sup.res.Resolve(context.Background(), web.URL+"/x"); err == nil {
			t.Error("download from another machine was allowed")
		}
	}
}

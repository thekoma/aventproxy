package rtsp

import (
	"context"
	"errors"
	"net"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"avent-webrtc-bridge/pkg/lan"

	"github.com/pion/rtp"
)

// fakeLANTalk is a talk on a session; the test reads what it was given.
type fakeLANTalk struct {
	mu     sync.Mutex
	pcm    []byte
	closed atomic.Bool
	done   chan struct{}
	once   sync.Once
	err    error
}

func newFakeLANTalk() *fakeLANTalk { return &fakeLANTalk{done: make(chan struct{})} }

func (f *fakeLANTalk) Write(pcm []byte) {
	f.mu.Lock()
	f.pcm = append(f.pcm, pcm...)
	f.mu.Unlock()
}

func (f *fakeLANTalk) Close() error {
	f.closed.Store(true)
	f.once.Do(func() { close(f.done) })
	return nil
}

func (f *fakeLANTalk) Done() <-chan struct{} { return f.done }
func (f *fakeLANTalk) Err() error            { return f.err }

func (f *fakeLANTalk) bytes() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return len(f.pcm)
}

// end ends the talk by itself, as a session that closed does.
func (f *fakeLANTalk) end(err error) {
	f.err = err
	f.once.Do(func() { close(f.done) })
}

// fakeTalkClient is a session's talk side.
type fakeTalkClient struct {
	ready    error
	startErr error
	talk     *fakeLANTalk
	starts   atomic.Int32
}

func (f *fakeTalkClient) TalkReady() error { return f.ready }

func (f *fakeTalkClient) StartTalk(context.Context) (lanTalk, error) {
	f.starts.Add(1)
	if f.startErr != nil {
		return nil, f.startErr
	}
	return f.talk, nil
}

// talkingLAN is a stream's LAN source with a talk side.
type talkingLAN struct {
	fakeLAN
	client *fakeTalkClient
}

func (f *talkingLAN) talkClient() lanTalkClient {
	if f.client == nil {
		return nil
	}
	return f.client
}

// onDemandStream is a stream with talk on demand, LANTalk as given, running
// on src (nil: on webrtc).
func onDemandStream(t *testing.T, lanTalk bool, src lanStreamer) *CameraStream {
	t.Helper()
	server, _ := newTestCameraStream(t)
	server.Talkback = true
	server.TalkbackMode = TalkbackOnDemand
	server.LANTalk = lanTalk
	cs, _ := newLANStream(t, server, "hd")
	cs.lan = src
	return cs
}

// openKind opens a talk session and says which kind it is, cleaning up a
// webrtc one.
func openKind(t *testing.T, cs *CameraStream, onError func(error)) (talkSession, string) {
	t.Helper()
	s, err := cs.openTalkSession(onError)
	if err != nil {
		t.Fatal(err)
	}
	switch b := s.(type) {
	case *lanTalkSession:
		return s, "lan"
	case talkBridge:
		b.cancel() // never started
		return s, "webrtc"
	}
	t.Fatalf("talk session %T", s)
	return nil, ""
}

func TestTalkUsesTheStreamsSessionWhenItCan(t *testing.T) {
	ready := func() *talkingLAN {
		return &talkingLAN{client: &fakeTalkClient{talk: newFakeLANTalk()}}
	}
	for _, tc := range []struct {
		name    string
		lanTalk bool
		src     func() lanStreamer
		want    string
	}{
		{"switch on, session ready", true, func() lanStreamer { return ready() }, "lan"},
		{"switch off", false, func() lanStreamer { return ready() }, "webrtc"},
		{"stream on webrtc", true, func() lanStreamer { return nil }, "webrtc"},
		{"session cannot talk yet", true, func() lanStreamer {
			src := ready()
			src.client.ready = lan.ErrTalkNotReady
			return src
		}, "webrtc"},
		{"session not streaming", true, func() lanStreamer { return &talkingLAN{} }, "webrtc"},
		{"source without a talk side", true, func() lanStreamer { return &fakeLAN{} }, "webrtc"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			cs := onDemandStream(t, tc.lanTalk, tc.src())
			if _, kind := openKind(t, cs, func(error) {}); kind != tc.want {
				t.Errorf("talk on %s, want %s", kind, tc.want)
			}
		})
	}
}

// A talk on the session takes the clients' G.711 as 16 kHz PCM and closes
// the session's talk when it stops.
func TestTalkOnTheSessionCarriesTheAudio(t *testing.T) {
	src := &talkingLAN{client: &fakeTalkClient{talk: newFakeLANTalk()}}
	cs := onDemandStream(t, true, src)
	s, kind := openKind(t, cs, func(error) {})
	if kind != "lan" {
		t.Fatalf("talk on %s", kind)
	}
	if s.BackchannelReady() {
		t.Error("ready before Start")
	}
	if err := s.Start(); err != nil {
		t.Fatal(err)
	}
	if !s.BackchannelReady() {
		t.Error("not ready after Start")
	}
	s.ForwardBackchannelAudioPacket(&rtp.Packet{Header: rtp.Header{PayloadType: 0, SSRC: 1}, Payload: make([]byte, 160)})
	s.ForwardBackchannelAudioPacket(&rtp.Packet{Header: rtp.Header{PayloadType: 96, SSRC: 1}, Payload: make([]byte, 160)})
	// 160 μ-law samples at 8 kHz are 320 samples at 16 kHz, 640 bytes; the
	// packet that is not G.711 is dropped.
	if n := src.client.talk.bytes(); n != 640 {
		t.Errorf("the talk got %d bytes, want 640", n)
	}
	s.Stop()
	if !src.client.talk.closed.Load() {
		t.Error("Stop did not close the session's talk")
	}
}

// A talk that failed on the session sends the next talks to webrtc until the
// stream has a new session.
func TestTalkFailedOnTheSessionFallsBackToWebRTC(t *testing.T) {
	src := &talkingLAN{client: &fakeTalkClient{startErr: lan.ErrTalkNoReply}}
	cs := onDemandStream(t, true, src)
	s, kind := openKind(t, cs, func(error) {})
	if kind != "lan" {
		t.Fatalf("first talk on %s", kind)
	}
	if err := s.Start(); !errors.Is(err, lan.ErrTalkNoReply) {
		t.Fatalf("Start = %v", err)
	}
	s.Stop()
	if _, kind := openKind(t, cs, func(error) {}); kind != "webrtc" {
		t.Errorf("after a failed talk, the next one went to %s", kind)
	}
	cs.mutex.Lock()
	cs.lan = &talkingLAN{client: &fakeTalkClient{talk: newFakeLANTalk()}}
	cs.mutex.Unlock()
	if _, kind := openKind(t, cs, func(error) {}); kind != "lan" {
		t.Errorf("a new session was skipped: talk on %s", kind)
	}
}

// When the session ends under a talk, the talker hears of it; a Stop is not
// reported.
func TestTalkOnTheSessionReportsTheSessionsEnd(t *testing.T) {
	src := &talkingLAN{client: &fakeTalkClient{talk: newFakeLANTalk()}}
	cs := onDemandStream(t, true, src)
	errs := make(chan error, 2)
	s, _ := openKind(t, cs, func(err error) { errs <- err })
	if err := s.Start(); err != nil {
		t.Fatal(err)
	}
	src.client.talk.end(net.ErrClosed)
	select {
	case err := <-errs:
		if !errors.Is(err, net.ErrClosed) {
			t.Errorf("onError(%v)", err)
		}
	case <-time.After(time.Second):
		t.Fatal("the session's end was not reported")
	}
	s.Stop()

	quiet := &talkingLAN{client: &fakeTalkClient{talk: newFakeLANTalk()}}
	cs = onDemandStream(t, true, quiet)
	s, _ = openKind(t, cs, func(err error) { errs <- err })
	if err := s.Start(); err != nil {
		t.Fatal(err)
	}
	s.Stop()
	select {
	case err := <-errs:
		t.Errorf("Stop reported %v", err)
	case <-time.After(50 * time.Millisecond):
	}
}

// fakeTalkingClient is a LAN client with a talk side.
type fakeTalkingClient struct {
	*fakeLANClient
	fakeTalkClient
}

// A LAN source offers its session's talk only while it streams.
func TestLANSourceOffersTheTalkWhileStreaming(t *testing.T) {
	fake := &fakeLANClient{start: func(f *fakeLANClient) error {
		go f.cfg.OnVideo(testIDR)
		return nil
	}}
	src, pkts := newTestLANSource(t, fake)
	newClient := src.newClient
	src.newClient = func(cfg lan.ClientConfig) lanClient {
		return &fakeTalkingClient{fakeLANClient: newClient(cfg).(*fakeLANClient)}
	}
	if src.talkClient() != nil {
		t.Error("talk offered before Start")
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	if err := src.Start(ctx); err != nil {
		t.Fatal(err)
	}
	nextPacket(t, pkts)
	if src.talkClient() == nil {
		t.Error("no talk while streaming")
	}
	src.Stop()
	if src.talkClient() != nil {
		t.Error("talk offered after Stop")
	}
	// The real client gets the adapter.
	adapted := &LANSource{client: lan.NewClient(lan.ClientConfig{}), running: true}
	if _, ok := adapted.talkClient().(lanClientTalk); !ok {
		t.Error("lan.Client not adapted")
	}
}

package rtsp

import (
	"context"
	"errors"
	"fmt"
	"testing"
	"time"

	"avent-webrtc-bridge/pkg/storage"
	"avent-webrtc-bridge/pkg/tuya"
)

// newNoCloudServer is newLANServer with the cloud fallback none, and imm on,
// so a stream that reached for imm would show it.
func newNoCloudServer() *RTSPServer {
	s := newLANServer()
	s.CloudFallback = CloudFallbackNone
	s.CloudTransport = CloudTransportIMM
	return s
}

func TestNoCloudFailedLANStartClosesClients(t *testing.T) {
	server := newNoCloudServer()
	cs, clientConn := newLANStream(t, server, "hd")
	a := fakeIMMAttempts(t, cs, func(context.Context) error {
		return fmt.Errorf("%w: %w", errNoFirstFrame, context.DeadlineExceeded)
	}, nil)

	begin(cs)

	expectClosed(t, clientConn)
	if n, m := a.cloudStarted.Load(), a.immBuilt.Load(); n != 0 || m != 0 {
		t.Fatalf("cloud started %d times, imm built %d times; want neither", n, m)
	}
	if active, connecting, lan := streamState(cs); active || connecting || lan != nil {
		t.Fatalf("active=%v connecting=%v lan=%v after a failed start", active, connecting, lan)
	}
	if !a.lan.isStopped() {
		t.Fatal("a failed LAN source must be stopped")
	}
	if server.lanCoolingDown("testdev") {
		t.Fatal("with no cloud to wait on, a failed start must not start a cool-down")
	}
}

func TestNoCloudLANDeathClosesClients(t *testing.T) {
	server := newNoCloudServer()
	cs, clientConn := newLANStream(t, server, "hd")
	a := fakeIMMAttempts(t, cs, nil, nil)
	begin(cs)
	if active, _, lan := streamState(cs); !active || lan != a.lan {
		t.Fatalf("active=%v lan=%v, want an active LAN stream", active, lan)
	}

	a.lan.die(errors.New("lan: Test Cam stopped streaming: EOF"))

	expectClosed(t, clientConn)
	if active, connecting, lan := streamState(cs); active || connecting || lan != nil {
		t.Fatalf("active=%v connecting=%v lan=%v after the LAN died", active, connecting, lan)
	}
	if n, m := a.cloudStarted.Load(), a.immBuilt.Load(); n != 0 || m != 0 {
		t.Fatalf("cloud started %d times, imm built %d times; want neither", n, m)
	}
	if server.lanCoolingDown("testdev") {
		t.Fatal("with no cloud to wait on, a LAN death must not start a cool-down")
	}
}

// A cool-down keeps a stream off the LAN only to give the cloud its turn;
// with no cloud, the stream still tries the LAN.
func TestNoCloudIgnoresTheCooldown(t *testing.T) {
	server := newNoCloudServer()
	server.startLANCooldown("testdev")
	cs, _ := newLANStream(t, server, "hd")
	a := fakeIMMAttempts(t, cs, nil, nil)

	begin(cs)

	if n := a.lanBuilt.Load(); n != 1 {
		t.Fatalf("LAN built %d times during a cool-down, want once", n)
	}
	if active, _, lan := streamState(cs); !active || lan != a.lan {
		t.Fatalf("active=%v lan=%v, want an active LAN stream", active, lan)
	}
	if a.cloudStarted.Load() != 0 {
		t.Fatal("the cloud started")
	}
}

// Over a real RTSP connection: a camera that can stream over the LAN is
// served on its one path, and a request with no LAN way (the SD stream, a
// camera without LAN credentials) answers 404 at once, without a cloud attempt.
func TestNoCloudServesTheLANOnly(t *testing.T) {
	h := newStallHarness(t, func(ctx context.Context, cs *CameraStream) error {
		t.Error("the cloud fallback none started a cloud attempt")
		return errors.New("no cloud")
	})
	h.server.CloudFallback = CloudFallbackNone
	h.server.LanStreaming = true
	h.server.LANTargets = map[string]LANTarget{"cam1": {LocalKey: "lk", Password: "pw", IP: "192.0.2.10", Protocol: "3.5"}}
	lan := &fakeLAN{}
	created := h.server.newStream
	h.server.newStream = func(cs *CameraStream) {
		created(cs)
		cs.lanFactory = func(*RTPForwarder) lanStreamer { return lan }
	}

	c := dialRTSP(t, h.port, "/cam1")
	c.play(2 * time.Second)
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		if cs := h.stream("cam1"); cs != nil {
			if active, _, l := streamState(cs); active && l == lan {
				break
			}
		}
		time.Sleep(10 * time.Millisecond)
	}
	if cs := h.stream("cam1"); cs == nil {
		t.Fatal("/cam1 has no stream")
	} else if active, _, l := streamState(cs); !active || l != lan {
		t.Fatalf("/cam1: active=%v lan=%v, want streaming over the LAN", active, l)
	}

	for _, path := range []string{"/cam1/sd", "/cam2"} {
		if code := dialRTSP(t, h.port, path).describe(2 * time.Second); code != 404 {
			t.Errorf("DESCRIBE %s = %d, want 404", path, code)
		}
	}
	if n := h.streamsCreated("cam2"); n != 0 {
		t.Errorf("/cam2 made %d streams, want none", n)
	}
}

func TestNoCloudMakesNoMQTTManager(t *testing.T) {
	t.Chdir(t.TempDir())
	sm, err := storage.NewStorageManager()
	if err != nil {
		t.Fatal(err)
	}
	for fallback, want := range map[string]bool{
		CloudFallbackWebRTC:    true,
		CloudFallbackWebRTCLAN: true,
		CloudFallbackNone:      false,
	} {
		s := NewRTSPServer(freePort(t), sm)
		s.BindAddress = "127.0.0.1"
		s.MobileClient = &tuya.MobileSDKClient{}
		s.CloudFallback = fallback
		if err := s.Start(); err != nil {
			t.Fatal(err)
		}
		made := s.mqttManager != nil
		_ = s.Stop()
		if made != want {
			t.Errorf("cloud fallback %q: MQTT manager made %v, want %v", fallback, made, want)
		}
	}
}

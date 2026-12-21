package rtsp

import (
	"net"
	"testing"
	"time"

	"github.com/pion/rtp"
)

// countingRequester counts the keyframe requests a forwarder makes; they run
// on goroutines of their own, so each one is a value on the channel.
func countingRequester(rf *RTPForwarder) <-chan struct{} {
	asked := make(chan struct{}, 16)
	rf.SetKeyframeRequester(func() { asked <- struct{}{} })
	return asked
}

// requests waits briefly for the requests made so far and returns how many.
func requests(asked <-chan struct{}) int {
	n := 0
	deadline := time.After(100 * time.Millisecond)
	for {
		select {
		case <-asked:
			n++
		case <-deadline:
			return n
		}
	}
}

var (
	nonIDR = &rtp.Packet{Payload: []byte{0x41, 0x9a}}
	idr    = &rtp.Packet{Payload: []byte{0x65, 0x88}}
)

// A client joining a stream that already runs has the camera asked for a
// keyframe, so its decoder need not wait for the camera's next one.
func TestPlayingClientAsksForKeyframe(t *testing.T) {
	server, client := net.Pipe()
	defer server.Close()
	defer client.Close()
	rf := NewRTPForwarder()
	asked := countingRequester(rf)

	if err := rf.AddTCPClient("s1", server, 0, 2, 4); err != nil {
		t.Fatal(err)
	}
	if got := requests(asked); got != 1 {
		t.Fatalf("%d keyframe requests for a client that started playing, want 1", got)
	}
}

// A UDP client is registered at SETUP but plays only from PLAY: the request
// waits for PLAY, and a repeated PLAY asks nothing more.
func TestUDPClientAsksAtPlay(t *testing.T) {
	rf := NewRTPForwarder()
	asked := countingRequester(rf)
	rf.mutex.Lock()
	rf.clients["u1"] = &RTPClient{sessionID: "u1", transportMode: TransportUDP}
	rf.mutex.Unlock()

	if got := requests(asked); got != 0 {
		t.Fatalf("%d keyframe requests before PLAY, want 0", got)
	}
	rf.Play("u1")
	rf.Play("u1")
	if got := requests(asked); got != 1 {
		t.Fatalf("%d keyframe requests for one PLAY and its repeat, want 1", got)
	}
}

// Clients that join together (a still image and a stream, opened by Home
// Assistant within milliseconds) share one request.
func TestClientsJoiningTogetherShareARequest(t *testing.T) {
	rf := NewRTPForwarder()
	asked := countingRequester(rf)
	now := time.Now()

	rf.mutex.Lock()
	rf.clientStartedLocked(&RTPClient{sessionID: "a"}, now)
	rf.clientStartedLocked(&RTPClient{sessionID: "b"}, now.Add(keyframeRequestGap/2))
	rf.mutex.Unlock()
	if got := requests(asked); got != 1 {
		t.Fatalf("%d keyframe requests for two clients %v apart, want 1", got, keyframeRequestGap/2)
	}

	rf.mutex.Lock()
	rf.clientStartedLocked(&RTPClient{sessionID: "c"}, now.Add(2*keyframeRequestGap))
	rf.mutex.Unlock()
	if got := requests(asked); got != 1 {
		t.Fatalf("%d keyframe requests for a client joining later, want 1", got)
	}
}

// A request lost on the way is repeated while no IDR comes, a bounded number
// of times; a camera that never answers is not asked for the whole stream.
func TestUnansweredRequestIsRepeatedAFewTimes(t *testing.T) {
	rf := NewRTPForwarder()
	asked := countingRequester(rf)
	now := time.Now()

	rf.mutex.Lock()
	rf.clientStartedLocked(&RTPClient{sessionID: "a"}, now)
	// Video without a keyframe, well past the point of every retry.
	for i := 1; i <= 10*keyframeRequests; i++ {
		rf.noteVideoLocked(nonIDR, 1, now.Add(time.Duration(i)*keyframeRetryAfter/2))
	}
	rf.mutex.Unlock()

	if got := requests(asked); got != keyframeRequests {
		t.Fatalf("%d keyframe requests for a camera that never answers, want %d", got, keyframeRequests)
	}
}

// Video before the retry time asks nothing more.
func TestNoRetryBeforeItsTime(t *testing.T) {
	rf := NewRTPForwarder()
	asked := countingRequester(rf)
	now := time.Now()

	rf.mutex.Lock()
	rf.clientStartedLocked(&RTPClient{sessionID: "a"}, now)
	rf.noteVideoLocked(nonIDR, 1, now.Add(keyframeRetryAfter-time.Millisecond))
	rf.mutex.Unlock()

	if got := requests(asked); got != 1 {
		t.Fatalf("%d keyframe requests before the retry time, want 1", got)
	}
}

// An IDR answers the wait: no retry follows it.
func TestKeyframeEndsTheWait(t *testing.T) {
	rf := NewRTPForwarder()
	asked := countingRequester(rf)
	now := time.Now()
	c := &RTPClient{sessionID: "a", playing: true}

	rf.mutex.Lock()
	rf.clients[c.sessionID] = c
	rf.clientStartedLocked(c, now)
	rf.noteVideoLocked(idr, 5, now.Add(100*time.Millisecond))
	rf.noteVideoLocked(nonIDR, 1, now.Add(10*keyframeRetryAfter))
	wanted, waitSince := rf.keyframeWanted, c.keyframeWaitSince
	rf.mutex.Unlock()

	if got := requests(asked); got != 1 {
		t.Fatalf("%d keyframe requests, want 1: the IDR answered the first", got)
	}
	if wanted || !waitSince.IsZero() {
		t.Fatalf("still waiting after an IDR (wanted=%v, waitSince=%v)", wanted, waitSince)
	}
}

// An IDR aggregated in an STAP-A ends the wait too.
func TestKeyframeInSTAPEndsTheWait(t *testing.T) {
	rf := NewRTPForwarder()
	_ = countingRequester(rf)
	now := time.Now()
	stap := &rtp.Packet{Payload: []byte{0x18, 0x00, 0x02, 0x67, 0x42, 0x00, 0x02, 0x65, 0x88}}

	rf.mutex.Lock()
	rf.clientStartedLocked(&RTPClient{sessionID: "a"}, now)
	rf.noteVideoLocked(stap, 24, now.Add(100*time.Millisecond))
	wanted := rf.keyframeWanted
	rf.mutex.Unlock()

	if wanted {
		t.Fatal("still waiting after an STAP-A that carries an IDR")
	}
}

// A new source (the cloud taking over from a failed LAN attempt) is asked
// afresh for a client still waiting, whatever the old one was asked.
func TestNewSourceIsAskedAfresh(t *testing.T) {
	rf := NewRTPForwarder()
	asked := countingRequester(rf)
	now := time.Now()

	rf.mutex.Lock()
	rf.clientStartedLocked(&RTPClient{sessionID: "a"}, now)
	for i := 1; i <= 2*keyframeRequests; i++ {
		rf.noteVideoLocked(nonIDR, 1, now.Add(time.Duration(i)*keyframeRetryAfter))
	}
	rf.mutex.Unlock()
	if got := requests(asked); got != keyframeRequests {
		t.Fatalf("%d keyframe requests of the first source, want %d", got, keyframeRequests)
	}

	rf.ResetMedia()
	rf.mutex.Lock()
	rf.noteVideoLocked(nonIDR, 1, now.Add(10*keyframeRetryAfter))
	rf.mutex.Unlock()
	if got := requests(asked); got != 1 {
		t.Fatalf("%d keyframe requests of the new source, want 1", got)
	}
}

// Without a requester nothing is asked, and nothing breaks.
func TestNoRequesterAsksNothing(t *testing.T) {
	rf := NewRTPForwarder()
	now := time.Now()
	rf.mutex.Lock()
	defer rf.mutex.Unlock()
	rf.clientStartedLocked(&RTPClient{sessionID: "a"}, now)
	rf.noteVideoLocked(nonIDR, 1, now.Add(10*keyframeRetryAfter))
	if rf.keyframeAsks != 0 {
		t.Fatalf("%d requests counted without a requester", rf.keyframeAsks)
	}
}

func TestStapCarries(t *testing.T) {
	cases := []struct {
		name    string
		payload []byte
		want    bool
	}{
		{"SPS and IDR", []byte{0x18, 0x00, 0x02, 0x67, 0x42, 0x00, 0x02, 0x65, 0x88}, true},
		{"SPS and PPS", []byte{0x18, 0x00, 0x02, 0x67, 0x42, 0x00, 0x02, 0x68, 0xce}, false},
		{"size past the end", []byte{0x18, 0x00, 0x09, 0x65, 0x88}, false},
		{"zero size", []byte{0x18, 0x00, 0x00, 0x65}, false},
		{"header only", []byte{0x18}, false},
	}
	for _, c := range cases {
		if got := stapCarries(&rtp.Packet{Payload: c.payload}, 5); got != c.want {
			t.Errorf("%s: stapCarries = %v, want %v", c.name, got, c.want)
		}
	}
}

// A session with no video track yet has nothing to send a PLI on.
func TestRequestKeyframeWithoutTrack(t *testing.T) {
	wb := &WebRTCBridge{}
	if err := wb.RequestKeyframe(); err != errNoKeyframeRequest {
		t.Fatalf("RequestKeyframe without a track = %v, want errNoKeyframeRequest", err)
	}
}

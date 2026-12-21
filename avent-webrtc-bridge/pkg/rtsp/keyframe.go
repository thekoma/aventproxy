package rtsp

import (
	"errors"
	"time"

	"avent-webrtc-bridge/pkg/core"

	"github.com/pion/rtcp"
	"github.com/pion/rtp"
	pion "github.com/pion/webrtc/v4"
)

// A viewer that joins a stream already running gets the H.264 stream from
// wherever it happens to be, and its decoder shows nothing until the next IDR.
// Over WebRTC the monitors send an IDR mostly when a receiver asks for one
// (RTCP PLI), and the bridge never asked: a viewer that joined a running
// stream (go2rtc next to Home Assistant's own player, a dashboard card next to
// a still image's ffmpeg) waited from seconds to minutes for a picture, while
// the Philips app, which asks, had one at once. So a client that starts
// playing makes the stream ask the camera for a keyframe, and asks again, a
// few times, while none comes.
const (
	// keyframeRequestGap coalesces the requests of clients that join together
	// (Home Assistant opens a still image and a stream within milliseconds):
	// one PLI serves them all.
	keyframeRequestGap = 500 * time.Millisecond
	// keyframeRetryAfter is how long a request waits for its IDR before the
	// next one: a PLI travels over UDP and can be lost like any packet.
	keyframeRetryAfter = time.Second
	// keyframeRequests bounds the requests for one wait. A camera that does
	// not answer PLI (or a source with no way to ask) is not pestered for the
	// whole stream; its viewers wait for its own keyframes, as before.
	keyframeRequests = 3
)

// errNoKeyframeRequest reports a session that has no way to ask its camera for
// a keyframe: one not connected yet, or one whose video comes over the HEVC
// datachannel, where no RTCP flows.
var errNoKeyframeRequest = errors.New("no video track to send a keyframe request on")

// keyframeTarget is where a PLI goes: the session's PeerConnection and the
// SSRC of the camera's video. Published together once the video track exists.
type keyframeTarget struct {
	pc   *pion.PeerConnection
	ssrc uint32
}

// RequestKeyframe asks the camera for an IDR with an RTCP Picture Loss
// Indication on the session's video track, which the offer negotiates
// ("nack pli"). Safe on any goroutine, and on a stopped session, whose closed
// PeerConnection refuses the write.
func (wb *WebRTCBridge) RequestKeyframe() error {
	target := wb.keyframeTarget.Load()
	if target == nil {
		return errNoKeyframeRequest
	}
	return target.pc.WriteRTCP([]rtcp.Packet{&rtcp.PictureLossIndication{MediaSSRC: target.ssrc}})
}

// requestKeyframe is the forwarder's keyframe requester: it asks the source
// that feeds the stream now. The forwarder runs it on its own goroutine, so
// waiting for the lock (a teardown can hold it for seconds) holds up no media.
func (cs *CameraStream) requestKeyframe() {
	cs.mutex.RLock()
	lan, bridge := cs.lan, cs.webrtcBridge
	cs.mutex.RUnlock()

	switch {
	case lan != nil:
		// The LAN and imm transports carry no RTCP, and no command to ask for
		// a keyframe is known for them.
		core.Logger.Trace().Msgf("No keyframe request for %s: its LAN source has no way to ask", cs.camera.DeviceName)
	case bridge == nil:
		// Between a stop and the next start: nothing to ask.
	default:
		if err := bridge.RequestKeyframe(); err != nil {
			core.Logger.Trace().Err(err).Msgf("Keyframe request to %s not sent", cs.camera.DeviceName)
			return
		}
		core.Logger.Trace().Msgf("Asked %s for a keyframe", cs.camera.DeviceName)
	}
}

// SetKeyframeRequester sets how the forwarder asks the source for a keyframe
// when a client starts playing; nil (the default) never asks. fn runs on a
// goroutine of its own.
func (rf *RTPForwarder) SetKeyframeRequester(fn func()) {
	rf.mutex.Lock()
	rf.keyframeRequester = fn
	rf.mutex.Unlock()
}

// clientStartedLocked notes a client whose media starts now: it waits for a
// keyframe, and the source is asked for one. Callers hold mutex.
func (rf *RTPForwarder) clientStartedLocked(client *RTPClient, now time.Time) {
	client.keyframeWaitSince = now
	// Parameter sets sent before this client joined did not reach it: the
	// next IDR gets the cached ones unless new ones precede it.
	rf.sentSPS, rf.sentPPS = false, false
	// A new viewer starts a new wait, with requests of its own.
	rf.keyframeAsks = 0
	rf.keyframeGaveUp = false
	rf.requestKeyframeLocked(now)
}

// requestKeyframeLocked asks the source for a keyframe unless a request went
// out within keyframeRequestGap, or this wait has used its requests. Callers
// hold mutex.
func (rf *RTPForwarder) requestKeyframeLocked(now time.Time) {
	rf.keyframeWanted = true
	if rf.keyframeRequester == nil || rf.keyframeAsks >= keyframeRequests {
		return
	}
	if !rf.keyframeAskedAt.IsZero() && now.Sub(rf.keyframeAskedAt) < keyframeRequestGap {
		return
	}
	rf.keyframeAsks++
	rf.keyframeAskedAt = now
	go rf.keyframeRequester()
}

// noteVideoLocked follows the wait for a keyframe as video passes: an IDR ends
// it, and a request that went unanswered for keyframeRetryAfter is repeated.
// Callers hold mutex.
func (rf *RTPForwarder) noteVideoLocked(packet *rtp.Packet, nalType byte, now time.Time) {
	if !rf.keyframeWanted {
		return
	}
	if nalType == 5 || (nalType == 24 && stapCarries(packet, 5)) {
		rf.keyframeWanted = false
		for sessionID, client := range rf.clients {
			if client.keyframeWaitSince.IsZero() {
				continue
			}
			core.Logger.Trace().Msgf("Keyframe for client %s %d ms after it started playing",
				sessionID, now.Sub(client.keyframeWaitSince).Milliseconds())
			client.keyframeWaitSince = time.Time{}
		}
		return
	}
	if now.Sub(rf.keyframeAskedAt) < keyframeRetryAfter {
		return
	}
	if rf.keyframeAsks >= keyframeRequests {
		if rf.keyframeRequester != nil && !rf.keyframeGaveUp {
			rf.keyframeGaveUp = true
			core.Logger.Debug().Msgf("No keyframe after %d requests; the viewers wait for the camera's own", keyframeRequests)
		}
		return
	}
	rf.requestKeyframeLocked(now)
}

// stapCarries reports whether an STAP-A packet aggregates a NAL unit of type
// nalType.
func stapCarries(packet *rtp.Packet, nalType byte) bool {
	payload := packet.Payload[1:]
	for len(payload) > 2 {
		size := int(payload[0])<<8 | int(payload[1])
		payload = payload[2:]
		if size == 0 || size > len(payload) {
			return false
		}
		if payload[0]&0x1F == nalType {
			return true
		}
		payload = payload[size:]
	}
	return false
}

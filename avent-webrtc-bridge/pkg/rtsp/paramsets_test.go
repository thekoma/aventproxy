package rtsp

import (
	"strings"
	"testing"

	"avent-webrtc-bridge/pkg/storage"

	"github.com/pion/rtp"
)

// The parameter sets of an SCD923 (Main 5.1, 1920x1080), as it sends them.
var (
	monitorSPS = []byte{0x27, 0x4d, 0x00, 0x33, 0xe7, 0x40, 0x3c, 0x01}
	monitorPPS = []byte{0x28, 0xee, 0x3c, 0x80}
)

func TestH264FmtpAnnouncesTheCamerasParameterSets(t *testing.T) {
	got := h264Fmtp(parameterSets{sps: monitorSPS, pps: monitorPPS})
	want := "packetization-mode=1;profile-level-id=4D0033;sprop-parameter-sets=J00AM+dAPAE=,KO48gA=="
	if got != want {
		t.Fatalf("fmtp = %q, want %q", got, want)
	}
}

// Without both parameter sets the SDP stays as it always was.
func TestH264FmtpWithoutParameterSets(t *testing.T) {
	for _, ps := range []parameterSets{{}, {sps: monitorSPS}, {pps: monitorPPS}, {sps: []byte{0x67}, pps: monitorPPS}} {
		if got := h264Fmtp(ps); got != "packetization-mode=1;profile-level-id=42001e" {
			t.Errorf("fmtp for %+v = %q, want the old fixed one", ps, got)
		}
	}
}

func TestForwarderKeepsParameterSetsFromSingleNALsAndSTAP(t *testing.T) {
	rf := NewRTPForwarder()
	rf.ForwardVideoPacket(&rtp.Packet{Header: rtp.Header{SequenceNumber: 1}, Payload: monitorSPS})
	rf.ForwardVideoPacket(&rtp.Packet{Header: rtp.Header{SequenceNumber: 2}, Payload: monitorPPS})
	if ps := rf.ParameterSets(); string(ps.sps) != string(monitorSPS) || string(ps.pps) != string(monitorPPS) {
		t.Fatalf("single NALs: kept %x / %x", ps.sps, ps.pps)
	}

	rf = NewRTPForwarder()
	stap := []byte{0x18, 0x00, byte(len(monitorSPS))}
	stap = append(stap, monitorSPS...)
	stap = append(stap, 0x00, byte(len(monitorPPS)))
	stap = append(stap, monitorPPS...)
	rf.ForwardVideoPacket(&rtp.Packet{Header: rtp.Header{SequenceNumber: 1}, Payload: stap})
	if ps := rf.ParameterSets(); string(ps.sps) != string(monitorSPS) || string(ps.pps) != string(monitorPPS) {
		t.Fatalf("STAP-A: kept %x / %x", ps.sps, ps.pps)
	}

	rf.ResetMedia()
	if ps := rf.ParameterSets(); ps.sps != nil || ps.pps != nil {
		t.Fatal("parameter sets survived a change of source")
	}
}

// DESCRIBE announces the stream's parameter sets, and those of an earlier
// stream of the camera while a new one has sent none yet.
func TestDescribeAnnouncesKnownParameterSets(t *testing.T) {
	s := NewRTSPServer(0, nil)
	first := &CameraStream{streamId: "cam-hd", forwarder: NewRTPForwarder()}
	if ps := s.describeParameterSets(first); ps.complete() {
		t.Fatal("parameter sets announced before any came")
	}
	first.forwarder.ForwardVideoPacket(&rtp.Packet{Header: rtp.Header{SequenceNumber: 1}, Payload: monitorSPS})
	first.forwarder.ForwardVideoPacket(&rtp.Packet{Header: rtp.Header{SequenceNumber: 2}, Payload: monitorPPS})
	if ps := s.describeParameterSets(first); string(ps.sps) != string(monitorSPS) {
		t.Fatalf("stream's SPS not announced: %x", ps.sps)
	}

	next := &CameraStream{streamId: "cam-hd", forwarder: NewRTPForwarder()}
	if ps := s.describeParameterSets(next); string(ps.sps) != string(monitorSPS) || string(ps.pps) != string(monitorPPS) {
		t.Fatalf("a new stream of the camera announced %x / %x, want the earlier stream's", ps.sps, ps.pps)
	}
	other := &CameraStream{streamId: "other-hd", forwarder: NewRTPForwarder()}
	if ps := s.describeParameterSets(other); ps.complete() {
		t.Fatal("another camera got this camera's parameter sets")
	}
}

func TestSDPCarriesTheParameterSets(t *testing.T) {
	sdp := NewRTSPServer(0, nil).generateSDP(&storage.CameraInfo{DeviceID: "d", DeviceName: "n"}, "rtsp://h/n",
		parameterSets{sps: monitorSPS, pps: monitorPPS}, false)
	if !strings.Contains(sdp, "a=fmtp:96 packetization-mode=1;profile-level-id=4D0033;sprop-parameter-sets=J00AM+dAPAE=,KO48gA==\r\n") {
		t.Fatalf("SDP lacks the camera's parameter sets:\n%s", sdp)
	}
}

// A stream that no client DESCRIBEd while it ran (one go2rtc, Frigate after
// a reconnect) still leaves its parameter sets for the next stream's DESCRIBE.
func TestStoppedStreamLeavesItsParameterSets(t *testing.T) {
	s := NewRTSPServer(0, nil)
	cs := &CameraStream{streamId: "cam-hd", forwarder: NewRTPForwarder(), server: s,
		camera: &storage.CameraInfo{DeviceID: "d", DeviceName: "n"}}
	cs.active.Store(true)
	cs.forwarder.ForwardVideoPacket(&rtp.Packet{Header: rtp.Header{SequenceNumber: 1}, Payload: monitorSPS})
	cs.forwarder.ForwardVideoPacket(&rtp.Packet{Header: rtp.Header{SequenceNumber: 2}, Payload: monitorPPS})
	cs.mutex.Lock()
	cs.stopStreamInternal()
	cs.mutex.Unlock()

	next := &CameraStream{streamId: "cam-hd", forwarder: NewRTPForwarder()}
	if ps := s.describeParameterSets(next); string(ps.sps) != string(monitorSPS) || string(ps.pps) != string(monitorPPS) {
		t.Fatalf("the next stream announced %x / %x, want the stopped stream's", ps.sps, ps.pps)
	}
}

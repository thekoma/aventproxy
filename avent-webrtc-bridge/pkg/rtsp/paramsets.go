package rtsp

import (
	"encoding/base64"
	"fmt"
)

// The SDP the bridge serves named no parameter sets and a fixed profile
// (42001e), whatever the camera sends: the monitors send Main 5.1. A client
// that takes its decoder setup from the SDP rather than from the stream got a
// wrong one: go2rtc then writes a placeholder SPS (Baseline 1.0) into the MP4
// and MSE init segments it builds from an RTSP source, and Apple's players
// (QuickTime, Quick Look, Safari's MSE, Home Assistant's player on iOS) decode
// nothing with it, while Firefox, which reads the SPS in the stream, plays.
// So DESCRIBE announces the camera's own SPS and PPS (sprop-parameter-sets)
// and the profile they declare.

// DESCRIBE never waits for them (issue #97: it is answered while the camera
// is still connecting, or Home Assistant and go2rtc give up), so it announces
// the parameter sets the stream has, or else those the camera sent on an
// earlier stream: only the first stream of a camera after the bridge started
// goes without them, as every stream did before.

// parameterSets are an H.264 SPS and PPS, each a NAL unit without start code.
type parameterSets struct {
	sps, pps []byte
}

func (p parameterSets) complete() bool {
	return len(p.sps) >= 4 && len(p.pps) > 0
}

// h264Fmtp returns the fmtp parameters of an H.264 stream: the profile the
// SPS declares and both parameter sets when they are known, otherwise the
// profile the bridge always announced.
func h264Fmtp(p parameterSets) string {
	if !p.complete() {
		return "packetization-mode=1;profile-level-id=42001e"
	}
	return fmt.Sprintf("packetization-mode=1;profile-level-id=%02X%02X%02X;sprop-parameter-sets=%s,%s",
		p.sps[1], p.sps[2], p.sps[3],
		base64.StdEncoding.EncodeToString(p.sps), base64.StdEncoding.EncodeToString(p.pps))
}

// noteParameterSetLocked keeps the NAL unit of an SPS (7) or PPS (8) from the
// stream. Callers hold mutex.
func (rf *RTPForwarder) noteParameterSetLocked(nalType byte, nal []byte) {
	if len(nal) == 0 {
		return
	}
	switch nalType {
	case 7:
		rf.spsNAL = append([]byte(nil), nal...)
	case 8:
		rf.ppsNAL = append([]byte(nil), nal...)
	}
}

// ParameterSets returns the SPS and PPS the source sent last, complete or not.
func (rf *RTPForwarder) ParameterSets() parameterSets {
	rf.mutex.RLock()
	defer rf.mutex.RUnlock()
	return parameterSets{sps: rf.spsNAL, pps: rf.ppsNAL}
}

// describeParameterSets returns the parameter sets DESCRIBE announces for a
// stream: those its source sent, or else those the camera sent on an earlier
// stream (they change only with its encoder settings), or none.
func (s *RTSPServer) describeParameterSets(stream *CameraStream) parameterSets {
	if ps := stream.forwarder.ParameterSets(); ps.complete() {
		s.rememberParameterSets(stream.streamId, ps)
		return ps
	}
	known, _ := s.knownParameterSets(stream.streamId)
	return known
}

// keepParameterSets remembers the parameter sets a stream's source sent, for
// the camera's next stream.
func (s *RTSPServer) keepParameterSets(stream *CameraStream) {
	if ps := stream.forwarder.ParameterSets(); ps.complete() {
		s.rememberParameterSets(stream.streamId, ps)
	}
}

func (s *RTSPServer) knownParameterSets(streamID string) (parameterSets, bool) {
	s.parameterSetsMu.Lock()
	defer s.parameterSetsMu.Unlock()
	ps, ok := s.parameterSets[streamID]
	return ps, ok
}

func (s *RTSPServer) rememberParameterSets(streamID string, ps parameterSets) {
	s.parameterSetsMu.Lock()
	defer s.parameterSetsMu.Unlock()
	if s.parameterSets == nil {
		s.parameterSets = make(map[string]parameterSets)
	}
	s.parameterSets[streamID] = ps
}

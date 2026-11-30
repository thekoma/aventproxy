package rtsp

import "fmt"

// The cloud fallbacks: what a stream uses when it does not take the LAN path
// (the integration's Cloud fallback option, cloud_fallback in the bridge
// config, --cloud-fallback on the direct bridge).
const (
	// CloudFallbackWebRTC is the webrtc session with the STUN and TURN
	// servers Tuya hands out, as the bridge has always done: the default.
	CloudFallbackWebRTC = "webrtc"
	// CloudFallbackWebRTCLAN keeps every webrtc session's media on the local
	// network: no STUN/TURN, only the camera's LAN candidates (see
	// WebRTCBridge.LANOnly).
	CloudFallbackWebRTCLAN = "webrtc_lan"
	// CloudFallbackNone streams over the LAN only and makes no cloud contact:
	// no cloud session, no imm, no MQTT connection, and no talkback, which
	// rides a cloud session. A stream that cannot take the LAN gets none (see
	// startLANOnly).
	CloudFallbackNone = "none"
)

// ParseCloudFallback checks a cloud_fallback setting; empty means webrtc.
func ParseCloudFallback(v string) (string, error) {
	switch v {
	case "", CloudFallbackWebRTC:
		return CloudFallbackWebRTC, nil
	case CloudFallbackWebRTCLAN, CloudFallbackNone:
		return v, nil
	}
	return "", fmt.Errorf("cloud fallback %q: want %s, %s or %s", v, CloudFallbackWebRTC, CloudFallbackWebRTCLAN, CloudFallbackNone)
}

// webrtcLANOnly reports whether webrtc sessions keep their media on the LAN.
func (s *RTSPServer) webrtcLANOnly() bool {
	return s.CloudFallback == CloudFallbackWebRTCLAN
}

// noCloud reports whether streams have no cloud fallback at all.
func (s *RTSPServer) noCloud() bool {
	return s != nil && s.CloudFallback == CloudFallbackNone
}

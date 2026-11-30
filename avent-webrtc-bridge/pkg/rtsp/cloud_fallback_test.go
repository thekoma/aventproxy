package rtsp

import (
	"testing"

	"avent-webrtc-bridge/pkg/storage"
)

func TestParseCloudFallback(t *testing.T) {
	for in, want := range map[string]string{
		"":           CloudFallbackWebRTC,
		"webrtc":     CloudFallbackWebRTC,
		"webrtc_lan": CloudFallbackWebRTCLAN,
		"none":       CloudFallbackNone,
	} {
		if got, err := ParseCloudFallback(in); err != nil || got != want {
			t.Errorf("ParseCloudFallback(%q) = %q, %v; want %q", in, got, err, want)
		}
	}
	for _, in := range []string{"WEBRTC_LAN", "webrtc-lan", "lan", "true"} {
		if got, err := ParseCloudFallback(in); err == nil {
			t.Errorf("ParseCloudFallback(%q) = %q, want an error", in, got)
		}
	}
}

// Only webrtc_lan keeps a stream's WebRTC bridge on the LAN; webrtc and an
// unset value leave it as it was.
func TestOnlyWebRTCLANMakesTheBridgeLANOnly(t *testing.T) {
	for fallback, want := range map[string]bool{
		"":                     false,
		CloudFallbackWebRTC:    false,
		CloudFallbackWebRTCLAN: true,
	} {
		server := NewRTSPServer(0, nil)
		server.CloudFallback = fallback
		stream := NewCameraStream(&storage.CameraInfo{DeviceID: "dev", DeviceName: "cam"}, "hd", nil, nil, server)
		if stream.webrtcBridge.LANOnly != want {
			t.Errorf("cloud fallback %q: LAN-only %v, want %v", fallback, stream.webrtcBridge.LANOnly, want)
		}
	}
}

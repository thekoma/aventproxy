package direct

import (
	"bytes"
	"strings"
	"testing"

	"github.com/rs/zerolog"

	"avent-webrtc-bridge/pkg/core"
	"avent-webrtc-bridge/pkg/rtsp"
)

func TestConfigureServerFromTheFlags(t *testing.T) {
	cmd := NewDirectCmd()
	for flag, value := range map[string]string{"talkback": "true", "cloud-fallback": "webrtc_lan", "lan-ip": "192.168.1.30"} {
		if err := cmd.Flags().Set(flag, value); err != nil {
			t.Fatal(err)
		}
	}
	server := rtsp.NewRTSPServer(0, nil)
	configureServer(server, cmd, "cam1")
	if !server.Talkback || server.CloudFallback != rtsp.CloudFallbackWebRTCLAN || server.CameraLANHosts["cam1"] != "192.168.1.30" {
		t.Fatalf("talkback %v, cloud fallback %q, hosts %v", server.Talkback, server.CloudFallback, server.CameraLANHosts)
	}

	plain := rtsp.NewRTSPServer(0, nil)
	configureServer(plain, NewDirectCmd(), "cam1")
	if plain.Talkback || plain.CloudFallback != rtsp.CloudFallbackWebRTC || plain.CameraLANHosts != nil {
		t.Fatalf("defaults: talkback %v, cloud fallback %q, hosts %v", plain.Talkback, plain.CloudFallback, plain.CameraLANHosts)
	}
}

// An unknown --cloud-fallback is refused (runDirect checks it before it logs in).
func TestCloudFallbackFlag(t *testing.T) {
	for value, want := range map[string]string{"webrtc": rtsp.CloudFallbackWebRTC, "webrtc_lan": rtsp.CloudFallbackWebRTCLAN} {
		cmd := NewDirectCmd()
		if err := cmd.Flags().Set("cloud-fallback", value); err != nil {
			t.Fatal(err)
		}
		if got, err := cloudFallbackFlag(cmd); err != nil || got != want {
			t.Errorf("%s: got %q, %v", value, got, err)
		}
	}
	cmd := NewDirectCmd()
	if err := cmd.Flags().Set("cloud-fallback", "none-yet"); err != nil {
		t.Fatal(err)
	}
	if _, err := cloudFallbackFlag(cmd); err == nil {
		t.Error("an unknown --cloud-fallback was taken")
	}
	// The direct bridge has no LAN path: without the cloud it has nothing.
	cmd = NewDirectCmd()
	if err := cmd.Flags().Set("cloud-fallback", "none"); err != nil {
		t.Fatal(err)
	}
	if _, err := cloudFallbackFlag(cmd); err == nil {
		t.Error("--cloud-fallback none was taken by the direct bridge")
	}
}

// With --cloud-fallback webrtc_lan, a --lan-ip the rewrite cannot use gets one warning
// at start, without the address; a usable one and one without the option none.
func TestConfigureServerWarnsOfAnUnusableLANIP(t *testing.T) {
	saved := core.Logger
	t.Cleanup(func() { core.Logger = saved })
	for _, tc := range []struct {
		fallback, lanIP, want string
	}{
		{"webrtc_lan", "203.0.113.9", "LAN-only WebRTC: --lan-ip is not a LAN address"},
		{"webrtc_lan", "fe80::1%eth0", "LAN-only WebRTC: --lan-ip is an IPv6 address with a zone"},
		{"webrtc_lan", "camera.local", "LAN-only WebRTC: --lan-ip is not an IP address"},
		{"webrtc_lan", "192.168.1.30", ""},
		{"webrtc", "203.0.113.9", ""},
	} {
		var buf bytes.Buffer
		core.Logger = zerolog.New(&buf)
		cmd := NewDirectCmd()
		if cmd.Flags().Set("cloud-fallback", tc.fallback) != nil || cmd.Flags().Set("lan-ip", tc.lanIP) != nil {
			t.Fatal("flags")
		}
		configureServer(rtsp.NewRTSPServer(0, nil), cmd, "cam1")
		out := buf.String()
		if tc.want == "" {
			if out != "" {
				t.Errorf("%s %s: logged %q", tc.fallback, tc.lanIP, out)
			}
			continue
		}
		if !strings.Contains(out, tc.want) || strings.Count(out, `"level":"warn"`) != 1 || strings.Contains(out, tc.lanIP) {
			t.Errorf("%s: want one warning %q without the address, got %q", tc.lanIP, tc.want, out)
		}
	}
}

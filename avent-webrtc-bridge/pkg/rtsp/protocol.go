package rtsp

import (
	"avent-webrtc-bridge/pkg/core"
	"avent-webrtc-bridge/pkg/storage"
	"avent-webrtc-bridge/pkg/tuya"
	"bufio"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/url"
	"strconv"
	"strings"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/pion/rtp"
)

type RTSPRequest struct {
	Method  string
	URL     string
	Version string
	Headers map[string]string
	CSeq    int
}

type RTSPResponse struct {
	Version    string
	StatusCode int
	Status     string
	Headers    map[string]string
	Body       string
}

func sendRTSPResponse(conn net.Conn, statusCode int, status string, headers map[string]string, body string) error {
	var response strings.Builder

	// Status line
	fmt.Fprintf(&response, "RTSP/1.0 %d %s\r\n", statusCode, status)
	fmt.Fprintf(&response, "Server: AventWebRTCBridge/1.0\r\n")
	fmt.Fprintf(&response, "Date: %s\r\n", time.Now().UTC().Format("Mon, 02 Jan 2006 15:04:05 GMT"))

	// Add custom headers
	for key, value := range headers {
		fmt.Fprintf(&response, "%s: %s\r\n", key, value)
	}

	// Content headers if body exists
	if body != "" {
		fmt.Fprintf(&response, "Content-Length: %d\r\n", len(body))
		if _, hasContentType := headers["Content-Type"]; !hasContentType {
			fmt.Fprintf(&response, "Content-Type: application/sdp\r\n")
		}
	}

	// Empty line to separate headers from body
	response.WriteString("\r\n")

	// Add body if present
	if body != "" {
		response.WriteString(body)
	}

	responseStr := response.String()

	core.Logger.Trace().Msgf("Sending RTSP response: %d %s", statusCode, status)

	_, err := conn.Write([]byte(responseStr))
	return err
}

func extractCameraPath(rtspURL string) (string, string) {
	parsed, err := url.Parse(rtspURL)
	if err != nil {
		return "", ""
	}

	// Return path (e.g., "/MyCamera")
	path := parsed.Path
	if path == "" || path == "/" {
		return "", ""
	}

	streamResolution := "hd" // Default to HD

	// check if ends with "/hd" or "/sd"
	if strings.HasSuffix(path, "/hd") {
		streamResolution = "hd"
		path = strings.TrimSuffix(path, "/hd")
	} else if strings.HasSuffix(path, "/sd") {
		streamResolution = "sd"
		path = strings.TrimSuffix(path, "/sd")
	}

	return path, streamResolution
}

func generateSessionID() string {
	bytes := make([]byte, 8)
	rand.Read(bytes)
	return hex.EncodeToString(bytes)
}

// requestReadTimeout bounds the wait for a client's next request, its first
// one included.
//
// It holds a time.Duration and is atomic because a test shortens it while
// connections that earlier tests opened may still be reading it.
var requestReadTimeout atomic.Int64

func init() { requestReadTimeout.Store(int64(60 * time.Second)) }

func (s *RTSPServer) handleRTSPProtocol(client *RTSPClient) {
	defer s.removeClient(client.session)

	for {
		if err := client.conn.SetReadDeadline(time.Now().Add(time.Duration(requestReadTimeout.Load()))); err != nil {
			break
		}

		// Check for interleaved RTP (backchannel)
		firstByte, err := client.reader.Peek(1)
		if err != nil {
			// EOF here falls between two requests: the client closed its
			// connection, as a health check does after its OPTIONS (#129).
			// net.ErrClosed means the bridge closed it: a client the forwarder
			// found dead, or a shutdown. Each has already logged why.
			if errors.Is(err, io.EOF) {
				core.Logger.Debug().Msgf("RTSP client closed the connection, session=%s", client.session)
			} else if errors.Is(err, net.ErrClosed) {
				core.Logger.Debug().Msgf("RTSP connection closed by the bridge, session=%s", client.session)
			} else if client.stream.active.Load() && !errors.Is(err, syscall.ECONNRESET) {
				core.Logger.Error().Err(err).Msg("Error peeking connection")
			}
			break
		}

		// Handle interleaved RTP packet
		if len(firstByte) > 0 && firstByte[0] == '$' {
			if err := s.handleInterleavedRTP(client); err != nil {
				core.Logger.Error().Err(err).Msg("Error handling interleaved RTP")
				break
			}
			continue
		}

		// Handle regular RTSP request
		request, err := s.parseRTSPRequestFromReader(client.reader)
		if err != nil {
			if client.stream.active.Load() && !errors.Is(err, syscall.ECONNRESET) {
				core.Logger.Error().Err(err).Msg("Error parsing RTSP request")
			}
			break
		}
		if !s.authorize(client.conn, client.session, request) {
			continue
		}

		if close := s.handleRTSPMethod(client, request); close == true {
			break
		}
	}
}

func (s *RTSPServer) handleInterleavedRTP(client *RTSPClient) error {
	// Read interleaved header: $ + channel + length(2 bytes)
	header := make([]byte, 4)
	if _, err := io.ReadFull(client.reader, header); err != nil {
		return fmt.Errorf("failed to read interleaved header: %v", err)
	}

	if header[0] != '$' {
		return fmt.Errorf("invalid interleaved magic byte: %x", header[0])
	}

	channel := header[1]
	length := (int(header[2]) << 8) | int(header[3])

	// Read RTP data
	data := make([]byte, length)
	if _, err := io.ReadFull(client.reader, data); err != nil {
		return fmt.Errorf("failed to read RTP data: %v", err)
	}

	// Check if this is backchannel
	if channel == client.backAudioRTPChannel {
		// Parse und forward backchannel packet
		packet := &rtp.Packet{}
		if err := packet.Unmarshal(data); err != nil {
			return fmt.Errorf("failed to parse backchannel RTP packet: %v", err)
		}

		if client.stream != nil {
			client.stream.forwarder.ForwardBackchannel(packet)
		}
	}

	return nil
}

// maxRequestBody bounds the body a request may announce. The bridge uses none
// of them, and a GET_PARAMETER body only names a few parameters.
const maxRequestBody = 64 << 10

func (s *RTSPServer) parseRTSPRequestFromReader(reader *bufio.Reader) (*RTSPRequest, error) {
	// Read request line
	line, _, err := reader.ReadLine()
	if err != nil {
		return nil, fmt.Errorf("failed to read request line: %w", err)
	}

	parts := strings.Split(string(line), " ")
	if len(parts) != 3 {
		return nil, fmt.Errorf("invalid request line: %s", string(line))
	}

	request := &RTSPRequest{
		Method:  parts[0],
		URL:     parts[1],
		Version: parts[2],
		Headers: make(map[string]string),
	}

	// Read headers
	for {
		line, _, err := reader.ReadLine()
		if err != nil {
			return nil, fmt.Errorf("failed to read header: %w", err)
		}

		lineStr := string(line)
		if lineStr == "" {
			break // End of headers
		}

		// Parse header
		colonIndex := strings.Index(lineStr, ":")
		if colonIndex == -1 {
			continue
		}

		key := strings.TrimSpace(lineStr[:colonIndex])
		value := strings.TrimSpace(lineStr[colonIndex+1:])
		request.Headers[key] = value

		// Extract CSeq
		if strings.ToLower(key) == "cseq" {
			if cseq, err := strconv.Atoi(value); err == nil {
				request.CSeq = cseq
			}
		}
	}

	if err := skipRequestBody(reader, request.Headers); err != nil {
		return nil, err
	}

	core.Logger.Trace().Msgf("Received RTSP request: %s %s (CSeq %d)", request.Method, request.URL, request.CSeq)

	return request, nil
}

// skipRequestBody discards the body a request announces in Content-Length, so
// that it is not read as the next request.
func skipRequestBody(reader *bufio.Reader, headers map[string]string) error {
	for key, value := range headers {
		if !strings.EqualFold(key, "Content-Length") {
			continue
		}
		length, err := strconv.Atoi(value)
		if err != nil || length < 0 || length > maxRequestBody {
			return fmt.Errorf("unusable Content-Length: %q", value)
		}
		if _, err := reader.Discard(length); err != nil {
			return fmt.Errorf("failed to read request body: %w", err)
		}
		return nil
	}
	return nil
}

func (s *RTSPServer) handleRTSPMethod(client *RTSPClient, request *RTSPRequest) bool {
	close := false

	switch request.Method {
	case "OPTIONS":
		s.handleOptions(client, request)
	case "DESCRIBE":
		s.handleDescribe(client, request)
	case "SETUP":
		s.handleSetup(client, request)
	case "PLAY":
		s.handlePlay(client, request)
	case "TEARDOWN":
		s.handleTeardown(client, request)
		close = true
	case "GET_PARAMETER":
		s.handleGetParameter(client, request)
	default:
		s.handleUnsupportedMethod(client, request)
	}

	return close
}

func (s *RTSPServer) handleOptions(client *RTSPClient, request *RTSPRequest) {
	headers := map[string]string{
		"CSeq":   strconv.Itoa(request.CSeq),
		"Public": "OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN",
	}

	sendRTSPResponse(client.conn, 200, "OK", headers, "")
}

func (s *RTSPServer) handleDescribe(client *RTSPClient, request *RTSPRequest) {
	// Generate SDP for the camera stream, with the camera's parameter sets.
	// The tracks' control URLs extend the path; a query on the request would
	// otherwise end up in front of them. The AAC track only for a connection
	// that asks for it (?audio=aac): other clients, such as Frigate or an NVR,
	// keep the description they had.
	ps := s.describeParameterSets(client.stream)
	core.Logger.Trace().Msgf("DESCRIBE for %s announces the camera's parameter sets: %v", client.stream.camera.DeviceName, ps.complete())
	client.aacAudio = s.AACFFmpeg != "" && asksForAAC(request.URL)
	sdp := s.generateSDP(client.stream.camera, controlBase(request.URL), ps, client.aacAudio)

	headers := map[string]string{
		"CSeq":          strconv.Itoa(request.CSeq),
		"Content-Base":  request.URL,
		"Cache-Control": "no-cache",
	}

	sendRTSPResponse(client.conn, 200, "OK", headers, sdp)
}

// controlBase is an RTSP URL without its query, fragment and trailing
// slash, the base the tracks' control URLs are built on.
func controlBase(rtspURL string) string {
	parsed, err := url.Parse(rtspURL)
	if err != nil {
		return rtspURL
	}
	parsed.RawQuery, parsed.Fragment, parsed.ForceQuery = "", "", false
	parsed.Path = strings.TrimRight(parsed.Path, "/")
	parsed.RawPath = ""
	return parsed.String()
}

// asksForAAC reports whether an RTSP URL asks for the AAC track: audio=aac
// in its query. Older bridges take the camera from the path only, so they
// ignore it.
func asksForAAC(rtspURL string) bool {
	parsed, err := url.Parse(rtspURL)
	if err != nil {
		return false
	}
	for _, v := range parsed.Query()["audio"] {
		if v == "aac" {
			return true
		}
	}
	return false
}

// setupTrack is the track a SETUP URL names: the last segment of its path,
// or, for a client that appended the control to a base with a query
// (rtsp://h/cam?audio=aac/aac), what follows the query's last slash. "" if
// none.
func setupTrack(rtspURL string) string {
	parsed, err := url.Parse(rtspURL)
	if err != nil {
		return ""
	}
	p := strings.TrimRight(parsed.Path, "/")
	if q := strings.TrimRight(parsed.RawQuery, "/"); strings.Contains(q, "/") {
		p = q
	}
	return p[strings.LastIndex(p, "/")+1:]
}

// redactedURL is an RTSP URL for a log line, without a password in it.
func redactedURL(rtspURL string) string {
	parsed, err := url.Parse(rtspURL)
	if err != nil {
		return "(an unparsable URL)"
	}
	return parsed.Redacted()
}

func (s *RTSPServer) handleSetup(client *RTSPClient, request *RTSPRequest) {
	transport := request.Headers["Transport"]
	if transport == "" {
		sendRTSPResponse(client.conn, 400, "Bad Request", nil, "Transport header missing")
		return
	}

	// The track is the last path segment, not a substring: a camera named
	// "audio…", "video…" or "aac…" would otherwise route its tracks wrong.
	track := setupTrack(request.URL)
	isBackchannel := track == "backchannel"
	isVideoTrack := track == "video"
	isAudioTrack := track == "audio"
	isAACTrack := track == "aac" && client.aacAudio
	if !isBackchannel && !isVideoTrack && !isAudioTrack && !isAACTrack {
		// A client that ignores the description's control URLs. Over TCP it
		// gets the video and G.711 at PLAY, as before tracks were matched by
		// name, unless it also set up a track that matched (handlePlay).
		core.Logger.Warn().Msgf("RTSP SETUP of %s matches no track of the stream; a TCP client that sets up no other track gets video on channel 0 and G.711 on channel 2", redactedURL(request.URL))
		client.unmatchedSetUp = true
	}

	core.Logger.Trace().Msgf("Setup track - Video: %v, Audio: %v, Backchannel: %v", isVideoTrack, isAudioTrack, isBackchannel)

	var responseTransport string

	// Check transport mode
	if strings.Contains(transport, "RTP/AVP/TCP") {
		// TCP Interleaved mode
		client.transportMode = TransportTCP

		var rtpChannel, rtcpChannel byte

		// Parse interleaved channels if specified by client
		if strings.Contains(transport, "interleaved=") {
			parts := strings.Split(transport, "interleaved=")
			if len(parts) > 1 {
				channelPart := strings.Split(strings.Split(parts[1], ";")[0], "-")
				if len(channelPart) >= 1 {
					var ch int
					fmt.Sscanf(channelPart[0], "%d", &ch)
					rtpChannel = byte(ch)
				}
				if len(channelPart) >= 2 {
					var ch int
					fmt.Sscanf(channelPart[1], "%d", &ch)
					rtcpChannel = byte(ch)
				} else {
					rtcpChannel = rtpChannel + 1
				}
			}
		} else {
			if isVideoTrack {
				rtpChannel = 0  // Video RTP
				rtcpChannel = 1 // Video RTCP
			} else if isAudioTrack {
				rtpChannel = 2  // Audio RTP
				rtcpChannel = 3 // Audio RTCP
			} else if isBackchannel {
				rtpChannel = 4  // Backchannel RTP
				rtcpChannel = 5 // Backchannel RTCP
			} else if isAACTrack {
				rtpChannel = 6  // AAC RTP
				rtcpChannel = 7 // AAC RTCP
			}
		}

		if isVideoTrack {
			client.videoRTPChannel = rtpChannel
			client.videoRTCPChannel = rtcpChannel
			client.videoSetUp = true
			core.Logger.Trace().Msgf("Setup video track - RTP channel: %d, RTCP channel: %d", rtpChannel, rtcpChannel)
		} else if isAudioTrack {
			client.audioRTPChannel = rtpChannel
			client.audioRTCPChannel = rtcpChannel
			client.audioSetUp = true
			core.Logger.Trace().Msgf("Setup audio track - RTP channel: %d, RTCP channel: %d", rtpChannel, rtcpChannel)
		} else if isBackchannel {
			client.backAudioRTPChannel = rtpChannel
			client.backAudioRTCPChannel = rtcpChannel
			core.Logger.Trace().Msgf("Setup backchannel track - RTP channel: %d, RTCP channel: %d", rtpChannel, rtcpChannel)
		} else if isAACTrack {
			client.aacRTPChannel = rtpChannel
			client.aacSetUp = true
			core.Logger.Trace().Msgf("Setup AAC track - RTP channel: %d, RTCP channel: %d", rtpChannel, rtcpChannel)
		}

		responseTransport = fmt.Sprintf("RTP/AVP/TCP;unicast;interleaved=%d-%d",
			rtpChannel, rtcpChannel)

		// The forwarder learns about this client at PLAY. Interleaved media
		// shares the socket the client is still setting its tracks up on, so
		// any sent now lands where the next SETUP response belongs.

	} else if strings.Contains(transport, "RTP/AVP") {
		// UDP mode
		client.transportMode = TransportUDP

		// Parse client ports
		var clientRTPPort, clientRTCPPort int
		if strings.Contains(transport, "client_port=") {
			parts := strings.Split(transport, "client_port=")
			if len(parts) > 1 {
				portParts := strings.Split(strings.Split(parts[1], ";")[0], "-")
				if len(portParts) >= 1 {
					fmt.Sscanf(portParts[0], "%d", &clientRTPPort)
				}
				if len(portParts) >= 2 {
					fmt.Sscanf(portParts[1], "%d", &clientRTCPPort)
				}
			}
		}

		if clientRTPPort == 0 {
			sendRTSPResponse(client.conn, 400, "Bad Request", nil, "Invalid client ports")
			return
		}

		// Store client ports based on track type
		if isVideoTrack {
			client.videoRTPPort = clientRTPPort
			client.videoRTCPPort = clientRTCPPort
			core.Logger.Trace().Msgf("Setup video track - Client RTP port: %d, RTCP port: %d", clientRTPPort, clientRTCPPort)
		} else if isAudioTrack {
			client.audioRTPPort = clientRTPPort
			client.audioRTCPPort = clientRTCPPort
			core.Logger.Trace().Msgf("Setup audio track - Client RTP port: %d, RTCP port: %d", clientRTPPort, clientRTCPPort)
		} else if isAACTrack {
			client.aacRTPPort = clientRTPPort
			client.aacSetUp = true
			core.Logger.Trace().Msgf("Setup AAC track - Client RTP port: %d, RTCP port: %d", clientRTPPort, clientRTCPPort)
		} else if isBackchannel {
			// For backchannel, setup the server listener and get actual server port
			if client.stream != nil {
				port, err := client.stream.forwarder.SetupUDPBackchannel(
					client.session, clientRTPPort, localIP(client.conn))
				if err != nil {
					core.Logger.Error().Err(err).Msg("Failed to setup UDP backchannel")
					sendRTSPResponse(client.conn, 500, "Internal Server Error", nil,
						"Failed to setup backchannel")
					return
				}
				client.backAudioRTPPort = port
				client.backAudioRTCPPort = port + 1
			}
			core.Logger.Trace().Msgf("Setup backchannel track - Client RTP port: %d, Server RTP port: %d", clientRTPPort, client.backAudioRTPPort)
		}

		// Build response transport
		if isBackchannel && client.backAudioRTPPort > 0 {
			// Include server ports for backchannel
			responseTransport = fmt.Sprintf("RTP/AVP;unicast;client_port=%d-%d;server_port=%d-%d",
				clientRTPPort, clientRTCPPort, client.backAudioRTPPort, client.backAudioRTCPPort)
		} else {
			// No server ports for video/audio (we're only sending to client)
			responseTransport = fmt.Sprintf("RTP/AVP;unicast;client_port=%d-%d",
				clientRTPPort, clientRTCPPort)
		}

		core.Logger.Trace().Msgf("UDP setup - Track type: video=%v audio=%v backchannel=%v, Video port: %d, Audio port: %d, Server port: %d",
			isVideoTrack, isAudioTrack, isBackchannel, client.videoRTPPort, client.audioRTPPort, client.backAudioRTPPort)

		// Add/update UDP client with current ports after video and audio setup
		if isVideoTrack || isAudioTrack || isAACTrack {
			rf := client.stream.forwarder
			err := rf.AddUDPClient(client.session, client.conn, client.videoRTPPort, client.audioRTPPort)
			if err == nil && isAACTrack {
				err = rf.SetupAACTrack(client.session, 0, client.aacRTPPort)
			}
			if err != nil {
				core.Logger.Error().Err(err).Msg("Error adding UDP RTP client")
				sendRTSPResponse(client.conn, 500, "Internal Server Error", nil,
					"Failed to setup RTP forwarding")
				return
			}
		}

	} else {
		sendRTSPResponse(client.conn, 461, "Unsupported Transport", nil,
			"Only RTP/AVP and RTP/AVP/TCP supported")
		return
	}

	// Increment setup count
	client.setupCount++

	core.Logger.Trace().Msgf("Client %s setup count: %d", client.session, client.setupCount)

	headers := map[string]string{
		"CSeq":      strconv.Itoa(request.CSeq),
		"Transport": responseTransport,
		"Session":   client.session + ";timeout=60",
	}

	sendRTSPResponse(client.conn, 200, "OK", headers, "")
}

func (s *RTSPServer) handlePlay(client *RTSPClient, request *RTSPRequest) {
	// Validate session
	sessionHeader := request.Headers["Session"]
	if sessionHeader == "" || !strings.Contains(sessionHeader, client.session) {
		sendRTSPResponse(client.conn, 454, "Session Not Found", nil, "")
		return
	}

	headers := map[string]string{
		"CSeq":     strconv.Itoa(request.CSeq),
		"Session":  client.session,
		"Range":    "npt=0.000-",
		"RTP-Info": fmt.Sprintf("url=%s;seq=1;rtptime=0", request.URL),
	}

	sendRTSPResponse(client.conn, 200, "OK", headers, "")

	// Only now does media flow, and on TCP only behind the response above,
	// since it shares the socket.
	if client.transportMode == TransportTCP {
		rf := client.stream.forwarder
		video, audio := client.videoSetUp, client.audioSetUp
		if client.unmatchedSetUp && !video && !audio && !client.aacSetUp {
			// Its SETUPs named no known track: both, as before.
			video, audio = true, true
		}
		err := rf.AddTCPClientTracks(client.session, client.conn,
			client.videoRTPChannel, client.audioRTPChannel, client.backAudioRTPChannel,
			video, audio)
		if err == nil && client.aacSetUp {
			err = rf.SetupAACTrack(client.session, client.aacRTPChannel, 0)
		}
		if err != nil {
			core.Logger.Error().Err(err).Msg("Error adding TCP RTP client")
			return
		}
	} else if !client.stream.forwarder.Play(client.session) {
		core.Logger.Warn().Msgf("PLAY from client %s before any SETUP of a media track", client.session)
	}

	core.Logger.Info().Msgf("Starting RTSP stream for client %s", client.session)
}

func (s *RTSPServer) handleTeardown(client *RTSPClient, request *RTSPRequest) {
	headers := map[string]string{
		"CSeq":    strconv.Itoa(request.CSeq),
		"Session": client.session,
	}

	sendRTSPResponse(client.conn, 200, "OK", headers, "")

	core.Logger.Info().Msgf("Tearing down RTSP stream for client %s", client.session)
}

// handleGetParameter answers the empty GET_PARAMETER that NVRs such as Ajax
// send as a keepalive (#129). The bridge has no parameters to report, so the
// answer has no body. Public does not list the method, so clients that choose
// their keepalive from that list (ffmpeg does) keep sending OPTIONS.
func (s *RTSPServer) handleGetParameter(client *RTSPClient, request *RTSPRequest) {
	headers := map[string]string{
		"CSeq":    strconv.Itoa(request.CSeq),
		"Session": client.session,
	}

	sendRTSPResponse(client.conn, 200, "OK", headers, "")
}

func (s *RTSPServer) handleUnsupportedMethod(client *RTSPClient, request *RTSPRequest) {
	headers := map[string]string{
		"CSeq": strconv.Itoa(request.CSeq),
	}

	sendRTSPResponse(client.conn, 501, "Not Implemented", headers, "")
}

// generateSDP describes the stream of camera; ps are the parameter sets an
// H.264 stream announces (h264Fmtp), empty when none are known; aac adds the
// AAC copy of the audio (aac.go).
func (s *RTSPServer) generateSDP(camera *storage.CameraInfo, baseURL string, ps parameterSets, aac bool) string {
	sdp := "v=0\r\n"
	sdp += fmt.Sprintf("o=- %d %d IN IP4 0.0.0.0\r\n", time.Now().Unix(), time.Now().Unix())
	sdp += "s=Tuya Camera Stream\r\n"
	sdp += "c=IN IP4 0.0.0.0\r\n"
	sdp += "t=0 0\r\n"
	sdp += "a=control:*\r\n"
	sdp += "a=range:npt=0-\r\n"

	var skill *tuya.Skill
	if camera.Skill != "" {
		if err := json.Unmarshal([]byte(camera.Skill), &skill); err != nil {
			core.Logger.Warn().Err(err).Msg("Could not parse skill, using defaults")
		}
	}

	audioSdp := ""
	videoSdp := ""

	// Video media description based on skill
	if skill != nil && len(skill.Videos) > 0 {
		// HD (main) as default
		streamType := tuya.GetStreamType(skill, "hd")
		isHEVC := tuya.IsHEVC(skill, streamType)

		var videoInfo *tuya.VideoSkill
		for _, video := range skill.Videos {
			if video.StreamType == streamType {
				videoInfo = &video
				break
			}
		}

		if videoInfo != nil {
			if isHEVC {
				// H.265/HEVC
				videoSdp += "m=video 0 RTP/AVP 96\r\n"
				videoSdp += "a=rtpmap:96 H265/90000\r\n"
				videoSdp += "a=fmtp:96 profile-id=1\r\n"
			} else {
				// H.264
				videoSdp += "m=video 0 RTP/AVP 96\r\n"
				videoSdp += "a=rtpmap:96 H264/90000\r\n"
				videoSdp += "a=fmtp:96 " + h264Fmtp(ps) + "\r\n"
			}
		}
	} else {
		// Fallback in case no video stream is found
		videoSdp += "m=video 0 RTP/AVP 96\r\n"
		videoSdp += "a=rtpmap:96 H264/90000\r\n"
		videoSdp += "a=fmtp:96 " + h264Fmtp(ps) + "\r\n"
	}

	videoSdp += fmt.Sprintf("a=control:%s/video\r\n", baseURL)
	videoSdp += "a=recvonly\r\n"

	// Audio media description based on skill
	if skill != nil && len(skill.Audios) > 0 {
		audioInfo := skill.Audios[0] // Nehme ersten audio stream

		switch audioInfo.CodecType {
		// case 101: // PCML
		// 	audioSdp += "m=audio 0 RTP/AVP 97\r\n"
		// 	audioSdp += "a=rtpmap:97 L16/8000\r\n"
		case 101, 105: // PCML and PCMU
			audioSdp += "m=audio 0 RTP/AVP 0\r\n"
			audioSdp += "a=rtpmap:0 PCMU/8000\r\n"
		case 106: // PCMA
			audioSdp += "m=audio 0 RTP/AVP 8\r\n"
			audioSdp += "a=rtpmap:8 PCMA/8000\r\n"
		default:
			// Fallback
			audioSdp += "m=audio 0 RTP/AVP 0\r\n"
			audioSdp += "a=rtpmap:0 PCMU/8000\r\n"
		}
	} else {
		// Fallback in case no audio stream is found
		audioSdp += "m=audio 0 RTP/AVP 0\r\n"
		audioSdp += "a=rtpmap:0 PCMU/8000\r\n"
	}

	backchannelAudio := audioSdp
	backchannelAudio += fmt.Sprintf("a=control:%s/backchannel\r\n", baseURL)
	backchannelAudio += "a=sendonly\r\n"

	audioSdp += fmt.Sprintf("a=control:%s/audio\r\n", baseURL)
	audioSdp += "a=recvonly\r\n"

	// The AAC copy of the audio goes before the G.711 track: Home Assistant
	// takes the first audio track for HLS, and only AAC or MP3 (aac.go).
	if aac {
		videoSdp += aacSDP(baseURL + "/aac")
	}

	finalSdp := sdp + videoSdp + audioSdp

	// Only advertise a return channel when talkback is on: clients set up
	// whatever the description offers (ffmpeg and Home Assistant both do),
	// and without talkback nothing would use it. It is not what interrupts a
	// playing lullaby (issue #72): DPS 253 flipped without it as well, which
	// points at the webrtc session itself (see WebRTCBridge.SpeakerOff).
	if s.Talkback {
		finalSdp += backchannelAudio
	}

	return finalSdp
}

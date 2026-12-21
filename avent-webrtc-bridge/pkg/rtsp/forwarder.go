package rtsp

import (
	"avent-webrtc-bridge/pkg/core"
	"avent-webrtc-bridge/pkg/utils"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/pion/rtp"
)

// RTP transport mode (UDP or TCP)
type TransportMode int

const (
	TransportUDP TransportMode = iota
	TransportTCP               // Interleaved
)

type RTPForwarder struct {
	clients map[string]*RTPClient
	mutex   sync.RWMutex

	// Packet count
	firstVideoPacket bool
	firstAudioPacket bool

	// The source's last SPS and PPS (NAL units), injected ahead of an IDR
	// that comes without them and announced in the SDP (paramsets.go).
	spsNAL, ppsNAL []byte

	// Timestamp rebasing. The camera sends one constant RTP timestamp, so
	// video timestamps come from the wall clock, one per frame (every packet
	// of a frame must share one), and audio ones count samples.
	videoTs frameClock
	audioTs audioClock

	// Packets injected into the video stream (cached SPS/PPS) shift the
	// sequence numbers of everything after them.
	videoSeqOffset uint16

	// Whether an SPS and a PPS reached the clients since the last slice of
	// a coded picture that was not an IDR: an IDR then has its parameter
	// sets, and cached ones are injected ahead of it only when it has not.
	sentSPS bool
	sentPPS bool

	// The camera's Wi-Fi link swaps adjacent packets; restore order before
	// frames are stamped and forwarded.
	videoOrder *rtpReorderBuffer
	// videoOrderTimer gives up a gap at its deadline when no packet arrives
	// to do it, as when the lost packet ended a frame; nil until the first gap.
	videoOrderTimer *time.Timer

	// backchannelSink takes talkback audio from the clients; see
	// SetBackchannelSink.
	backchannelSink func(*rtp.Packet)

	// AACFFmpeg is the ffmpeg that encodes the AAC track (aac.go); "" leaves
	// the track out. AACLabel names the stream in its log lines.
	AACFFmpeg string
	AACLabel  string
	aac       *aacEncoder
	aacGen    uint64 // which encoder's frames are current
	aacClock  aacClock
	aacSeq    uint16
	// aacStarted: the AAC clients got their first frame (the silent one).
	aacStarted bool
	// aacRetry holds off a new encoder after one that failed; aacFailures
	// counts failures in a row (the wait doubles, and only the first is
	// logged as a warning). aacStarting: an encoder is being started, outside
	// the lock.
	aacRetry    time.Time
	aacFailures int
	aacStarting bool
	// aacALaw is the G.711 law of the encoder running or starting.
	aacALaw bool

	// Keyframe requests for clients that start playing (keyframe.go).
	// keyframeRequester asks the source for one; see SetKeyframeRequester.
	keyframeRequester func()
	keyframeWanted    bool      // a client started playing and no IDR came since
	keyframeAskedAt   time.Time // when the last request went out
	keyframeAsks      int       // requests made for the current wait
	keyframeGaveUp    bool      // the current wait used its requests, and said so
}

// aacRetryAfter is the wait after the given number of encoder failures in a
// row: 5 s, doubling, at most 5 minutes.
func aacRetryAfter(failures int) time.Duration {
	wait := 5 * time.Second
	for i := 1; i < failures && wait < 5*time.Minute; i++ {
		wait *= 2
	}
	return min(wait, 5*time.Minute)
}

type RTPClient struct {
	sessionID     string
	transportMode TransportMode

	// UDP transport - Outgoing connections (server -> client)
	videoConn *net.UDPConn // For sending video to client
	audioConn *net.UDPConn // For sending audio to client

	// UDP transport - Client addresses
	videoAddr *net.UDPAddr
	audioAddr *net.UDPAddr

	// UDP transport - Client ports
	videoRTPPort          int // Client's video receiving port
	audioRTPPort          int // Client's audio receiving port
	backchannelClientPort int // Client's backchannel sending port

	// UDP backchannel listeners (server side)
	backchannelListener     *net.UDPConn // Server's RTP listener for backchannel
	backchannelRTCPListener *net.UDPConn // Server's RTCP listener for backchannel
	backchannelServerPort   int          // Server's RTP listening port
	backchannelRTCPPort     int          // Server's RTCP listening port

	// control is the client's RTSP connection, closed when the client is
	// found dead so that it reconnects and its session ends at once.
	control net.Conn

	// TCP interleaved transport
	tcpConn             net.Conn
	videoRTPChannel     byte
	audioRTPChannel     byte
	backAudioRTPChannel byte
	// noVideo and noAudio mark a TCP client that did not set up that track
	// (AddTCPClientTracks): an unset channel is 0, the video's, so the channel
	// number cannot tell. Both false, the default, sends both, as before.
	noVideo, noAudio bool

	// The AAC track, only for a client that set it up (SetupAACTrack).
	aacOn         bool
	aacRTPChannel byte
	aacConn       *net.UDPConn

	lastActivity time.Time

	// playing is set by PLAY: media goes only to clients that asked for it,
	// although a UDP client is registered at SETUP (its backchannel needs it).
	playing bool

	// failing is set while sends to this client fail with an error that is
	// not a dead client's, so that streak is logged once, not per packet.
	failing bool

	// keyframeWaitSince is when the client started playing, until the first
	// IDR after it; zero otherwise. Only for the log line that says how long
	// the client waited for a picture.
	keyframeWaitSince time.Time
}

func NewRTPForwarder() *RTPForwarder {
	return &RTPForwarder{
		clients:          make(map[string]*RTPClient),
		firstVideoPacket: true,
		firstAudioPacket: true,
		videoOrder:       newRTPReorderBuffer(),
	}
}

// dialClientUDP opens a connected socket to a client's media port. The host is
// the source address of the client's RTSP connection, as RFC 2326 places it; a
// client-supplied destination= is not honoured, since that would let anyone
// aim the stream at a third party.
func dialClientUDP(ip net.IP, port int) (*net.UDPConn, error) {
	return net.DialUDP("udp", nil, &net.UDPAddr{IP: ip, Port: port})
}

// remoteIP returns the peer IP of a TCP connection, or nil when it is not one.
func remoteIP(conn net.Conn) net.IP {
	if conn == nil {
		return nil
	}
	if addr, ok := conn.RemoteAddr().(*net.TCPAddr); ok {
		return addr.IP
	}
	return nil
}

// AddUDPClient sends a client's media to the address its RTSP connection,
// control, comes from, or updates the ports of a client already added.
func (rf *RTPForwarder) AddUDPClient(sessionID string, control net.Conn, videoRTPPort, audioRTPPort int) error {
	ip := remoteIP(control)
	if ip == nil {
		return fmt.Errorf("no address to send UDP client %s its media", sessionID)
	}

	rf.mutex.Lock()
	defer rf.mutex.Unlock()

	client, exists := rf.clients[sessionID]
	if !exists {
		client = &RTPClient{sessionID: sessionID, transportMode: TransportUDP, control: control}
	}
	client.videoRTPPort = videoRTPPort
	client.audioRTPPort = audioRTPPort
	client.lastActivity = time.Now()

	if videoRTPPort > 0 && client.videoConn == nil {
		conn, err := dialClientUDP(ip, videoRTPPort)
		if err != nil {
			if !exists {
				client.close()
			}
			return fmt.Errorf("failed to create video UDP connection: %w", err)
		}
		client.videoAddr = conn.RemoteAddr().(*net.UDPAddr)
		client.videoConn = conn
	}
	if audioRTPPort > 0 && client.audioConn == nil {
		conn, err := dialClientUDP(ip, audioRTPPort)
		if err != nil {
			if !exists {
				client.close()
			}
			return fmt.Errorf("failed to create audio UDP connection: %w", err)
		}
		client.audioAddr = conn.RemoteAddr().(*net.UDPAddr)
		client.audioConn = conn
	}

	rf.clients[sessionID] = client
	core.Logger.Trace().Msgf("Added UDP RTP client %s at %v (video port:%d, audio port:%d)",
		sessionID, ip, videoRTPPort, audioRTPPort)
	return nil
}

// SetupUDPBackchannel opens the server-side RTP/RTCP ports for talkback audio.
// bindIP is the local address of the client's RTSP connection: the ports then
// live on the same interface the client already reached (loopback when the
// RTSP server is bound to localhost) instead of on every interface, where
// anyone could push audio to the camera speaker. nil keeps the old 0.0.0.0.
func (rf *RTPForwarder) SetupUDPBackchannel(sessionID string, clientPort int, bindIP net.IP) (int, error) {
	rf.mutex.Lock()
	defer rf.mutex.Unlock()

	client, exists := rf.clients[sessionID]
	if !exists {
		return 0, fmt.Errorf("client %s not found", sessionID)
	}

	if client.transportMode != TransportUDP {
		return 0, fmt.Errorf("client %s is not using UDP transport", sessionID)
	}

	// Store client's backchannel port
	client.backchannelClientPort = clientPort

	// If listeners already exist, return existing port
	if client.backchannelListener != nil {
		return client.backchannelServerPort, nil
	}

	// Allocate consecutive ports for RTP/RTCP
	portPair, err := utils.DefaultPortAllocator.GetConsecutiveUDPPorts(bindIP, 10)
	if err != nil {
		return 0, fmt.Errorf("failed to allocate UDP ports for backchannel: %v", err)
	}

	// Store listeners and ports
	client.backchannelListener = portPair.RTPListener
	client.backchannelRTCPListener = portPair.RTCPListener
	client.backchannelServerPort = portPair.RTPPort
	client.backchannelRTCPPort = portPair.RTCPPort

	// Start goroutines to handle incoming packets
	go rf.handleUDPBackchannelRTP(sessionID, client.backchannelListener, remoteIP(client.control))
	go rf.handleUDPBackchannelRTCP(client.backchannelRTCPListener)

	core.Logger.Trace().Msgf("Setup UDP backchannel for client %s (client ports:%d-%d, server ports:%d-%d)",
		sessionID, clientPort, clientPort+1, portPair.RTPPort, portPair.RTCPPort)

	return portPair.RTPPort, nil
}

// Play starts sending media to a client registered at SETUP. It reports
// whether the forwarder knew the client.
func (rf *RTPForwarder) Play(sessionID string) bool {
	rf.mutex.Lock()
	defer rf.mutex.Unlock()
	client, ok := rf.clients[sessionID]
	if ok && !client.playing {
		client.playing = true
		rf.clientStartedLocked(client, time.Now())
	}
	return ok
}

// AddTCPClient adds an interleaved client, at PLAY, and starts its media,
// on both the video and the G.711 track.
func (rf *RTPForwarder) AddTCPClient(sessionID string, conn net.Conn, videoRTPChannel, audioRTPChannel, backAudioRTPChannel byte) error {
	return rf.AddTCPClientTracks(sessionID, conn, videoRTPChannel, audioRTPChannel, backAudioRTPChannel, true, true)
}

// AddTCPClientTracks is AddTCPClient for a client that set up only some of
// the tracks: video and audio say which, and a track it did not set up gets
// nothing. The flags are set with the client, before any media reaches it.
func (rf *RTPForwarder) AddTCPClientTracks(sessionID string, conn net.Conn, videoRTPChannel, audioRTPChannel, backAudioRTPChannel byte, video, audio bool) error {
	rf.mutex.Lock()
	defer rf.mutex.Unlock()

	// Check if client already exists, update it
	if existingClient, exists := rf.clients[sessionID]; exists {
		core.Logger.Trace().Msgf("TCP client %s already exists, updating channels (video:%d->%d, audio:%d->%d, back:%d->%d)",
			sessionID, existingClient.videoRTPChannel, videoRTPChannel, existingClient.audioRTPChannel, audioRTPChannel, existingClient.backAudioRTPChannel, backAudioRTPChannel)
		existingClient.videoRTPChannel = videoRTPChannel
		existingClient.audioRTPChannel = audioRTPChannel
		existingClient.backAudioRTPChannel = backAudioRTPChannel
		existingClient.noVideo, existingClient.noAudio = !video, !audio
		existingClient.lastActivity = time.Now()
		if !existingClient.playing {
			existingClient.playing = true
			rf.clientStartedLocked(existingClient, existingClient.lastActivity)
		}
		return nil
	}

	client := &RTPClient{
		sessionID:           sessionID,
		transportMode:       TransportTCP,
		tcpConn:             conn,
		control:             conn,
		videoRTPChannel:     videoRTPChannel,
		audioRTPChannel:     audioRTPChannel,
		backAudioRTPChannel: backAudioRTPChannel,
		noVideo:             !video,
		noAudio:             !audio,
		lastActivity:        time.Now(),
		playing:             true, // added at PLAY
	}

	rf.clients[sessionID] = client
	rf.clientStartedLocked(client, client.lastActivity)

	core.Logger.Trace().Msgf("Added TCP RTP client %s (video channel:%d, audio channel:%d, back audio channel:%d)",
		sessionID, videoRTPChannel, audioRTPChannel, backAudioRTPChannel)
	return nil
}

// close releases the sockets the forwarder opened for a client. The RTSP
// connection of a TCP client belongs to the server and is left alone.
func (c *RTPClient) close() {
	for _, conn := range []*net.UDPConn{c.videoConn, c.audioConn, c.aacConn, c.backchannelListener, c.backchannelRTCPListener} {
		if conn != nil {
			_ = conn.Close()
		}
	}
}

func (rf *RTPForwarder) RemoveClient(sessionID string) {
	rf.mutex.Lock()
	defer rf.mutex.Unlock()

	if client, exists := rf.clients[sessionID]; exists {
		client.close()
		delete(rf.clients, sessionID)
		core.Logger.Trace().Msgf("Removed RTP client %s", sessionID)
		rf.stopAACIfUnusedLocked()
	}
}

// SetupAACTrack gives a client the AAC track: on the interleaved channel for
// TCP, to udpPort at the address of its RTSP connection for UDP (as the other
// tracks). The client must have been added already.
func (rf *RTPForwarder) SetupAACTrack(sessionID string, channel byte, udpPort int) error {
	rf.mutex.Lock()
	defer rf.mutex.Unlock()

	client, exists := rf.clients[sessionID]
	if !exists {
		return fmt.Errorf("client %s not found", sessionID)
	}
	if client.transportMode == TransportUDP && client.aacConn == nil {
		if udpPort <= 0 {
			return fmt.Errorf("client %s: no UDP port for the AAC track", sessionID)
		}
		ip := remoteIP(client.control)
		if ip == nil {
			return fmt.Errorf("no address to send UDP client %s its AAC track", sessionID)
		}
		conn, err := dialClientUDP(ip, udpPort)
		if err != nil {
			return fmt.Errorf("failed to create AAC UDP connection: %w", err)
		}
		client.aacConn = conn
	}
	client.aacRTPChannel = channel
	client.aacOn = true
	return nil
}

// encodeAACLocked hands one G.711 payload to the AAC encoder, starting one
// when a client has the track. Callers hold rf.mutex.
func (rf *RTPForwarder) encodeAACLocked(packet *rtp.Packet) {
	if rf.AACFFmpeg == "" || !rf.hasAACClientLocked() {
		return
	}
	// Only PCMU (0) and PCMA (8) are G.711; anything else, such as Opus
	// from a WebRTC session, would come out of the encoder as noise.
	if packet.PayloadType != 0 && packet.PayloadType != 8 {
		return
	}
	alaw := packet.PayloadType == 8
	if (rf.aac != nil || rf.aacStarting) && alaw != rf.aacALaw {
		// The law changed, as when the cloud takes over from the LAN, which
		// tags everything PCMU: a new encoder, on the same timeline, since
		// the clients stay. One still starting is dropped by its generation,
		// and the next packet starts the new one.
		law := "PCMU"
		if alaw {
			law = "PCMA"
		}
		core.Logger.Info().Msgf("Audio for %s changed to %s: restarting its AAC encoder", rf.AACLabel, law)
		rf.closeAACLocked()
		rf.aacGen++
		rf.aacALaw = alaw
	}
	if rf.aac == nil {
		if rf.aacStarting || time.Now().Before(rf.aacRetry) {
			return
		}
		// ffmpeg is started outside the lock, which every packet of the
		// stream needs; the audio until it runs goes without AAC.
		rf.aacGen++
		rf.aacStarting = true
		rf.aacALaw = alaw
		go rf.startAAC(rf.aacGen, alaw)
		return
	}
	rf.aac.Write(packet.Payload)
}

// startAAC starts encoder gen and hands it to the forwarder, unless the
// forwarder moved on meanwhile (no AAC client left, or a newer encoder).
func (rf *RTPForwarder) startAAC(gen uint64, alaw bool) {
	enc, err := newAACEncoder(rf.AACFFmpeg, alaw,
		func(frame []byte) { rf.forwardAAC(gen, frame) },
		func(stderr string) { rf.aacStopped(gen, stderr) })
	rf.mutex.Lock()
	defer rf.mutex.Unlock()
	rf.aacStarting = false
	if rf.aacGen != gen || !rf.hasAACClientLocked() {
		// The forwarder moved on (a law change, no AAC client left): this
		// start, failed or not, is not the current one and counts for nothing.
		if err == nil {
			enc.Close()
		}
		return
	}
	if err != nil {
		rf.aacFailedLocked("could not start: " + err.Error())
		return
	}
	select {
	case <-enc.done:
		// ffmpeg exited before this could take the lock: its aacStopped
		// found no encoder and counted nothing, so the failure is counted
		// here, and the dead one is not installed.
		why := "exited at once"
		if enc.stderr != nil {
			if msg := strings.TrimSpace(enc.stderr.String()); msg != "" {
				why += ": " + msg
			}
		}
		rf.aacFailedLocked(why)
		return
	default:
	}
	rf.aac = enc
}

// aacFailedLocked holds off the next encoder for longer each failure in a
// row and warns only about the first. Callers hold rf.mutex.
func (rf *RTPForwarder) aacFailedLocked(why string) {
	rf.aacFailures++
	wait := aacRetryAfter(rf.aacFailures)
	rf.aacRetry = time.Now().Add(wait)
	if rf.aacFailures == 1 {
		core.Logger.Warn().Msgf("AAC encoder for %s stopped (%s); trying again in %v, then less often while it keeps failing", rf.AACLabel, why, wait)
	} else {
		core.Logger.Debug().Msgf("AAC encoder for %s failed again (%s); next try in %v", rf.AACLabel, why, wait)
	}
}

func (rf *RTPForwarder) hasAACClientLocked() bool {
	for _, client := range rf.clients {
		if client.aacOn {
			return true
		}
	}
	return false
}

// stopAACIfUnusedLocked ends the encoder once no client has the AAC track;
// the next client starts a new timeline. An encoder that stopped by itself
// is replaced on the same timeline: its clients are still listening.
func (rf *RTPForwarder) stopAACIfUnusedLocked() {
	if !rf.hasAACClientLocked() {
		rf.closeAACLocked()
		rf.aacClock = aacClock{}
		rf.aacStarted = false
	}
}

func (rf *RTPForwarder) closeAACLocked() {
	if rf.aac != nil {
		rf.aac.Close()
		rf.aac = nil
		rf.aacGen++
	}
}

// aacStopped runs when an encoder's ffmpeg is gone. One that was not closed
// on purpose is logged and replaced, after a pause, on the next audio.
func (rf *RTPForwarder) aacStopped(gen uint64, stderr string) {
	rf.mutex.Lock()
	defer rf.mutex.Unlock()
	if rf.aac == nil || rf.aacGen != gen {
		return
	}
	rf.closeAACLocked()
	if stderr == "" {
		stderr = "no message"
	}
	rf.aacFailedLocked(stderr)
}

// forwardAAC sends one encoded frame to every client with the AAC track.
func (rf *RTPForwarder) forwardAAC(gen uint64, frame []byte) {
	rf.mutex.Lock()
	defer rf.mutex.Unlock()
	if rf.aac == nil || rf.aacGen != gen {
		return // a stopped encoder's last frames
	}
	rf.aacStarted = true
	if rf.aacFailures > 0 {
		core.Logger.Info().Msgf("AAC encoder for %s runs again", rf.AACLabel)
		rf.aacFailures = 0
	}
	rf.sendAACLocked(frame)
}

// sendAACLocked stamps one AAC frame and sends it to every playing client
// with the track. Callers hold rf.mutex.
func (rf *RTPForwarder) sendAACLocked(frame []byte) {
	rf.aacSeq++
	data, err := aacPacket(frame, rf.aacSeq, rf.aacClock.next(time.Now()), aacSSRC).Marshal()
	if err != nil {
		return
	}
	// A client that set up only the AAC track never meets forward()'s dead
	// client check (it has no socket for the other tracks), so this path
	// removes the dead ones itself, as forward() does.
	var dead []string
	for sessionID, client := range rf.clients {
		if !client.aacOn || !client.playing {
			continue
		}
		var err error
		if client.transportMode == TransportUDP && client.aacConn != nil {
			_, err = client.aacConn.Write(data)
		} else if client.transportMode == TransportTCP && client.tcpConn != nil {
			err = rf.sendInterleavedRTP(client.tcpConn, client.aacRTPChannel, data)
		}
		if err == nil {
			continue
		}
		if isDeadClientError(err) {
			dead = append(dead, sessionID)
		} else {
			core.Logger.Debug().Err(err).Msgf("Error forwarding AAC to client %s", sessionID)
		}
	}
	rf.removeDeadClientsLocked(dead, "AAC")
}

// startAACLocked sends the AAC clients a silent frame with the first video
// packet once an encoder runs (aacSilentFrame); the encoder's frames follow.
// Without a running encoder (no G.711 yet, or a back-off after a failure) no
// AAC would follow it, and the clients would keep an empty audio track.
// Callers hold rf.mutex.
func (rf *RTPForwarder) startAACLocked() {
	if rf.aacStarted || rf.aac == nil || !rf.hasAACClientLocked() {
		return
	}
	rf.aacStarted = true
	rf.sendAACLocked(aacSilentFrame)
	rf.aacClock.resync = true
}

// tcpWriteTimeout bounds one interleaved write. Packets go to every client in
// turn with the forwarder locked, so a client that stops reading would
// otherwise stall all of them, and the LAN source with them. The bound is the
// trade-off: a stalled viewer can still hold the others up for this long
// before it is dropped, while a shorter one drops viewers on a busy host for
// a hiccup (a dropped Frigate ffmpeg is a recording gap). go2rtc gives up on
// a silent source after 5 s, which is as long as this can afford to be.
var tcpWriteTimeout = 5 * time.Second

// isDeadClientError reports whether a client is gone for good rather than hit
// by a transient failure worth logging. A UDP client that closed its socket
// answers with ICMP port unreachable, which a connected socket reports as
// ECONNREFUSED on every later packet; a TCP client that stopped reading runs
// into the write deadline.
func isDeadClientError(err error) bool {
	return errors.Is(err, syscall.EPIPE) ||
		errors.Is(err, syscall.ECONNRESET) ||
		errors.Is(err, syscall.ECONNREFUSED) ||
		errors.Is(err, net.ErrClosed) ||
		errors.Is(err, io.ErrClosedPipe) ||
		errors.Is(err, os.ErrDeadlineExceeded)
}

// send writes one marshalled packet to a client on the video or audio track.
// sent is false when the client has no socket for that track (a UDP client
// that set up only one of them), so nothing was written.
func (rf *RTPForwarder) send(client *RTPClient, video bool, data []byte) (sent bool, err error) {
	if client.transportMode == TransportTCP {
		if client.tcpConn == nil {
			return false, nil
		}
		channel := client.audioRTPChannel
		if video {
			channel = client.videoRTPChannel
		}
		if (video && client.noVideo) || (!video && client.noAudio) {
			return false, nil // a track it did not set up
		}
		return true, rf.sendInterleavedRTP(client.tcpConn, channel, data)
	}
	conn := client.audioConn
	if video {
		conn = client.videoConn
	}
	if conn == nil {
		return false, nil
	}
	_, err = conn.Write(data)
	return true, err
}

// forward sends one marshalled packet to every client and drops the ones that
// are gone. Callers hold rf.mutex for writing.
func (rf *RTPForwarder) forward(data []byte, video bool) {
	track := "audio"
	if video {
		track = "video"
	}
	var dead []string
	for sessionID, client := range rf.clients {
		if !client.playing {
			continue
		}
		client.lastActivity = time.Now()
		sent, err := rf.send(client, video, data)
		if err != nil {
			if isDeadClientError(err) {
				dead = append(dead, sessionID)
			} else if !client.failing {
				// A remote client off the network (EHOSTUNREACH, ENETUNREACH)
				// fails every packet until it comes back or its session ends.
				client.failing = true
				core.Logger.Warn().Err(err).Msgf("Cannot send %s to client %s, not logging again until it recovers", track, sessionID)
			}
			continue
		}
		if !sent { // no socket for this track: nothing tried, nothing recovered
			continue
		}
		if client.failing {
			client.failing = false
			core.Logger.Info().Msgf("Sending to client %s again", sessionID)
		}
		if video && rf.firstVideoPacket {
			rf.firstVideoPacket = false
			core.Logger.Trace().Msgf("Sent the first video packet to client %s", sessionID)
		} else if !video && rf.firstAudioPacket {
			rf.firstAudioPacket = false
			core.Logger.Trace().Msgf("Sent the first audio packet to client %s", sessionID)
		}
	}

	rf.removeDeadClientsLocked(dead, track)
}

// removeDeadClientsLocked drops the clients a send found gone for good.
// Callers hold rf.mutex.
func (rf *RTPForwarder) removeDeadClientsLocked(dead []string, track string) {
	for _, sessionID := range dead {
		client := rf.clients[sessionID]
		core.Logger.Info().Msgf("Removing dead %s client %s", track, sessionID)
		client.close()
		// Its RTSP connection goes too. A stalled or broken interleaved
		// stream cannot be resumed, and a UDP client that refuses packets
		// would otherwise keep its session, and the stream, up until its
		// own timeout. Ending the connection ends the session at once, and
		// a client still alive reconnects.
		if client.control != nil {
			_ = client.control.Close()
		}
		delete(rf.clients, sessionID)
	}
	if len(dead) > 0 {
		rf.stopAACIfUnusedLocked()
	}
}

func (rf *RTPForwarder) getNALType(packet *rtp.Packet) byte {
	if len(packet.Payload) == 0 {
		return 0
	}
	nalType := packet.Payload[0] & 0x1F
	if nalType == 28 && len(packet.Payload) > 1 {
		// FU-A: real NAL type is in second byte, only on start bit
		if packet.Payload[1]&0x80 != 0 {
			return packet.Payload[1] & 0x1F
		}
		return 0
	}
	return nalType
}

// cacheSTAP keeps the SPS and PPS an STAP-A (type 24) aggregates.
func (rf *RTPForwarder) cacheSTAP(packet *rtp.Packet) {
	payload := packet.Payload[1:] // skip STAP-A header byte
	for len(payload) > 2 {
		nalSize := int(payload[0])<<8 | int(payload[1])
		payload = payload[2:]
		if nalSize == 0 || nalSize > len(payload) {
			break
		}
		rf.noteParameterSetLocked(payload[0]&0x1F, payload[:nalSize])
		payload = payload[nalSize:]
	}
}

// ForwardVideoPacket restores sequence order, then restamps each H.264 RTP
// packet (one timestamp per frame, sequence numbers shifted past injected
// packets), injects the cached SPS/PPS ahead of each IDR, and sends it to
// every client.
func (rf *RTPForwarder) ForwardVideoPacket(packet *rtp.Packet) {
	// Write lock: this mutates forwarder state, and forwardVideoData may
	// remove dead clients from the map.
	rf.mutex.Lock()
	defer rf.mutex.Unlock()

	now := time.Now()
	for _, ready := range rf.videoOrder.Push(packet, now) {
		rf.forwardOrderedVideo(ready)
	}
	rf.armVideoOrderLocked(now)
}

// armVideoOrderLocked sets the timer for the gap the buffer waits on, or stops
// it when nothing is held; the caller holds mutex.
func (rf *RTPForwarder) armVideoOrderLocked(now time.Time) {
	deadline, waiting := rf.videoOrder.Deadline()
	switch {
	case !waiting:
		if rf.videoOrderTimer != nil {
			rf.videoOrderTimer.Stop()
		}
	case rf.videoOrderTimer == nil:
		rf.videoOrderTimer = time.AfterFunc(deadline.Sub(now), rf.releaseVideoGap)
	default:
		rf.videoOrderTimer.Reset(deadline.Sub(now))
	}
}

// releaseVideoGap forwards what a gap held once its wait has passed. It may
// run after a reset, when the buffer holds nothing and it does nothing.
func (rf *RTPForwarder) releaseVideoGap() {
	rf.mutex.Lock()
	defer rf.mutex.Unlock()
	now := time.Now()
	for _, ready := range rf.videoOrder.Release(now) {
		rf.forwardOrderedVideo(ready)
	}
	rf.armVideoOrderLocked(now)
}

// forwardOrderedVideo stamps and forwards one in-order packet; the caller holds mutex.
func (rf *RTPForwarder) forwardOrderedVideo(packet *rtp.Packet) {
	// The clock and the parameter-set cache run whether or not anyone
	// watches: the first viewer still needs the SPS and PPS that came before.
	packet.Timestamp = rf.videoTs.timestamp(packet.Marker, 90000)
	packet.SequenceNumber += rf.videoSeqOffset

	nalType := rf.getNALType(packet)

	// Cache SPS (7), PPS (8), and STAP-A (24) which may contain both
	switch nalType {
	case 7, 8:
		rf.noteParameterSetLocked(nalType, packet.Payload)
	case 24:
		rf.cacheSTAP(packet)
	}

	if len(rf.clients) == 0 {
		return
	}
	rf.noteVideoLocked(packet, nalType, time.Now())

	switch nalType {
	case 1: // a slice of a picture that is not an IDR: the parameter sets sent so far precede it
		rf.sentSPS, rf.sentPPS = false, false
	case 7:
		rf.sentSPS = true
	case 8:
		rf.sentPPS = true
	case 24:
		rf.sentSPS = rf.sentSPS || stapCarries(packet, 7)
		rf.sentPPS = rf.sentPPS || stapCarries(packet, 8)
	}

	// An IDR (5) that has not had an SPS and a PPS since the last coded
	// picture gets the cached ones ahead of it, for a viewer that joined since
	// they last came. They belong to the IDR's access unit, so they take its
	// timestamp and get their own sequence numbers. Never a second copy: the
	// monitors send both ahead of every IDR, and Apple's WebRTC decoder takes
	// the SPS and PPS that open an access unit as its parameter sets and the
	// rest as picture data (nalu_rewriter.cc in WebKit), so the repeated pair
	// reached VideoToolbox as part of the picture, which refused every IDR: a
	// black picture in Safari and the Home Assistant app on iOS, with the video
	// flowing. Whether they came is not told by the timestamp: the monitors
	// mark the SPS and the PPS, which the frame clock takes as the end of a
	// frame, so they get timestamps of their own. An IDR in several slices
	// gets them once.
	if nalType == 5 && !(rf.sentSPS && rf.sentPPS) && rf.spsNAL != nil && rf.ppsNAL != nil {
		core.Logger.Trace().Msg("Injecting the cached SPS and PPS ahead of an IDR that came without them")
		for _, nal := range [][]byte{rf.spsNAL, rf.ppsNAL} {
			injected := &rtp.Packet{Header: packet.Header, Payload: append([]byte(nil), nal...)}
			injected.Marker = false
			injected.Extension, injected.Extensions = false, nil
			rf.forwardVideoData(injected)
			packet.SequenceNumber++
			rf.videoSeqOffset++
		}
		rf.sentSPS, rf.sentPPS = true, true
	}

	rf.forwardVideoData(packet)
	rf.startAACLocked()
}

func (rf *RTPForwarder) forwardVideoData(packet *rtp.Packet) {
	data, err := packet.Marshal()
	if err != nil {
		core.Logger.Error().Err(err).Msg("Error marshaling video RTP packet")
		return
	}
	rf.forward(data, true)
}

// ForwardAudioPacket restamps a G.711 RTP packet by its samples and sends it
// to every client, and to the AAC encoder when a client has that track.
func (rf *RTPForwarder) ForwardAudioPacket(packet *rtp.Packet) {
	rf.mutex.Lock()
	defer rf.mutex.Unlock()

	// G.711 (PCMU 0, PCMA 8) carries one sample per byte at 8 kHz. Anything
	// else is stamped from the wall clock.
	samples := -1
	if packet.PayloadType == 0 || packet.PayloadType == 8 {
		samples = len(packet.Payload)
	}
	packet.Timestamp = rf.audioTs.timestamp(samples, 8000)

	if len(rf.clients) == 0 {
		return
	}
	rf.encodeAACLocked(packet)

	data, err := packet.Marshal()
	if err != nil {
		core.Logger.Error().Err(err).Msg("Error marshaling audio RTP packet")
		return
	}
	rf.forward(data, false)
}

// Stop drops every client and forgets the media state, so the stream that
// owns the forwarder starts its next session clean.
func (rf *RTPForwarder) Stop() {
	rf.mutex.Lock()
	defer rf.mutex.Unlock()

	for sessionID, client := range rf.clients {
		client.close()
		delete(rf.clients, sessionID)
	}
	rf.stopAACIfUnusedLocked()
	// No client survives a stop, so the clocks may start over too, and no
	// one waits for a keyframe any more.
	rf.resetSourceLocked()
	rf.keyframeWanted = false
	rf.videoTs, rf.audioTs = frameClock{}, audioClock{}

	core.Logger.Trace().Msg("RTPForwarder stopped and all clients cleared")
}

// ResetMedia forgets what belonged to the source that fed the forwarder so
// far (its parameter sets and sequence offset), keeping the clients, as when
// the cloud takes over from a failed LAN attempt. The clocks keep running:
// they follow the wall clock, so timestamps stay monotonic for the clients
// that stay attached across the change of source.
func (rf *RTPForwarder) ResetMedia() {
	rf.mutex.Lock()
	defer rf.mutex.Unlock()
	rf.resetSourceLocked()
	rf.videoTs.open = false // the old source's last picture ends here
}

func (rf *RTPForwarder) resetSourceLocked() {
	rf.firstVideoPacket = true
	rf.firstAudioPacket = true
	rf.spsNAL, rf.ppsNAL = nil, nil
	rf.videoSeqOffset = 0
	rf.sentSPS, rf.sentPPS = false, false
	rf.resetVideoOrderLocked()
	// Requests made of the old source say nothing about the next one: a
	// client still waiting has the next source asked afresh.
	rf.keyframeAskedAt = time.Time{}
	rf.keyframeAsks = 0
	rf.keyframeGaveUp = false
}

// ResetVideoOrder forgets the packets held for reordering, for a new session
// that feeds the same clients; the caller must not hold mutex.
func (rf *RTPForwarder) ResetVideoOrder() {
	rf.mutex.Lock()
	defer rf.mutex.Unlock()
	rf.resetVideoOrderLocked()
}

func (rf *RTPForwarder) resetVideoOrderLocked() {
	rf.videoOrder.Reset()
	if rf.videoOrderTimer != nil {
		rf.videoOrderTimer.Stop()
	}
}

// SetBackchannelSink sets where talkback audio from the clients goes: the
// stream's current WebRTC bridge.
func (rf *RTPForwarder) SetBackchannelSink(sink func(*rtp.Packet)) {
	rf.mutex.Lock()
	rf.backchannelSink = sink
	rf.mutex.Unlock()
}

// ForwardBackchannel hands one talkback packet from a client to the sink.
// A packet with no payload carries no voice and is dropped: ffmpeg, which Home
// Assistant runs for a still image, sends one to every server RTP port after
// SETUP to open the way through NAT, and taken for audio it opened a two-way
// session that pauses a playing lullaby (issue #72).
func (rf *RTPForwarder) ForwardBackchannel(packet *rtp.Packet) {
	if len(packet.Payload) == 0 {
		return
	}
	rf.mutex.RLock()
	sink := rf.backchannelSink
	rf.mutex.RUnlock()
	if sink != nil {
		sink(packet)
	}
}

func (rf *RTPForwarder) GetClientCount() int {
	rf.mutex.RLock()
	defer rf.mutex.RUnlock()
	return len(rf.clients)
}

func (rf *RTPForwarder) CleanupInactiveClients(timeout time.Duration) {
	rf.mutex.Lock()
	defer rf.mutex.Unlock()

	now := time.Now()
	var toRemove []string

	for sessionID, client := range rf.clients {
		if now.Sub(client.lastActivity) > timeout {
			toRemove = append(toRemove, sessionID)
		}
	}

	for _, sessionID := range toRemove {
		if client, exists := rf.clients[sessionID]; exists {
			client.close()
			delete(rf.clients, sessionID)
			core.Logger.Trace().Msgf("Cleaned up inactive RTP client %s", sessionID)
		}
	}
	rf.stopAACIfUnusedLocked()
}

// handleUDPBackchannelRTP passes on return audio sent from peer, the address of
// the client's RTSP connection, and drops the rest. UDP carries no session, so
// without this any host that can reach the port could talk into the room.
func (rf *RTPForwarder) handleUDPBackchannelRTP(sessionID string, listener *net.UDPConn, peer net.IP) {
	defer listener.Close()

	buffer := make([]byte, 1500)
	warned := false

	for {
		n, from, err := listener.ReadFromUDP(buffer)
		if err != nil {
			if !strings.Contains(err.Error(), "closed") {
				core.Logger.Error().Err(err).Msgf("Error reading UDP RTP backchannel for client %s", sessionID)
			}
			break
		}
		if peer == nil || from == nil || !from.IP.Equal(peer) {
			if !warned {
				warned = true
				var source net.IP
				if from != nil {
					source = from.IP
				}
				core.Logger.Warn().Msgf("Dropping return audio for RTSP client %s from %v, which is not the address of its RTSP connection", sessionID, source)
			}
			continue
		}

		// Parse RTP packet
		packet := &rtp.Packet{}
		if err := packet.Unmarshal(buffer[:n]); err != nil {
			continue
		}

		rf.ForwardBackchannel(packet)
	}
}

func (rf *RTPForwarder) handleUDPBackchannelRTCP(listener *net.UDPConn) {
	defer listener.Close()

	buffer := make([]byte, 1500)

	for {
		_, _, err := listener.ReadFromUDP(buffer)
		if err != nil {
			// Ignore
			break
		}

		// Simply discard RTCP packets
	}
}

func (rf *RTPForwarder) sendInterleavedRTP(conn net.Conn, channel byte, rtpData []byte) error {
	// Interleaved format: $ + channel + length(2 bytes) + RTP data
	header := make([]byte, 4)
	header[0] = '$'                     // Magic byte
	header[1] = channel                 // Channel number
	header[2] = byte(len(rtpData) >> 8) // Length high byte
	header[3] = byte(len(rtpData))      // Length low byte

	// Send header + data in one write to avoid fragmentation
	fullPacket := append(header, rtpData...)

	// The deadline is lifted afterwards: the RTSP responses written on this
	// connection must not inherit an expired one once media stops.
	if err := conn.SetWriteDeadline(time.Now().Add(tcpWriteTimeout)); err != nil {
		return err
	}
	_, err := conn.Write(fullPacket)
	if err == nil {
		err = conn.SetWriteDeadline(time.Time{})
	}
	return err
}

// frameClock stamps video packets with the wall clock, once per frame. A frame
// runs from its first packet to the one carrying the RTP marker bit; if that
// packet is lost, a frame is closed anyway after maxFrameSpan so the next one
// does not inherit its timestamp.
type frameClock struct {
	started   bool
	wallStart time.Time
	open      bool
	frameWall time.Time
	frameTs   uint32
}

const maxFrameSpan = 100 * time.Millisecond

// timestamp returns the RTP timestamp for the next video packet. marker is
// the packet's RTP marker bit, which ends the current frame.
func (c *frameClock) timestamp(marker bool, clockRate int) uint32 {
	now := time.Now()
	if !c.started {
		c.started = true
		c.wallStart = now
		c.frameWall = now
	} else if !c.open || now.Sub(c.frameWall) > maxFrameSpan {
		ts := rtpTicks(now.Sub(c.wallStart), clockRate)
		// Keep frames strictly increasing; the int32 difference survives wraparound.
		if int32(ts-c.frameTs) <= 0 {
			ts = c.frameTs + 1
		}
		c.frameTs = ts
		c.frameWall = now
	}
	c.open = !marker
	return c.frameTs
}

// audioClock stamps audio packets by the samples they carry, which is what a
// continuous stream needs: the timestamp says when the audio was recorded,
// not when its packet arrived. Packets reach the bridge in bursts (WebRTC
// jitter, KCP retransmits), and wall-clock stamps gave a burst nearly one
// timestamp. When the count falls behind the wall clock by more than
// audioMaxLag (a silence, or packets lost on the way) it catches up at once
// instead of pretending no time passed. Within that, an offset beyond
// audioSlewFrom either way (the monitor's sample clock drifting from the
// host's, a burst after a stall, a few lost packets) is steered back by one
// tick per packet: well above crystal drift, and too small to hear. The
// timestamps never step back.
type audioClock struct {
	started   bool
	wallStart time.Time
	next      uint32 // timestamp of the next packet
}

const (
	audioMaxLag   = time.Second
	audioSlewFrom = 100 * time.Millisecond
)

// timestamp returns the RTP timestamp of a packet carrying samples samples, or
// the wall-clock time when samples is negative (an unknown codec).
func (c *audioClock) timestamp(samples, clockRate int) uint32 {
	return c.stamp(time.Now(), samples, clockRate)
}

func (c *audioClock) stamp(now time.Time, samples, clockRate int) uint32 {
	if !c.started {
		c.started = true
		c.wallStart = now
		c.next = 0
	}
	wall := rtpTicks(now.Sub(c.wallStart), clockRate)
	maxLag := int32(rtpTicks(audioMaxLag, clockRate))
	if samples < 0 || int32(wall-c.next) > maxLag {
		c.next = wall
	}
	ts := c.next
	if samples > 0 {
		step := uint32(samples)
		slew := int32(rtpTicks(audioSlewFrom, clockRate))
		switch ahead := int32(c.next - wall); {
		case ahead > slew && step > 1:
			step--
		case ahead < -slew:
			step++
		}
		c.next += step
	}
	return ts
}

// rtpTicks converts elapsed time to RTP clock ticks, wrapping at 2^32 the way
// RTP timestamps do. It uses integer arithmetic because the Go spec leaves a
// float-to-uint32 conversion past the uint32 range implementation-dependent,
// and at 90 kHz the clock passes that range after about 13 hours.
func rtpTicks(elapsed time.Duration, clockRate int) uint32 {
	secs := uint64(elapsed / time.Second)
	frac := uint64(elapsed % time.Second)
	return uint32(secs*uint64(clockRate) + frac*uint64(clockRate)/uint64(time.Second))
}

package lan

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"sync"
	"sync/atomic"
	"time"
)

// Talkback over the session's own transport, the way the Philips app talks
// (its libThingCameraSDK.so, app 1.9.1, read without a monitor; WHITEPAPER
// section 21): command 8 (IOCtrlAudioSpeaker) opens and closes the
// speaker on the control conversation, and the audio goes out in frames of
// its own on P2P channel 2. The format follows the monitor's answer to
// QueryAudioInfo (command 2), which the startup sequence already asks for.
// Tried on 01-12-2026 on an SCD923 (Tuya LAN 3.3, talk protocol 1.1) and an
// SCD951 (3.4, talk protocol 1.2): both answered 16 kHz PCM, took the talk
// on conversation 2 and played it.

// Control commands this file sends or reads.
const (
	cmdQueryAudioInfo  = 2
	cmdAudioSpeaker    = 8
	cmdProtocolVersion = 10

	// commandHeaderLen is magic, requestId, type, cmd (u16), sub (u16) and
	// the payload length, all little-endian.
	commandHeaderLen = 20
	commandResponse  = 1

	// The operations command 8 carries after its channel word.
	speakerStart = 0
	speakerStop  = 1

	// firstTalkRequest is the first requestId a talk uses: the startup
	// sequence takes 0 to 6, as the app's counter does before a talk.
	firstTalkRequest = 7
)

// Talk audio codecs (Thing_AV_CODEC_ID).
const (
	CodecPCM   = 0x81 // signed 16-bit little-endian
	CodecG711U = 0x85
)

const (
	// talkChannel is the P2P channel the app sends talk frames on.
	talkChannel = 2
	// talkFrameHeaderLen is magic, requestId, codec, sample, databits and
	// channel indexes, a millisecond clock and the data length.
	talkFrameHeaderLen = 32
	// talkChunkBytes is how much audio one frame carries, as the app cuts it.
	talkChunkBytes = 320
	// talkQueueChunks bounds the audio waiting to go out: half a second of
	// 16 kHz PCM. A sender that falls further behind drops, rather than let
	// the delay grow.
	talkQueueChunks = 50
)

// talkReplyTimeout is how long StartTalk waits for the monitor's answer, as
// long as the app waits. A variable so tests can shorten it.
var talkReplyTimeout = 8 * time.Second

// Why a talk did not start.
var (
	ErrTalkNotReady = errors.New("lan: session cannot talk yet")
	ErrTalkBusy     = errors.New("lan: a talk is already running")
	ErrTalkNoReply  = errors.New("lan: the monitor did not answer the talk request")
	// ErrTalkUnsupported is a monitor whose protocol major version is 2 or
	// more, which the app does not talk to (NetProtocolSupported).
	ErrTalkUnsupported = errors.New("lan: the monitor's protocol version has no talk")
)

// TalkRefusedError is a command-8 answer whose result is neither success nor
// the interim answer of protocol 1.1 (talkVersion.outcome).
type TalkRefusedError struct {
	Result  uint32
	Payload []byte
}

func (e *TalkRefusedError) Error() string {
	return fmt.Sprintf("lan: the monitor refused to talk: result %d, answer % x", e.Result, e.Payload)
}

// talkConversation is the KCP conversation the talk frames go on.
//
// The app's P2P layer gives every channel a conversation of its own: the
// channel number, or (handle<<16)|channel. Keeping the media conversation's
// upper half and putting the talk channel in the lower half fits both. On
// the SCD923 and the SCD951 (01-12-2026) the upper half was 0: video on 1,
// the talk on 2.
//
// Channel 2 is the monitor's own audio as well: the app reads video from
// channel 1 and the microphone from channel 2 (ThingAvStreamReader's
// ReadFromNet), and sends its talk on channel 2 too. So a talk usually
// writes to a conversation the client already reads, which is harmless: a
// KCP conversation carries each direction with its own sequence numbers, so
// the reader only ever gets what the monitor sent, and a talk frame would
// not be taken for video or audio anyway (it starts with the command magic,
// not a media command). Measured on
// the SCD951: 500 talk frames out, all acknowledged, while the 481 segments
// the monitor sent on that conversation were exactly the 481 audio messages
// the stream delivered. For the same reason a talk never closes its
// conversation, which would end the stream's audio
// (TestTalkSharesTheMonitorsAudioConversation).
func talkConversation(mediaConv uint32) uint32 {
	return mediaConv&^0xffff | talkChannel
}

// talkVersion is the monitor's protocol version, as it answers command 10
// during the startup sequence: one little-endian word, major in the upper
// half and minor in the lower (the app's OnCommandPackageRecved). An SCD923
// answers 01 00 01 00 (1.1), an SCD951 02 00 01 00 (1.2).
type talkVersion struct{ major, minor uint32 }

func (v talkVersion) String() string { return fmt.Sprintf("%d.%d", v.major, v.minor) }

// parseVersion reads a command-10 answer's payload.
func parseVersion(payload []byte) (talkVersion, bool) {
	if len(payload) < 4 {
		return talkVersion{}, false
	}
	w := binary.LittleEndian.Uint32(payload)
	return talkVersion{major: w >> 16, minor: w & 0xffff}, true
}

// What a command-8 answer means for the talk.
type talkOutcome int

const (
	talkRefused talkOutcome = iota
	talkAgreed
	talkPending // keep waiting for the next answer
)

// outcome reads a command-8 answer's result word the way the app's
// onAudioTalk does for the monitor's version: before 1.1 1 is success; on
// 1.1 1 is interim (keep waiting), 3 success and 2 failure; from 1.2 on 1 or
// 4 is success and 2 failure. The app sends talk audio only after a success.
// A session without a version answer is read as before 1.1 (version zero).
// A result the app does not name counts as refused here.
func (v talkVersion) outcome(result uint32) talkOutcome {
	switch {
	case v.major < 1 || v.major == 1 && v.minor < 1:
		if result == 1 {
			return talkAgreed
		}
	case v.major == 1 && v.minor == 1:
		switch result {
		case 1:
			return talkPending
		case 3:
			return talkAgreed
		}
	default:
		if result == 1 || result == 4 {
			return talkAgreed
		}
	}
	return talkRefused
}

// AudioInfo is the monitor's answer to QueryAudioInfo: its codec and the
// indexes of its sample rate, sample size and channel count, the enums its
// own audio frames use.
type AudioInfo struct {
	Codec, SampleIndex, BitsIndex, ChannelsIndex uint32
}

// SampleRate is the rate SampleIndex names, or 0 for an index this package
// does not know.
func (a AudioInfo) SampleRate() int {
	if a.SampleIndex >= uint32(len(sampleRates)) {
		return 0
	}
	return sampleRates[a.SampleIndex]
}

// parseAudioInfo reads a command-2 answer's payload: codec, rate, sample
// size and channels at offsets 8, 12, 16 and 20, as the app reads them.
func parseAudioInfo(payload []byte) (AudioInfo, bool) {
	if len(payload) < 24 {
		return AudioInfo{}, false
	}
	le := binary.LittleEndian
	return AudioInfo{
		Codec:         le.Uint32(payload[8:]),
		SampleIndex:   le.Uint32(payload[12:]),
		BitsIndex:     le.Uint32(payload[16:]),
		ChannelsIndex: le.Uint32(payload[20:]),
	}, true
}

// talkFormat picks what the talk frames carry, as the app picks it: raw PCM
// when the monitor runs at 16 kHz, G.711 μ-law otherwise, with the monitor's
// own indexes. Talk input is 16 kHz mono, so μ-law is offered at 8 kHz only.
func talkFormat(info AudioInfo) (AudioInfo, error) {
	f := info
	switch {
	case info.ChannelsIndex != 0:
		return AudioInfo{}, fmt.Errorf("lan: the monitor's audio has channel index %d, talk sends mono", info.ChannelsIndex)
	case info.SampleRate() == 16000 && info.BitsIndex == 1:
		f.Codec = CodecPCM
	case info.SampleRate() == 8000:
		f.Codec = CodecG711U
	default:
		return AudioInfo{}, fmt.Errorf("lan: the monitor's audio is rate index %d, size index %d: talk sends 16 kHz PCM or 8 kHz μ-law",
			info.SampleIndex, info.BitsIndex)
	}
	return f, nil
}

// chunkDuration is how long one frame of format f plays.
func chunkDuration(f AudioInfo) time.Duration {
	perSecond := f.SampleRate()
	if f.Codec == CodecPCM {
		perSecond *= 2
	}
	return time.Duration(talkChunkBytes) * time.Second / time.Duration(perSecond)
}

// command renders a control request.
func command(requestID uint32, cmd, sub uint16, payload []byte) []byte {
	msg := make([]byte, commandHeaderLen+len(payload))
	le := binary.LittleEndian
	le.PutUint32(msg[0:], mediaMagic)
	le.PutUint32(msg[4:], requestID)
	// msg[8:12] is the type, 0 for a request.
	le.PutUint16(msg[12:], cmd)
	le.PutUint16(msg[14:], sub)
	le.PutUint32(msg[16:], uint32(len(payload)))
	copy(msg[commandHeaderLen:], payload)
	return msg
}

// speakerCommand is command 8 for channel 0 with op: speakerStart (the app's
// StartAudioTalk) or speakerStop (StopAudioTalk, which sends requestId 0).
func speakerCommand(requestID, op uint32) []byte {
	payload := make([]byte, 8)
	binary.LittleEndian.PutUint32(payload[4:], op)
	return command(requestID, cmdAudioSpeaker, 0, payload)
}

// controlMessage is one decrypted message from the control conversation.
type controlMessage struct {
	requestID, typ uint32
	cmd, sub       uint16
	payload        []byte
}

// parseCommand splits a control message; ok is false for anything else.
func parseCommand(msg []byte) (controlMessage, bool) {
	if len(msg) < commandHeaderLen || binary.LittleEndian.Uint32(msg) != mediaMagic {
		return controlMessage{}, false
	}
	le := binary.LittleEndian
	n := le.Uint32(msg[16:])
	if uint64(n) > uint64(len(msg)-commandHeaderLen) {
		return controlMessage{}, false
	}
	return controlMessage{
		requestID: le.Uint32(msg[4:]),
		typ:       le.Uint32(msg[8:]),
		cmd:       le.Uint16(msg[12:]),
		sub:       le.Uint16(msg[14:]),
		payload:   msg[commandHeaderLen : commandHeaderLen+int(n)],
	}, true
}

// talkFrame renders one frame of talk audio. Frames carry no sequence
// number; ms is the sender's wall clock, as the app sends it.
func talkFrame(requestID uint32, f AudioInfo, ms uint32, data []byte) []byte {
	msg := make([]byte, talkFrameHeaderLen+len(data))
	le := binary.LittleEndian
	le.PutUint32(msg[0:], mediaMagic)
	le.PutUint32(msg[4:], requestID)
	le.PutUint32(msg[8:], f.Codec)
	le.PutUint32(msg[12:], f.SampleIndex)
	le.PutUint32(msg[16:], f.BitsIndex)
	le.PutUint32(msg[20:], f.ChannelsIndex)
	le.PutUint32(msg[24:], ms)
	le.PutUint32(msg[28:], uint32(len(data)))
	copy(msg[talkFrameHeaderLen:], data)
	return msg
}

// talkState is what a running client knows for talking: filled by the
// stream once the login is done and by the control reader as answers come.
type talkState struct {
	mu sync.Mutex
	// Set by ready.
	life    context.Context
	control io.Writer // the control conversation
	key     []byte
	// open returns the conversation conv, opening it if the monitor has not.
	open func(conv uint32) (io.Writer, error)

	mediaConv uint32 // the first conversation the monitor opened
	haveMedia bool
	audio     AudioInfo
	haveAudio bool
	version   talkVersion // the answer to command 10; zero until it came
	busy      bool        // a talk is starting or running
	wait      *talkWait
	requests  uint32 // the last requestId a talk used
	// onMessage, when set, sees every control message (ClientConfig.OnControlMessage).
	onMessage func([]byte)
}

// talkWait is a talk start waiting for the answers to its request: on
// protocol 1.1 an interim one comes before the result.
type talkWait struct {
	requestID uint32
	reply     chan []byte
}

// talkWaitAnswers bounds the answers a start keeps; more are dropped.
const talkWaitAnswers = 4

// ready records what the talk needs from a session that has logged in.
func (s *talkState) ready(life context.Context, control io.Writer, key []byte, open func(uint32) (io.Writer, error)) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.life, s.control, s.key, s.open = life, control, key, open
}

// sawMedia records a conversation the monitor opened; the first one names
// the talk's (talkConversation).
func (s *talkState) sawMedia(conv uint32) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.haveMedia {
		s.mediaConv, s.haveMedia = conv, true
	}
}

// controlMessage takes one raw message from the control conversation.
func (s *talkState) controlMessage(key, raw []byte) {
	plain, err := open(key, raw)
	if err != nil {
		return
	}
	s.mu.Lock()
	onMessage := s.onMessage
	s.mu.Unlock()
	if onMessage != nil {
		onMessage(plain)
	}
	m, ok := parseCommand(plain)
	if !ok || m.typ != commandResponse {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	switch m.cmd {
	case cmdQueryAudioInfo:
		if info, ok := parseAudioInfo(m.payload); ok {
			s.audio, s.haveAudio = info, true
		}
	case cmdProtocolVersion:
		if v, ok := parseVersion(m.payload); ok && m.sub == 0 {
			s.version = v
		}
	case cmdAudioSpeaker:
		if w := s.wait; w != nil && w.requestID == m.requestID {
			select {
			case w.reply <- append([]byte(nil), m.payload...):
			default:
			}
		}
	}
}

// readyLocked says why the session cannot start a talk now; nil when it can.
func (s *talkState) readyLocked() error {
	switch {
	case s.control == nil:
		return fmt.Errorf("%w: not logged in", ErrTalkNotReady)
	case s.life.Err() != nil:
		return fmt.Errorf("%w: %w", ErrTalkNotReady, net.ErrClosed)
	case !s.haveAudio:
		return fmt.Errorf("%w: no answer to QueryAudioInfo", ErrTalkNotReady)
	case !s.haveMedia:
		return fmt.Errorf("%w: no media conversation yet", ErrTalkNotReady)
	case s.version.major >= 2:
		return fmt.Errorf("%w: %v", ErrTalkUnsupported, s.version)
	case s.busy:
		return ErrTalkBusy
	}
	_, err := talkFormat(s.audio)
	return err
}

func (s *talkState) readyErr() error {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.readyLocked()
}

// send seals msg and writes it on the control conversation.
func (s *talkState) send(msg []byte) error {
	s.mu.Lock()
	control, key := s.control, s.key
	s.mu.Unlock()
	sealed, err := seal(key, msg)
	if err != nil {
		return err
	}
	_, err = control.Write(sealed)
	return err
}

// finish closes the speaker and frees the session for the next talk.
func (s *talkState) finish() error {
	err := s.send(speakerCommand(0, speakerStop))
	s.mu.Lock()
	s.busy = false
	s.mu.Unlock()
	return err
}

// start sends the talk request and, once the monitor agreed, opens the talk.
// Once the request went out, every failure sends the stop as well.
func (s *talkState) start(ctx context.Context) (*Talk, error) {
	s.mu.Lock()
	if err := s.readyLocked(); err != nil {
		s.mu.Unlock()
		return nil, err
	}
	format, _ := talkFormat(s.audio) // readyLocked checked it
	s.busy = true
	if s.requests < firstTalkRequest || s.requests >= 0xffff {
		s.requests = firstTalkRequest - 1
	}
	s.requests++
	wait := &talkWait{requestID: s.requests, reply: make(chan []byte, talkWaitAnswers)}
	s.wait = wait
	life, media, version := s.life, s.mediaConv, s.version
	s.mu.Unlock()

	done := func() {
		s.mu.Lock()
		if s.wait == wait {
			s.wait = nil
		}
		s.mu.Unlock()
	}
	fail := func(err error) (*Talk, error) {
		done()
		_ = s.finish()
		return nil, err
	}
	if err := s.send(speakerCommand(wait.requestID, speakerStart)); err != nil {
		return fail(fmt.Errorf("lan: talk request: %w", err))
	}
	// One limit for all answers, as the app waits 8 s for the result.
	timer := time.NewTimer(talkReplyTimeout)
	defer timer.Stop()
	var reply []byte
	for agreed := false; !agreed; {
		select {
		case reply = <-wait.reply:
		case <-timer.C:
			if reply != nil {
				return fail(fmt.Errorf("%w within %v, only the interim answer % x", ErrTalkNoReply, talkReplyTimeout, reply))
			}
			return fail(fmt.Errorf("%w within %v", ErrTalkNoReply, talkReplyTimeout))
		case <-ctx.Done():
			return fail(ctx.Err())
		case <-life.Done():
			return fail(net.ErrClosed)
		}
		var result uint32
		if len(reply) >= 8 {
			result = binary.LittleEndian.Uint32(reply[4:])
		}
		switch outcome := version.outcome(result); {
		case len(reply) < 8 || outcome == talkRefused:
			return fail(&TalkRefusedError{Result: result, Payload: reply})
		case outcome == talkAgreed:
			agreed = true
		}
	}
	done()
	conv := talkConversation(media)
	out, err := s.open(conv)
	if err != nil {
		return fail(fmt.Errorf("lan: talk conversation %d: %w", conv, err))
	}
	s.mu.Lock()
	key := s.key
	s.mu.Unlock()
	t := &Talk{
		RequestID: wait.requestID,
		Version:   version.String(),
		Conv:      conv,
		MediaConv: media,
		Format:    format,
		Reply:     reply,
		state:     s,
		out:       out,
		key:       key,
		every:     chunkDuration(format),
		chunks:    make(chan []byte, talkQueueChunks),
		stop:      make(chan struct{}),
		done:      make(chan struct{}),
	}
	go t.run(life)
	return t, nil
}

// Talk carries one talk's audio to the monitor, paced in real time.
type Talk struct {
	// What the talk runs on, for the log.
	RequestID       uint32
	Version         string // the monitor's protocol version, 0.0 when it did not say
	Conv, MediaConv uint32
	Format          AudioInfo
	Reply           []byte // the payload of the answer that agreed to the talk

	state *talkState
	out   io.Writer
	key   []byte
	every time.Duration // one frame's playing time

	mu      sync.Mutex
	pending []byte // encoded audio short of a frame
	carry   []byte // input short of a sample pair (μ-law halves the rate)

	chunks    chan []byte
	stop      chan struct{}
	done      chan struct{}
	closeOnce sync.Once
	closeErr  error
	err       atomic.Pointer[error]

	sent, dropped atomic.Uint64
}

// Write takes 16 kHz mono signed 16-bit little-endian PCM. It never blocks:
// audio beyond what the queue holds is dropped and counted.
func (t *Talk) Write(pcm []byte) {
	t.mu.Lock()
	defer t.mu.Unlock()
	select {
	case <-t.done:
		return
	default:
	}
	t.pending = append(t.pending, t.encode(pcm)...)
	for len(t.pending) >= talkChunkBytes {
		chunk := append([]byte(nil), t.pending[:talkChunkBytes]...)
		t.pending = append(t.pending[:0], t.pending[talkChunkBytes:]...)
		select {
		case t.chunks <- chunk:
		default:
			t.dropped.Add(1)
		}
	}
}

// encode turns input PCM into the talk's format. Called with t.mu held.
func (t *Talk) encode(pcm []byte) []byte {
	if t.Format.Codec == CodecPCM {
		return pcm
	}
	in := append(t.carry, pcm...)
	out := make([]byte, 0, len(in)/4)
	for len(in) >= 4 {
		a := int32(int16(binary.LittleEndian.Uint16(in)))
		b := int32(int16(binary.LittleEndian.Uint16(in[2:])))
		out = append(out, muLaw(int16((a+b)/2)))
		in = in[4:]
	}
	t.carry = append(t.carry[:0], in...)
	return out
}

// run sends the queued frames, one per frame's playing time; after a pause it
// starts again at once rather than catching up.
func (t *Talk) run(life context.Context) {
	defer close(t.done)
	var next time.Time
	for {
		var chunk []byte
		select {
		case <-t.stop:
			return
		case <-life.Done():
			t.fail(net.ErrClosed)
			return
		case chunk = <-t.chunks:
		}
		now := time.Now()
		if next.Before(now) {
			next = now
		} else {
			timer := time.NewTimer(next.Sub(now))
			select {
			case <-timer.C:
			case <-t.stop:
				timer.Stop()
				return
			case <-life.Done():
				timer.Stop()
				t.fail(net.ErrClosed)
				return
			}
		}
		sealed, err := seal(t.key, talkFrame(t.RequestID, t.Format, uint32(time.Now().UnixMilli()), chunk))
		if err == nil {
			_, err = t.out.Write(sealed)
		}
		if err != nil {
			t.fail(fmt.Errorf("lan: talk frame: %w", err))
			return
		}
		t.sent.Add(1)
		next = next.Add(t.every)
	}
}

func (t *Talk) fail(err error) { t.err.CompareAndSwap(nil, &err) }

// Done is closed when the talk ends: Close, the session's end, or a failed
// write; Err then says which of the last two.
func (t *Talk) Done() <-chan struct{} { return t.done }

// Err is why the talk ended by itself, nil after Close or while it runs.
func (t *Talk) Err() error {
	if p := t.err.Load(); p != nil {
		return *p
	}
	return nil
}

// String describes the talk for the log.
func (t *Talk) String() string {
	return fmt.Sprintf("protocol %s, requestId %d, conversation %#x (media %#x), codec %#x, rate index %d, answer % x",
		t.Version, t.RequestID, t.Conv, t.MediaConv, t.Format.Codec, t.Format.SampleIndex, t.Reply)
}

// Stats is how many frames went out and how many were dropped.
func (t *Talk) Stats() (sent, dropped uint64) { return t.sent.Load(), t.dropped.Load() }

// Close stops the audio and closes the monitor's speaker. Audio still queued
// is dropped.
func (t *Talk) Close() error {
	t.closeOnce.Do(func() {
		close(t.stop)
		<-t.done
		t.closeErr = t.state.finish()
	})
	return t.closeErr
}

// muLaw is G.711 μ-law of one linear sample.
func muLaw(s int16) byte {
	const bias, clip = 0x84, 32635
	x := int32(s)
	sign := byte(0)
	if x < 0 {
		x, sign = -x, 0x80
	}
	if x > clip {
		x = clip
	}
	x += bias
	exp := byte(7)
	for mask := int32(0x4000); x&mask == 0 && exp > 0; mask >>= 1 {
		exp--
	}
	mantissa := byte(x>>(exp+3)) & 0x0f
	return ^(sign | exp<<4 | mantissa)
}

package lan

import (
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"io"
	"net"
	"strings"
	"sync"
	"testing"
	"time"

	kcp "github.com/xtaci/kcp-go/v5"
)

// spacedHex is unhex for hex written in groups.
func spacedHex(t *testing.T, s string) []byte {
	t.Helper()
	return unhex(t, strings.ReplaceAll(s, " ", ""))
}

// The bytes the reverse-engineering report (talkback-re REPORT.md, "Bytes
// the bridge would build") gives for the start, the stop and one frame.
func TestTalkMessagesMatchTheApp(t *testing.T) {
	start := spacedHex(t, "78563412 07000000 00000000 0800 0000 08000000 00000000 00000000")
	if got := speakerCommand(7, speakerStart); !bytes.Equal(got, start) {
		t.Errorf("start = % x\nwant    % x", got, start)
	}
	stop := spacedHex(t, "78563412 00000000 00000000 0800 0000 08000000 00000000 01000000")
	if got := speakerCommand(0, speakerStop); !bytes.Equal(got, stop) {
		t.Errorf("stop = % x\nwant   % x", got, stop)
	}

	pcm := make([]byte, talkChunkBytes)
	for i := range pcm {
		pcm[i] = byte(i)
	}
	want := append(spacedHex(t, "78563412 07000000 81000000 03000000 01000000 00000000 04030201 40010000"), pcm...)
	f := AudioInfo{Codec: CodecPCM, SampleIndex: 3, BitsIndex: 1, ChannelsIndex: 0}
	if got := talkFrame(7, f, 0x01020304, pcm); !bytes.Equal(got, want) {
		t.Errorf("frame header = % x\nwant           % x", got[:talkFrameHeaderLen], want[:talkFrameHeaderLen])
	}

	// The same framing renders the startup sequence's QueryAudioInfo and
	// QueryVideoClarity, which the monitor already answers.
	for _, i := range []int{1, 5} {
		raw := unhex(t, startupMessages[i])
		m, ok := parseCommand(raw)
		if !ok {
			t.Fatalf("startup message %d does not parse", i)
		}
		if got := command(m.requestID, m.cmd, m.sub, m.payload); !bytes.Equal(got, raw) {
			t.Errorf("startup message %d = % x, want % x", i, got, raw)
		}
	}
}

// audioInfoReply is a command-2 answer's payload with the given format.
func audioInfoReply(codec, rate, bits, channels uint32) []byte {
	p := make([]byte, 24)
	for i, v := range []uint32{0, 0, codec, rate, bits, channels} {
		binary.LittleEndian.PutUint32(p[4*i:], v)
	}
	return p
}

func TestAudioInfoChoosesTheTalkFormat(t *testing.T) {
	if _, ok := parseAudioInfo(make([]byte, 23)); ok {
		t.Error("a short answer parsed")
	}
	for _, tc := range []struct {
		name  string
		reply []byte
		codec uint32
		every time.Duration
		bad   bool
	}{
		{"16 kHz", audioInfoReply(0x81, 3, 1, 0), CodecPCM, 10 * time.Millisecond, false},
		{"8 kHz", audioInfoReply(0x85, 0, 1, 0), CodecG711U, 40 * time.Millisecond, false},
		{"48 kHz", audioInfoReply(0x81, 8, 1, 0), 0, 0, true},
		{"stereo", audioInfoReply(0x81, 3, 1, 1), 0, 0, true},
		{"unknown rate", audioInfoReply(0x81, 99, 1, 0), 0, 0, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			info, ok := parseAudioInfo(tc.reply)
			if !ok {
				t.Fatal("did not parse")
			}
			f, err := talkFormat(info)
			if tc.bad {
				if err == nil {
					t.Fatalf("talkFormat(%+v) = %+v, want an error", info, f)
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			if f.Codec != tc.codec || f.SampleIndex != info.SampleIndex || f.BitsIndex != 1 || f.ChannelsIndex != 0 {
				t.Errorf("format %+v from %+v", f, info)
			}
			if d := chunkDuration(f); d != tc.every {
				t.Errorf("a frame plays %v, want %v", d, tc.every)
			}
		})
	}
}

func TestTalkConversationKeepsTheMediaHandle(t *testing.T) {
	for media, want := range map[uint32]uint32{1: 2, 2: 2, 0x00030001: 0x00030002, 0xabcd0005: 0xabcd0002} {
		if got := talkConversation(media); got != want {
			t.Errorf("talkConversation(%#x) = %#x, want %#x", media, got, want)
		}
	}
}

func TestMuLaw(t *testing.T) {
	for s, want := range map[int16]byte{0: 0xff, 32767: 0x80, -32768: 0x00, 1000: 0xce, -1000: 0x4e} {
		if got := muLaw(s); got != want {
			t.Errorf("muLaw(%d) = %#x, want %#x", s, got, want)
		}
	}
}

// scriptedSpeaker is the monitor's side of the control conversation for a
// talk: it decrypts what the client writes and answers command 8 as answer
// says (nil: no answer).
type scriptedSpeaker struct {
	state  *talkState
	answer func(m controlMessage) []byte
	// answers, when set, gives several answers to one request, in order.
	answers func(m controlMessage) [][]byte

	mu   sync.Mutex
	sent []controlMessage
}

func (s *scriptedSpeaker) Write(p []byte) (int, error) {
	plain, err := open(testKey, p)
	if err != nil {
		return 0, err
	}
	m, ok := parseCommand(plain)
	if !ok {
		return 0, errors.New("not a command")
	}
	s.mu.Lock()
	s.sent = append(s.sent, m)
	s.mu.Unlock()
	if m.cmd == cmdAudioSpeaker && s.answers != nil {
		var sealed [][]byte
		for _, reply := range s.answers(m) {
			b, err := seal(testKey, reply)
			if err != nil {
				return 0, err
			}
			sealed = append(sealed, b)
		}
		go func() {
			for _, b := range sealed {
				s.state.controlMessage(testKey, b)
			}
		}()
	}
	if m.cmd == cmdAudioSpeaker && s.answer != nil {
		if reply := s.answer(m); reply != nil {
			sealed, err := seal(testKey, reply)
			if err != nil {
				return 0, err
			}
			go s.state.controlMessage(testKey, sealed)
		}
	}
	return len(p), nil
}

// ops is the command-8 operations the client sent, in order.
func (s *scriptedSpeaker) ops() []uint32 {
	s.mu.Lock()
	defer s.mu.Unlock()
	var out []uint32
	for _, m := range s.sent {
		if m.cmd == cmdAudioSpeaker {
			out = append(out, binary.LittleEndian.Uint32(m.payload[4:]))
		}
	}
	return out
}

func answer(m controlMessage, requestID, result uint32) []byte {
	payload := make([]byte, 8)
	binary.LittleEndian.PutUint32(payload[4:], result)
	reply := command(requestID, m.cmd, m.sub, payload)
	binary.LittleEndian.PutUint32(reply[8:], commandResponse)
	return reply
}

// frameSink is the talk conversation: it keeps the frames and when each came.
type frameSink struct {
	mu     sync.Mutex
	frames [][]byte
	at     []time.Time
}

func (f *frameSink) Write(p []byte) (int, error) {
	plain, err := open(testKey, p)
	if err != nil {
		return 0, err
	}
	f.mu.Lock()
	f.frames = append(f.frames, plain)
	f.at = append(f.at, time.Now())
	f.mu.Unlock()
	return len(p), nil
}

func (f *frameSink) count() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return len(f.frames)
}

// talkReadyState is a logged-in session whose monitor answered
// QueryAudioInfo with reply and opened media conversation 0x00030001.
func talkReadyState(t *testing.T, reply []byte, answer func(controlMessage) []byte) (*talkState, *scriptedSpeaker, *frameSink, *[]uint32) {
	t.Helper()
	life, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	s := &talkState{}
	speaker := &scriptedSpeaker{state: s, answer: answer}
	sink := &frameSink{}
	var opened []uint32
	s.ready(life, speaker, testKey, func(conv uint32) (io.Writer, error) {
		opened = append(opened, conv)
		return sink, nil
	})
	if reply != nil {
		info := command(2, cmdQueryAudioInfo, 0, reply)
		binary.LittleEndian.PutUint32(info[8:], commandResponse)
		sealed, err := seal(testKey, info)
		if err != nil {
			t.Fatal(err)
		}
		s.controlMessage(testKey, sealed)
	}
	s.sawMedia(0x00030001)
	return s, speaker, sink, &opened
}

// sayVersion delivers the monitor's command-10 answer with payload.
func sayVersion(t *testing.T, s *talkState, payload []byte) {
	t.Helper()
	msg := command(0, cmdProtocolVersion, 0, payload)
	binary.LittleEndian.PutUint32(msg[8:], commandResponse)
	sealed, err := seal(testKey, msg)
	if err != nil {
		t.Fatal(err)
	}
	s.controlMessage(testKey, sealed)
}

// The command-10 answers the two monitors gave on 01-12-2026: SCD923
// 01 00 01 00, SCD951 02 00 01 00. Major is the upper half of the word.
func TestProtocolVersionFromCommand10(t *testing.T) {
	for _, tc := range []struct {
		payload []byte
		want    talkVersion
	}{
		{[]byte{1, 0, 1, 0}, talkVersion{1, 1}},
		{[]byte{2, 0, 1, 0}, talkVersion{1, 2}},
		{[]byte{0, 0, 2, 0}, talkVersion{2, 0}},
	} {
		var s talkState
		sayVersion(t, &s, tc.payload)
		if s.version != tc.want {
			t.Errorf("% x: version %v, want %v", tc.payload, s.version, tc.want)
		}
	}
	var s talkState
	sayVersion(t, &s, []byte{1, 0, 1})
	if s.version != (talkVersion{}) {
		t.Errorf("a short answer gave version %v", s.version)
	}
}

// The app talks only to major versions below 2; nothing is sent to others.
func TestStartTalkRefusesProtocolMajor2(t *testing.T) {
	s, speaker, _, _ := talkReadyState(t, audioInfoReply(0x81, 3, 1, 0), func(m controlMessage) []byte {
		return answer(m, m.requestID, 1)
	})
	sayVersion(t, s, []byte{0, 0, 2, 0})
	if err := s.readyErr(); !errors.Is(err, ErrTalkUnsupported) {
		t.Errorf("TalkReady on 2.0 = %v, want ErrTalkUnsupported", err)
	}
	if _, err := s.start(context.Background()); !errors.Is(err, ErrTalkUnsupported) {
		t.Fatalf("start on 2.0 = %v, want ErrTalkUnsupported", err)
	}
	if len(speaker.ops()) != 0 {
		t.Error("a talk on protocol 2.0 sent command 8")
	}
}

// The command-8 answer is read per protocol version, as the app's
// onAudioTalk reads it: on 1.1 a first 1 is interim and the talk waits for
// 3; from 1.2 on 1 and 4 both agree.
func TestStartTalkReadsTheAnswerPerVersion(t *testing.T) {
	shortReplyTimeout(t, 200*time.Millisecond)
	const agreed, noReply = 0, 1 << 31 // want: 0 agreed, noReply, or the refused result
	for _, tc := range []struct {
		name    string
		version []byte // nil: the monitor did not say
		results []uint32
		want    uint32 // agreed, noReply or the refused result
		reply   uint32 // the agreeing answer's result
	}{
		{"no version, 1", nil, []uint32{1}, agreed, 1},
		{"1.0, 1", []byte{0, 0, 1, 0}, []uint32{1}, agreed, 1},
		{"1.0, 4", []byte{0, 0, 1, 0}, []uint32{4}, 4, 0},
		{"1.1, 1 then 3", []byte{1, 0, 1, 0}, []uint32{1, 3}, agreed, 3},
		{"1.1, 3", []byte{1, 0, 1, 0}, []uint32{3}, agreed, 3},
		{"1.1, only 1", []byte{1, 0, 1, 0}, []uint32{1}, noReply, 0},
		{"1.1, 1 then 2", []byte{1, 0, 1, 0}, []uint32{1, 2}, 2, 0},
		{"1.2, 1", []byte{2, 0, 1, 0}, []uint32{1}, agreed, 1},
		{"1.2, 4", []byte{2, 0, 1, 0}, []uint32{4}, agreed, 4},
		{"1.2, 2", []byte{2, 0, 1, 0}, []uint32{2}, 2, 0},
		{"1.2, 3", []byte{2, 0, 1, 0}, []uint32{3}, 3, 0},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s, speaker, _, opened := talkReadyState(t, audioInfoReply(0x81, 3, 1, 0), nil)
			speaker.answers = func(m controlMessage) [][]byte {
				if binary.LittleEndian.Uint32(m.payload[4:]) != speakerStart {
					return nil
				}
				var out [][]byte
				for _, r := range tc.results {
					out = append(out, answer(m, m.requestID, r))
				}
				return out
			}
			if tc.version != nil {
				sayVersion(t, s, tc.version)
			}
			talk, err := s.start(context.Background())
			switch tc.want {
			case agreed:
				if err != nil {
					t.Fatalf("start = %v, want a talk", err)
				}
				if got := binary.LittleEndian.Uint32(talk.Reply[4:]); got != tc.reply {
					t.Errorf("the talk opened on answer %d, want %d", got, tc.reply)
				}
				if len(*opened) != 1 {
					t.Errorf("opened conversations %v", *opened)
				}
				_ = talk.Close()
			case noReply:
				if !errors.Is(err, ErrTalkNoReply) {
					t.Fatalf("start = %v, %v, want ErrTalkNoReply", talk, err)
				}
			default:
				var refused *TalkRefusedError
				if !errors.As(err, &refused) || refused.Result != tc.want {
					t.Fatalf("start = %v, %v, want refused with result %d", talk, err, tc.want)
				}
			}
			if tc.want != agreed && len(*opened) != 0 {
				t.Errorf("a failed talk opened conversations %v", *opened)
			}
			if ops := speaker.ops(); len(ops) != 2 || ops[0] != speakerStart || ops[1] != speakerStop {
				t.Errorf("command 8 operations %v, want start then stop", ops)
			}
		})
	}
}

func shortReplyTimeout(t *testing.T, d time.Duration) {
	t.Helper()
	old := talkReplyTimeout
	talkReplyTimeout = d
	t.Cleanup(func() { talkReplyTimeout = old })
}

func TestStartTalkAgreedSendsFramesThenStops(t *testing.T) {
	s, speaker, sink, opened := talkReadyState(t, audioInfoReply(0x81, 3, 1, 0), func(m controlMessage) []byte {
		return answer(m, m.requestID, 1)
	})
	talk, err := s.start(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if talk.RequestID != firstTalkRequest || talk.Conv != 0x00030002 || talk.MediaConv != 0x00030001 || talk.Format.Codec != CodecPCM {
		t.Errorf("talk %+v", talk)
	}
	if len(*opened) != 1 || (*opened)[0] != 0x00030002 {
		t.Errorf("opened conversations %#x, want [0x30002]", *opened)
	}
	if err := s.readyErr(); !errors.Is(err, ErrTalkBusy) {
		t.Errorf("TalkReady during a talk = %v, want ErrTalkBusy", err)
	}
	talk.Write(make([]byte, 2*talkChunkBytes+10)) // two frames and a rest that waits
	eventually(t, "two frames", func() bool { return sink.count() == 2 })
	if err := talk.Close(); err != nil {
		t.Fatal(err)
	}
	for _, f := range sink.frames {
		if !bytes.Equal(f[:24], talkFrame(firstTalkRequest, talk.Format, 0, nil)[:24]) || len(f) != talkFrameHeaderLen+talkChunkBytes {
			t.Errorf("frame header % x, %d bytes", f[:talkFrameHeaderLen], len(f))
		}
	}
	if ops := speaker.ops(); len(ops) != 2 || ops[0] != speakerStart || ops[1] != speakerStop {
		t.Errorf("command 8 operations %v, want start then stop", ops)
	}
	if speaker.sent[1].requestID != 0 {
		t.Errorf("stop requestId %d, want 0 as the app sends it", speaker.sent[1].requestID)
	}
	if err := s.readyErr(); err != nil {
		t.Errorf("TalkReady after the talk = %v", err)
	}
	// The next talk takes the next requestId.
	next, err := s.start(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	defer next.Close()
	if next.RequestID != firstTalkRequest+1 {
		t.Errorf("second talk requestId %d", next.RequestID)
	}
}

func TestStartTalkFailuresStillSendTheStop(t *testing.T) {
	shortReplyTimeout(t, 150*time.Millisecond)
	for _, tc := range []struct {
		name   string
		answer func(controlMessage) []byte
		want   func(error) bool
	}{
		{"refused", func(m controlMessage) []byte { return answer(m, m.requestID, 0) }, func(err error) bool {
			var refused *TalkRefusedError
			return errors.As(err, &refused) && refused.Result == 0
		}},
		{"no answer", nil, func(err error) bool { return errors.Is(err, ErrTalkNoReply) }},
		{"answer to another request", func(m controlMessage) []byte {
			if binary.LittleEndian.Uint32(m.payload[4:]) == speakerStart {
				return answer(m, m.requestID+1, 1)
			}
			return nil
		}, func(err error) bool { return errors.Is(err, ErrTalkNoReply) }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s, speaker, _, opened := talkReadyState(t, audioInfoReply(0x81, 3, 1, 0), tc.answer)
			talk, err := s.start(context.Background())
			if talk != nil || !tc.want(err) {
				t.Fatalf("start = %v, %v", talk, err)
			}
			if ops := speaker.ops(); len(ops) != 2 || ops[0] != speakerStart || ops[1] != speakerStop {
				t.Errorf("command 8 operations %v, want start then stop", ops)
			}
			if len(*opened) != 0 {
				t.Errorf("a failed talk opened conversations %v", *opened)
			}
			if err := s.readyErr(); err != nil {
				t.Errorf("a failed talk left the session unready: %v", err)
			}
		})
	}
}

// Without the format the app would not talk either; nothing is sent.
func TestStartTalkNeedsTheAudioInfo(t *testing.T) {
	s, speaker, _, _ := talkReadyState(t, nil, nil)
	if _, err := s.start(context.Background()); !errors.Is(err, ErrTalkNotReady) {
		t.Fatalf("start without QueryAudioInfo = %v, want ErrTalkNotReady", err)
	}
	if len(speaker.ops()) != 0 {
		t.Error("a talk that could not start sent command 8")
	}
	var unready talkState
	if err := unready.readyErr(); !errors.Is(err, ErrTalkNotReady) {
		t.Errorf("TalkReady before the login = %v", err)
	}
}

// One frame per 10 ms of audio, however fast the audio arrives, and a pause
// does not make the sender catch up in a burst.
func TestTalkPacesFramesInRealTime(t *testing.T) {
	s, _, sink, _ := talkReadyState(t, audioInfoReply(0x81, 3, 1, 0), func(m controlMessage) []byte {
		return answer(m, m.requestID, 1)
	})
	talk, err := s.start(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	defer talk.Close()
	const n = 20
	begin := time.Now()
	talk.Write(make([]byte, n*talkChunkBytes))
	eventually(t, "the frames", func() bool { return sink.count() == n })
	took := time.Since(begin)
	if took < (n-1)*10*time.Millisecond || took > (n-1)*10*time.Millisecond+300*time.Millisecond {
		t.Errorf("%d frames took %v, want about %v", n, took, (n-1)*10*time.Millisecond)
	}
	// No frame goes out before its time: frame i at least i*10 ms after the
	// first. A late timer may shorten the next gap, which keeps the rate.
	sink.mu.Lock()
	for i := 1; i < len(sink.at); i++ {
		if d := sink.at[i].Sub(sink.at[0]); d < time.Duration(i)*10*time.Millisecond-3*time.Millisecond {
			t.Errorf("frame %d came %v after the first", i, d)
		}
	}
	sink.mu.Unlock()

	time.Sleep(100 * time.Millisecond) // a pause in the talk
	again := time.Now()
	talk.Write(make([]byte, talkChunkBytes))
	eventually(t, "the frame after the pause", func() bool { return sink.count() == n+1 })
	if d := time.Since(again); d > 50*time.Millisecond {
		t.Errorf("the first frame after a pause waited %v", d)
	}
	if sent, dropped := talk.Stats(); sent != n+1 || dropped != 0 {
		t.Errorf("stats %d sent, %d dropped", sent, dropped)
	}
}

// At 8 kHz the talk goes out as μ-law at half the rate: 4 input bytes make one.
func TestTalkSendsMuLawAt8kHz(t *testing.T) {
	s, _, sink, _ := talkReadyState(t, audioInfoReply(0x85, 0, 1, 0), func(m controlMessage) []byte {
		return answer(m, m.requestID, 1)
	})
	talk, err := s.start(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	defer talk.Close()
	talk.Write(make([]byte, 2*talkChunkBytes+2)) // 160 bytes of μ-law and half a pair
	talk.Write(make([]byte, 2*talkChunkBytes+2)) // completes the pair: 321
	eventually(t, "a frame", func() bool { return sink.count() == 1 })
	f := sink.frames[0]
	if binary.LittleEndian.Uint32(f[8:]) != CodecG711U || binary.LittleEndian.Uint32(f[12:]) != 0 {
		t.Errorf("frame header % x", f[:talkFrameHeaderLen])
	}
	if !bytes.Equal(f[talkFrameHeaderLen:], bytes.Repeat([]byte{0xff}, talkChunkBytes)) {
		t.Error("silence did not come out as μ-law silence")
	}
}

// The session's end ends the talk.
func TestTalkEndsWithTheSession(t *testing.T) {
	s, _, _, _ := talkReadyState(t, audioInfoReply(0x81, 3, 1, 0), func(m controlMessage) []byte {
		return answer(m, m.requestID, 1)
	})
	life, cancel := context.WithCancel(context.Background())
	s.life = life
	talk, err := s.start(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	cancel()
	select {
	case <-talk.Done():
	case <-time.After(time.Second):
		t.Fatal("the talk outlived its session")
	}
	if !errors.Is(talk.Err(), net.ErrClosed) {
		t.Errorf("Err() = %v", talk.Err())
	}
	_ = talk.Close()
}

func eventually(t *testing.T, what string, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for !cond() {
		if time.Now().After(deadline) {
			t.Fatalf("timed out waiting for %s", what)
		}
		time.Sleep(2 * time.Millisecond)
	}
}

// talkMonitor is a fake monitor over the real transport: it answers every
// control request, QueryAudioInfo with 16 kHz PCM and command 8 with result
// 1, streams video on mediaConv and collects what arrives on any other
// conversation the client opens.
type talkMonitor struct {
	sock      *net.UDPConn
	mediaConv uint32
	control   chan controlMessage
	talkConv  chan uint32
	frames    chan []byte
	// audio makes the monitor send its microphone on the talk conversation
	// from the start, as the real monitors do on channel 2, numbering the
	// messages' timestamps 0, 1, 2 and so on.
	audio bool
}

func startTalkMonitor(t *testing.T, mediaConv uint32) *talkMonitor {
	return newTalkMonitor(t, mediaConv, false)
}

func newTalkMonitor(t *testing.T, mediaConv uint32, audio bool) *talkMonitor {
	t.Helper()
	sock, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { sock.Close() })
	m := &talkMonitor{sock: sock, mediaConv: mediaConv, control: make(chan controlMessage, 32),
		talkConv: make(chan uint32, 4), frames: make(chan []byte, 256), audio: audio}
	go m.run()
	return m
}

func (m *talkMonitor) addr() *net.UDPAddr { return m.sock.LocalAddr().(*net.UDPAddr) }

func (m *talkMonitor) run() {
	client := acceptICE(m.sock)
	if client == nil {
		return
	}
	router := newPacketRouter(m.sock, client, testKey, iceCreds{Ufrag: "mntr", Pwd: monitorPwd})
	control, err := newKCP(router, convControl, client)
	if err != nil {
		return
	}
	defer control.Close()
	media, err := newKCP(router, m.mediaConv, client)
	if err != nil {
		return
	}
	defer media.Close()
	go m.collect(router, client)
	go func() {
		sps, _ := seal(testKey, message(longSubHeader(4, 1), []byte{0x67, 0x42, 0x00, 0x1f}))
		for i := 0; i < 100; i++ {
			if _, err := media.Write(sps); err != nil {
				return
			}
			time.Sleep(50 * time.Millisecond)
		}
	}()
	if m.audio {
		talk, err := newKCP(router, talkConversation(m.mediaConv), client)
		if err != nil {
			return
		}
		defer talk.Close()
		go m.read(talk)
		go func() {
			for i := 0; i < 400; i++ {
				msg := message(longSubHeader(talkChunkBytes, uint64(i)), make([]byte, talkChunkBytes))
				binary.LittleEndian.PutUint32(msg[:4], CmdMediaAudio)
				sealed, _ := seal(testKey, msg)
				if _, err := talk.Write(sealed); err != nil {
					return
				}
				time.Sleep(10 * time.Millisecond)
			}
		}()
	}
	buf := make([]byte, 65535)
	for {
		_ = control.SetReadDeadline(time.Now().Add(5 * time.Second))
		n, err := control.Read(buf)
		if err != nil {
			return
		}
		plain, err := open(testKey, buf[:n])
		if err != nil {
			continue
		}
		req, ok := parseCommand(plain)
		if !ok || req.typ != 0 {
			continue // the login, which the monitor does not answer
		}
		m.control <- req
		payload := make([]byte, 8)
		switch req.cmd {
		case cmdQueryAudioInfo:
			payload = audioInfoReply(0x81, 3, 1, 0)
		case cmdAudioSpeaker:
			binary.LittleEndian.PutUint32(payload[4:], 1)
		}
		reply := command(req.requestID, req.cmd, req.sub, payload)
		binary.LittleEndian.PutUint32(reply[8:], commandResponse)
		sealed, _ := seal(testKey, reply)
		_, _ = control.Write(sealed)
	}
}

// collect reads the conversations the client opens.
func (m *talkMonitor) collect(router *packetRouter, client *net.UDPAddr) {
	for conv := range router.opened {
		if conv == convControl || conv == m.mediaConv {
			continue
		}
		m.talkConv <- conv
		s, err := newKCP(router, conv, client)
		if err != nil {
			return
		}
		go m.read(s)
	}
}

// read hands every message the client sends on s to frames.
func (m *talkMonitor) read(s *kcp.UDPSession) {
	defer s.Close()
	buf := make([]byte, 65535)
	for {
		_ = s.SetReadDeadline(time.Now().Add(5 * time.Second))
		n, err := s.Read(buf)
		if err != nil {
			return
		}
		if plain, err := open(testKey, buf[:n]); err == nil {
			m.frames <- plain
		}
	}
}

// A whole talk over the real transport: the format comes from the startup
// sequence's QueryAudioInfo, the frames arrive on the talk conversation, and
// the stop follows Close.
func TestTalkOverTheSession(t *testing.T) {
	loopbackMonitors(t)
	cloud := newFakeCloud()
	monitor := startTalkMonitor(t, 0x00030001)
	var seen sync.Map
	c := NewClient(ClientConfig{
		DeviceID: "dev", LocalKey: "fake-local-key-0", Password: "fake-p2p-pass", UID: "uid",
		Signaller: cloud, MotoID: "moto-1", HandshakeTimeout: 5 * time.Second,
		OnControlMessage: func(msg []byte) {
			if m, ok := parseCommand(msg); ok {
				seen.Store(m.cmd, true)
			}
		},
	})
	defer c.Close()
	go func() {
		if _, ok := cloud.await(2 * time.Second).(SignalFrame); ok {
			cloud.say(TypeAnswer, answerSDP(true), "")
			cloud.say(TypeCandidate, "", candidateLine(monitor.addr()))
		}
	}()
	if err := c.Start(context.Background()); err != nil {
		t.Fatalf("start: %v", err)
	}
	eventually(t, "the talk to be ready", func() bool { return c.TalkReady() == nil })
	if info, ok := c.AudioInfo(); !ok || info.SampleRate() != 16000 {
		t.Errorf("AudioInfo() = %+v, %v", info, ok)
	}
	if _, ok := seen.Load(uint16(cmdQueryAudioInfo)); !ok {
		t.Error("OnControlMessage did not see the QueryAudioInfo answer")
	}

	talk, err := c.StartTalk(context.Background())
	if err != nil {
		t.Fatalf("StartTalk: %v", err)
	}
	if talk.Conv != 0x00030002 {
		t.Errorf("talk conversation %#x", talk.Conv)
	}
	talk.Write(make([]byte, 3*talkChunkBytes))
	select {
	case conv := <-monitor.talkConv:
		if conv != 0x00030002 {
			t.Errorf("frames on conversation %#x", conv)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("no talk conversation reached the monitor")
	}
	for i := 0; i < 3; i++ {
		select {
		case f := <-monitor.frames:
			if binary.LittleEndian.Uint32(f[4:]) != talk.RequestID || binary.LittleEndian.Uint32(f[8:]) != CodecPCM {
				t.Errorf("frame header % x", f[:talkFrameHeaderLen])
			}
		case <-time.After(3 * time.Second):
			t.Fatalf("frame %d did not arrive", i)
		}
	}
	if err := talk.Close(); err != nil {
		t.Fatal(err)
	}
	var ops []uint32
	deadline := time.After(3 * time.Second)
	for len(ops) < 2 {
		select {
		case m := <-monitor.control:
			if m.cmd == cmdAudioSpeaker {
				ops = append(ops, binary.LittleEndian.Uint32(m.payload[4:]))
			}
		case <-deadline:
			t.Fatalf("command 8 operations %v, want start then stop", ops)
		}
	}
	if ops[0] != speakerStart || ops[1] != speakerStop {
		t.Errorf("command 8 operations %v", ops)
	}
}

// The monitor sends its microphone on the conversation the talk uses
// (channel 2; the SCD951 did, 01-12-2026), so the talk writes to the
// stream's own audio conversation. The stream's audio keeps coming, each
// message once and in order, during the talk and after its Close, and the
// talk frames reach the monitor on that conversation.
func TestTalkSharesTheMonitorsAudioConversation(t *testing.T) {
	loopbackMonitors(t)
	cloud := newFakeCloud()
	monitor := newTalkMonitor(t, 0x00030001, true)
	var mu sync.Mutex
	var stamps []uint64
	audio := func() int {
		mu.Lock()
		defer mu.Unlock()
		return len(stamps)
	}
	closed := make(chan error, 1)
	c := NewClient(ClientConfig{
		DeviceID: "dev", LocalKey: "fake-local-key-0", Password: "fake-p2p-pass", UID: "uid",
		Signaller: cloud, MotoID: "moto-1", HandshakeTimeout: 5 * time.Second,
		OnAudio: func(f *AudioFrame) {
			mu.Lock()
			stamps = append(stamps, f.Timestamp)
			mu.Unlock()
		},
		OnClosed: func(err error) { closed <- err },
	})
	defer c.Close()
	go func() {
		if _, ok := cloud.await(2 * time.Second).(SignalFrame); ok {
			cloud.say(TypeAnswer, answerSDP(true), "")
			cloud.say(TypeCandidate, "", candidateLine(monitor.addr()))
		}
	}()
	if err := c.Start(context.Background()); err != nil {
		t.Fatalf("start: %v", err)
	}
	eventually(t, "the talk to be ready", func() bool { return c.TalkReady() == nil })
	eventually(t, "the monitor's audio", func() bool { return audio() >= 5 })

	talk, err := c.StartTalk(context.Background())
	if err != nil {
		t.Fatalf("StartTalk: %v", err)
	}
	if talk.Conv != 0x00030002 {
		t.Fatalf("talk conversation %#x, want the monitor's audio conversation 0x30002", talk.Conv)
	}
	const frames = 20
	talk.Write(make([]byte, frames*talkChunkBytes))
	for i := 0; i < frames; i++ {
		select {
		case f := <-monitor.frames:
			if binary.LittleEndian.Uint32(f[:4]) != mediaMagic || binary.LittleEndian.Uint32(f[4:]) != talk.RequestID {
				t.Fatalf("frame %d header % x", i, f[:talkFrameHeaderLen])
			}
		case <-time.After(3 * time.Second):
			t.Fatalf("talk frame %d did not arrive", i)
		}
	}
	if err := talk.Close(); err != nil {
		t.Fatal(err)
	}
	after := audio()
	eventually(t, "the monitor's audio after the talk", func() bool { return audio() >= after+20 })
	select {
	case err := <-closed:
		t.Fatalf("the stream ended: %v", err)
	default:
	}
	mu.Lock()
	defer mu.Unlock()
	for i, ts := range stamps {
		if ts != stamps[0]+uint64(i) {
			t.Fatalf("audio message %d has timestamp %d after %d: lost, repeated or out of order", i, ts, stamps[i-1])
		}
	}
}

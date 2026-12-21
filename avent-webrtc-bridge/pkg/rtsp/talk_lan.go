package rtsp

import (
	"context"
	"errors"
	"fmt"
	"sync"

	"avent-webrtc-bridge/pkg/core"
	"avent-webrtc-bridge/pkg/lan"

	"github.com/pion/rtp"
)

// Talk on demand over the stream's own LAN or imm session, the RTSPServer's
// LANTalk option: the monitor's speaker opens with command 8, as the app's
// talk button opens it, and no second session (and no cloud) is needed. When
// the stream runs on webrtc, or its session cannot talk, a talk opens its
// webrtc session as before. The talk itself was tried on two monitors with
// pkg/lan's client (see pkg/lan/talk.go), and through this path on an SCD951
// (01-12-2026), with go2rtc 1.9.15 sending a file to the backchannel.

// lanTalk is a talk running on a LAN or imm session (lan.Talk).
type lanTalk interface {
	Write(pcm []byte)
	Close() error
	Done() <-chan struct{}
	Err() error
}

// lanTalkClient is the part of lan.Client a talk on its session needs.
type lanTalkClient interface {
	TalkReady() error
	StartTalk(ctx context.Context) (lanTalk, error)
}

// lanClientTalk adapts lan.Client to lanTalkClient.
type lanClientTalk struct{ *lan.Client }

func (c lanClientTalk) StartTalk(ctx context.Context) (lanTalk, error) {
	t, err := c.Client.StartTalk(ctx)
	if err != nil {
		return nil, err
	}
	return t, nil
}

// talkClient is the session's talk side while the source streams, nil before
// Start succeeded and once it stopped or died.
func (s *LANSource) talkClient() lanTalkClient {
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.running || s.stopped || s.reported {
		return nil
	}
	switch c := s.client.(type) {
	case *lan.Client:
		return lanClientTalk{c}
	case lanTalkClient:
		return c
	}
	return nil
}

// lanTalkSession returns a talk session on the stream's LAN or imm session,
// or nil when the talk must open its webrtc session: LANTalk off, no such
// session, one that cannot talk now, or one a talk already failed on.
func (cs *CameraStream) lanTalkSession(onError func(error)) talkSession {
	if cs.server == nil || !cs.server.LANTalk {
		return nil
	}
	cs.mutex.RLock()
	src, failed := cs.lan, cs.lanTalkFailed
	cs.mutex.RUnlock()
	if src == nil {
		return nil
	}
	if src == failed {
		core.Logger.Info().Msgf("Not talking to %s over its stream's session: a talk failed on it", cs.camera.DeviceName)
		return nil
	}
	owner, ok := src.(interface{ talkClient() lanTalkClient })
	if !ok {
		return nil
	}
	client := owner.talkClient()
	if client == nil {
		return nil
	}
	if err := client.TalkReady(); err != nil {
		core.Logger.Info().Msgf("Not talking to %s over its stream's session: %v", cs.camera.DeviceName, err)
		return nil
	}
	ctx, cancel := context.WithCancel(context.Background())
	return &lanTalkSession{
		name:    cs.camera.DeviceName,
		client:  client,
		onError: onError,
		ctx:     ctx,
		cancel:  cancel,
		failed: func() {
			cs.mutex.Lock()
			if cs.lan == src {
				cs.lanTalkFailed = src
			}
			cs.mutex.Unlock()
		},
	}
}

// lanTalkSession is a talk on the stream's LAN or imm session. It turns the
// clients' G.711 into the 16 kHz PCM the talk takes, as the webrtc path does.
type lanTalkSession struct {
	name    string
	client  lanTalkClient
	onError func(error)
	// failed keeps later talks on this stream's session off it.
	failed func()
	ctx    context.Context // ends with Stop, which ends a start still waiting
	cancel context.CancelFunc
	pcm    talkPCM

	mu      sync.Mutex
	talk    lanTalk
	stopped bool
}

func (s *lanTalkSession) Start() error {
	t, err := s.client.StartTalk(s.ctx)
	if err != nil {
		if s.ctx.Err() == nil {
			s.failed()
		}
		return fmt.Errorf("talk over the stream's session: %w", err)
	}
	s.mu.Lock()
	if s.stopped {
		s.mu.Unlock()
		_ = t.Close()
		return errors.New("talk over the stream's session: stopped")
	}
	s.talk = t
	s.mu.Unlock()
	core.Logger.Info().Msgf("Talking to %s over its stream's session: %v", s.name, t)
	go func() {
		<-t.Done()
		if err := t.Err(); err != nil { // not Stop: the session ended or a write failed
			s.onError(fmt.Errorf("talk over the stream's session: %w", err))
		}
	}()
	return nil
}

func (s *lanTalkSession) Stop() {
	s.cancel()
	s.mu.Lock()
	s.stopped = true
	t := s.talk
	s.talk = nil
	s.mu.Unlock()
	if t != nil {
		// A session that already ended cannot carry the stop; that is no news.
		if err := t.Close(); err != nil && t.Err() == nil {
			core.Logger.Warn().Err(err).Msgf("Could not tell %s that the talk ended", s.name)
		}
	}
}

func (s *lanTalkSession) BackchannelReady() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.talk != nil
}

// ForwardBackchannelAudioPacket takes G.711, the only audio the backchannel
// offers; anything else is dropped.
func (s *lanTalkSession) ForwardBackchannelAudioPacket(p *rtp.Packet) {
	if p.PayloadType != 0 && p.PayloadType != 8 {
		return
	}
	s.mu.Lock()
	t := s.talk
	s.mu.Unlock()
	if t == nil {
		return
	}
	for _, pcm := range s.pcm.convert(p) {
		t.Write(pcm.Payload)
	}
}

package rtsp

import "avent-webrtc-bridge/pkg/core"

// startLANOnly runs a stream with the cloud fallback none: one LAN attempt
// and nothing else, so no stream ever reaches the cloud. When the attempt
// fails the clients are closed, so the request ends instead of waiting for
// media that will not come. Neither a failure here nor a stream that dies
// (lanDied) starts a cool-down, and lanEligible ignores one: with no cloud to
// wait on, the next start tries the LAN again.
func (cs *CameraStream) startLANOnly(gen uint64) {
	cs.mutex.Lock()
	if cs.superseded(gen) {
		cs.mutex.Unlock()
		return
	}
	fail := func(reason string) {
		core.Logger.Warn().Msgf("Stream of %s did not start over the LAN: %s; the cloud fallback is none, so its clients are closed", cs.camera.DeviceName, reason)
		clients := cs.teardownLocked()
		cs.mutex.Unlock()
		closeClients(clients)
	}
	if ok, reason := cs.lanEligible(); !ok {
		fail(reason)
		return
	}
	source := cs.lanFactory(cs.forwarder)
	// Set before Start, so a death between Start and the commit below reaches
	// lanDied, whose teardown cancels the attempt.
	cs.lan = source
	source.SetOnError(func(err error) { cs.lanDied(source, err) })
	stopped, err := cs.runLANAttempt(source)
	if stopped {
		cs.mutex.Unlock()
		return
	}
	if err != nil {
		cs.lan = nil
		source.Stop()
		fail(err.Error())
		return
	}
	cs.markActive(PathLocal)
	if len(cs.clients) == 0 { // the last client left during the attempt
		cs.scheduleShutdown()
	}
	cs.mutex.Unlock()
	core.Logger.Info().Msgf("Streaming %s with LAN signalling", cs.camera.DeviceName)
}

package lan

import (
	"bytes"
	"context"
	"crypto/aes"
	"crypto/cipher"
	"encoding/binary"
	"errors"
	"net"
	"strconv"
	"testing"
	"time"
)

func TestSessionKeyMatchesSDK(t *testing.T) {
	localNonce := []byte("0123456789ABCDEF")
	remoteNonce := []byte("fedcba9876543210")

	mixed := make([]byte, nonceLen)
	for i := range mixed {
		mixed[i] = localNonce[i] ^ remoteNonce[i]
	}
	block, err := aes.NewCipher(testKey)
	if err != nil {
		t.Fatal(err)
	}
	gcm, err := cipher.NewGCMWithNonceSize(block, gcmIVLen)
	if err != nil {
		t.Fatal(err)
	}
	// Go's Seal returns ciphertext||tag with no IV prefix, so the key is the first 16 bytes.
	want := gcm.Seal(nil, localNonce[:gcmIVLen], mixed, nil)[:nonceLen]

	got, err := sessionKey(V35, testKey, localNonce, remoteNonce)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(got, want) {
		t.Fatalf("sessionKey = %x, want %x", got, want)
	}
}

func TestDialHonoursContextDeadline(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	go func() {
		c, err := ln.Accept()
		if err == nil {
			defer c.Close()
			time.Sleep(3 * time.Second) // accept and never write
		}
	}()

	old := dialPort
	_, port, _ := net.SplitHostPort(ln.Addr().String())
	dialPort, _ = strconv.Atoi(port)
	defer func() { dialPort = old }()

	ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer cancel()
	start := time.Now()
	if _, err := Dial(ctx, "127.0.0.1", "dev", string(testKey), V35); err == nil {
		t.Fatal("expected an error from a silent monitor")
	}
	if d := time.Since(start); d > time.Second {
		t.Fatalf("Dial took %v, want under 1s", d)
	}
}

func TestRecvResyncsPastAnImplausibleLength(t *testing.T) {
	client, monitor := pipeSessions()
	defer client.Close()
	defer monitor.Close()

	// A 6699 header whose length field is zero, as a desynced stream would
	// produce, followed by a real frame.
	bogus := make([]byte, header6699Len)
	binary.BigEndian.PutUint32(bogus[0:4], Prefix6699)
	go func() {
		_, _ = monitor.conn.Write(bogus)
		_ = monitor.Send(CmdHeartbeat, testIV, []byte("ok"))
	}()

	h, payload, err := client.Recv(time.Second)
	if err != nil {
		t.Fatalf("Recv after a bad length: %v", err)
	}
	if h.Cmd != CmdHeartbeat || string(payload) != "ok" {
		t.Fatalf("got cmd %d payload %q, want the frame after the bad header", h.Cmd, payload)
	}
	if len(client.readBuf) != 0 {
		t.Fatalf("%d bytes left in the read buffer", len(client.readBuf))
	}
}

func TestDialReturnsTheContextErrorWhenCancelled(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	go func() {
		c, err := ln.Accept()
		if err == nil {
			defer c.Close()
			time.Sleep(2 * time.Second) // accept and never write
		}
	}()

	old := dialPort
	_, port, _ := net.SplitHostPort(ln.Addr().String())
	dialPort, _ = strconv.Atoi(port)
	defer func() { dialPort = old }()

	ctx, cancel := context.WithCancel(context.Background())
	time.AfterFunc(100*time.Millisecond, cancel)
	_, err = Dial(ctx, "127.0.0.1", "dev", string(testKey), V35)
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("Dial = %v, want context.Canceled", err)
	}
}

// fakeNegotiation answers Dial's key negotiation with frame, as a monitor
// at dialPort would, and holds the connection until Dial lets go.
func fakeNegotiation(t *testing.T, frame []byte) {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ln.Close() })
	old := dialPort
	_, port, _ := net.SplitHostPort(ln.Addr().String())
	dialPort, _ = strconv.Atoi(port)
	t.Cleanup(func() { dialPort = old })
	go func() {
		conn, err := ln.Accept()
		if err != nil {
			return
		}
		defer conn.Close()
		_, _ = conn.Write(frame)
		_ = conn.SetReadDeadline(time.Now().Add(2 * time.Second))
		buf := make([]byte, 512)
		for {
			if _, err := conn.Read(buf); err != nil {
				return
			}
		}
	}()
}

// A negotiation that fails on the key or on the answer's form says which,
// for errors.Is, with the error's text as it was.
func TestDialNamesWhyTheNegotiationFailed(t *testing.T) {
	nonce := []byte("fedcba9876543210")
	otherKey := []byte("another-key-1234")
	retcode := make([]byte, retcodeLen)
	answer := append(append(append([]byte{}, retcode...), nonce...), make([]byte, 32)...) // HMAC all zero
	pack35 := func(key []byte, cmd uint32, plain []byte) []byte {
		f, err := Pack6699(key, testIV, 1, cmd, plain)
		if err != nil {
			t.Fatal(err)
		}
		return f
	}
	pack34 := func(key []byte, plain []byte) []byte {
		f, err := pack55AA34(key, 1, CmdSessKeyNegResp, plain, true)
		if err != nil {
			t.Fatal(err)
		}
		return f
	}
	for _, c := range []struct {
		name    string
		version Version
		frame   []byte
		kind    error
		text    string
	}{
		{"3.5 under another key", V35, pack35(otherKey, CmdSessKeyNegResp, answer), ErrWrongKey,
			"lan: neg response: lan: decrypt cmd 4: cipher: message authentication failed"},
		{"3.5 HMAC of another key", V35, pack35(testKey, CmdSessKeyNegResp, answer), ErrWrongKey,
			"lan: negotiation HMAC mismatch, wrong localKey"},
		{"3.5 short answer", V35, pack35(testKey, CmdSessKeyNegResp, append(retcode, nonce...)), ErrNegotiation,
			"lan: negotiation response too short"},
		{"3.5 another command", V35, pack35(testKey, CmdHeartbeat, answer), ErrNegotiation,
			"lan: expected cmd 4, got 9"},
		{"3.4 under another key", V34, pack34(otherKey, answer[retcodeLen:]), ErrWrongKey,
			"lan: neg response: lan: cmd 4: HMAC mismatch"},
	} {
		t.Run(c.name, func(t *testing.T) {
			fakeNegotiation(t, c.frame)
			ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
			defer cancel()
			s, err := Dial(ctx, "127.0.0.1", "dev", string(testKey), c.version)
			if err == nil {
				s.Close()
				t.Fatal("Dial accepted the answer")
			}
			if !errors.Is(err, c.kind) || err.Error() != c.text {
				t.Fatalf("Dial = %q; want %q, errors.Is %v", err, c.text, c.kind)
			}
		})
	}
}

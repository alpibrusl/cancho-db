// A PostgreSQL client through TLS whose key exchange groups are given (docs/m3-engine.md 6ec): Go's crypto/tls, which has
// X25519MLKEM768 from Go 1.24. It asks for TLS with an SSLRequest, checks the server's certificate against a file, logs in
// with no password, runs `select 1` and says `ok`, or why not, and its status. Which group was agreed is not its to say:
// tests/engine_pq.py reads it from the bytes between it and the server.
//
//	pqclient HOST:PORT CAFILE SERVERNAME GROUP[,GROUP...]     (groups: X25519MLKEM768, X25519, P256, P384)
package main

import (
	"crypto/tls"
	"crypto/x509"
	"encoding/binary"
	"fmt"
	"io"
	"net"
	"os"
	"strings"
	"time"
)

var groups = map[string]tls.CurveID{"X25519MLKEM768": tls.X25519MLKEM768, "X25519": tls.X25519, "P256": tls.CurveP256, "P384": tls.CurveP384}

func message(t byte, body []byte) []byte {
	m := []byte{t, 0, 0, 0, 0}
	binary.BigEndian.PutUint32(m[1:], uint32(len(body)+4))
	return append(m, body...)
}

// until reads messages up to ReadyForQuery, and says whether a DataRow was `want` and whether an error came.
func until(c io.Reader, want string) (bool, error) {
	seen := false
	for {
		head := make([]byte, 5)
		if _, err := io.ReadFull(c, head); err != nil {
			return seen, err
		}
		body := make([]byte, binary.BigEndian.Uint32(head[1:])-4)
		if _, err := io.ReadFull(c, body); err != nil {
			return seen, err
		}
		switch head[0] {
		case 'E':
			return seen, fmt.Errorf("error: %q", body)
		case 'D':
			seen = seen || (len(body) >= 6 && string(body[6:]) == want)
		case 'Z':
			return seen, nil
		}
	}
}

func run() error {
	if len(os.Args) != 5 {
		return fmt.Errorf("usage: pqclient HOST:PORT CAFILE SERVERNAME GROUP[,GROUP...]")
	}
	pem, err := os.ReadFile(os.Args[2])
	if err != nil {
		return err
	}
	roots := x509.NewCertPool()
	if !roots.AppendCertsFromPEM(pem) {
		return fmt.Errorf("no certificate in %s", os.Args[2])
	}
	var prefs []tls.CurveID
	for _, g := range strings.Split(os.Args[4], ",") {
		id, ok := groups[g]
		if !ok {
			return fmt.Errorf("no group %q", g)
		}
		prefs = append(prefs, id)
	}
	raw, err := net.DialTimeout("tcp", os.Args[1], 10*time.Second)
	if err != nil {
		return err
	}
	defer raw.Close()
	raw.SetDeadline(time.Now().Add(20 * time.Second))
	if _, err := raw.Write([]byte{0, 0, 0, 8, 4, 210, 22, 47}); err != nil {
		return err
	}
	answer := make([]byte, 1)
	if _, err := io.ReadFull(raw, answer); err != nil || answer[0] != 'S' {
		return fmt.Errorf("TLS not given: %q %v", answer, err)
	}
	c := tls.Client(raw, &tls.Config{RootCAs: roots, ServerName: os.Args[3], MinVersion: tls.VersionTLS13, CurvePreferences: prefs})
	if err := c.Handshake(); err != nil {
		return fmt.Errorf("handshake: %v", err)
	}
	startup := []byte{0, 3, 0, 0}
	startup = append(startup, "user\x00tester\x00database\x00anything\x00\x00"...)
	length := make([]byte, 4)
	binary.BigEndian.PutUint32(length, uint32(len(startup)+4))
	if _, err := c.Write(append(length, startup...)); err != nil {
		return err
	}
	if _, err := until(c, ""); err != nil {
		return fmt.Errorf("startup: %v", err)
	}
	if _, err := c.Write(message('Q', []byte("select 1\x00"))); err != nil {
		return err
	}
	one, err := until(c, "1")
	if err != nil || !one {
		return fmt.Errorf("select 1: %v %v", one, err)
	}
	c.Write(message('X', nil))
	return c.Close()
}

func main() {
	if err := run(); err != nil {
		fmt.Println("fail:", err)
		os.Exit(1)
	}
	fmt.Println("ok")
}

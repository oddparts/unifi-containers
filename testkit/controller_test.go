package testkit

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func fastPoll(t *testing.T) {
	old := readyPollInterval
	readyPollInterval = time.Millisecond
	t.Cleanup(func() { readyPollInterval = old })
}

func alive(context.Context) error { return nil }

func TestWaitReady(t *testing.T) {
	fastPoll(t)
	calls := 0
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		if calls++; calls < 3 {
			w.WriteHeader(http.StatusServiceUnavailable)
		}
	}))
	defer srv.Close()
	if err := waitReady(context.Background(), srv.URL, time.Minute, alive); err != nil || calls != 3 {
		t.Fatalf("err %v after %d polls", err, calls)
	}
}

func TestWaitReadyTimesOut(t *testing.T) {
	fastPoll(t)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusServiceUnavailable)
	}))
	defer srv.Close()
	err := waitReady(context.Background(), srv.URL, 50*time.Millisecond, alive)
	if !errors.Is(err, context.DeadlineExceeded) || !strings.Contains(err.Error(), "HTTP 503") {
		t.Fatalf("got %v", err)
	}
}

func TestWaitReadyStopsOnADeadContainer(t *testing.T) {
	fastPoll(t)
	srv := httptest.NewServer(http.NotFoundHandler())
	defer srv.Close()
	dead := errors.New("container exited")
	err := waitReady(context.Background(), srv.URL, time.Minute, func(context.Context) error { return dead })
	if !errors.Is(err, dead) {
		t.Fatalf("got %v", err)
	}
}

func TestInformURL(t *testing.T) {
	if got, err := informURL("172.18.0.2"); err != nil || got != "http://172.18.0.2:8080/inform" {
		t.Fatalf("%q %v", got, err)
	}
	for _, ip := range []string{"", "localhost", "127.0.0.1", "0.0.0.0", "fd00::2", "::ffff:172.18.0.2"} {
		if _, err := informURL(ip); err == nil {
			t.Errorf("%q accepted", ip)
		}
	}
}

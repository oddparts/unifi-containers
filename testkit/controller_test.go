package testkit

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/moby/moby/api/types/container"
	"github.com/testcontainers/testcontainers-go"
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

func TestRetryDocker(t *testing.T) {
	saved := dockerBackoff
	dockerBackoff = []time.Duration{time.Millisecond, time.Millisecond}
	t.Cleanup(func() { dockerBackoff = saved })
	opts := Options{Logf: t.Logf}
	reaper := errors.New("reaper: context deadline exceeded")

	calls := 0
	v, err := retryDocker(t.Context(), opts, "flaky", func() (int, error) {
		if calls++; calls < 3 {
			return 0, reaper
		}
		return 7, nil
	})
	if err != nil || v != 7 || calls != 3 {
		t.Errorf("a create that recovers: got %d, %v after %d calls", v, err, calls)
	}

	calls = 0
	broken := func() (int, error) {
		calls++
		return 0, reaper
	}
	_, err = retryDocker(t.Context(), opts, "broken", broken)
	if !errors.Is(err, reaper) || calls != len(dockerBackoff)+1 {
		t.Errorf("a create that never recovers: %v after %d calls", err, calls)
	}

	// Long enough that only the context can end the wait.
	dockerBackoff = []time.Duration{time.Hour}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	calls = 0
	if _, err = retryDocker(ctx, opts, "cancelled", broken); !errors.Is(err, reaper) || calls != 1 {
		t.Errorf("a cancelled context: %v after %d calls", err, calls)
	}
}

type stateOnly struct {
	testcontainers.Container
	st *container.State
}

func (s stateOnly) State(context.Context) (*container.State, error) { return s.st, nil }

func (s stateOnly) Logs(context.Context) (io.ReadCloser, error) { return nil, errors.New("no logs") }

func TestDiagnoseShowsDockersVerdict(t *testing.T) {
	start := time.Date(2026, 10, 5, 7, 38, 30, 0, time.UTC)
	long := "head-of-a-long-probe" + strings.Repeat("x", 5000) + "tail-of-a-long-probe"
	var got strings.Builder
	c := &Controller{
		opts: Options{Logf: func(f string, a ...any) { fmt.Fprintf(&got, f+"\n", a...) }},
		Container: stateOnly{st: &container.State{
			Status:    "running",
			StartedAt: "2026-10-05T07:38:00Z",
			Health: &container.Health{
				Status:        container.Starting,
				FailingStreak: 2,
				Log: []*container.HealthcheckResult{
					{Start: start, End: start.Add(1500 * time.Millisecond), ExitCode: 1, Output: "unifi-core not ready\n"},
					{Start: start.Add(30 * time.Second), End: start.Add(31 * time.Second), ExitCode: 1, Output: long},
				},
			},
		}},
	}
	c.diagnose(t.Context())

	for _, want := range []string{
		"container state: running, exit code 0, OOM-killed false, started 2026-10-05T07:38:00Z",
		"health: starting, failing streak 2",
		"probe 2026-10-05T07:38:30Z (1.5s): exit 1: unifi-core not ready",
		"tail-of-a-long-probe",
	} {
		if !strings.Contains(got.String(), want) {
			t.Errorf("diagnostics lack %q:\n%s", want, &got)
		}
	}
	if strings.Contains(got.String(), "head-of-a-long-probe") {
		t.Error("a long probe output was logged whole")
	}
}

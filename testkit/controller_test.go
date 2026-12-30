package testkit

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"runtime"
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

func TestStartupTimeoutIsTheStandaloneOnes(t *testing.T) {
	long := Options{StartupTimeout: time.Hour}
	for name, tc := range map[string]struct {
		img  imageConfig
		opts Options
		want time.Duration
	}{
		"standalone default": {networkImage(), Options{}, standaloneStartup},
		"standalone set":     {networkImage(), long, time.Hour},
		"console":            {consoleImage(), long, 13 * time.Minute},
	} {
		s, err := specFor(tc.img)
		if err != nil {
			t.Fatal(err)
		}
		s.override(tc.opts)
		if s.startup != tc.want {
			t.Errorf("%s: startup %s, want %s", name, s.startup, tc.want)
		}
	}
	if got := (Options{}).bootLimit(); got != UOSBoot {
		t.Errorf("default boot limit %s, want %s", got, UOSBoot)
	}
	if got := long.bootLimit(); got != PullAllowance+time.Hour {
		t.Errorf("boot limit %s does not outlast the startup timeout", got)
	}
}

// keyed is a container whose log and key file a failed boot reads.
type keyed struct {
	stateOnly
	log, key string
}

func (k keyed) Logs(context.Context) (io.ReadCloser, error) {
	return io.NopCloser(strings.NewReader(k.log)), nil
}

func (k keyed) CopyFileFromContainer(context.Context, string) (io.ReadCloser, error) {
	return io.NopCloser(strings.NewReader(k.key + "\n")), nil
}

func TestDiagnoseMasksSecrets(t *testing.T) {
	var got strings.Builder
	c := &Controller{
		Interface: Interface{APIKeyFile: "/unifi/api-key"},
		opts: Options{
			Env: map[string]string{
				"UOS_ADMIN_PASS": "hunter2-hunter2", "UOS_ADMIN_USER": "plain-username",
				"UOS_API_KEY_FILE": "/unifi/api-key",
			},
			Secrets: []string{"caller-held-secret"},
			Logf:    func(f string, a ...any) { fmt.Fprintf(&got, f+"\n", a...) },
		},
		Container: keyed{
			stateOnly: stateOnly{st: &container.State{Health: &container.Health{
				Log: []*container.HealthcheckResult{{Output: "probe saw minted-api-key-value"}},
			}}},
			key: "minted-api-key-value",
			log: "reusing minted-api-key-value from /unifi/api-key\n" +
				"login plain-username hunter2-hunter2 caller-held-secret\n",
		},
	}
	c.diagnose(t.Context())

	for _, secret := range []string{"minted-api-key-value", "hunter2-hunter2", "caller-held-secret"} {
		if strings.Contains(got.String(), secret) {
			t.Errorf("diagnostics show %q:\n%s", secret, &got)
		}
	}
	for _, want := range []string{"probe saw [redacted]", "plain-username [redacted] [redacted]", "from /unifi/api-key"} {
		if !strings.Contains(got.String(), want) {
			t.Errorf("diagnostics lack %q:\n%s", want, &got)
		}
	}
}

func TestDiagnoseMasksShortSecrets(t *testing.T) {
	var got strings.Builder
	c := &Controller{
		opts: Options{
			Env:     map[string]string{"UOS_ADMIN_PASS": "pw7char", "UOS_SEED_API_KEY": "true"},
			Secrets: []string{"s3cr"},
			Logf:    func(f string, a ...any) { fmt.Fprintf(&got, f+"\n", a...) },
		},
		Container: keyed{stateOnly: stateOnly{st: &container.State{}}, log: "login pw7char s3cr true\n"},
	}
	c.diagnose(t.Context())
	if !strings.Contains(got.String(), "login [redacted] [redacted] true") {
		t.Errorf("diagnostics:\n%s", &got)
	}
}

func TestDiagnoseMasksASecretEndingInASpaceInProbeOutput(t *testing.T) {
	var got strings.Builder
	probe := &container.HealthcheckResult{Output: "login example-password "}
	c := &Controller{
		opts: Options{
			Env:  map[string]string{"UOS_ADMIN_PASS": "example-password "},
			Logf: func(f string, a ...any) { fmt.Fprintf(&got, f+"\n", a...) },
		},
		Container: keyed{stateOnly: stateOnly{st: &container.State{
			Health: &container.Health{Log: []*container.HealthcheckResult{probe}},
		}}},
	}
	c.diagnose(t.Context())
	if strings.Contains(got.String(), "example-password") {
		t.Errorf("diagnostics:\n%s", &got)
	}
}

// noisy is a container with a log far larger than what a failed boot prints.
type noisy struct {
	stateOnly
	log func() io.Reader
}

func (n noisy) Logs(context.Context) (io.ReadCloser, error) { return io.NopCloser(n.log()), nil }

// xs is an endless run of one byte.
type xs struct{}

func (xs) Read(p []byte) (int, error) {
	for i := range p {
		p[i] = 'x'
	}
	return len(p), nil
}

func TestDiagnoseReadsABoundedLogAndMasksASecretAtTheCut(t *testing.T) {
	const secret = "a-secret-that-straddles-the-tail-boundary"
	var got strings.Builder
	c := &Controller{
		opts: Options{
			Secrets: []string{secret},
			Logf:    func(f string, a ...any) { fmt.Fprintf(&got, f+"\n", a...) },
		},
		Container: noisy{stateOnly: stateOnly{st: &container.State{}}, log: func() io.Reader {
			// The last 16 KiB begins halfway through the secret.
			return io.MultiReader(io.LimitReader(xs{}, 64<<20), strings.NewReader(secret),
				io.LimitReader(xs{}, 16<<10-int64(len(secret)/2)))
		}},
	}
	var before, after runtime.MemStats
	runtime.ReadMemStats(&before)
	c.diagnose(t.Context())
	runtime.ReadMemStats(&after)
	if used := after.TotalAlloc - before.TotalAlloc; used > 4<<20 {
		t.Errorf("diagnosing a 64 MiB log allocated %d MiB", used>>20)
	}
	if strings.Contains(got.String(), "boundary") {
		t.Error("diagnostics show the end of a secret")
	}
	if n := got.Len(); n < 15<<10 || n > 17<<10 {
		t.Errorf("printed %d bytes, want about 16 KiB", n)
	}
}

// pulled is a console whose daemon names the mirror in what it says.
func TestRunKeepsTheMirrorOutOfMessages(t *testing.T) {
	t.Setenv(MirrorEnv, "mirror.internal:5000/ghcr")
	var got strings.Builder
	opts := Options{Logf: func(f string, a ...any) { fmt.Fprintf(&got, f+"\n", a...) }}
	opts.logf("create container failed: %v", errors.New("no such image mirror.internal:5000/ghcr/x/y"))
	tclog := scrubbed{to: testLogger(func(f string, a ...any) { fmt.Fprintf(&got, f+"\n", a...) })}
	tclog.Printf("No image auth found for %s", "mirror.internal:5000")
	wrapped := hide(fmt.Errorf("pull mirror.internal:5000/ghcr/x/y: %w", context.DeadlineExceeded))
	if !errors.Is(wrapped, context.DeadlineExceeded) {
		t.Error("the cause is lost")
	}
	fmt.Fprintln(&got, wrapped)
	if strings.Contains(got.String(), "mirror.internal") {
		t.Errorf("the mirror is named:\n%s", &got)
	}
}

type testLogger func(string, ...any)

func (l testLogger) Printf(f string, a ...any) { l(f, a...) }

func TestOptionsLimitTheContainer(t *testing.T) {
	s, err := specFor(networkImage())
	if err != nil {
		t.Fatal(err)
	}
	s.override(Options{Memory: 4 << 30, CPUs: 1.5})
	hc := &container.HostConfig{}
	request("ref", "net", nil, s).HostConfigModifier(hc)
	if hc.Memory != 4<<30 || hc.NanoCPUs != 1_500_000_000 {
		t.Errorf("memory %d, nano CPUs %d", hc.Memory, hc.NanoCPUs)
	}
}

func TestRunNamesTheImageAsTheCallerDid(t *testing.T) {
	t.Setenv(MirrorEnv, "mirror.internal:5000")
	// No daemon, so the boot fails after naming its image.
	t.Setenv("DOCKER_HOST", "tcp://127.0.0.1:1")
	var got strings.Builder
	_, err := Run(t.Context(), Options{
		Image: "ghcr.io/oddparts/unifi-network:1",
		Logf:  func(f string, a ...any) { fmt.Fprintf(&got, f+"\n", a...) },
	})
	if err == nil {
		t.Fatal("booted with no daemon")
	}
	fmt.Fprintln(&got, err)
	if s := got.String(); strings.Contains(s, "mirror.internal") || !strings.Contains(s, "ghcr.io/oddparts/unifi-network:1") {
		t.Errorf("got:\n%s", s)
	}
}

// keyedAt holds the key at one path only.
type keyedAt struct {
	keyed
	path string
}

func (k keyedAt) CopyFileFromContainer(ctx context.Context, path string) (io.ReadCloser, error) {
	if path != k.path {
		return nil, fmt.Errorf("no file %s", path)
	}
	return k.keyed.CopyFileFromContainer(ctx, path)
}

func TestTheCallersEnvironmentPlacesTheKey(t *testing.T) {
	for name, tc := range map[string]struct {
		env  map[string]string
		at   string
		read bool
	}{
		"image":     {nil, "/unifi/api-key", true},
		"moved":     {map[string]string{"UOS_API_KEY_FILE": "/unifi/mine"}, "/unifi/mine", true},
		"empty":     {map[string]string{"UOS_API_KEY_FILE": ""}, "/unifi/api-key", true},
		"on":        {map[string]string{"UOS_SEED_API_KEY": "1"}, "/unifi/api-key", true},
		"zero":      {map[string]string{"UOS_SEED_API_KEY": "0"}, "/unifi/api-key", false},
		"false":     {map[string]string{"UOS_SEED_API_KEY": "false"}, "/unifi/api-key", false},
		"set to ''": {map[string]string{"UOS_SEED_API_KEY": ""}, "/unifi/api-key", false},
	} {
		var got strings.Builder
		key := "minted-api-key-value"
		c := &Controller{
			Interface: Interface{APIKeyFile: "/unifi/api-key"},
			opts:      Options{Env: tc.env, Logf: func(f string, a ...any) { fmt.Fprintf(&got, f+"\n", a...) }},
			Container: keyedAt{keyed{stateOnly: stateOnly{st: &container.State{}}, key: key, log: "reusing " + key + "\n"}, tc.at},
		}
		if err := c.readAPIKey(t.Context()); err != nil || (c.APIKey == key) != tc.read {
			t.Errorf("%s: key %q, %v", name, c.APIKey, err)
		}
		// A boot that fails early has read nothing yet.
		c.APIKey = ""
		c.diagnose(t.Context())
		if strings.Contains(got.String(), key) {
			t.Errorf("%s: diagnostics show the key:\n%s", name, &got)
		}
	}
}

func TestAnOversizedKeyFileIsRefused(t *testing.T) {
	for size, ok := range map[int]bool{maxKeyFile - 1: true, maxKeyFile + 1: false} {
		// keyed ends the file with a newline.
		c := &Controller{Interface: Interface{APIKeyFile: "/unifi/api-key"}, Container: keyed{key: strings.Repeat("k", size)}}
		err := c.readAPIKey(t.Context())
		if (err == nil) != ok || (!ok && c.APIKey != "") {
			t.Errorf("%d bytes: key of %d, %v", size, len(c.APIKey), err)
		}
	}
}

package testkit

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/netip"
	"os"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/moby/moby/api/types/container"
	"github.com/testcontainers/testcontainers-go"
	tcexec "github.com/testcontainers/testcontainers-go/exec"
	tclog "github.com/testcontainers/testcontainers-go/log"
	"github.com/testcontainers/testcontainers-go/network"
)

// informPort is the controller's device inform port. It is never published:
// devices are containers on the controller's own network.
const informPort = 8080

// Options says what to boot.
type Options struct {
	// Image is the ref to boot, required. Pin it by digest: the tags slide.
	Image string
	Env   map[string]string
	// StartupTimeout is a standalone image's wait for readiness, 5m when zero.
	// Run's caller sizes its context to PullAllowance plus this.
	StartupTimeout time.Duration
	// Memory in bytes and CPUs limit the container; zero is no limit.
	Memory int64
	CPUs   float64
	// Secrets are masked in boot-failure diagnostics, as are the API key and the
	// values of Env that are named as secrets, public defaults apart.
	Secrets []string
	// Logf receives progress and failure diagnostics; nil means log.Printf.
	Logf func(format string, args ...any)
}

// Controller is a running, ready controller.
type Controller struct {
	// Image is the ref that was booted, after Mirror. It can name a private mirror.
	Image string
	// BaseURL is the Network API. On a UniFi OS console it includes the
	// /proxy/network prefix and RootURL is the console, where SSO login lives.
	BaseURL, RootURL   string
	Username, Password string
	// APIKey is the console's minted X-API-KEY, empty when the image mints none.
	APIKey string
	Site   string
	// IP is the controller's address on Network, the docker network device
	// containers join; InformURL is where they inform.
	IP, Network, InformURL string
	Interface              Interface
	// Labels are all of the image's OCI labels.
	Labels    map[string]string
	Container testcontainers.Container

	spec    spec
	opts    Options
	network *testcontainers.DockerNetwork
}

func (o Options) logf(format string, args ...any) {
	to := o.Logf
	if to == nil {
		to = log.Printf
	}
	to("%s", hideMirror(fmt.Sprintf(format, args...)))
}

// bootLimit bounds a boot that Start or Shared runs.
func (o Options) bootLimit() time.Duration {
	return max(UOSBoot, PullAllowance+o.StartupTimeout)
}

// Run boots the image on a docker network of its own and returns once its
// readiness endpoint answers. The caller must Terminate the result. With
// UNIFI_TEST_KEEP set, Terminate and failure cleanup leave everything in place;
// testcontainers' reaper still removes it unless TESTCONTAINERS_RYUK_DISABLED=true.
func Run(ctx context.Context, opts Options) (_ *Controller, err error) {
	if opts.Image == "" {
		return nil, errors.New("testkit: Options.Image is required")
	}
	ref := Mirror(opts.Image)
	opts.logf("controller image: %s", opts.Image)
	defer func() { err = hide(err) }()

	img, err := pullAndInspect(ctx, ref)
	if err != nil {
		return nil, fmt.Errorf("testkit: image %s: %w", opts.Image, err)
	}
	if img.digest != "" {
		opts.logf("controller image digest: %s", img.digest)
	}
	s, err := specFor(img)
	s.override(opts)
	if err != nil {
		return nil, fmt.Errorf("testkit: image %s: %w", opts.Image, err)
	}

	c := &Controller{Image: ref, Site: "default", Interface: s.iface, Labels: img.labels, spec: s, opts: opts}
	defer func() {
		if err != nil {
			cleanup, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
			defer cancel()
			c.diagnose(cleanup)
			if terr := c.Terminate(cleanup); terr != nil {
				opts.logf("cleanup: %v", terr)
			}
		}
	}()

	c.network, err = retryDocker(ctx, opts, "network", func() (*testcontainers.DockerNetwork, error) {
		return network.New(ctx)
	})
	if err != nil {
		return nil, fmt.Errorf("testkit: create network: %w", err)
	}
	c.Network = c.network.Name

	req := request(ref, c.Network, opts.Env, s)
	c.Container, err = retryDocker(ctx, opts, "container", func() (testcontainers.Container, error) {
		got, err := testcontainers.GenericContainer(ctx, testcontainers.GenericContainerRequest{
			ContainerRequest: req,
			Logger:           scrubbed{tclog.Default()},
		})
		if err != nil && got != nil {
			// Docker made it but its setup failed, most often in the reaper.
			rm, cancel := context.WithTimeout(context.Background(), time.Minute)
			defer cancel()
			if terr := got.Terminate(rm); terr != nil {
				opts.logf("remove half-created container: %v", terr)
			}
			got = nil
		}
		return got, err
	})
	if err != nil {
		return nil, fmt.Errorf("testkit: create container: %w", err)
	}
	// A failed start is a boot failure, which a retry would only repeat.
	if err = c.Container.Start(ctx); err != nil {
		return nil, fmt.Errorf("testkit: start container: %w", err)
	}
	if err = c.Refresh(ctx); err != nil {
		return nil, err
	}
	return c, nil
}

func request(ref, networkName string, env map[string]string, s spec) testcontainers.ContainerRequest {
	ports := []string{s.apiPort, fmt.Sprintf("%d/tcp", s.iface.Readiness.Port)}
	req := testcontainers.ContainerRequest{
		Image:        ref,
		Env:          env,
		ExposedPorts: ports,
		// Exactly one network, so the container has one address to advertise.
		Networks: []string{networkName},
		HostConfigModifier: func(hc *container.HostConfig) {
			s.runtime.apply(hc)
			hc.Memory, hc.NanoCPUs = s.memory, s.nanoCPUs
		},
	}
	if s.runtime != nil && s.runtime.StopSignal != "" {
		req.ConfigModifier = func(cfg *container.Config) { cfg.StopSignal = s.runtime.StopSignal }
	}
	return req
}

// Refresh waits for readiness and re-reads what a restart or an upgrade can
// change: published ports, the address and the API key.
func (c *Controller) Refresh(ctx context.Context) (err error) {
	defer func() { err = hide(err) }()
	host, err := c.Container.Host(ctx)
	if err != nil {
		return fmt.Errorf("testkit: container host: %w", err)
	}
	mapped := func(port string) (string, error) {
		p, err := c.Container.MappedPort(ctx, port)
		if err != nil {
			return "", fmt.Errorf("testkit: mapped port %s: %w", port, err)
		}
		return host + ":" + p.Port(), nil
	}

	r := c.Interface.Readiness
	ready, err := mapped(fmt.Sprintf("%d/tcp", r.Port))
	if err != nil {
		return err
	}
	if err := waitReady(ctx, "http://"+ready+r.Path, c.spec.startup, c.running); err != nil {
		return fmt.Errorf("testkit: %s: %w", c.opts.Image, err)
	}

	api, err := mapped(c.spec.apiPort)
	if err != nil {
		return err
	}
	c.BaseURL = c.spec.scheme + "://" + api + c.spec.prefix
	if c.spec.prefix != "" {
		c.RootURL = c.spec.scheme + "://" + api
	}
	if c.IP, err = c.Container.ContainerIP(ctx); err != nil {
		return fmt.Errorf("testkit: container IP: %w", err)
	}
	if c.InformURL, err = informURL(c.IP); err != nil {
		return fmt.Errorf("testkit: network %s: %w", c.Network, err)
	}
	c.Username, c.Password = credentials(c.Interface, c.opts.Env)
	return c.readAPIKey(ctx)
}

// credentials are the label's, which UOS_ADMIN_USER and UOS_ADMIN_PASS
// override on a console. Images that state none are simulation mode's.
func credentials(i Interface, env map[string]string) (user, password string) {
	user, password = "admin", "admin"
	if cred := i.Credentials; cred != nil {
		user, password = cred.Username, cred.Password
		if cred.API == "unifi-os" {
			if v := env["UOS_ADMIN_USER"]; v != "" {
				user = v
			}
			if v := env["UOS_ADMIN_PASS"]; v != "" {
				password = v
			}
		}
	}
	return user, password
}

// maxKeyFile is far more than a key takes.
const maxKeyFile = 4 << 10

// keyFile is where the image writes its key, which a caller may have moved.
func (c *Controller) keyFile() string {
	if c.Interface.APIKeyFile == "" {
		return ""
	}
	return cmp.Or(c.opts.Env["UOS_API_KEY_FILE"], c.Interface.APIKeyFile)
}

// readAPIKey fails on a missing key: clients authenticate with it in
// production, so a silent fallback would leave that path untested.
func (c *Controller) readAPIKey(ctx context.Context) error {
	path := c.keyFile()
	// As the image reads it: once set, only "true" and "1" mint a key.
	seed, set := c.opts.Env["UOS_SEED_API_KEY"]
	if path == "" || set && seed != "true" && seed != "1" {
		return nil
	}
	rc, err := c.Container.CopyFileFromContainer(ctx, path)
	if err != nil {
		return fmt.Errorf("testkit: read API key %s: %w", path, err)
	}
	defer rc.Close()
	raw, err := io.ReadAll(io.LimitReader(rc, maxKeyFile+1))
	if err != nil {
		return fmt.Errorf("testkit: read API key %s: %w", path, err)
	}
	if len(raw) > maxKeyFile {
		return fmt.Errorf("testkit: API key file %s is over %d bytes", path, maxKeyFile)
	}
	if c.APIKey = strings.TrimSpace(string(raw)); c.APIKey == "" {
		return fmt.Errorf("testkit: API key file %s is empty", path)
	}
	return nil
}

func (c *Controller) running(ctx context.Context) error {
	state, err := c.Container.State(ctx)
	if err != nil {
		return nil // a slow daemon is not a dead container; the deadline bounds it
	}
	if !state.Running {
		return fmt.Errorf("container %s, exit code %d, OOM-killed %t", state.Status, state.ExitCode, state.OOMKilled)
	}
	return nil
}

// readyPollInterval is a variable so unit tests can poll fast.
var readyPollInterval = 2 * time.Second

// waitReady polls url until it answers 200. alive ends the wait early.
func waitReady(ctx context.Context, url string, timeout time.Duration, alive func(context.Context) error) error {
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	client := &http.Client{Timeout: 10 * time.Second}
	last := errors.New("not polled")
	for {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
		if err != nil {
			return err
		}
		resp, err := client.Do(req)
		if err == nil {
			resp.Body.Close()
			if resp.StatusCode == http.StatusOK {
				return nil
			}
			last = fmt.Errorf("HTTP %d", resp.StatusCode)
		} else if ctx.Err() == nil {
			last = err
		}
		if err := alive(ctx); err != nil && ctx.Err() == nil {
			return err
		}
		select {
		case <-ctx.Done():
			return fmt.Errorf("%s not ready within %s (last: %v): %w", url, timeout, last, ctx.Err())
		case <-time.After(readyPollInterval):
		}
	}
}

// informURL is http://<IPv4 literal>:8080/inform. Device containers resolve no
// names, and the controller rejects a non-literal inform_ip after adoption.
func informURL(ip string) (string, error) {
	addr, err := netip.ParseAddr(ip)
	if err != nil || !addr.Is4() || addr.IsLoopback() || addr.IsUnspecified() || addr.String() != ip {
		return "", fmt.Errorf("inform host %q is not a reachable IPv4 literal", ip)
	}
	return fmt.Sprintf("http://%s:%d/inform", ip, informPort), nil
}

// Terminate removes the container, then its network. A controller handed out
// by Shared is not the caller's to remove, and is left alone.
func (c *Controller) Terminate(ctx context.Context) error {
	if os.Getenv("UNIFI_TEST_KEEP") != "" {
		if c.Container != nil {
			c.opts.logf("UNIFI_TEST_KEEP set; leaving %s running", c.Container.GetContainerID())
		}
		return nil
	}
	if c.network == nil {
		return nil
	}
	if c.Container != nil {
		if err := c.Container.Terminate(ctx); err != nil {
			return fmt.Errorf("testkit: terminate container: %w", err)
		}
	}
	if err := c.network.Remove(ctx); err != nil {
		return fmt.Errorf("testkit: remove network %s: %w", c.network.Name, err)
	}
	return nil
}

// Start is Run for a test: it skips when docker is unreachable (never with
// UNIFI_TEST_REQUIRE set), fails on any boot error and terminates on cleanup.
// It bounds the boot by UOSBoot, or by a longer StartupTimeout, so create the test's work context after it.
func Start(t testing.TB, opts Options) *Controller {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), opts.bootLimit())
	defer cancel()
	skipWithoutDocker(ctx, t)
	if opts.Logf == nil {
		opts.Logf = t.Logf
	}
	c, err := Run(ctx, opts)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
		defer cancel()
		if err := c.Terminate(ctx); err != nil {
			t.Error(err)
		}
	})
	return c
}

func skipWithoutDocker(ctx context.Context, t testing.TB) {
	t.Helper()
	if os.Getenv("UNIFI_TEST_REQUIRE") != "" {
		return
	}
	provider, err := testcontainers.NewDockerProvider()
	if err == nil {
		defer provider.Close()
		err = provider.Health(ctx)
	}
	if err != nil {
		t.Skipf("docker is not reachable: %v", err)
	}
}

// pullAndInspect reads the image's config, pulling it first if the daemon does
// not hold it: the labels decide how the container is created.
func pullAndInspect(ctx context.Context, ref string) (imageConfig, error) {
	provider, err := testcontainers.NewDockerProvider(testcontainers.WithLogger(scrubbed{tclog.Default()}))
	if err != nil {
		return imageConfig{}, err
	}
	defer provider.Close()
	docker := provider.Client()
	got, err := docker.ImageInspect(ctx, ref)
	if err != nil {
		if err := provider.PullImage(ctx, ref); err != nil {
			return imageConfig{}, fmt.Errorf("pull: %w", err)
		}
		if got, err = docker.ImageInspect(ctx, ref); err != nil {
			return imageConfig{}, err
		}
	}
	if got.Config == nil {
		return imageConfig{}, errors.New("image has no config")
	}
	img := imageConfig{labels: got.Config.Labels, env: got.Config.Env}
	for port := range got.Config.ExposedPorts {
		img.exposed = append(img.exposed, port)
	}
	slices.Sort(img.exposed)
	if len(got.RepoDigests) > 0 {
		_, img.digest, _ = strings.Cut(got.RepoDigests[0], "@")
	}
	if hc := got.Config.Healthcheck; hc != nil && len(hc.Test) > 0 && hc.Test[0] != "NONE" {
		img.healthWindow = healthWindow(hc.StartPeriod, hc.Interval, hc.Timeout, hc.Retries)
	}
	return img, nil
}

// healthWindow is the longest Docker takes to call a container unhealthy,
// filling Docker's defaults for the fields an image leaves unset.
func healthWindow(start, interval, timeout time.Duration, retries int) time.Duration {
	if interval <= 0 {
		interval = 30 * time.Second
	}
	if timeout <= 0 {
		timeout = 30 * time.Second
	}
	if retries <= 0 {
		retries = 3
	}
	return start + time.Duration(retries)*(interval+timeout)
}

// dockerBackoff is the wait before each retry of a docker create. Creates fail
// on an overloaded host, most often in testcontainers' own reaper.
var dockerBackoff = []time.Duration{5 * time.Second, 15 * time.Second, 30 * time.Second}

func retryDocker[T any](ctx context.Context, opts Options, what string, create func() (T, error)) (T, error) {
	for attempt := 0; ; attempt++ {
		v, err := create()
		if err == nil || attempt == len(dockerBackoff) {
			return v, err
		}
		opts.logf("create %s failed, retrying in %v: %v", what, dockerBackoff[attempt], err)
		select {
		case <-ctx.Done():
			return v, err
		case <-time.After(dockerBackoff[attempt]):
		}
	}
}

// diagnose logs what a controller that failed to boot can still tell.
func (c *Controller) diagnose(ctx context.Context) {
	if c.Container == nil {
		return
	}
	redact, overlap := c.redactor(ctx)
	if st, err := c.Container.State(ctx); err == nil {
		c.opts.logf("container state: %s, exit code %d, OOM-killed %t, started %s",
			st.Status, st.ExitCode, st.OOMKilled, st.StartedAt)
		if h := st.Health; h != nil {
			c.opts.logf("health: %s, failing streak %d", h.Status, h.FailingStreak)
			for _, r := range h.Log {
				out := strings.TrimSpace(redact(r.Output))
				out = out[max(0, len(out)-2<<10):]
				c.opts.logf("probe %s (%s): exit %d: %s", r.Start.UTC().Format(time.RFC3339),
					r.End.Sub(r.Start).Round(time.Millisecond), r.ExitCode, out)
			}
		}
	}
	if rc, err := c.Container.Logs(ctx); err == nil {
		c.logTail("container log", rc, redact, overlap)
		rc.Close()
	}
	// A console logs to files and the journal, not to the container's output.
	if c.spec.runtime != nil {
		for _, cmd := range [][]string{
			// Exec holds all of a command's output in memory.
			{"tail", "-c", "65536", "/var/log/unifi-core-pre-start.log"},
			{"journalctl", "-p", "warning", "-n", "40", "--no-pager"},
		} {
			if _, out, err := c.Container.Exec(ctx, cmd, tcexec.Multiplexed()); err == nil {
				c.logTail(strings.Join(cmd, " "), out, redact, overlap)
			}
		}
	}
}

// publicValues are defaults anyone can read; masking them would only spoil the log.
var publicValues = []string{"admin", "true", "false", "0", "1"}

const redacted = "[redacted]"

// redactor masks the secrets a failing boot can print. It also returns how much
// text before a cut can still hold part of one.
func (c *Controller) redactor(ctx context.Context) (func(string) string, int) {
	secrets := append([]string{c.APIKey}, c.opts.Secrets...)
	for name, value := range c.opts.Env {
		if secretName(name) && !slices.Contains(publicValues, value) {
			secrets = append(secrets, value)
		}
	}
	// A boot that failed early has not read the key the console may have minted.
	if path := c.keyFile(); path != "" {
		if rc, err := c.Container.CopyFileFromContainer(ctx, path); err == nil {
			defer rc.Close()
			if raw, err := io.ReadAll(io.LimitReader(rc, maxKeyFile)); err == nil {
				secrets = append(secrets, strings.TrimSpace(string(raw)))
			}
		}
	}
	// Longest first, so a secret inside another cannot leave the rest showing.
	slices.SortFunc(secrets, func(a, b string) int { return len(b) - len(a) })
	var pairs []string
	for _, s := range secrets {
		if s != "" {
			pairs = append(pairs, s, redacted)
		}
	}
	if len(pairs) == 0 {
		return func(s string) string { return s }, 0
	}
	// Masking can lengthen what is left of a cut secret, by this much at most.
	return strings.NewReplacer(pairs...).Replace, len(secrets[0]) * len(redacted)
}

func secretName(name string) bool {
	if strings.HasSuffix(name, "_FILE") || strings.HasSuffix(name, "_NAME") {
		return false
	}
	name = strings.ToUpper(name)
	return slices.ContainsFunc([]string{"PASS", "SECRET", "TOKEN", "KEY"}, func(word string) bool {
		return strings.Contains(name, word)
	})
}

// lastBytes reads all of r, keeping no more than its final n bytes.
func lastBytes(r io.Reader, n int) (last []byte, cut bool, err error) {
	chunk := make([]byte, 32<<10)
	for {
		read, err := r.Read(chunk)
		last = append(last, chunk[:read]...)
		if len(last) > n {
			cut, last = true, last[:copy(last, last[len(last)-n:])]
		}
		if errors.Is(err, io.EOF) {
			return last, cut, nil
		}
		if err != nil {
			return nil, cut, err
		}
	}
}

func (c *Controller) logTail(what string, r io.Reader, redact func(string) string, overlap int) {
	const tail = 16 << 10
	last, cut, err := lastBytes(r, tail+overlap)
	if err != nil || len(last) == 0 {
		return
	}
	// Before the last cut, which could otherwise leave part of a secret.
	raw := redact(string(last))
	if cut {
		// What the first cut left of a secret is in here.
		raw = raw[min(overlap, len(raw)):]
	}
	if len(raw) > tail {
		raw = raw[len(raw)-tail:]
	}
	c.opts.logf("%s:\n%s", what, raw)
}

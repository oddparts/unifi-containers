package testkit

import (
	"context"
	"fmt"
	"os"
	"strings"
	"sync"
	"testing"
	"time"
)

// SharedEnv, when set, makes Shared.Controller hand out one controller per
// Shared, with a fresh site per test, in place of a fresh container.
const SharedEnv = "UNIFI_TEST_SHARED_CONTROLLER"

// siteTimeout bounds CreateSite, apart from the boot and the test's own work.
const siteTimeout = 5 * time.Minute

// SiteProvisioner creates sites with the caller's own API client.
type SiteProvisioner interface {
	// CreateSite creates an empty site and returns its short name, which the
	// API addresses, and a func that deletes it. It returns only once the new
	// site answers requests. ctx is bounded and ends when CreateSite returns.
	CreateSite(ctx context.Context, c *Controller, desc string) (site string, remove func(context.Context) error, err error)
}

// Shared hands out controllers for one image. Declare one per test package.
//
// Site isolation holds only for state that lives in a site: settings, networks,
// firewall objects, DNS records. A test that touches controller-wide state
// (admins, the super site, site management, device adoption) uses Private.
type Shared struct {
	Options Options
	Sites   SiteProvisioner

	once sync.Once
	c    *Controller
	err  error

	mu  sync.Mutex
	seq int

	run func(context.Context, Options) (*Controller, error) // tests replace it
}

// Private boots a controller of the test's own, whatever SharedEnv says.
func (s *Shared) Private(t testing.TB) *Controller {
	t.Helper()
	return Start(t, s.Options)
}

// Controller returns a controller for the test. With SharedEnv unset it is
// Private. Otherwise it is the shared one with Site set to a site of the test's
// own, removed when the test ends. The boot and the site have time limits of
// their own, so create the test's work context after the call.
func (s *Shared) Controller(t testing.TB) *Controller {
	t.Helper()
	if os.Getenv(SharedEnv) == "" {
		return s.Private(t)
	}
	if s.Sites == nil {
		t.Fatalf("testkit: %s is set but Shared.Sites is nil", SharedEnv)
	}
	// Only the reaper removes a shared controller, when the test binary exits.
	if strings.EqualFold(os.Getenv("TESTCONTAINERS_RYUK_DISABLED"), "true") {
		t.Fatalf("testkit: %s needs ryuk, but TESTCONTAINERS_RYUK_DISABLED=true", SharedEnv)
	}
	if s.run == nil {
		skipWithoutDocker(t.Context(), t)
	}
	s.once.Do(func() {
		run := s.run
		if run == nil {
			run = Run
		}
		opts := s.Options
		// Outlives the test that triggered it, so it cannot log through t.
		boot, cancel := context.WithTimeout(context.Background(), opts.bootLimit())
		defer cancel()
		s.c, s.err = run(boot, opts)
	})
	// A failed boot is not retried: it would fail the same way again.
	if s.err != nil {
		t.Fatalf("testkit: shared controller: %v", s.err)
	}

	s.mu.Lock()
	s.seq++
	desc := fmt.Sprintf("test-%d-%d", os.Getpid(), s.seq)
	s.mu.Unlock()

	ctx, cancel := context.WithTimeout(t.Context(), siteTimeout)
	defer cancel()
	name, remove, err := s.Sites.CreateSite(ctx, s.c, desc)
	if err != nil {
		t.Fatalf("testkit: create site %s: %v", desc, err)
	}
	t.Cleanup(func() {
		// Not t.Context(): it is cancelled by now, and a site left behind
		// reads as leakage to the next test.
		ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
		defer cancel()
		if err := remove(ctx); err != nil {
			t.Errorf("testkit: delete site %s: %v", name, err)
		}
	})
	site := *s.c
	site.Site = name
	site.network = nil // Terminate on a test's copy must not remove the shared one
	return &site
}

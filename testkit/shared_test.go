package testkit

import (
	"context"
	"fmt"
	"slices"
	"testing"

	"github.com/testcontainers/testcontainers-go"
)

type fakeSites struct {
	created, removed []string
}

func (f *fakeSites) CreateSite(_ context.Context, _ *Controller, desc string) (string, func(context.Context) error, error) {
	name := fmt.Sprintf("s%d", len(f.created))
	f.created = append(f.created, desc)
	return name, func(ctx context.Context) error {
		if err := ctx.Err(); err != nil {
			return err
		}
		f.removed = append(f.removed, name)
		return nil
	}, nil
}

func TestSharedIsolatesBySite(t *testing.T) {
	t.Setenv(SharedEnv, "1")
	t.Setenv("TESTCONTAINERS_RYUK_DISABLED", "")
	sites := &fakeSites{}
	boots := 0
	s := &Shared{Sites: sites, run: func(context.Context, Options) (*Controller, error) {
		boots++
		return &Controller{Site: "default", network: &testcontainers.DockerNetwork{}}, nil
	}}

	var got []string
	for range 2 {
		t.Run("", func(t *testing.T) {
			// A test's context is often done by the time cleanups run.
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			c := s.Controller(ctx, t)
			got = append(got, c.Site)
			if err := c.Terminate(ctx); err != nil {
				t.Error(err)
			}
		})
	}

	if boots != 1 || !slices.Equal(got, []string{"s0", "s1"}) || !slices.Equal(sites.removed, got) {
		t.Errorf("boots %d, sites %v, removed %v", boots, got, sites.removed)
	}
	if sites.created[0] == sites.created[1] {
		t.Errorf("descriptions collide: %v", sites.created)
	}
	if s.c.Site != "default" || s.c.network == nil {
		t.Errorf("a test's copy changed the shared controller: %+v", s.c)
	}
}

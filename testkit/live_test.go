//go:build live

package testkit

import (
	"context"
	"crypto/tls"
	"io"
	"net/http"
	"os"
	"strings"
	"testing"
	"time"
)

// TestLive boots each image the environment names and holds it to the contract
// a consumer relies on. The variables are the python integration suite's;
// "none" means the lane does not build that variant.
func TestLive(t *testing.T) {
	booted := 0
	for _, v := range []struct {
		env     string
		console bool
	}{
		{"UNIFI_TEST_NETWORK_IMAGE", false},
		{"UNIFI_TEST_NETWORK_SIM_IMAGE", false},
		{"UNIFI_TEST_UOS_IMAGE", true},
		{"UNIFI_TEST_UOS_SIM_IMAGE", true},
		{"UNIFI_TEST_UOS_SEEDED_IMAGE", true},
		{"UNIFI_TEST_UOS_UPGRADE_IMAGE", true},
	} {
		image := os.Getenv(v.env)
		if image == "" || image == "none" {
			continue
		}
		booted++
		t.Run(v.env, func(t *testing.T) {
			boot := StandaloneBoot
			if v.console {
				boot = UOSBoot
			}
			ctx, cancel := context.WithTimeout(context.Background(), boot+time.Minute)
			defer cancel()
			c := Start(ctx, t, Options{Image: image})

			if c.Labels[interfaceLabel] == "" {
				t.Errorf("no %s label", interfaceLabel)
			}
			if got := c.Labels[runtimeLabel] != ""; got != v.console {
				t.Errorf("%s label present: %t, want %t", runtimeLabel, got, v.console)
			}
			if c.spec.startup > boot-PullAllowance {
				t.Errorf("health window %s outgrows the boot budget %s", c.spec.startup, boot)
			}
			// Start already waited for /readyz. Prove BaseURL reaches the API.
			switch {
			case c.APIKey != "":
				call(t, ctx, http.MethodGet, c.BaseURL+"/api/s/default/stat/sysinfo", "", c.APIKey)
			case strings.HasSuffix(image, "sim"):
				call(t, ctx, http.MethodPost, c.BaseURL+"/api/login",
					`{"username":"`+c.Username+`","password":"`+c.Password+`"}`, "")
			}
		})
	}
	if booted == 0 {
		t.Fatal("no UNIFI_TEST_*_IMAGE set")
	}
}

func call(t *testing.T, ctx context.Context, method, url, body, apiKey string) {
	t.Helper()
	req, err := http.NewRequestWithContext(ctx, method, url, strings.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	req.Header.Set("Content-Type", "application/json")
	if apiKey != "" {
		req.Header.Set("X-Api-Key", apiKey)
	}
	client := &http.Client{Timeout: 30 * time.Second, Transport: &http.Transport{
		TLSClientConfig: &tls.Config{InsecureSkipVerify: true}, //nolint:gosec // throwaway controller
	}}
	resp, err := client.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(resp.Body)
	if err != nil {
		t.Fatal(err)
	}
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(raw), `"ok"`) {
		t.Fatalf("%s %s: HTTP %d: %.300s", method, url, resp.StatusCode, raw)
	}
}

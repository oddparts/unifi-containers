package testkit

import (
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/moby/moby/api/types/container"
)

const (
	testInterface = `{"schema":1,"readiness":{"port":9099,"method":"GET","path":"/readyz","latched":true},"later":1}`
	testRuntime   = `{"schema":1,"cap_drop":["ALL"],"cap_add":["SYS_ADMIN","SETPCAP"],"security_opt":["apparmor=unconfined"],` +
		`"cgroupns":"host","volumes":{"/sys/fs/cgroup":{"bind":"/sys/fs/cgroup","mode":"rw"}},` +
		`"tmpfs":{"/run":"exec","/run/lock":""},"data_volume":"/unifi","stop_signal":"SIGRTMIN+3"}`
)

func networkImage() imageConfig {
	return imageConfig{
		labels:  map[string]string{interfaceLabel: testInterface},
		exposed: []string{"8443/tcp", "9099/tcp"},
	}
}

func consoleImage(env ...string) imageConfig {
	return imageConfig{
		labels:       map[string]string{interfaceLabel: testInterface, runtimeLabel: testRuntime},
		env:          env,
		exposed:      []string{"443/tcp", "7443/tcp", "9099/tcp"},
		healthWindow: 13 * time.Minute,
	}
}

func TestSpecFor(t *testing.T) {
	for name, tc := range map[string]struct {
		img                  imageConfig
		port, scheme, prefix string
		startup              time.Duration
	}{
		"standalone": {networkImage(), "8443/tcp", "https", "", standaloneStartup},
		"console":    {consoleImage(), "443/tcp", "https", "/proxy/network", 13 * time.Minute},
		"direct":     {consoleImage("UOS_NETWORK_DIRECT=true"), "7443/tcp", "http", "", 13 * time.Minute},
	} {
		s, err := specFor(tc.img)
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if s.apiPort != tc.port || s.scheme != tc.scheme || s.prefix != tc.prefix || s.startup != tc.startup {
			t.Errorf("%s: got %s %s %q %s", name, s.apiPort, s.scheme, s.prefix, s.startup)
		}
	}
}

func TestSpecForRefuses(t *testing.T) {
	with := func(img imageConfig, name, value string) imageConfig {
		img.labels[name] = value
		return img
	}
	noHealth := consoleImage()
	noHealth.healthWindow = 0
	for want, img := range map[string]imageConfig{
		"not a unifi-containers image":     {},
		"interface: unknown schema 2":      with(networkImage(), interfaceLabel, `{"schema":2}`),
		"interface: unexpected end":        with(networkImage(), interfaceLabel, `{`),
		"unusable readiness":               with(networkImage(), interfaceLabel, `{"schema":1}`),
		"runtime: unknown schema 0":        with(consoleImage(), runtimeLabel, `{}`),
		"only a standalone Network image":  with(consoleImage(), runtimeLabel, ""),
		"a console's boot budget comes fr": noHealth,
	} {
		if _, err := specFor(img); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("want error containing %q, got %v", want, err)
		}
	}
}

func TestRequestHostConfig(t *testing.T) {
	s, err := specFor(consoleImage())
	if err != nil {
		t.Fatal(err)
	}
	req := request("ref", "net", nil, s)
	var hc container.HostConfig
	req.HostConfigModifier(&hc)
	var cfg container.Config
	req.ConfigModifier(&cfg)
	if !slices.Equal(hc.CapDrop, []string{"ALL"}) || !slices.Equal(hc.CapAdd, []string{"SYS_ADMIN", "SETPCAP"}) ||
		!slices.Equal(hc.SecurityOpt, []string{"apparmor=unconfined"}) || hc.CgroupnsMode != "host" ||
		!slices.Equal(hc.Binds, []string{"/sys/fs/cgroup:/sys/fs/cgroup:rw"}) || hc.Tmpfs["/run"] != "exec" ||
		len(hc.Tmpfs) != 2 || hc.Privileged || cfg.StopSignal != "SIGRTMIN+3" {
		t.Errorf("host config %+v, stop signal %q", hc, cfg.StopSignal)
	}
	if !slices.Equal(req.ExposedPorts, []string{"443/tcp", "9099/tcp"}) {
		t.Errorf("ports %v", req.ExposedPorts)
	}

	s, err = specFor(networkImage())
	if err != nil {
		t.Fatal(err)
	}
	req = request("ref", "net", nil, s)
	hc = container.HostConfig{}
	req.HostConfigModifier(&hc)
	if hc.CapAdd != nil || hc.CapDrop != nil || hc.CgroupnsMode != "" || hc.Binds != nil || req.ConfigModifier != nil {
		t.Errorf("a standalone image got a host contract: %+v", hc)
	}
}

func TestMirror(t *testing.T) {
	const ref = "ghcr.io/oddparts/unifi-network:1-sim@sha256:ab"
	if got := Mirror(ref); got != ref {
		t.Errorf("no mirror: %s", got)
	}
	t.Setenv(MirrorEnv, "mirror.example:5000/ghcr/")
	for in, want := range map[string]string{
		ref:                        "mirror.example:5000/ghcr/oddparts/unifi-network:1-sim@sha256:ab",
		"localhost/x:1":            "mirror.example:5000/ghcr/x:1",
		"unifi-network:ci":         "unifi-network:ci",
		"oddparts/unifi-network:1": "oddparts/unifi-network:1",
	} {
		if got := Mirror(in); got != want {
			t.Errorf("Mirror(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestBudgetsCoverImageWindows(t *testing.T) {
	// The seeded console's HEALTHCHECK, the longest unifi-containers declares.
	if w := healthWindow(30*time.Minute, 10*time.Second, 20*time.Second, 6); w != consoleStartup {
		t.Errorf("consoleStartup %s, seeded window %s", consoleStartup, w)
	}
	// The base network image leaves everything but the start period unset.
	if w := healthWindow(5*time.Minute, 0, 0, 0); w != 8*time.Minute {
		t.Errorf("default window %s", w)
	}
}

func TestCredentials(t *testing.T) {
	var i Interface
	if u, p := credentials(i, nil); u != "admin" || p != "admin" {
		t.Errorf("sim: %s %s", u, p)
	}
	s, err := specFor(imageConfig{
		labels: map[string]string{interfaceLabel: strings.Replace(testInterface, `"later":1`,
			`"credentials":{"api":"unifi-os","username":"owner","password":"pw"}`, 1)},
		exposed: []string{"8443/tcp"},
	})
	if err != nil {
		t.Fatal(err)
	}
	if u, p := credentials(s.iface, map[string]string{"UOS_ADMIN_PASS": "other"}); u != "owner" || p != "other" {
		t.Errorf("seeded: %s %s", u, p)
	}
}

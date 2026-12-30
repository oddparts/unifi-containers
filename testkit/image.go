// Package testkit boots disposable UniFi controllers from unifi-containers
// images. How to run and reach one is read from the image's own OCI labels and
// config, never from its name.
package testkit

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"slices"
	"strings"
	"time"

	"github.com/moby/moby/api/types/container"
	tclog "github.com/testcontainers/testcontainers-go/log"
)

const (
	// MirrorEnv names a registry, optionally with a path prefix, that stands in
	// for the registry of every image ref that names one.
	MirrorEnv = "UNIFI_TEST_REGISTRY_MIRROR"

	runtimeLabel   = "org.unifi-containers.runtime"
	interfaceLabel = "org.unifi-containers.interface"
)

const (
	// PullAllowance covers what happens before the readiness wait: pulling the
	// image and creating the container. The slowest measured was 89s, a cold
	// pull of a UniFi OS image on a fresh runner; 1.5x that, rounded up.
	PullAllowance = 3 * time.Minute

	// standaloneStartup is the wait for a standalone Network image.
	standaloneStartup = 5 * time.Minute

	// consoleStartup is the longest health window a UniFi OS image declares:
	// the seeded one's 30m start period plus 6 probes of 10s+20s.
	consoleStartup = 33 * time.Minute

	// StandaloneBoot and UOSBoot are what a boot can take before it returns,
	// for sizing Run's context. Start applies UOSBoot itself.
	StandaloneBoot = PullAllowance + standaloneStartup
	UOSBoot        = PullAllowance + consoleStartup
)

// Mirror returns ref with its registry replaced by MirrorEnv. A ref that names
// no registry, such as a locally built tag, is returned unchanged.
func Mirror(ref string) string {
	mirror := strings.TrimRight(os.Getenv(MirrorEnv), "/")
	host, rest, ok := strings.Cut(ref, "/")
	if mirror == "" || !ok || !(strings.ContainsAny(host, ".:") || host == "localhost") {
		return ref
	}
	return mirror + "/" + rest
}

// hideMirror replaces the mirror's address in s: it is often a private host,
// and what testkit says ends up in public CI logs.
func hideMirror(s string) string {
	mirror := strings.TrimRight(os.Getenv(MirrorEnv), "/")
	if mirror == "" {
		return s
	}
	host, _, _ := strings.Cut(mirror, "/")
	return strings.NewReplacer(mirror, "<mirror>", host, "<mirror>").Replace(s)
}

type hidden struct{ err error }

func (h hidden) Error() string { return hideMirror(h.err.Error()) }
func (h hidden) Unwrap() error { return h.err }

func hide(err error) error {
	if err == nil {
		return nil
	}
	return hidden{err}
}

// scrubbed is testcontainers' logger, which names images and registries too.
type scrubbed struct{ to tclog.Logger }

func (l scrubbed) Printf(format string, args ...any) {
	l.to.Printf("%s", hideMirror(fmt.Sprintf(format, args...)))
}

// Interface is the org.unifi-containers.interface label: what a harness may
// rely on in the running image. An absent field means the image lacks it.
type Interface struct {
	Schema    int `json:"schema"`
	Readiness struct {
		Port    int    `json:"port"`
		Method  string `json:"method"`
		Path    string `json:"path"`
		Latched bool   `json:"latched"`
	} `json:"readiness"`
	Credentials *struct {
		API      string `json:"api"`
		Username string `json:"username"`
		Password string `json:"password"`
	} `json:"credentials"`
	APIKeyFile string `json:"api_key_file"`
	Upgrade    *struct {
		Command       []string `json:"command"`
		ResultFile    string   `json:"result_file"`
		IDMappingFile string   `json:"id_mapping_file"`
	} `json:"upgrade"`
	Fixture         map[string]string `json:"fixture"`
	EmulatedDevices *struct {
		StateDir      string `json:"state_dir"`
		HerderRequest string `json:"herder_request"`
	} `json:"emulated_devices"`
}

// runtimeContract is the org.unifi-containers.runtime label: the docker run
// options a UniFi OS image needs for systemd to work as PID 1.
type runtimeContract struct {
	Schema      int      `json:"schema"`
	CapDrop     []string `json:"cap_drop"`
	CapAdd      []string `json:"cap_add"`
	SecurityOpt []string `json:"security_opt"`
	Cgroupns    string   `json:"cgroupns"`
	Volumes     map[string]struct {
		Bind string `json:"bind"`
		Mode string `json:"mode"`
	} `json:"volumes"`
	Tmpfs      map[string]string `json:"tmpfs"`
	StopSignal string            `json:"stop_signal"`
}

func (r *runtimeContract) apply(hc *container.HostConfig) {
	if r == nil {
		return
	}
	hc.CapDrop = r.CapDrop
	hc.CapAdd = r.CapAdd
	hc.SecurityOpt = append(hc.SecurityOpt, r.SecurityOpt...)
	hc.CgroupnsMode = container.CgroupnsMode(r.Cgroupns)
	hc.Tmpfs = r.Tmpfs
	for host, v := range r.Volumes {
		hc.Binds = append(hc.Binds, host+":"+v.Bind+":"+v.Mode)
	}
	slices.Sort(hc.Binds)
}

// imageConfig is the part of an image's config a boot depends on.
type imageConfig struct {
	labels  map[string]string
	env     []string
	exposed []string // "8443/tcp"
	digest  string   // the registry's, empty for a local build
	// healthWindow is how long Docker allows the image before calling it
	// unhealthy; zero when it declares no healthcheck.
	healthWindow time.Duration
}

type spec struct {
	iface   Interface
	runtime *runtimeContract
	// apiPort and scheme reach the Network API; prefix is the console's path to it.
	apiPort, scheme, prefix string
	startup                 time.Duration
	memory, nanoCPUs        int64
}

// override applies the caller's limits, and the timeout, which only a standalone
// image takes.
func (s *spec) override(o Options) {
	s.memory, s.nanoCPUs = o.Memory, int64(o.CPUs*1e9)
	if s.runtime == nil && o.StartupTimeout > 0 {
		s.startup = o.StartupTimeout
	}
}

// label decodes a versioned JSON label. Unknown keys are ignored: the published
// schemas add fields without a bump.
func label(labels map[string]string, name string, into any) error {
	var version struct {
		Schema int `json:"schema"`
	}
	raw := []byte(labels[name])
	if err := json.Unmarshal(raw, &version); err != nil {
		return fmt.Errorf("label %s: %w", name, err)
	}
	if version.Schema != 1 {
		return fmt.Errorf("label %s: unknown schema %d", name, version.Schema)
	}
	if err := json.Unmarshal(raw, into); err != nil {
		return fmt.Errorf("label %s: %w", name, err)
	}
	return nil
}

func specFor(img imageConfig) (spec, error) {
	var s spec
	if img.labels[interfaceLabel] == "" {
		return s, fmt.Errorf("no %s label: not a unifi-containers image, or one too old to boot here", interfaceLabel)
	}
	if err := label(img.labels, interfaceLabel, &s.iface); err != nil {
		return s, err
	}
	r := s.iface.Readiness
	if r.Method != "GET" || r.Port < 1 || !strings.HasPrefix(r.Path, "/") {
		return s, fmt.Errorf("label %s: unusable readiness %+v", interfaceLabel, r)
	}

	if img.labels[runtimeLabel] == "" {
		if !slices.Contains(img.exposed, "8443/tcp") {
			return s, fmt.Errorf("no %s label, and no 8443/tcp: only a standalone Network image boots without one", runtimeLabel)
		}
		s.apiPort, s.scheme, s.startup = "8443/tcp", "https", standaloneStartup
		return s, nil
	}
	s.runtime = &runtimeContract{}
	if err := label(img.labels, runtimeLabel, s.runtime); err != nil {
		return s, err
	}
	if img.healthWindow == 0 {
		return s, errors.New("no HEALTHCHECK: a console's boot budget comes from it")
	}
	s.startup = img.healthWindow
	// The sim images publish the Network API directly, without the console's SSO.
	if slices.Contains(img.env, "UOS_NETWORK_DIRECT=true") {
		s.apiPort, s.scheme = "7443/tcp", "http"
	} else {
		s.apiPort, s.scheme, s.prefix = "443/tcp", "https", "/proxy/network"
	}
	return s, nil
}

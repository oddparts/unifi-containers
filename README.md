# unifi-containers

<p align="center">
  <img src="assets/logo.png" alt="unifi-containers — an otter hugging a stack of shipping containers" width="280">
</p>

Version-pinned, multi-arch (amd64 + arm64) OCI images of UniFi controllers,
built as **test targets** for automation: deterministic startup, a health
signal that means "the controller API is answering", no setup wizard in
simulation mode, testcontainers-friendly.

Not production hosting. Runs anywhere standard OCI images run — Docker,
Podman, Colima, Kubernetes.

## What the images contain

These images are mostly other people's software:

- `unifi-network`: Ubuntu, OpenJDK, MongoDB Server and Ubiquiti's UniFi
  Network Application, installed from Ubiquiti's `.deb`.
- `unifi-os-server`: the root filesystem taken from Ubiquiti's UniFi OS Server
  installer (Debian and the UniFi OS applications, with nginx, PostgreSQL,
  MongoDB and RabbitMQ among their services) and the UniFi Network
  Application. The `-upgrade` variant also carries a staged Network release,
  and the `-migrated` variants a fixture site and emulated devices' state.

The Ubiquiti software stays under Ubiquiti's licence and terms of service, and
everything else under its own. Only the code in this repository is MIT
licensed, so the images carry `LicenseRef-mixed` as their licence label.

## Images

| Image | Product |
|---|---|
| `ghcr.io/oddparts/unifi-network` | UniFi Network Application (standalone) |
| `ghcr.io/oddparts/unifi-os-server` | UniFi OS Server, in two lanes: `network10` and `network11` |

Releases from before the move to `oddparts` stay published under
`ghcr.io/jamesbraid/unifi-network` and `ghcr.io/jamesbraid/unifi-os-server`.
Those images are frozen: nothing builds them or moves their tags any more.

## Current versions

| Image | Version | Release notes |
|---|---|---|
| `ghcr.io/oddparts/unifi-network` | 10.6.111 | [Release notes](https://community.ui.com/releases/UniFi-Network-Application-10-6-111/9559b5b4-7939-4f22-8c58-934c7ed624ef) |
| `ghcr.io/oddparts/unifi-os-server:network10` | 6.0.27 | [Release notes](https://community.ui.com/releases) |
| `ghcr.io/oddparts/unifi-os-server:network11` | 6.0.24 | [Release notes](https://community.ui.com/releases) |

The `unifi-os-server` versions are UniFi OS versions; each lane's Network
version is in its pins file and leads its image tags (see below).

## The two UniFi OS lanes

`unifi-os-server` is published in two lanes, named for the Network application
they test. They share the package; what differs is where the Network comes
from.

| Lane | Pins | UniFi OS | Network |
|---|---|---|---|
| `network10` | `unifi-os/pins-network10.env` | the newest release, followed nightly | whatever that installer bundles (10.6.x today) |
| `network11` | `unifi-os/pins-network11.env` | UniFi OS 6, set by hand | a Network 11 release, chosen by hand |

Every version tag carries both versions, Network first: `10.6.109-uos6.0.24`
is Network 10.6.109 on UniFi OS 6.0.24. A UniFi OS version alone would not
say which Network an image runs, and both lanes can pin the same one.

The `network10` lane carries the Network application the installer bundles.
When the nightly updater moves `UOS_VERSION`, it reads the new installer's own
dpkg status (over HTTP ranges, without downloading the installer) and pins that
Network version with it. The build installs the pin through the product's own
updater (`uos runnable install unifi`), the same OTA a real console performs.
The Network version is on every image, `unifi-network` and UOS alike, as the
OCI label `org.unifi-containers.network-version`: the installed package's full
dpkg version, e.g. `10.6.109-36013-1`. At runtime it is in `stat/sysinfo`.

| Variant | Image tags |
|---|---|
| Base | `N.N.N-uosX.Y.Z`, `network10` |
| Simulation | `N.N.N-uosX.Y.Z-sim`, `network10-sim` |
| Seeded | `N.N.N-uosX.Y.Z-seeded`, `network10-seeded` |

The `network10` lane publishes Network 10 only. Once a UniFi OS installer
bundles 11, the updater leaves the pins where they are, and `verify-pins` and
`release-plan` refuse an 11 pin, so the lane stays on its last 10.x release.

### Network 11

Network 11 needs UniFi OS 6, and Ubiquiti publishes no standalone Network 11
at all, so the `network11` lane is the only way to test it. Its UniFi OS pins
are set by hand from the community releases API, which also lists builds the
firmware API does not. Its releases are cut by hand too, never by CI on its
own, and they never move the `network10` names.

The nightly updater watches UniFi's uos-deb13 Network channel for this lane.
When a release newer than `UOS_APP_TRIAGED` in `pins-network11.env` appears, it
opens a PR moving the lane's Network pin, with the release date and the
package's dependencies in the body. That PR never merges or tags itself: a new
Network version is a deliberate move.

The product's updater does not offer a UniFi OS Server 6.0.24 console any
Network 11 by version (seen 2026-12-28), although the public firmware API lists
it as a release. So this lane pins the release's deb as `UOS_APP_URL` beside the
version, and the build hands it to the updater with `--direct-url`. The tracker
moves both.

| Variant | Image tags | What it is |
|---|---|---|
| Base | `N.N.N-uosX.Y.Z`, `network11` | UniFi OS 6 with the pinned Network 11 |
| Seeded | `N.N.N-uosX.Y.Z-seeded`, `network11-seeded` | the same, with the owner and an X-API-KEY seeded |
| Upgrade | `N.N.N-uosX.Y.Z-upgrade`, `network11-upgrade` | seeded, on Network 10.x, with Network 11 staged |
| Migrated | `N.N.N-uosX.Y.Z-migrated`, `network11-migrated` | seeded, with a fixture site written on 10.x and already upgraded |
| Migrated, zone-based | `N.N.N-uosX.Y.Z-migrated-zbf`, `network11-migrated-zbf` | the same, converted to the zone-based firewall before the upgrade |

`N.N.N` is the Network 11 version the base and seeded images run; the upgrade
variant starts on 10.x and upgrades to it.

There is no `network11-sim`, because Network 11 removed simulation mode: the
11.x jars no longer contain `is_simulation` or any `demo.*` key. Devices come
from real adoption.

The upgrade variant exists because Network 11 moves the controller database
from MongoDB to PostgreSQL and re-keys every ObjectId to a UUID, but only
when an existing 10.x database is upgraded. Write state on 10.x, then:

```bash
docker exec <container> python3 -m unifi_runtime.upgrade
```

That installs the staged release through the product's own updater, with no
firmware API needed, and returns once the migrator has finished. It leaves
`/unifi/upgrade.json` and `/unifi/id-mapping.json`, the migrator's own table of
old ObjectId to new UUID for each collection type. The target version is in
the `org.unifi-containers.upgrade-network-version` label. Expect about a
minute with egress, or six without.

The fixture site is one of everything the migration re-keys: two WANs (the
second disabled), a VLAN, a WLAN, an AP group, a user group, a port profile, a
firewall group, static DNS, a port forward, NAT, a traffic route, and clients
with reserved addresses. The migrated variants also carry an emulated AP,
switch and gateway, adopted on 10.x and re-keyed by the upgrade. They are
offline in the image until something informs as them again; see below for
resuming them. Seed it yourself on the upgrade variant with
`python3 -m unifi_runtime.fixture seed [--zbf]`. The migrated variants ship it
already upgraded, with `/unifi/fixture-report.json` recording, for every
seeded object, its old id, its new id and the migrator's mapping, which
references still hold old ids, and which watched fields changed.

#### Resuming the migrated fixture's devices

An emulated device holds the inform key the console gave it. The build stops
the emulator before the snapshot, so a fresh unifi-emu with the same MACs
would start on the default key, and the console won't take an adopted device
back on that. So the build saves each device's state with unifi-emu's
`-state-dir` (0.6.1 or later) and ships it in the image, outside `/unifi`, at
`/usr/local/share/unifi-containers/devices/`:

- `<mac hex>.json`, one per device: unifi-emu's own state file, inform key
  included.
- `request.json`: the whole fleet as a unifi-emu-herder request, each device
  with its `model`, `mac` and `state`.

The interface label's `emulated_devices` names both. The state is read after
the post-upgrade report, from devices that have been informing the upgraded
console since it came back, so it holds the key that console last accepted.
Where the console's device records show their key, the build checks the saved
key against it and fails on a mismatch. The MACs are locally administered
(`02:27:22:e0:00:01` to `:03`), because the herder accepts no others.

Copy the directory out, then hand it back to an emulator pointed at the
console:

```bash
docker create --name devices ghcr.io/oddparts/unifi-os-server:network11-migrated
docker cp devices:/usr/local/share/unifi-containers/devices ./devices
docker rm devices

# through the herder
unifi-emu-herder --network <network> --devices devices/request.json \
  --inform-url http://<console-ip>:8080/inform

# or the emulator itself; the same models in the same order keep the same MACs
docker run --rm --network <network> -v "$PWD/devices:/state" -e SIM_STATE_DIR=/state \
  -e SIM_MAC_BASE=02:27:22:e0:00:00 -e SIM_MODELS=U7PRO,USM8P,UXGENT \
  ghcr.io/oddparts/unifi-emu:0.7.0 -inform http://<console>:8080/inform
```

A resumed device informs the URL it was started with, not the build-time
console's address saved in its state, and it ignores an inform URL the console
pushes in `mgmt_cfg`. Only a `set-adopt` changes it, which an adopted device
doesn't get unless it is adopted again.

**Not yet measured:** whether the console accepts the resumed devices and
marks them connected, and whether anything else in the saved state ties a
device to the console it was built against. The first release built with this
will say whether the console's device records carry the key to check.

## Tags

`unifi-network`:

| Variant | Image tags |
|---|---|
| Base | `X.Y.Z`, `latest` |
| Simulation | `X.Y.Z-sim`, `sim` |
| Seeded | `X.Y.Z-seeded`, `seeded` |

`X.Y.Z` is the upstream version. `unifi-os-server` names its versions
`N.N.N-uosX.Y.Z` and slides `network10*` and `network11*` instead of `latest`;
see the two UniFi OS lanes above.

Build numbers are a git concept and never appear as an image tag: `X.Y.Z-sim`
is the current build of that upstream version, and it moves when we rebuild
the image without an upstream change — a Dockerfile or healthcheck fix. The
unqualified names (`latest`, `network10-sim`, `network11-seeded`, ...) follow
the product's *highest* release, not its most recent one, so rebuilding an
older version does not drag them backwards.

**For something that never moves, pin the digest** (`image@sha256:…`). Every
other name slides. `docker inspect` reports what you actually have in
`org.opencontainers.image.version` and which commit built it in
`org.opencontainers.image.revision`.

The consequence of everything sliding: a superseded build ends up untagged and
becomes garbage-collectable, so rolling back means cutting a new build rather
than repointing at an old one.

### Cutting a release

Git tags are product-scoped and carry the build number:
`network/10.6.109-4`, `uos-network10/6.0.24-1`, `uos-network11/6.0.21-1`. A
UniFi OS lane's tag names the UniFi OS version its pins file holds; the Network
version comes from the same file when the image tags are made.

The nightly updaters pin GA upstream versions only. Ubiquiti publishes release
candidates too,
and the community feed cannot tell you which is which — it carries no channel
field at all, so a candidate and a GA release appear identically. The channel is
stated in the firmware API, which is what the updater asks.

That API publishes the same application under two product ids, and the
difference matters:

| product | artifact | says GA is |
|---|---|---|
| `unifi` | the app bundled into UniFi OS | current, and complete |
| `unifi-controller` | the standalone `.deb` these images install | days to weeks behind, and skips versions |

So the **version** comes from `unifi` and the **checksum** from
`unifi-controller` whenever it has caught up to that version — otherwise the
`.deb` is hashed. Reading the version from the `.deb` product instead would park
the pin on a superseded release with nothing to say so: it has no 10.2.x record
at all, though 10.2.105 was GA.

The updaters own their `bump/` branches and rewrite them each night. A branch
holding a commit someone else made is left alone and the run fails: merge or
delete the branch.

The version comes from the pins, the build number from the tags. So a bump is
automatic — the updater rewrites the pin, and CI notices the pinned version has
no tag yet and cuts build 1. A rebuild is deliberate:

```bash
unifi-containers cut-release --all                      # what is due; no --push, no tag
unifi-containers cut-release network --rebuild --push   # next build of the pinned version
unifi-containers cut-release uos-network11 --push       # the network11 lane, by hand
```

`--all`, which CI runs on every push to main, covers `network` and
`uos-network10`. `uos-network11` is only ever cut by name.

`--push` tags only a commit whose `checks` and `integration` jobs all passed,
and says which are missing. Besides `CI_REPO_CLONE_URL` it needs `CI_FORGE_URL`,
`CI_REPO` and a `FORGEJO_TOKEN` that can read the repository. The release
workflows refuse a tag made any other way.

Pushing the tag is the whole release trigger: the mirror to GitHub syncs on
push, so a tag reaching the canonical repo reaches the image build by itself.
Nothing in this repo asks anything to synchronise.

Tags from before this scheme are archived under `legacy/` and still
checkout-able. They were not renamed because they could not be: `v10.4.57` and
`v10.4.57-1` are different commits and were different published releases, so
both would have mapped onto `network/10.4.57-1`.

The UniFi OS lanes were once named by release stage, with git tags under
`unifi-os/` and `unifi-os-rc/`. Those tags stay in the repository, but they are
not releases any more: nothing builds from them, and they don't count toward
build numbers. The images they published stay under `ghcr.io/jamesbraid`.

## Simulation mode

The `-sim` tags boot straight into a demo controller: `admin`/`admin`
account, seeded demo sites and devices (3 APs, 1 gateway, 5 switches), no
setup wizard. The image's healthcheck reports healthy only once a real JSON
login succeeds, the v2 API surface answers, and all 9 demo devices are
present — the three things that come up at different times during boot. So
"wait for healthy" is the whole readiness contract:

```bash
docker run -d --name unifi -p 8443:8443 ghcr.io/oddparts/unifi-network:sim
# wait for healthy, then:
curl -ks -X POST -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"admin"}' https://localhost:8443/api/login
```

or `TAG=sim docker compose -f network/examples/docker-compose.yml up --wait`.

Simulation fidelity (which writes stick, how stats evolve) is a per-version
empirical question — treat it as a controller-API test double, not a
device-network emulator. `unifi-containers sim-keys <version>` prints the
full simulation/demo key set a release ships, which doubles as the de facto
documentation for it (notably `demo.username` / `demo.password` /
`demo.skip_wizard` / `demo.*_model`).

Two things about the demo fleet worth knowing before you write assertions
against it. Demo device **models randomize per boot** and some drawn models
are un-adoptable (e.g. legacy `BZ2LR`), so a fleet is not deterministic
across restarts — pin models via the `demo.*_model` keys if a test needs
stable hardware. And demo devices arrive **pending-adoption** (no `_id`)
until a test adopts them; the pool does not refill, so treat sim containers
as **per-session disposable** rather than reusing one across many
adopt-heavy runs.

## Seeded mode

The `-seeded` tags carry a controller whose first-run setup is already
completed, so the container boots straight to a working login — no wizard,
no demo devices, real empty site. The two products seed different API
surfaces (see below), so their credentials differ.

**`unifi-network:seeded`** — the Network App wizard is completed at image
build time. Credentials: **`admin` / `unifi-containers-seeded`**

```bash
docker run -d --name unifi -p 8443:8443 ghcr.io/oddparts/unifi-network:seeded
# wait for healthy (healthcheck = seeded-login + v2 probes), then the API is yours:
curl -ks -X POST -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"unifi-containers-seeded"}' \
  https://localhost:8443/api/login
```

**`unifi-os-server:network10-seeded`** (and `network11-seeded`) — the UOS
first-run setup is completed headlessly at first boot via unifi-core's own
`/api/setup` (no UI account, no cloud/SSO), giving an **Owner** admin on the
UOS-native API (`:443`).
This is the future-proof surface: it works regardless of the bundled
Network App. It seeds no demo devices — for fake devices on the Network App
API use `-sim` (the two setup paths are mutually exclusive; see below).
Credentials: **`admin` / `admin`** (override with `UOS_ADMIN_USER` /
`UOS_ADMIN_PASS`; also `UOS_COUNTRY`, `UOS_TIMEZONE`).

```bash
TAG=network10-seeded docker compose -f unifi-os/examples/docker-compose.yml up --wait
# healthcheck = API-key probe + ucore-login probe + v2 probe; then:
curl -ks -X POST -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"admin"}' \
  https://localhost:11443/api/auth/login
```

### The seeded X-API-KEY

The same boot mints an **X-API-KEY** and writes it to **`/unifi/api-key`**.
Production UniFi OS clients authenticate with that header rather than a
cookie, so a harness holding this key drives the real `/proxy/network`
dialect and skips SSO entirely.

Read it from the key file, into a variable rather than onto the terminal or a
CI log:

```bash
key=$(docker exec <container> cat /unifi/api-key)   # from the container
key=$(cat /path/to/volume/api-key)                  # from a mounted volume

curl -ks -H "X-API-KEY: $key" \
  https://localhost:11443/proxy/network/api/s/default/stat/device
```

That file is the only place the value appears: the seed names the file and the
key in its log and in `docker logs`, never the value. Images built before this
change also printed it to both on a restart.

The path is the contract; the value is not. UniFi OS mints the key itself and
ignores any value a caller supplies, so expect 32 random characters, fresh for
each volume, carrying full admin scope and no expiry. Restarts reuse the same
key. Set `UOS_API_KEY_FILE` or `UOS_API_KEY_NAME` to move or rename it, and
`UOS_SEED_API_KEY=false` to skip minting.

What the key opens:

| Endpoint | With `X-API-KEY` |
|---|---|
| `/proxy/network/api/s/<site>/...` (classic dialect) | works |
| `/proxy/network/integration/v1/...` (integration API) | works |
| `/api/...` (ucore, e.g. `/api/users/self`) | **401** — these need a session |

The console's identity service owns API keys, so mint further ones there:
`POST /api/v2/user/<owner-uuid>/keys` on `127.0.0.1:9080` inside the
container, taking the owner UUID from `GET /api/v2/info`. unifi-core has no
API-key route of its own. The `-sim` variant seeds no key, having no UOS
owner.

## Data volumes on UniFi OS

The Network application lives on the `/unifi` volume, so a newer image cannot
upgrade it. A `unifi-os-server` container stops at boot, saying why, when the
volume holds an older Network than the image, or when the first copy onto the
volume did not finish. Use a new volume, or for a real upgrade the `-upgrade`
variant.

## Using from test harnesses

Set `UNIFI_TEST_REGISTRY_MIRROR` to a registry, with an optional path, to pull
from a private mirror: `testkit` and this repository's Python harness then
replace the registry of every image ref that names one, so
`ghcr.io/oddparts/unifi-network` becomes
`<mirror>/oddparts/unifi-network`. In CI here it is a repository variable.
Refs with no registry in them, such as a Docker Hub base image, are left to the
docker daemon's own mirror settings.

Every image's healthcheck proves the surfaces a harness actually uses are
live, not merely that the port is open: a real JSON login, the v2 API (which
5xxs for a window after login works, while zone-based-firewall defaults
materialize), and on `-sim` the full demo fleet. Waiting for healthy is
therefore sufficient — you should not need a readiness poll of your own:

- **docker compose**: `docker compose up --wait`
- **testcontainers (any language)**: use the container-healthy wait
  strategy, e.g. Go: `wait.ForHealthCheck()`; Java:
  `Wait.forHealthcheck()`. Container reuse across tests works well with the
  sim/seeded variants since state is deterministic.
- **Anything holding only a URL**: `GET :9099/readyz` — **200** once ready,
  **503** until then. Docker will not serve its health verdict over the
  network, so a caller that did not start the container has no way to read
  it. This does. It runs the same probe the healthcheck runs, so it is the
  same verdict, not a second opinion.
- **Startup budgets**, measured to healthy on Apple Silicon / native arm64:
  `unifi-network:sim` 39 s; `unifi-os-server` base 32 s, `-sim` 66 s,
  `-seeded` 78 s. Healthy now also waits for the v2 surface and the demo
  fleet, so on a loaded machine it can land well past these — that wait used
  to happen in your test code instead. Size your own timeout off the CI
  gate's ceilings instead —
  300 s for the network images, 900 s for UOS — because a cold pull and an
  emulated arch both dwarf the boot itself.
- **Colima / Docker Desktop / Podman**: all fine for `unifi-network`.
  `unifi-os-server` additionally needs cgroup v2 and the runtime contract
  below; Colima works out of the box.
  [sysbox-runc](https://github.com/nestybox/sysbox) can run systemd
  containers without the explicit capability list — an option, not a
  requirement.

### The readiness endpoint

Some orchestrators start a container for you and hand back only a URL. CI
services (Woodpecker, GitLab) do it, Kubernetes does it, and none of them can
run `docker inspect`. Those callers used to reimplement readiness against an
API they do not own — typically a login poll, which goes green before the v2
surface and the demo fleet do.

Every image serves the verdict instead:

```bash
curl -fsS http://localhost:9099/readyz     # 200 ready, 503 not yet
until curl -fsS http://host:9099/readyz >/dev/null; do sleep 2; done
```

```yaml
readinessProbe:                              # Kubernetes
  httpGet: { path: /readyz, port: 9099 }
  periodSeconds: 5
  failureThreshold: 60
```

It answers 503 rather than refusing the connection from the moment the
container starts, so "not ready yet" never has to be told apart from "wrong
host". Poll it as fast as you like: the probe underneath runs at most once
every two seconds however many callers ask, because its first stage is a
login and UniFi rate-limits those globally.

Set `READYZ_PORT` to move it, `READYZ_DISABLE=true` to switch it off.

`ghcr.io/oddparts/unifi-os-server` runs the full UOS stack with systemd
as PID 1, which needs an explicit runtime contract: a capability list (no
privileged mode), AppArmor lifted (`apparmor=unconfined`), the host cgroup
namespace with `/sys/fs/cgroup` mounted rw, and a tmpfs set.
`unifi-os/examples/docker-compose.yml` is the complete, copy-pasteable version.
UniFi OS 6's systemd 257 is what needs `SETPCAP` and the AppArmor change; 5.x
boots with or without them.

Every UOS image also carries the contract as JSON in its
`org.unifi-containers.runtime` label, so a harness can read it from the digest
it pulled instead of keeping its own copy:

```bash
docker image inspect -f '{{index .Config.Labels "org.unifi-containers.runtime"}}' \
  ghcr.io/oddparts/unifi-os-server:network11-seeded
```

[`schemas/runtime.schema.json`](schemas/runtime.schema.json) is the
machine-readable contract: a JSON Schema (draft 2020-12) for the label, which
CI holds both the Dockerfile's label and the harness's own copy to. The
label's `schema` field is its format version. Fields may be added within a
version, so ignore keys you don't know; a breaking change bumps `schema`, and
the schema file with it.

UniFi OS exposes **two independent API surfaces**, each with its own admin,
and the two test variants target one each:

- **UOS ucore API** (`:443`, HTTPS) — the OS itself (`/api/auth/login`,
  `/api/users/self`, settings, backups, updates). The future-proof surface.
  The `-seeded` variant seeds an Owner here headlessly. The **platform**
  version is readable pre-auth at `GET /api/system` → `firmwareVersion`
  (e.g. `5.1.21`) — no login needed. Don't conflate it with the Network App
  version below: on `-sim`, `7443` reports the *Network App* version —
  the current pinned release, not the installer's bundle — never the
  platform's.
- **Network Application API** (`127.0.0.1:8081` loopback; behind UOS SSO
  externally) — the classic UniFi controller API that go-unifi and
  terraform-provider-unifi target today. `UOS_NETWORK_DIRECT=true` (default
  in `-sim`) exposes it on port **7443 as plain HTTP** via a systemd socket
  proxy, so tests hit it directly with no SSO dance:

```bash
TAG=network10-sim docker compose -f unifi-os/examples/docker-compose.yml up --wait
curl -X POST -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"admin"}' http://localhost:7443/api/login
```

The sim healthcheck reports healthy once that login answers `rc: ok`, the v2
API surface stops 5xxing, and the demo fleet is fully populated. Those three
land at different times during boot, so reading `stat/device` or a v2
endpoint the instant the container goes healthy is safe — no poll of your
own. The expected device count follows `DEMO_NUM_UAP` / `DEMO_NUM_UGW` /
`DEMO_NUM_USW`. Set `SIM_EXPECT_DEVICES` to override the total outright.
Note `7443` is plain HTTP: an HTTPS client gets a TLS-handshake error
(`SSL: WRONG_VERSION_NUMBER`), not a redirect.

The `-sim` (Network App demo, with devices) and `-seeded` (UOS-native owner)
paths are **mutually exclusive within one container** — a demo Network App
is already "installed", so unifi-core's `/api/setup` can't drive it. Run the
variant that matches the API surface you're testing.

### The interface label

Every image, in both lanes, says what a harness may rely on once it runs, as
JSON in its `org.unifi-containers.interface` label, so a harness need not
hard-code it:

```bash
docker image inspect -f '{{index .Config.Labels "org.unifi-containers.interface"}}' \
  ghcr.io/oddparts/unifi-os-server:network11-upgrade
```

Each variant's label is whole and claims only what that image has. A field
that is absent means the image doesn't offer it.

| Field | On | What it says |
|---|---|---|
| `readiness` | every image | `GET /readyz` on 9099, as above. `latched` is true where the probe proves readiness once per boot (`-sim`, `-seeded`, and the variants built on `-seeded`): from then on it answers 200 until the container restarts, through an in-place upgrade too. It is false on the base images, whose probe asks the app every time. |
| `credentials` | `unifi-os-server` `-seeded`, `-upgrade`, `-migrated`; `unifi-network` `-seeded` | the seeded admin and which API it logs in to: `admin`/`admin` on the UniFi OS API, `admin`/`unifi-containers-seeded` on the Network app |
| `api_key_file` | `unifi-os-server` `-seeded`, `-upgrade`, `-migrated` | `/unifi/api-key` |
| `upgrade` | `network11` `-upgrade` | the command (`python3 -m unifi_runtime.upgrade`), and the `upgrade.json` and `id-mapping.json` it leaves. Exit 0 means the upgrade is done; readiness is no signal, since it stays 200 throughout. |
| `fixture` | `network11` `-migrated`, `-migrated-zbf` | `fixture-report.json`, `fixture-before.json`, `fixture-after.json`, `id-mapping.json` and `upgrade.json`, all under `/unifi` |
| `emulated_devices` | `network11` `-migrated`, `-migrated-zbf` | the saved state of the fleet the console has adopted: `state_dir` for unifi-emu's `-state-dir`, `herder_request` for the herder. See "Resuming the migrated fixture's devices". |

The simulation variants' demo login (`admin`/`admin`) is not in the label:
it is the Network app's demo account, described under Simulation mode.

On UniFi OS the endpoint is a systemd unit started early in the boot, so the
first connects of a boot can be refused before it answers 503. Treat a refused
connect as "not yet".

[`schemas/interface.schema.json`](schemas/interface.schema.json) is the
machine-readable contract (JSON Schema, draft 2020-12), and its descriptions
are the field semantics. `testing.interface()` is the label's one source:
CI holds every Dockerfile's label to it and to the schema. The rules match the
runtime label's: fields may be added within a version, so ignore keys you
don't know; a breaking change bumps `schema`.

## Go: testkit

`oddparts.dev/unifi-containers/testkit` boots any of these images with
testcontainers. It reads how to run and reach the controller from the image's
labels, waits for `/readyz`, and hands back the URL, credentials, API key and
inform URL.

```go
c := testkit.Start(t, testkit.Options{Image: ref})       // cleaned up with t
c, err := testkit.Run(ctx, testkit.Options{Image: ref})  // for TestMain; call c.Terminate
```

Pass refs pinned by digest; [`pins.json`](pins.json) lists the current ones and
is refreshed nightly by `unifi-containers update pins`.

`Start`, `Shared.Private` and `Shared.Controller` bound the boot and site
creation themselves, so create the test's work context after the call. Around
`Run`, size the context as `testkit.StandaloneBoot` or `testkit.UOSBoot`.
`Options.Memory` (bytes) and `Options.CPUs` limit the container.

| Setting | Effect |
|---|---|
| `UNIFI_TEST_REGISTRY_MIRROR` | pull from this registry (and path prefix) instead of the one in the ref; testkit's messages do not name it |
| `UNIFI_TEST_SHARED_CONTROLLER` | `testkit.Shared` boots one controller and gives each test its own site, made by your `SiteProvisioner` |
| `UNIFI_TEST_REQUIRE` | fail instead of skipping when docker is unreachable |
| `UNIFI_TEST_KEEP` | leave containers and networks running; also set `TESTCONTAINERS_RYUK_DISABLED=true`, or testcontainers' reaper removes them when the test binary exits |

The module is versioned by `testkit/vX.Y.Z` git tags.

## Attribution and licensing

- The `network/` entrypoint and healthchecks are written against Ubiquiti's
  own `unifi.init` and `unifi-network-service-helper` from the deb. An
  earlier version was vendored from
  [jacobalberty/unifi-docker](https://github.com/jacobalberty/unifi-docker)
  (MIT); the Ubuntu 24.04 / Java 25 / MongoDB 6 modernization of that build
  is by Joshua Stark
  ([jacobalberty/unifi-docker#903](https://github.com/jacobalberty/unifi-docker/pull/903)).
  Both remain in the git history with their original authorship.
- The `unifi-os/` extraction approach and single-volume entrypoint layout
  are adapted from
  [toquanghieu/unifi-os-server-docker](https://github.com/toquanghieu/unifi-os-server-docker)
  (MIT). The direct-API-port idea is from
  [unihosted/unifi-os-server-docker](https://github.com/unihosted/unifi-os-server-docker)
  (concept only — reimplemented from scratch here);
  [lemker/unifi-os-server](https://github.com/lemker/unifi-os-server)
  (AGPL-3.0) informed the runtime contract, ideas only, no code.
- Images download official Ubiquiti artifacts at build time; artifact URLs
  are pinned and sha256-verified. Nothing Ubiquiti-proprietary is
  redistributed in this repository.
- UniFi is a trademark of Ubiquiti Inc. This project is not affiliated with
  or endorsed by Ubiquiti.

The code in this repository is MIT licensed. The images are not: see
[What the images contain](#what-the-images-contain).

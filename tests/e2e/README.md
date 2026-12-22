# Shinken E2E — AlmaLinux 9 + systemd + Thruk

Automated end-to-end test of the whole Shinken stack in an AlmaLinux 9
container **with systemd as PID 1** (`almalinux/9-init` image, started
with `podman run --systemd=always`): the daemons and Apache httpd (which
serves Thruk) are managed through `systemctl`, exactly like in production.
Covers: RPM packages, livestatus/logstore-sqlite modules installed via the
`shinken` CLI, Thruk web UI behind Apache httpd under `/thruk/`, hosts
**with services**, force check via LQL `COMMAND`, systemd unit validation,
log flood and error checks.

## Layout

| File | Role |
|---|---|
| `Containerfile` | `almalinux/9-init` image (systemd as PID 1); everything is installed at container start by `setup.sh` so the artifacts under test are never stale |
| `setup.sh` | runs **inside** the container: repos (EPEL+CRB), RPM install, E2E config, module install via CLI, Thruk + Apache httpd install, `systemctl enable/start` of all units |
| `run-tests.sh` | runs **inside** the container: all assertions incl. `systemctl is-active`/`is-enabled` and a stop/start cycle, exit code = result |
| `lql.py` | tiny LQL client (raw TCP 50000, query on stdin) used by the tests |
| `run-e2e.sh` | runs **on the host**: builds RPMs, clones the module sources from their GitHub repositories (`MOD_LIVESTATUS_REPO` / `MOD_LOGSTORE_SQLITE_REPO`, branch `MODULES_REF`, default `python3`) and zips them, stages `artifacts/`, builds the image, starts the container with `--systemd=always`, runs setup + tests via `podman exec`, collects logs |
| `conf/` | example hosts/services/commands dropped into `/etc/shinken/` by `setup.sh` |

## Run it

```bash
# full run: build RPMs + zips + image, then setup + tests in the container
tests/e2e/run-e2e.sh

# faster iteration: reuse already-built RPMs
E2E_SKIP_RPM_BUILD=1 tests/e2e/run-e2e.sh
```

Requirements on the host: `podman`, `zip`, `git`, network access (dnf repos +
download.thruk.org + the module GitHub repositories). Logs are collected in
`${E2E_WORK:-/tmp/shinken-e2e}/logs`
(even on failure) and uploaded as a CI artifact.

`run-e2e.sh` invokes podman rootless by default (dev machine). On CI
runners where rootless podman is unreliable with systemd containers
(GitHub-hosted `ubuntu-latest`: no cgroup v2 delegation, no user dbus
session), set `PODMAN_SUDO=1` to use rootful `sudo podman` instead
(`PODMAN_SUDO=auto`, the default, detects: rootless if `podman info`
works, else sudo when passwordless sudo exists). In rootful mode the
containers write root-owned files into `$E2E_WORK`: the script
sudo-cleans them on re-runs and chmods the logs readable at the end so
CI `upload-artifact` (running as the runner user) can collect them.
The E2E workflow (.github/workflows/e2e.yml) runs on ubuntu-latest with
`PODMAN_SUDO=1`.

### Interactive debugging

```bash
podman build -t shinken-e2e:el9 tests/e2e          # after run-e2e.sh staged artifacts/
podman run -d --systemd=always --name e2e-debug shinken-e2e:el9
podman exec e2e-debug /opt/e2e/setup.sh             # install + systemctl start everything
podman exec e2e-debug /opt/e2e/run-tests.sh         # run the assertions
podman exec e2e-debug bash                          # poke around (systemctl status, logs...)
podman rm -f e2e-debug
```

## What is tested (run-tests.sh)

1. **systemd + daemons** — `systemctl is-system-running` is `running`;
   the 6 shinken units are `is-active` **and** `is-enabled`.
2. **Unit validation** — a `systemctl stop`/`start` cycle on
   `shinken-reactionner` (inactive then active again) proves the units
   shipped in the RPMs actually work.
3. **Livestatus LQL** (raw TCP 50000, via `lql.py`):
   - `GET hosts` lists `localhost` (packaged default) and `e2e-host` (E2E config)
   - `GET services` is **non-empty** and lists the E2E services
   - `Filter: name = localhost` returns exactly that host
   - `Stats: state = 0` returns a numeric count
4. **Force check** — `COMMAND [ts] SCHEDULE_HOST_CHECK;e2e-host;ts` is sent,
   then `last_check` must increase and the arbiter log must show
   `EXTERNAL COMMAND` (regression test for the `satellitelink.py`
   `isinstance(tab, list)` NameError that silently broke all external
   commands).
4bis. **check_ping** — `check_ping` executed as the `nagios` user returns
   `PING OK`, and the `e2e-ping` service checked by the poller reports
   `PING OK` via livestatus (validates the `ping_group_range` sysctl fix,
   see the dedicated section below).
5. **Thruk** — served by **Apache httpd** under `http://127.0.0.1/thruk/`
   (httpd is the systemd unit; the thruk-base RPM ships the Apache gateway
   config `/etc/httpd/conf.d/thruk.conf` based on mod_fcgid). The tests
   check `httpd.service` is active/enabled, that `/thruk/` answers HTTP 200
   with the Thruk UI (basic auth `thrukadmin:thrukadmin`), and that the
   report endpoints `/thruk/r/csv/hosts` + `/thruk/r/csv/services` return
   the shinken data (validates the whole chain apache → thruk → livestatus
   → shinken).
6. **No log flood** — arbiter/broker logs grow by less than 50 lines over 10s.
7. **No errors** — no `ERROR`/`Traceback` lines in `/var/log/shinken/*.log`
   since the daemons started (timestamp-aware scan).

## Configuration under test (`conf/`)

- `commands/e2e-commands.cfg` — `check_dummy_ok` (deterministic host check),
  `check_load`, `check_disk`, `check_users`, `check_dummy_service`,
  `e2e-ping` (real `check_ping`, see the ping section below).
  Thresholds are deliberately generous: the goal is that the real
  nagios-plugins execute and return OK inside a container.
- `hosts/e2e-host.cfg` — a second host using the packaged `generic-host`
  template with a deterministic `check_dummy` check (kept deterministic on
  purpose; the real ping path is covered by the `e2e-ping` service).
- `services/e2e-services.cfg` — 6 services across `e2e-host` and the
  packaged `localhost`: dummy, load, disk, users, ping.

`setup.sh` also rewrites the packaged `check_host_alive` to `check_dummy`
so the default `localhost` host is UP too (no notification noise in the
logs; the real check_ping path is validated separately by `e2e-ping`).

## check_ping in a rootless podman container (ping_group_range)

`check_ping` executed by the poller (user `nagios`) fails in a default
rootless podman container with:

```
CRITICAL - Could not interpret output from ping command
```

Root cause (verified empirically, see git log of this file): this is **not**
a shinken bug and **not** an RPM packaging bug. The chain is:

- `check_ping` (nagios-plugins-ping, shipped 0755 root:root, no setuid, no
  file capabilities — normal for EPEL) execs `/usr/bin/ping` and parses its
  output;
- the EL9 `iputils` RPM also ships `/usr/bin/ping` without setuid/caps: on
  bare metal, unprivileged ping works through **ICMP datagram sockets**,
  governed by the `net.ipv4.ping_group_range` sysctl (host default:
  `0 2147483647` = everyone may ping);
- a rootless podman container gets a netns with `ping_group_range = 0 0`
  (empty range): only CAP_NET_RAW holders (root) can open ICMP sockets, so
  `ping` as nagios fails with `ping: socket: Operation not permitted` and
  check_ping cannot parse the output.

Neither `setuid` nor file capabilities nor in-container `sysctl -w` work
around this in rootless podman (verified: setuid bit ignored, setcap
executable refused, sysctl write permission denied). The working fix is to
pass the sysctl at container creation:

```
podman run --sysctl "net.ipv4.ping_group_range=0 65536" ...
```

The range must fit inside the rootless userns gid map (65536 ids), hence
`65536` and not `2147483647` (crun rejects the larger range with EINVAL).
`run-e2e.sh` does this, and `run-tests.sh` asserts both that `check_ping`
run as `nagios` returns `PING OK` and that the `e2e-ping` service checked
by the poller reports `PING OK` through livestatus.

## Thruk on EL9 — installation notes

Thruk is **not** in EPEL/standard repos. The setup uses the official RPMs:

- repos: `epel-release` **and** `crb` (CodeReady Builder) must be enabled —
  several perl deps of the plugins/Thruk live in CRB;
- packages ( pinned in `setup.sh`, overridable via `THRUK_VERSION` /
  `THRUK_BUILD` / `THRUK_BASE_URL`):
  `libthruk`, `thruk-base`, `thruk-plugin-reporting`, `thruk`
  from `https://download.thruk.org/pkg/v<version>/rhel9/x86_64/`;
- **deployment**: Thruk runs behind **Apache httpd**, not as a standalone
  server. `setup.sh` installs `httpd` + `mod_fcgid` (EPEL) and relies on
  the `/etc/httpd/conf.d/thruk.conf` shipped by the thruk-base RPM, which
  maps `/thruk/` to `fcgid_env.sh` → `thruk_fastcgi.pl` (mod_fcgid spawns
  and manages the Thruk processes). **httpd is the systemd unit**
  (`systemctl enable --now httpd`); there is no dedicated Thruk unit.
  `thruk_fastcgi.pl` sets its own perl `use lib` paths, so no PERL5LIB
  is needed;
- **Apache basic auth**: the shipped `thruk.conf` protects `/thruk/` with
  `Require valid-user` (AuthUserFile `/etc/thruk/htpasswd`). `setup.sh`
  sets a known password (`htpasswd -sb ... thrukadmin thrukadmin`) and the
  tests authenticate with `thrukadmin:thrukadmin`; REMOTE_USER is forwarded
  to Thruk which authenticates through its "basic auth" source;
- the local config file is **`thruk_local.conf`** (not `.cfg` — that was a
  trap during development) and must set an absolute
  `cgi.cfg = /etc/thruk/cgi.cfg`;
- **backends**: the legacy flat `backend = tcp://...` directive is *not*
  converted into runtime backends by Thruk 3.34 (the pool reads
  `$config->{'Thruk::Backend'}->{'peer'}`); backends must be declared as a
  block, as in the commented examples at the end of the shipped
  `/etc/thruk/thruk.conf`:
  ```
  <Component Thruk::Backend>
      <peer>
          name   = Shinken-E2E
          type   = livestatus
          <options>
              peer = 127.0.0.1:50000
          </options>
      </peer>
  </Component>
  ```
- **authentication**: with no cookie/REMOTE_USER, Thruk falls back to
  `default_user_name`; without it every page answers 403
  "You are not authorized" (`Context.pm::_request_username` returns undef).
  The E2E config therefore sets `default_user_name = thrukadmin`,
  `use_authentication = 0` and `authorized_for_* = *` (the shipped
  `cgi.cfg` has `use_authentication=1` and empty `authorized_for_*` lists);
- Thruk refuses to run as root; the mod_fcgid gateway runs the Thruk
  processes as the `apache` user (created by the RPM) with the var dirs
  owned by it.

### Verifying Thruk data

The status pages render their tables via javascript, so the tests assert
on the server-side report endpoints instead:
`curl -u thrukadmin:thrukadmin http://127.0.0.1/thruk/r/csv/hosts` (and
`.../services`) must list the E2E hosts/services. The backend health is
also visible in any page's `var initial_backends = {...}` (state `UP`,
`data_src_version: Livestatus 2.0-shinken`).

## CI

`.github/workflows/e2e.yml` runs `tests/e2e/run-e2e.sh` on a self-hosted
runner with podman and uploads `$E2E_WORK/logs` as an artifact on failure.

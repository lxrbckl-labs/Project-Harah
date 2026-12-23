# The server — machine map, guardrails, gotchas (read when touching the mini)

Everything below was the back half of `SKILL.md` until 2026-10-25, when the
doctrine was shortened to the three layers. Nothing here changed; it moved.
Read the section the task needs.

## The machine

| | |
|---|---|
| **Hardware** | Mac mini (2024), **Apple M4 Pro**, 12-core CPU (8P+4E), 16-core GPU, **48 GB** unified RAM |
| **OS** | macOS 15.x |
| **LAN IP** | `192.168.1.200` (fixed allocation on the BGW320; `.68.200` was the previous network, until 2026-10) |
| **Public** | Domains (`*.lxrbckl.com`, `[redacted]`, etc.) resolve **straight to the home IP** — no Cloudflare |
| **Docker** | Docker Desktop, containerd image store, ~35 containers; the Linux VM is allocated **~23.4 GB** |
| **Storage** | internal ~926 GB boot + **2× 4 TB external NVMe**: `/Volumes/NVME1` (immich photos), `/Volumes/NVME2` (vaultwarden data) |

Everything is fronted by **Caddy** doing automatic HTTPS + reverse proxy. Since
**2026-11-28 Caddy runs natively on macOS as a LaunchAgent, not as a Docker
container** — see *Caddy runs natively* below. The container `caddy` still
exists, stopped, as the rollback.

---

## Caddy runs natively (since 2026-11-28)

Caddy is a **native macOS process**, user `alexarbuckle`, no sudo: binary
`~/.caddy/bin/caddy` (v2.11.9 with the `caddy-ratelimit` plugin, built with
xcaddy), LaunchAgent `~/Library/LaunchAgents/com.lxrbckl.caddy.plist` (label
`com.lxrbckl.caddy`, KeepAlive, ProcessType Standard), process log
`~/.caddy/caddy.log`. Certificates and the ACME account live in
`~/.caddy/data/caddy/` (`XDG_DATA_HOME=~/.caddy/data`,
`XDG_CONFIG_HOME=~/.caddy/config`). The admin API listens on `127.0.0.1:2019`.

| | was (container, 2025-07 → 2026-11-28) | is (native) |
|---|---|---|
| config | `~/caddyfile`, bind-mounted to `/etc/caddy/Caddyfile` | `~/caddyfile`, read in place |
| upstreams | `host.docker.internal:<port>` | `127.0.0.1:<port>` |
| access log | `/data/access.log` in the `caddy_data` volume | `~/.caddy/access.log` (JSON, rolls 50MiB, keeps 5) |
| validate | `docker run … caddy-ratelimit:latest caddy validate` | `~/.caddy/bin/caddy validate --config ~/caddyfile --adapter caddyfile` |
| apply | `docker compose … up -d --force-recreate` | `~/.caddy/bin/caddy reload --config ~/caddyfile --adapter caddyfile` |
| process log | `docker logs caddy` | `~/.caddy/caddy.log` |
| liveness | `docker ps` | `launchctl print gui/$(id -u)/com.lxrbckl.caddy` |

**Why.** Docker Desktop on macOS presents every published-port client as the
bridge gateway (`10.90.0.1` on the pinned `caddy_default` network; `192.168.65.1`
before the pin), so the `rate_limit` zones keyed on `{remote_host}` for
Vaultwarden and Immich were **one bucket for the whole internet** — the
brute-force protection added 2026-11-26 could not tell clients apart. Native
Caddy terminates TLS on the host and sees real client IPs. Verified 2026-11-28
18:50 CST: external probes were logged under their own addresses, and the ninth
bad login from one address answered 429.

**Never `docker exec caddy` again.** The container `caddy`
(`caddy-ratelimit:latest`, compose at `~/docker-bare-run/caddy`) is stopped with
restart policy `no` and kept only as the rollback: `bash
~/.caddy/stage/rollback.sh` boots out the LaunchAgent, restores the pre-cutover
`~/caddyfile` and reloader plist, and starts the container. Rolling back is a
user-facing disruption: Alex's call, per action.

The HiveDeck fleet reloader LaunchAgent `com.hivedeck.core-caddy-reloader` runs
the pinned Core script unchanged; its plist env points it at the native layout
(`DOCKER=~/.caddy/bin/docker-shim`, a stand-in that turns `docker exec <c>
<cmd…>` into `<cmd…>` on the host with the native caddy first in PATH;
`CADDY_CONFIG=~/caddyfile`; `CADDY_LIVE_MOUNT=~/hivedeck-fleet/live`). The fleet
import at the bottom of `~/caddyfile` is `~/hivedeck-fleet/live/hivedeck-fleet.caddy`.

---

## Where things live

- **`~/lxrbckl-dev/Project-Harah`** — the project repo — **on the mini: one checkout only, this path** (the launchd routines run from it; a second mini clone invites split-brain). Other machines may hold their own clone for doctrine/dev work (the MacBook's lives at `~/lxrbckl-labs/Project-Harah`); routines never run there. Remote: `github.com/lxrbckl-labs/Project-Harah` (**public**; was `lxRbckl/ServerManager`, transferred + renamed 2026-08-15 — old URLs redirect, but update local remotes when convenient), `main` tracks origin. **Moved here from `~/Documents/ServerManager` 2026-08-16 — macOS TCC blocks launchd from running scripts inside `~/Documents`, which silently broke every scheduled routine in this repo (exit 126). Do not move it back under `~/Documents`, `~/Desktop`, or `~/Downloads`.**
  - `tools/caddy-traffic.py`, `tools/caddy-ensure-logging.py` — standalone CLI tools
  - `AGENT.md` — portable playbook for instrumenting *any* Caddy host (container or native)
  - `docs/caddy-reverse-proxy-setup.md` — shareable Caddy setup guide
- **`~/caddyfile`** — the live Caddy config, read in place by the native Caddy (`127.0.0.1:<port>` upstreams; imports `~/hivedeck-fleet/live/hivedeck-fleet.caddy`)
- **`~/.caddy/`** — the native Caddy: `bin/caddy` (+ `bin/docker-shim`), `access.log`, `caddy.log`, `data/` (certs + ACME account), `config/`, `stage/` (the 2026-11-28 cutover artifacts and `rollback.sh`)
- **`~/docker-bare-run/`** — compose definitions for the non-compose containers (vaultwarden, watchtower, etc.; `caddy/` is now only the stopped rollback container). **Contains plaintext secrets — never commit.**
- **`~/servermanager-backups/`** — `pg_dumpall` output (the folder keeps its old name)
- **`~/rxresume/`, `~/immich/`, `~/minecraft/`, `~/Project-*`** — individual stacks

### The dashboard is gone (2026-11-26)

The ServerManager dashboard (FastAPI + React on port 8770: host stats, Caddy
traffic, container start/stop/restart, the guardian, the backups panel) was
retired on Alex's word, 2026-11-26: "we are not using that anymore". Nothing
listens on 8770. The routines still write their state to `~/.harah/*.json`;
read those files, the logs and `doctor.sh` instead. The code is in git history
before the commit that removed `dashboard/`.

---

## Hard guardrails

These aren't bureaucracy — each one exists because the downside is severe and irreversible.

**Never remove or delete containers, images, or volumes.** Stop / start / restart only.
Alex's data lives in named volumes and bind mounts; a stray `rm` is unrecoverable.
`incident/respond.py` holds the same limit in code. Keep that invariant in anything
new that drives Docker.

**Back up and validate before changing `~/caddyfile`.** Caddy fronts Vaultwarden, Immich,
and every public site — a syntax error takes them all down. Copy the file, run
`~/.caddy/bin/caddy validate --config ~/caddyfile --adapter caddyfile` (the
native binary carries the rate-limit plugin), and only then `reload`.

**Every hosted site with a login gets a Caddy rate limit on its credential
endpoints before it is public.** Caddy is the only brute-force protection left
on this host (the dashboard's guardian went with it, 2026-11-26), and Alex's
word is "so we don't get hacked so easily". The limit is a `rate_limit` block,
keyed on `{remote_host}`, on the path(s) the login form actually POSTs to —
never on the whole site. A site found without one (new or old) is a gap: name
it to Alex with the proposed endpoint and apply on his word; the procedure is
*Add a subdomain* and *Audit login rate limits* in WORKFLOWS.md.

**Don't commit secrets.** `config.env` and everything in `~/docker-bare-run/` are
gitignored or out-of-repo. Check `git status`
before committing.

**Confirm before user-facing disruption.** Stopping a service, restarting Caddy (a `reload` is
zero-downtime; `launchctl kickstart -k` and the rollback are not), or anything
with downtime: say what you're about to do and why. Reversible beats clever.

---

## Gotchas (hard-won — this is the real value here)

**Docker Desktop's single-file bind mount goes stale — historical since 2026-11-28.** While
Caddy was a container, editing `~/caddyfile` on the host and `docker exec caddy caddy reload`
loaded a **stale copy** (the mount pinned the original inode; validation passed on the host
file while reload errored on a phantom line), so the apply was a `--force-recreate`. The
native Caddy reads `~/caddyfile` in place: `~/.caddy/bin/caddy reload --config ~/caddyfile
--adapter caddyfile` is the apply and takes effect without a restart. The gotcha comes back
only if the rollback container is ever started again.

**Caddy access logging is per-site.** There is no global "log everything" switch — an
unmapped host is silently absent from the log. Every site block needs `import accesslog`.
`tools/caddy-ensure-logging.py --check` reports gaps, `--fix` injects them. Treat "add a
subdomain" and "run the guard" as one action, or monitoring silently drifts.

**Docker Desktop masks external client IPs — fixed for Caddy on 2026-11-28 by taking it out
of Docker.** Published-port traffic is NAT'd, so a container sees the bridge gateway
(`192.168.65.1`, later `10.90.0.1`) as the source for *all* external clients (confirmed with a
real internet scanner in the logs). For as long as Caddy was a container that meant **GeoIP,
IP-banning, attack attribution and the per-IP `rate_limit` zones could not see real external
IPs on this host** — the login limits were one bucket for everyone. The native Caddy
terminates TLS on the host and logs real client addresses (verified 2026-11-28). The
limitation still holds for **every other container** that publishes a port: nothing behind
Docker Desktop on this host can tell who connected to it; attribution comes from Caddy's
access log, and access-log entries older than 2026-11-28 all carry the gateway address.

**macOS memory accounting is ambiguous.** psutil's `used` (active+wired) and `total −
available` (which includes ~6 GB compressed) differ by a lot. Use **`total − available`** —
it matches Activity Monitor's "Memory Used". Alex's own formula for a single number is
`docker_used + (host_used − docker_alloc)` over total RAM, deliberately de-duplicating
Docker's reserved-but-unused allocation.

**`docker inspect .State.Health` errors** on containers without a healthcheck ("map has no
entry for key Health"). Parse health from the `docker ps` **Status** string instead
(`(healthy)` / `(unhealthy)`).

**Container logs often go to stderr** (Caddy did, as a container; natively its process log is
`~/.caddy/caddy.log`). `docker logs` writes them to *stderr*,
so a helper that only captures stdout returns empty. Merge the streams.

**launchd's PATH does not include `/usr/local/bin`** — where Docker Desktop
symlinks the `docker` CLI. The retired dashboard ran for months as a hand-started
process inheriting Alex's shell PATH; the moment it became a launchd job its
API still answered `/api/health` **200** while every Docker call failed with
`docker not found on PATH`. A plist for anything that calls Docker therefore
sets `EnvironmentVariables → PATH` explicitly. Health-checking a service is
**not** the same as checking it can still reach Docker; exercise a
Docker-backed call after any change to how a service is launched. (Hit and
fixed 2026-08-16.)

**Python 3.14** is the system Python.

---

## Standard workflows → [WORKFLOWS.md](WORKFLOWS.md)

Read it when actually doing the task: Caddy config change (backup →
validate with `~/.caddy/bin/caddy` → reload), add a
subdomain (+ accesslog guard), traffic investigation, DB backup (manual
only), ship a change (commit → push, automatic).

---

## Working style Alex expects

Verify with real commands before asserting; surface findings even when
inconvenient; flag a tradeoff once, then do what he asked; build tools
into the repo, not throwaway shell; commit and push automatically after
meaningful work.

---

## Standing rules for changing this system

Each of these was paid for on 2026-08-16. They are cheap to follow and were
expensive to learn.

**1. Doctrine must name its mechanism, or say it's hand-run.**
This repo spent a day describing a resolve-and-verify mandate that *nothing
scheduled could execute* — `groom.sh` has no resolution logic, and the mandate
silently assumed a human-started agent session. Doctrine that describes what
"Harah does" without naming the script, the schedule, and the log that does it
is a wish, not a routine. When adding or editing a duty here: name the runner,
or write plainly that it only happens in a hand-run session. Then check the
runner actually exists.

**2. A scheduled job is verified by `launchctl kickstart`, never by hand.**
Running the script yourself proves nothing about the scheduled path — TCC
permissions, `PATH`, working directory and environment all differ. Both harah
routines were declared "live and verified" off manual runs while every real
fire failed with exit 126. **The only acceptable evidence is: kickstart it,
read the exit code, read the log.** Report the exit code you actually saw.

**3. Liveness is not function.** The retired dashboard's `/api/health` returning
200 said nothing about whether it could reach Docker — it couldn't, and the UI
showed zero containers. After any change to how a service starts, exercise a
call that *uses the dependency*, not just the one that proves the process is
breathing.

**4. Re-derive from live data; every brief goes stale — including this file.**
Version targets, alert counts, and "the fix is in X" age badly. The resolver's
own standing brief was wrong about two criticals within hours of being written:
a human PR already shipped a better version, and a higher patch on the same
line closed double the alerts. Before acting on any recorded target, re-check
it against the API. Treat numbers here as a starting point, never as truth.

**5. Enumerate human PRs before starting work.** Alex authors PRs too. Check
`gh pr list -R <repo> --state open` in full — not just dependabot's — or you
will duplicate finished work and collide with a branch you are forbidden to
touch.

**6. Merging is NOT deploying — the build is gated on a `publish` commit.**
(Corrected 2026-08-16 from the opposite claim, which was wrong and had been
driving sessions to queue safe work out of an imagined blast radius.) The shared
reusable workflow `lxrbckl-labs/.github/.github/workflows/dockerhub-build-push.yml`
builds only when the head commit message **starts with `publish`** (or is a
`Merge …` commit containing `publish`):

```yaml
if: startsWith(inputs.caller_commit_message, 'publish') ||
    (startsWith(inputs.caller_commit_message, 'Merge ') && contains(inputs.caller_commit_message, 'publish'))
```

So an ordinary merge to `main` reports `skipped`, produces **no image**, and
`watchtower` has nothing new to pull — the live container keeps running.
(Watchtower itself: defined under `~/docker-bare-run/watchtower/` on the
mini; poll interval and per-container scope are NOT yet recorded here —
[MINI-VERIFY 2026-08-22: read its compose/env and record both, so
merge-to-live latency stops being a guess].) Releases
are an explicit act: a commit literally named `publish` (see
`Project-FlyingGitman`'s history, which is a run of them).

Two consequences. **The post-merge deployment check still matters, but its usual
honest answer is "merged, not deployed"** — say that plainly instead of waiting
out a watchtower poll that will never fire. And **shipping is Alex's call**: never
author a `publish` commit unattended to make a merge take effect.

Verify per repo rather than assuming — check the run's conclusion (`skipped` vs
`success`) and the image's build date (`docker image inspect <img> --format
'{{.Created}}'`) against the container's uptime.

**7. Read the doctrine before extending the machinery, not after.** The
on-demand stance in [README.md](README.md) is right for *doing a task*. It is
wrong for *adding to this system*: read SKILL.md, POLICY.md, and
[docs/dev-notes.md](../docs/dev-notes.md) first, or you will rebuild something
that exists, contradict a rule, or miss the gate.

**8. Careful with bulk path edits.** A blanket find/replace across docs
corrupts *historical* statements — it rewrote "moved here from `<old path>`"
into the new path, making the record claim the repo moved from itself. After
any sweep, re-read the sentences that describe history.

---

## Open items → [OPEN-ITEMS.md](OPEN-ITEMS.md)

Mutable status (exposed PATs, missing backup schedule, stale Caddy blocks,
unhealthy container, auto-defense state) — read when planning server work;
keep it current there.

---


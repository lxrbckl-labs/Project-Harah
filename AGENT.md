# Agent Playbook — instrumenting a Caddy server (Docker or native)

This is the ordered procedure an agent follows to set up monitoring on a server
whose reverse proxy is **Caddy** — running either as a **Docker container** or
as a **native process** on the host. It assumes shell access to the host (local
or over SSH) and, where Caddy is a container, that Docker is usable without
prompting. Every step below names both cases where they differ.

The goal state: Caddy is emitting access logs, the monitoring tools are
installed and runnable, and at least the traffic monitor is scheduled to run on
an interval with its output captured.

> **Guardrails.** Monitoring is read-only, but instrumenting a server is not.
> Adding access logging and (re)starting Caddy touches a live reverse proxy.
> - Never touch application containers or their data — only the Caddy layer.
> - Prefer reversible actions; `stop`, never `rm`, unless explicitly told.
> - Confirm before anything that recreates/restarts a container, or restarts a
>   native Caddy, in production (a native `caddy reload` is zero-downtime).
> - Back up the `Caddyfile` before editing it.

---

## Step 0 — Discover the server

Build a picture before changing anything.

```sh
docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}'
```

Identify:
- **How Caddy runs.** A **container** (usually named `caddy`, image `caddy*`, in
  the `docker ps` output) or a **native process** (`pgrep -fl 'caddy run'`; on
  macOS also `launchctl list | grep -i caddy`). Record which — later steps branch
  on it. On **Docker Desktop (macOS/Windows) prefer native**: see the client-IP
  warning in Step 2.
- **Where its Caddyfile is.**
  - Container: inspect the mounts —
    ```sh
    docker inspect <caddy> --format '{{json .Mounts}}'
    ```
    Most setups **bind-mount** the Caddyfile from the host (e.g.
    `/host/path/Caddyfile:/etc/caddy/Caddyfile`). Record the host path — that's
    the file you edit.
  - Native: the `--config` argument of the running process (`ps -o args= -p
    $(pgrep -f 'caddy run')`), or the LaunchAgent/systemd unit that starts it.
    Record the binary path too — validation must use the same binary so plugins
    match.
- **The sites** — read the Caddyfile to enumerate the reverse-proxied hosts.

Record findings in `config.env` (copy from `config.example.env`): at minimum how
Caddy runs (container name, or the native binary and its log file) and the
access-log path you'll use.

---

## Step 1 — Instrument Caddy with access logging

Caddy does **not** log requests by default, and there is **no global switch** —
access logging is enabled per-site with a `log` directive. The
pattern here: define one reusable snippet and `import` it into every site block, all
writing to a single JSON log — `/data/access.log` inside the `caddy_data` volume for
a container, a host path such as `~/.caddy/access.log` for a native Caddy.

1. **Back up** the Caddyfile: `cp <caddyfile> <caddyfile>.bak.<date>`.
2. Add the snippet from [`templates/accesslog.snippet`](templates/accesslog.snippet)
   near the top of the Caddyfile (after any global `{ ... }` options block).
3. Add `import accesslog` as the first line inside **each** site block.
4. **Validate** before applying — with the same image or binary that is running,
   so plugins match:
   ```sh
   # container:
   docker run --rm -v <caddyfile>:/etc/caddy/Caddyfile:ro <caddy-image> \
     caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
   # native:
   <caddy-binary> validate --config <caddyfile> --adapter caddyfile
   ```

The log lands at the path in the snippet: `/data/access.log` inside the container
(in the `caddy_data` volume, no new mounts required), or the host path you chose
for a native Caddy.

> **Coverage is per-site — keep it from drifting.** Caddy has no global "log
> everything" switch; a site block without `import accesslog` is silently absent
> from the log and invisible to the monitor. Use the guard to verify/repair
> coverage — run it now, and again every time you add a subdomain/channel:
> ```sh
> tools/caddy-ensure-logging.py --caddyfile <caddyfile>          # report gaps
> tools/caddy-ensure-logging.py --caddyfile <caddyfile> --fix    # inject the import
> ```
> Then re-validate and re-apply (Step 2). Treat "add a site" and "run the guard"
> as a single action.

---

## Step 2 — Apply the config

**Native Caddy:** a hot reload, zero downtime, reads the file in place:
```sh
<caddy-binary> reload --config <caddyfile> --adapter caddyfile
```

**Container on a native-Linux Docker host:** `docker exec <caddy> caddy reload
--config /etc/caddy/Caddyfile --adapter caddyfile` is usually reliable — prefer
it there to avoid the restart blip.

> ⚠️ **Docker Desktop single-file bind-mount gotcha.** On Docker Desktop
> (macOS/Windows), editing the host Caddyfile and running `caddy reload` inside
> the running container often **fails** — the container's mount is pinned to the
> file's original inode and reads a stale/truncated copy (validation passes on
> the host file, but reload errors on a bogus line). `caddy fmt` in a throwaway
> container edits in place and is fine; live `reload` after a host edit is not.

**Container on Docker Desktop:** recreate it so it re-mounts the current file.
Caddy's certs live in **external named volumes**, so a recreate is safe and keeps
them:

```sh
docker compose -f <caddy-compose-dir>/docker-compose.yml up -d --force-recreate
```

> ⚠️ **Docker Desktop masks client IPs.** On Docker Desktop every published-port
> connection reaches the container from the bridge gateway (e.g. `192.168.65.1`
> or the stack's `10.x.0.1`), so the access log, GeoIP, IP bans and any
> `rate_limit` keyed on `{remote_host}` see **one address for the whole
> internet**. If anything per-client matters on such a host, run Caddy natively
> (the reference implementation below did, 2026-11-28) or put a proxy in front
> that passes `X-Forwarded-For` and configure Caddy to trust it. Say this plainly
> when security features come up — don't imply protection that isn't there.

**Verify** logging works:
```sh
curl -sk https://<a-site>/ -o /dev/null
docker exec <caddy> sh -c 'tail -n1 /data/access.log'   # container
tail -n1 <access-log-path>                               # native
```
You should see a JSON line with `request.host`, `status`, `size`, etc.

---

## Step 3 — Install the tools

Place this repo on the host (or run it remotely). The traffic monitor reads the
log either from a host file (`--logfile`, native Caddy; the default when
`~/.caddy/access.log` exists or `CADDY_LOGFILE` is set) or via `docker exec
<caddy> cat <logpath>` (`--container`, container Caddy — Docker access, no mount).
Set whichever applies in `config.env`.

Smoke-test the traffic monitor:
```sh
python3 tools/caddy-traffic.py -n 15
```

---

## Step 4 — Schedule

Pick a cadence and capture output.

- **Quick / foreground:** `caddy-traffic.py -n 10 --watch` (lasts as long as the
  shell stays open).
- **Background on macOS:** install a launchd agent from
  [`templates/launchd.plist`](templates/launchd.plist) — fill in the interval and
  an output path, then `launchctl load` it.
- **Background on Linux:** a `cron` entry or systemd timer running the same command.

Decide where output goes: a rolling text log for humans, and/or `--json` piped to
a file another tool can read.

---

## Step 5 — (Optional) Alerting & health

Extensions to layer on once the base is running:
- Flag spikes in `429` (rate-limit) or `5xx` counts between runs.
- Container health: `docker ps` unhealthy/exited containers.
- Cert expiry: inspect Caddy's stored certs for near-expiry domains.
- Disk / volume pressure on the Docker host.

Each becomes a new `tools/` citizen following the same shape: read-only, config-driven, `--json`-capable.

---

## Reference implementation

The canonical worked example is the author's Mac homelab (Docker Desktop, ~35
containers, Caddy fronting `*.lxrbckl.com`). The rate-limiting + access-logging
setup there is what this playbook generalizes. Caddy ran there as a container
from 2025-07 until **2026-11-28**, when it moved to a native macOS LaunchAgent
because Docker Desktop hid client IPs from the rate limiter (see the warning in
Step 2); the live layout is in [`skill/SERVER.md`](skill/SERVER.md), *Caddy runs
natively*.

<p align="center"><img src="assets/harah.png" width="220" alt="Harah"></p>

# Project-Harah

A portable toolkit + agent playbook for **monitoring Docker + Caddy servers**.

Point an agent (or yourself) at any server running Docker behind a Caddy reverse
proxy, follow [`AGENT.md`](AGENT.md), and come out the other side with request
monitoring, container health checks, and scheduled reporting in place.

The toolkit is deliberately **Caddy-oriented**. It assumes:

- **Caddy** is the reverse proxy, either as a Docker container (its `Caddyfile`
  bind-mounted from the host) or as a native process on the host (the author's
  Mac mini runs it natively since 2026-11-28 — Docker Desktop hides client IPs,
  which defeats per-IP rate limiting; see `AGENT.md`, Step 2).
- Where Caddy is a container, Docker is usable (`docker ps`, `docker exec`, …).

## Harah — the housekeeper (2026-10-25)

Harah keeps Alex's GitHub estate in three scheduled layers on the Mac mini:
**sweep** (merge the safe Dependabot PRs), **resolve** (a headless session
fixes the rest through verified pull requests), **prove** (after a deploy,
test the live app against its last known-good baseline). Doctrine in
[`skill/`](skill/README.md); merge authority only in
[`skill/grooming/POLICY.md`](skill/grooming/POLICY.md). Harah merges; Alex
publishes. The `project-harah` GitHub App identity (`skill/app/`) is optional
machinery; without its credentials everything runs as the legacy identity with
the `— Harah` signature.

## What's here

| Path | Purpose |
|------|---------|
| [`AGENT.md`](AGENT.md) | The setup playbook — the ordered steps an agent follows to instrument a server. |
| `tools/` | The monitors themselves. Self-contained, stdlib-only where possible. |
| `templates/` | Drop-in fragments: the Caddy access-log snippet, a launchd scheduling plist. |
| `lib/` | Shared helpers used by the tools. |
| `config.example.env` | Per-server settings (container name, log path, thresholds). Copy to `config.env`. |

## Tools

- **`tools/caddy-traffic.py`** — reads Caddy's JSON access log (a host file for a
  native Caddy, or through `docker exec` for a container) and reports request
  volume, throughput, status-code mix, per-site breakdown, top client IPs, and
  rate-limit (429) activity over a rolling window. `--watch` to loop, `--json`
  for machine output.
- **`tools/caddy-ensure-logging.py`** — coverage guard. Caddy logs per-site, so a
  newly-added subdomain with no `import accesslog` is invisible to the monitor.
  This scans the Caddyfile and flags (`--check`) or auto-injects (`--fix`) the
  logging snippet into any site block that's missing it. Run it after adding
  channels so coverage never drifts.

## Quickstart

```sh
cp config.example.env config.env      # then edit for this server
python3 tools/caddy-traffic.py -n 15  # last 15 min of traffic through Caddy
```

See [`AGENT.md`](AGENT.md) for the full "instrument a fresh server" flow.

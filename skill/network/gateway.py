#!/usr/bin/env python3
"""Harah's eyes and hands on the apartment network: the AT&T BGW320-500 gateway.

Read side (no login; the gateway's status pages are open on the LAN):

  gateway.py status                 WAN, LAN/DHCP, radios, uptime, in one screen
  gateway.py devices [--json]       every device the gateway knows (MAC, IP, name,
                                    on/off, dhcp/static, link, last seen)
  gateway.py diff                   what changed since the last pass: new MACs,
                                    devices gone, IPs moved. State in
                                    ~/.harah/network-state.json. Exit 1 on change.
  gateway.py vault [--vault PATH]   rewrite the device table in the vault note
                                    Homelab/Network/Devices.md between the
                                    markers, PRESERVING the Owner and Purpose
                                    columns Alex fills in by hand (matched by MAC).

Write side (needs the gateway's Device Access Code, which Alex alone types:
write it, one line, to ~/.harah/gateway-access-code, mode 600):

  gateway.py login                  prove the code works; prints the session state
  gateway.py static --list          the IP Allocation table as the gateway shows it:
                                    which hosts are Fixed and which are DHCP
  gateway.py static <mac> <ip>      fixed DHCP allocation for a device (ipalloc.ha);
                                    the address must be inside the DHCP pool, the
                                    only range the gateway offers. A host that is
                                    already fixed at <ip> is reported, not re-posted.
                                    --dry-run stops before Save.
  gateway.py static --clear <mac>   back to a dynamic lease
  gateway.py pinhole --list         the NAT/Gaming "Hosted Applications" table
  gateway.py pinhole <mac> <service>
                                    open a firewall pinhole: forward the gateway's
                                    predefined <service> (apphosting.ha's list,
                                    e.g. HTTP = 80, HTTPS = 443, both TCP/UDP) to
                                    the device with that MAC. --dry-run stops
                                    before Add.
  gateway.py pinhole --remove <mac> <service>
                                    delete that rule again.
  gateway.py dhcp [--json]                 the LAN DHCP server: on/off, pool, lease (access code)
  gateway.py dhcp on|off [--dry-run]      switch the gateway's DHCP server (Alex's word per change;
                                          off = the mini's dnsmasq hands out addresses, see dnsmasq.conf)
  gateway.py ipv6lan [--json]              LAN IPv6 / DHCPv6 switches (access code)
  gateway.py ipv6lan ipv6|dhcpv6 on|off [--dry-run]

The write side follows the BGW320's form flow (login.ha with the page nonce,
password hashed md5(code + nonce), as the gateway's own login.js does;
ipalloc.ha posts per-MAC allocation).
Verified against the real form 2026-10-25. On any unexpected page it stops
and prints what it saw instead of guessing. Nothing here ever factory-resets,
reboots, or changes Wi-Fi.

Set GATEWAY=https://192.168.1.254 to point elsewhere. TLS is self-signed.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import ssl
import sys
import time
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

GATEWAY = os.environ.get("GATEWAY", "https://192.168.1.254").rstrip("/")
STATE = Path.home() / ".harah" / "network-state.json"
CODE_FILE = Path.home() / ".harah" / "gateway-access-code"
DEFAULT_VAULT = Path.home() / "lxrbckl" / "Obsidian" / "Homelab" / "Network" / "Devices.md"
MARK_START = "<!-- harah:devices:start -->"
MARK_END = "<!-- harah:devices:end -->"
TIMEOUT = 20

_ctx = ssl.create_default_context()
_ctx.check_hostname = False
_ctx.verify_mode = ssl.CERT_NONE
_jar = CookieJar()
_opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_ctx),
                                      urllib.request.HTTPCookieProcessor(_jar))


def get(path: str, data: dict | None = None) -> str:
    url = f"{GATEWAY}/cgi-bin/{path}"
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers={"User-Agent": "harah-network/1"})
    with _opener.open(req, timeout=TIMEOUT) as r:
        return r.read().decode("utf-8", "replace")


def strip_tags(s: str) -> str:
    s = re.sub(r"<script.*?</script>|<style.*?</style>", "", s, flags=re.S)
    s = re.sub(r"<[^>]+>", " ", s)
    return html.unescape(re.sub(r"\s+", " ", s)).strip()


def rows(page: str) -> list[list[str]]:
    """Every <tr> as a list of its non-empty cell texts."""
    page = re.sub(r"<script.*?</script>|<style.*?</style>", "", page, flags=re.S)
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page, flags=re.S):
        cells = [strip_tags(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, flags=re.S)]
        cells = [c for c in cells if c]
        if cells:
            out.append(cells)
    return out


def kv(page: str) -> dict[str, str]:
    d: dict[str, str] = {}
    for r in rows(page):
        if len(r) >= 2 and r[0] not in d:
            d[r[0]] = r[1]
    return d


# ── read side ────────────────────────────────────────────────────────────────

def status() -> dict:
    sysinfo, bb, lan = kv(get("sysinfo.ha")), kv(get("broadbandstatistics.ha")), kv(get("lanstatistics.ha"))
    return {
        "gateway": {k: sysinfo.get(k) for k in ("Manufacturer", "Model Number", "Software Version", "Time Since Last Reboot")},
        "wan": {k: bb.get(k) for k in ("Broadband Connection", "Broadband IPv4 Address", "Gateway IPv4 Address",
                                        "Primary DNS", "Secondary DNS", "Global Unicast IPv6 Address", "Current Speed (Mbps)")},
        "lan": {k: lan.get(k) for k in ("Device IPv4 Address", "DHCPv4 Netmask", "DHCPv4 Start Address", "DHCPv4 End Address",
                                         "DHCP Leases Allocated", "IP Passthrough Status", "Cascaded Router Status",
                                         "IPv6 Addressing Subnet (including length)")},
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def devices() -> list[dict]:
    """devices.ha is one table per device with rows 'MAC Address', 'IPv4 Address / Name',
    'Last Activity', 'Status', 'Allocation', 'Connection Type', ... Split on the MAC row.
    Its 'Allocation' is the lease kind as the gateway's DHCP server sees it: 'dhcp' covers
    fixed allocations too (a reservation is still a DHCP lease); 'static' means the device
    set its own address. For fixed-vs-dynamic use `static --list` (ipalloc.ha, needs the
    access code)."""
    page = get("devices.ha")
    out: list[dict] = []
    cur: dict | None = None
    for r in rows(page):
        key = r[0]
        val = " ".join(r[1:]) if len(r) > 1 else ""
        if key == "MAC Address" and re.match(r"^[0-9a-f:]{17}$", val):
            cur = {"mac": val, "ip": "", "name": "", "status": "", "allocation": "", "link": "", "last_seen": "", "ipv6": []}
            out.append(cur)
            continue
        if cur is None:
            continue
        if key == "IPv4 Address / Name":
            m = re.match(r"^(\d+\.\d+\.\d+\.\d+)\s*/\s*(.*)$", val)
            if m:
                cur["ip"], cur["name"] = m.group(1), m.group(2).strip()
            else:
                cur["name"] = val
        elif key == "Name" and not cur["name"]:
            cur["name"] = val
        elif key == "Last Activity":
            cur["last_seen"] = val
        elif key == "Status":
            cur["status"] = val
        elif key == "Allocation":
            cur["allocation"] = val
        elif key == "Connection Type":
            cur["link"] = re.sub(r"\s*(Type: Home|Name: \S+)\s*", " ", val).strip()
        elif key == "IPv6 Address" and val and not val.startswith("fe80"):
            cur["ipv6"].append(val.split()[0])
    return out


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(s: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=2))
    tmp.replace(STATE)


def diff() -> int:
    now = {d["mac"]: d for d in devices()}
    st = load_state()
    prev = st.get("devices", {})
    changes = []
    for mac, d in now.items():
        p = prev.get(mac)
        if p is None:
            changes.append(f"NEW      {mac} {d['ip'] or '-':15} {d['name'] or '(no name)'}  via {d['link']}")
        else:
            if d["ip"] and p.get("ip") and d["ip"] != p["ip"]:
                changes.append(f"IP MOVED {mac} {p['ip']} -> {d['ip']}  {d['name']}")
            if d["status"] != p.get("status"):
                changes.append(f"{'ONLINE  ' if d['status'] == 'on' else 'OFFLINE '} {mac} {d['ip'] or '-':15} {d['name']}")
    for mac, p in prev.items():
        if mac not in now:
            changes.append(f"GONE     {mac} {p.get('ip') or '-':15} {p.get('name')}  (dropped from the gateway's list)")
    st["devices"] = now
    st["last_pass"] = time.time()
    hist = st.setdefault("history", [])
    if changes:
        hist.append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "changes": changes})
        del hist[:-50]
    save_state(st)
    if not prev:
        print(f"baseline: {len(now)} devices recorded; nothing to compare yet")
        return 0
    if changes:
        print("\n".join(changes))
        return 1
    print(f"steady: {len(now)} devices, no change")
    return 0


def vault(path: Path) -> int:
    devs = sorted(devices(), key=lambda d: tuple(int(x) for x in d["ip"].split(".")) if d["ip"] else (999,))
    text = path.read_text() if path.exists() else ""
    # preserve Owner / Purpose by MAC from the existing table
    keep: dict[str, tuple[str, str]] = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 8 and re.match(r"^`?[0-9a-f:]{17}`?$", cells[1]):
            keep[cells[1].strip("`")] = (cells[6], cells[7])
    hdr = ["| IP | MAC | Name (gateway) | Status | Alloc | Link | Owner | Purpose | Last seen |",
           "|---|---|---|---|---|---|---|---|---|"]
    body = []
    for d in devs:
        owner, purpose = keep.get(d["mac"], ("", ""))
        body.append(f"| {d['ip'] or '-'} | `{d['mac']}` | {d['name'] or '-'} | {d['status']} | {d['allocation']} | "
                    f"{d['link']} | {owner} | {purpose} | {d['last_seen']} |")
    table = "\n".join([MARK_START, f"_Regenerated {time.strftime('%Y-%m-%d %-I:%M %p')} by `harah/network/gateway.py vault`. "
                       f"Edit **Owner** and **Purpose** freely; every other column is overwritten from the gateway._", ""] + hdr + body + [MARK_END])
    if MARK_START in text and MARK_END in text:
        new = text[:text.index(MARK_START)] + table + text[text.index(MARK_END) + len(MARK_END):]
    else:
        new = (text.rstrip() + "\n\n" if text else "") + table + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new)
    print(f"vault: {len(devs)} devices written to {path}")
    return 0


# ── write side (EXPERIMENTAL until first run with a real code) ───────────────

def access_code() -> str:
    try:
        code = CODE_FILE.read_text().strip().splitlines()[0].strip()
    except (OSError, IndexError):
        sys.exit(f"no access code: write the gateway's Device Access Code to {CODE_FILE} (chmod 600). Alex types it; Harah never prints it.")
    return code


def _nonce(page: str) -> str | None:
    m = re.search(r"""<input[^>]*name=["']nonce["'][^>]*value=["']([^"']+)["']""", page, flags=re.I | re.S) \
        or re.search(r"""<input[^>]*value=["']([^"']+)["'][^>]*name=["']nonce["']""", page, flags=re.I | re.S)
    return m.group(1) if m else None


def login() -> bool:
    get("home.ha")          # a cold login.ha renders "Cookies must be enabled"; any prior hit fixes it
    page = get("login.ha")
    nonce = _nonce(page)
    if not nonce:
        if "web server sessions are in use" in page:
            print("login: the gateway has no free web sessions (it caps concurrent logins and each one lives "
                  "until it times out, a few minutes). Wait, then retry; nothing was changed.")
            return False
        print("login.ha has no nonce field; page title:", (re.search(r"<title>(.*?)</title>", page, re.S) or [None, "?"])[1])
        return False
    code = access_code()
    # The gateway's own login.js: hashpassword = hex_md5(password + nonce); the
    # clear password field is blanked before submit.
    hashed = hashlib.md5((code + nonce).encode()).hexdigest()
    get("login.ha", {"nonce": nonce, "password": "", "hashpassword": hashed, "Continue": "Continue"})
    # A good login lands on Status with no "Logout" marker; the proof is that a
    # gated page now renders instead of the login wall.
    probe = get("ipalloc.ha")
    title = (re.search(r"<title>(.*?)</title>", probe, re.S) or [None, "?"])[1].strip()
    ok = title != "Login" and "Access Code Required" not in probe
    print("login:", "ok" if ok else "FAILED (code wrong, or the form differs)")
    if not ok:
        print("  ipalloc title after login:", title)
    return ok


def logout() -> None:
    """There is no logout on the BGW320 (logout.ha is a 400; home.ha carries no
    Logout control; verified 2026-11-02). A web session lives until its idle
    timeout, and the gateway caps concurrent sessions, so a burst of commands
    that each log in can lock everyone out with "all web server sessions are
    in use" (hit 2026-11-02 after ~10 logins in a few minutes). The lockout
    cleared on its own within the hour. Keep logins few: one command, one
    login. Kept as a no-op hook so a future firmware with a logout can use it."""
    return None


def _ipalloc_rows(page: str) -> list[dict]:
    """Rows of ipalloc.ha: ip, name, mac, status, allocation ("Fixed Allocation" /
    "DHCP Allocation") and the name of the row's Allocate button. The button is
    `Allocate_<mac>` for dynamic hosts but `ConnHost_<x>_<y>` for hosts that are
    already fixed (seen 2026-11-07: the mini at .200 had no Allocate_ button and
    the old check called it "not on the allocation list")."""
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I):
        cells = [strip_tags(c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
        mac = next((c.lower() for c in cells if re.fullmatch(r"[0-9a-fA-F:]{17}", c)), None)
        if not mac:
            continue
        btn = re.search(r'<input[^>]*name="([^"]+)"[^>]*value="Allocate"', tr, re.I) or \
              re.search(r'<input[^>]*value="Allocate"[^>]*name="([^"]+)"', tr, re.I)
        ipname = cells[0] if cells else ""
        m = re.match(r"^(\d+\.\d+\.\d+\.\d+)\s*(?:/\s*(.*))?$", ipname)
        alloc = next((c for c in cells if "Allocation" in c), "")
        out.append({
            "ip": m.group(1) if m else "", "name": (m.group(2) or "").strip() if m else ipname,
            "mac": mac, "status": next((c for c in cells if c in ("on", "off")), ""),
            "allocation": "fixed" if alloc.lower().startswith("fixed") else ("dhcp" if alloc else ""),
            "button": btn.group(1) if btn else "",
        })
    return out


def static_list() -> int:
    if not login():
        return 1
    rws = _ipalloc_rows(get("ipalloc.ha"))
    if not rws:
        print("no allocation rows parsed; check the UI")
        return 1
    for r in sorted(rws, key=lambda r: tuple(int(x) for x in r["ip"].split(".")) if r["ip"] else (999,)):
        print(f"{r['ip'] or '-':15} {r['mac']}  {r['status']:3} {r['allocation']:5}  {r['name']}")
    return 0


def static(mac: str, ip: str | None, clear: bool = False, dry: bool = False) -> int:
    """Fixed DHCP allocation on the BGW320 (Home Network > IP Allocation).
    The gateway's own flow, verified 2026-10-25: POST Allocate_<mac> to open the
    device's editor; it renders a <select name="alloc_<mac>"> whose options are
    "normal" (address from the DHCP pool) and every address IN THE POOL as
    "Private fixed"; POST alloc_<mac>=<choice> with Save. Addresses outside the
    pool are not offered, so a fixed address must be inside .64-.253 here."""
    mac = mac.lower()
    want = "normal" if clear else ip
    if not login():
        return 1
    page = get("ipalloc.ha")
    nonce = _nonce(page)
    row = next((r for r in _ipalloc_rows(page) if r["mac"] == mac), None)
    if not nonce or row is None or not row["button"]:
        known = sorted(r["mac"] for r in _ipalloc_rows(page))
        print(f"{mac} is not on the gateway's allocation list. Known: {known}")
        return 1
    if row["allocation"] == "fixed":
        if not clear and row["ip"] == want:
            print(f"{mac} is already a fixed allocation at {row['ip']}; nothing to do")
            return 0
        print(f"{mac} is currently fixed at {row['ip']}")
    editor = get("ipalloc.ha", {"nonce": nonce, row["button"]: "Allocate"})
    # The editor's select is alloc_<mac> for a dynamic host but alloc_<x>_<y> for a
    # host whose button was ConnHost_<x>_<y> (verified 2026-11-07 against the mini).
    field = mac if row["button"].startswith("Allocate_") else row["button"].replace("ConnHost_", "", 1)
    sel = re.search(r'<select[^>]*name="alloc_' + re.escape(field) + r'"[^>]*>(.*?)</select>', editor, re.S)
    if not sel:
        print("the editor did not render a select for this MAC; not posting. Page text:", strip_tags(editor)[:300])
        return 1
    options = dict(re.findall(r'<option[^>]*value="([^"]+)"[^>]*>(.*?)</option>', sel.group(1), re.S))
    current = next((m for m in re.finditer(r'<option([^>]*)>', sel.group(1)) if "selected" in m.group(1).lower()), None)
    # no "selected" attribute means the browser would show the first option, which is "normal"
    current_val = (re.search(r'value="([^"]+)"', current.group(1)).group(1) if current else next(iter(options), None))
    if want not in options:
        pool = [k for k in options if k != "normal"]
        print(f"{want} is not offered for {mac}. The gateway only allows addresses in its DHCP pool: "
              f"{pool[0] if pool else '?'} .. {pool[-1] if pool else '?'} (or 'normal').")
        return 1
    label = strip_tags(options[want])
    # a fixed host's editor marks nothing selected; its current address is the table row's
    current_label = (f"Private fixed {row['ip']}" if row["allocation"] == "fixed"
                     else (strip_tags(options.get(current_val, current_val)) if current_val else "current unknown"))
    print(f"{mac}: {current_label}  ->  {label}")
    if dry:
        print("dry run: not saving")
        return 0
    nonce2 = _nonce(editor) or nonce
    get("ipalloc.ha", {"nonce": nonce2, f"alloc_{field}": want, "Save": "Save"})
    after = get("ipalloc.ha")
    row = re.search(r'<tr[^>]*>(?:(?!</tr>).)*' + re.escape(mac) + r'(?:(?!</tr>).)*</tr>', after, re.S)
    row_text = strip_tags(row.group(0)) if row else "(row not found)"
    ok = ("Private fixed" in row_text and (clear is False and (want in row_text))) or (clear and "DHCP" in row_text)
    print("gateway now shows:", row_text)
    print("saved" if ok else "WARNING: the row does not show the requested allocation; check the UI")
    return 0 if ok else 1


def _hosted(page: str) -> list[dict]:
    """Rows of the NAT/Gaming "Hosted Applications" table: service, device
    (name the gateway shows), and the name of the row's Delete button so a
    rule can be removed by posting it back."""
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I):
        cells = [strip_tags(c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
        btn = re.search(r'name="(Delete[^"]*)"', tr) or re.search(r'name="(Remove[^"]*)"', tr)
        if cells and btn:
            out.append({"cells": cells, "delete": btn.group(1)})
    return out


def _names_device(cell: str, mac: str, labels: list[str]) -> bool:
    """Does this table cell name the device: its MAC, or one of its labels (name
    or address) as a whole word, so `pi-zero-1` is not found in `pi-zero-10`
    nor `.24` in `.240`. A blank label names nothing."""
    low = cell.lower()
    if mac in low:
        return True
    return any(re.search(r"(?<![\w.-])" + re.escape(l.lower()) + r"(?![\w-])", low) for l in labels if l.strip())


def _device_labels(mac: str, devs: dict[str, str]) -> list[str]:
    """What the Hosted Applications table may call this device. First the label
    from apphosting.ha's own device dropdown; when the MAC is not listed there,
    or is listed with no text, the name and address from devices.ha (open on
    the LAN, no login)."""
    labels = [devs[mac]] if devs.get(mac, "").strip() else []
    if not labels:
        try:
            d = next((d for d in devices() if d["mac"] == mac), None)
        except Exception as e:  # the fallback must not turn a readable answer into a traceback
            print(f"devices.ha did not answer ({type(e).__name__}); matching {mac} by MAC only")
            d = None
        if d:
            labels = [x for x in (d.get("name", ""), d.get("ip", "")) if x.strip()]
    return labels


def pinhole(mac: str | None, service: str | None, remove: bool = False, dry: bool = False, list_only: bool = False) -> int:
    """Firewall pinhole on the BGW320 (Firewall > NAT/Gaming, apphosting.ha).
    The gateway's own flow, verified 2026-11-02: the page carries a <select
    name="service"> of ~150 predefined services (HTTP is 80-80 TCP/UDP, HTTPS
    443-443 TCP/UDP; custom ones are defined on services.ha) and a <select
    name="device"> keyed by MAC; POST service + device with Add. Each row of
    the resulting "Hosted Applications" table (service, ports, device name)
    carries a Remove_<n> button whose name is posted back to remove the rule. Port-80 services trigger a Warning
    interstitial (apphostwarn.ha) that this confirms.

    The table is the truth for what is forwarded, and it is read FIRST: a
    service in use is dropped from the service dropdown (seen 2026-12-29: SMTP
    was forwarded and `--remove` answered "not a predefined service"), so a
    removal and "already there" are decided from the rows alone. The two
    dropdowns gate only a real Add. The device dropdown does keep a device that
    has rules (checked the same day), so its label is what the row is matched
    on; devices.ha is the fallback if a firmware ever drops it."""
    if not login():
        return 1
    page = get("apphosting.ha")
    if list_only:
        rows = _hosted(page)
        if not rows:
            print("no hosted applications (nothing is forwarded)")
        for r in rows:
            print("  " + " | ".join(r["cells"]) + f"   [{r['delete']}]")
        return 0
    mac = mac.lower()
    nonce = _nonce(page)
    svc_sel = re.search(r'<select[^>]*name="service"[^>]*>(.*?)</select>', page, re.S)
    dev_sel = re.search(r'<select[^>]*name="device"[^>]*>(.*?)</select>', page, re.S)
    before = _hosted(page)
    # An Add needs the whole form. A removal needs the nonce and the table; the
    # form or a row proves this is the NAT/Gaming page and not some other one.
    if not nonce or not ((svc_sel and dev_sel) or (remove and (svc_sel or dev_sel or before))):
        print("apphosting.ha did not render the service/device form; not posting. Title:",
              (re.search(r"<title>(.*?)</title>", page, re.S) or [None, "?"])[1])
        return 1
    opts = r'<option[^>]*value="([^"]+)"[^>]*>(.*?)</option>'
    services = dict(re.findall(opts, svc_sel.group(1), re.S)) if svc_sel else {}
    devs = {k.lower(): strip_tags(v) for k, v in re.findall(opts, dev_sel.group(1), re.S)} if dev_sel else {}
    labels = _device_labels(mac, devs)
    who = f"{labels[0]} ({mac})" if labels else mac

    def held(rows: list[dict]) -> list[dict]:
        return [r for r in rows if r["cells"][0] == service]

    def ours(rows: list[dict]) -> list[dict]:
        return [r for r in held(rows) if any(_names_device(c, mac, labels) for c in r["cells"])]

    def show(rows: list[dict]) -> list[str]:
        return [" | ".join(r["cells"]) for r in rows]

    have = ours(before)
    if remove:
        if not have:
            if held(before):
                print(f"{service} is forwarded, but not to {who}: {show(held(before))}; not removing")
            else:
                print(f"no rule {service} -> {who} to remove")
            return 1
        print(f"remove: {service} -> {who}")
        if dry:
            print("dry run: not removing")
            return 0
        get("apphosting.ha", {"nonce": nonce, have[0]["delete"]: "Delete"})
    else:
        if have:
            print(f"already there: {service} -> {who}")
            return 0
        if service not in services:
            if held(before):
                print(f"{service} is already forwarded to another device: {show(held(before))}; "
                      f"the gateway no longer offers it, remove that rule first.")
                return 1
            near = [k for k in services if service.lower() in k.lower()]
            print(f"{service!r} is not a predefined service on the gateway. Close matches: {near or 'none'}; define it on services.ha first.")
            return 1
        if mac not in devs:
            print(f"{mac} is not in the gateway's device list; known: {sorted(devs)}")
            return 1
        print(f"add: {service} -> {who}")
        if dry:
            print("dry run: not adding")
            return 0
        resp = get("apphosting.ha", {"nonce": nonce, "service": service, "device": mac, "Add": "Add"})
        # Some services (HTTP/80, seen 2026-11-02) come back as a "Warning" page:
        # "may cause AT&T U-verse TV to stop working properly", Confirm/Cancel,
        # posted to apphostwarn.ha with its own nonce. Confirm it; there is no
        # U-verse TV here.
        if "<title>Warning</title>" in resp and 'action="/cgi-bin/apphostwarn.ha"' in resp:
            wn = _nonce(resp)
            print("gateway asked to confirm (U-verse TV warning); confirming")
            get("apphostwarn.ha", {"nonce": wn, "Confirm": "Confirm"})
    after = _hosted(get("apphosting.ha"))
    now = ours(after)
    print("gateway now shows:", show(after) or "no hosted applications")
    ok = (not now) if remove else bool(now)
    print("saved" if ok else "WARNING: the table does not show the change; check the UI")
    return 0 if ok else 1



def _form_state(page: str) -> dict[str, str]:
    """Every control on a gateway settings page with its current value: text inputs
    as rendered, selects as the selected option (first option when none is
    marked), checked radios. Submit buttons are left out so the caller picks one."""
    state: dict[str, str] = {}
    for tag in re.finditer(r'<input[^>]*>', page, re.I):
        t = tag.group(0)
        name = re.search(r'name="([^"]+)"', t)
        typ = (re.search(r'type="([^"]+)"', t) or re.search(r'()', ""))
        typ = typ.group(1).lower() if typ and typ.group(1) else "text"
        if not name or typ in ("submit", "button"):
            continue
        val = re.search(r'value="([^"]*)"', t)
        if typ == "radio":
            if "checked" in t.lower():
                state[name.group(1)] = val.group(1) if val else "on"
        elif typ == "checkbox":
            if "checked" in t.lower():
                state[name.group(1)] = val.group(1) if val else "on"
        else:
            state[name.group(1)] = val.group(1) if val else ""
    for sel in re.finditer(r'<select[^>]*name="([^"]+)"[^>]*>(.*?)</select>', page, re.S | re.I):
        opts = list(re.finditer(r'<option([^>]*)>', sel.group(2), re.I))
        chosen = next((o for o in opts if "selected" in o.group(1).lower()), opts[0] if opts else None)
        if chosen:
            v = re.search(r'value="([^"]*)"', chosen.group(1))
            state[sel.group(1)] = v.group(1) if v else ""
    return state


def _switch_page(page_name: str, field: str, want: str, dry: bool, label: str) -> int:
    """Flip one on/off select on a gateway settings page and Save, keeping every
    other control at its current value (the page posts the whole form). Verified
    shape: dhcpserver.ha and ip6lan.ha both post to themselves with a nonce and a
    Save button (2026-11-12)."""
    if want not in ("on", "off"):
        print(f"usage: {label} on|off [--dry-run]")
        return 2
    if not login():
        return 1
    page = get(page_name)
    state = _form_state(page)
    nonce = _nonce(page)
    if field not in state or not nonce:
        print(f"{page_name} did not render a {field!r} control; not posting. Page text:", strip_tags(page)[:300])
        return 1
    print(f"{label}: {state[field]}  ->  {want}")
    if state[field] == want:
        print("already there; nothing to do")
        return 0
    body = dict(state)
    body[field] = want
    body["nonce"] = nonce
    body["Save"] = "Save"
    if dry:
        shown = {k: v for k, v in body.items() if k != "nonce"}
        print("dry run: would POST to", page_name, json.dumps(shown, indent=2))
        return 0
    get(page_name, body)
    after = _form_state(get(page_name))
    now = after.get(field)
    print(f"gateway now shows {field} = {now}")
    print("saved" if now == want else "WARNING: the page does not show the requested value; check the UI")
    return 0 if now == want else 1


def dhcp_status(as_json: bool) -> int:
    if not login():
        return 1
    st = _form_state(get("dhcpserver.ha"))
    info = {"dhcp": st.get("dhcp"), "lan_ip": st.get("ipaddr"), "mask": st.get("ipmask"),
            "pool_start": st.get("dhcpstart"), "pool_end": st.get("dhcpend"),
            "lease": f"{st.get('dhcpday','?')}d {st.get('dhcphour','?')}h {st.get('dhcpmin','?')}m",
            "public_subnet": st.get("pubsub"), "cascaded_router": st.get("cr")}
    if as_json:
        print(json.dumps(info, indent=2))
    else:
        for k, v in info.items():
            print(f"{k:16} {v}")
    return 0


def ipv6lan_status(as_json: bool) -> int:
    if not login():
        return 1
    st = _form_state(get("ip6lan.ha"))
    info = {"ipv6": st.get("ipv6lan"), "dhcpv6": st.get("dhcpv6"), "dhcpv6_pd": st.get("dhcpv6pd"), "ra_mtu": st.get("MTU6")}
    if as_json:
        print(json.dumps(info, indent=2))
    else:
        for k, v in info.items():
            print(f"{k:16} {v}")
    return 0


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd, args = argv[0], argv[1:]
    if cmd == "status":
        print(json.dumps(status(), indent=2))
        return 0
    if cmd == "devices":
        devs = devices()
        if "--json" in args:
            print(json.dumps(devs, indent=2))
        else:
            for d in sorted(devs, key=lambda d: d["ip"] or "zz"):
                print(f"{d['ip'] or '-':15} {d['mac']}  {d['status']:3} {d['allocation']:6} {d['link']:22} {d['name']}")
        return 0
    if cmd == "diff":
        return diff()
    if cmd == "vault":
        p = Path(args[args.index("--vault") + 1]) if "--vault" in args else DEFAULT_VAULT
        return vault(p)
    if cmd == "login":
        return 0 if login() else 1
    if cmd == "static":
        dry = "--dry-run" in args
        args = [a for a in args if a != "--dry-run"]
        if args == ["--list"]:
            return static_list()
        if args and args[0] == "--clear" and len(args) == 2:
            return static(args[1], None, clear=True, dry=dry)
        if len(args) != 2:
            print("usage: gateway.py static --list | static <mac> <ip> [--dry-run] | static --clear <mac> [--dry-run]")
            return 2
        return static(args[0], args[1], dry=dry)
    if cmd == "pinhole":
        dry = "--dry-run" in args
        args = [a for a in args if a != "--dry-run"]
        if args == ["--list"]:
            return pinhole(None, None, list_only=True)
        if args and args[0] == "--remove" and len(args) == 3:
            return pinhole(args[1], args[2], remove=True, dry=dry)
        if len(args) != 2:
            print("usage: gateway.py pinhole --list | pinhole <mac> <service> [--dry-run] | pinhole --remove <mac> <service> [--dry-run]")
            return 2
        return pinhole(args[0], args[1], dry=dry)
    if cmd == "dhcp":
        dry = "--dry-run" in args
        args = [a for a in args if a != "--dry-run"]
        if not args or args == ["--json"]:
            return dhcp_status("--json" in args)
        return _switch_page("dhcpserver.ha", "dhcp", args[0], dry, "gateway DHCP server")
    if cmd == "ipv6lan":
        dry = "--dry-run" in args
        args = [a for a in args if a != "--dry-run"]
        if not args or args == ["--json"]:
            return ipv6lan_status("--json" in args)
        if len(args) != 2 or args[0] not in ("ipv6", "dhcpv6"):
            print("usage: gateway.py ipv6lan [--json] | ipv6lan ipv6|dhcpv6 on|off [--dry-run]")
            return 2
        return _switch_page("ip6lan.ha", "ipv6lan" if args[0] == "ipv6" else "dhcpv6", args[1], dry, f"LAN {args[0]}")
    print(f"unknown command {cmd!r}")
    return 2


if __name__ == "__main__":
    try:
        rc = main(sys.argv[1:])
    finally:
        if len(sys.argv) > 1 and sys.argv[1] in ("login", "static", "pinhole", "dhcp", "ipv6lan"):
            logout()
    sys.exit(rc)

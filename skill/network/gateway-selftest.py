#!/usr/bin/env python3
"""Guard the pinhole rule: a rule that exists must be removable.

The BGW320 drops a service from apphosting.ha's <select name="service"> the
moment a device hosts it. `pinhole()` used to check that dropdown before it
looked at the "Hosted Applications" table, so `pinhole --remove <mac> SMTP`
answered "'SMTP' is not a predefined service on the gateway" for a rule that
was sitting in the table (found 2026-12-29 against the real gateway; the rule
came out by posting the row's Delete button by hand). The same early check
turned a repeat `add` into that error instead of "already there".

The rule this file enforces: the table is the truth for what is forwarded.
Removal and "already there" are decided from its rows; the dropdowns only
gate a real Add.

`pinhole` is IMPORTED from gateway.py, never re-typed here (the
dispatch-selftest.py discipline). Nothing here touches a gateway: `get`,
`login` and `devices` are replaced by a fake that serves synthetic pages and
records every POST, and GATEWAY points at a name that cannot resolve.

    python3 skill/network/gateway-selftest.py    # exit 0 = the rule holds
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import sys
from pathlib import Path

os.environ["GATEWAY"] = "https://gateway.invalid"

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("harah_gateway", HERE / "gateway.py")
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)

MINI = ("02:00:00:00:00:01", "lab-mini", "192.168.1.200")
BOOK = ("02:00:00:00:00:02", "lab-book", "192.168.1.201")
PI1 = ("02:00:00:00:00:03", "pi-zero-1", "192.168.1.220")
PI10 = ("02:00:00:00:00:04", "pi-zero-10", "192.168.1.230")
BLANK = ("02:00:00:00:00:05", "", "192.168.1.240")     # the gateway never learned a name
ALL = [MINI, BOOK, PI1, PI10, BLANK]
CATALOG = {"HTTP": "80", "HTTPS": "443", "SMTP": "25", "FTP": "21"}


class FakeGateway:
    """apphosting.ha as the BGW320 serves it: a service select WITHOUT the
    services in use, a device select keyed by MAC, and one table row per rule
    (service, ports, device name) with its own Remove_<n> button, the layout of
    the real page on 2026-12-29."""

    def __init__(self, hosted: list[tuple[str, tuple]], listed=ALL, known=ALL):
        self.hosted = [(svc, dev[1] or dev[2], f"Remove_{i + 1}") for i, (svc, dev) in enumerate(hosted)]
        self.listed = list(listed)      # devices in the <select name="device">
        self.known = list(known)        # devices on devices.ha
        self.posts: list[tuple[str, dict]] = []
        self.gets = 0

    def page(self) -> str:
        used = {svc for svc, _, _ in self.hosted}
        svc_opts = "".join(f'<option value="{s}">{s}</option>' for s in CATALOG if s not in used)
        dev_opts = "".join(f'<option value="{m}">{n or ip}</option>' for m, n, ip in self.listed)
        trs = "".join(
            f'<tr><td>{svc}</td><td>TCP/UDP: {CATALOG[svc]}</td><td>{dev}</td>'
            f'<td><input type="submit" name="{btn}" value="Delete"></td></tr>'
            for svc, dev, btn in self.hosted)
        return (
            "<html><head><title>NAT/Gaming</title></head><body>"
            '<form action="/cgi-bin/apphosting.ha" method="post">'
            '<input type="hidden" name="nonce" value="n0nce">'
            f'<select name="service">{svc_opts}</select><select name="device">{dev_opts}</select>'
            '<input type="submit" name="Add" value="Add">'
            "<table><tr><th>Service</th><th>Ports</th><th>Device</th><th></th></tr>"
            f"{trs}</table></form></body></html>")

    def get(self, path: str, data: dict | None = None) -> str:
        assert path == "apphosting.ha", f"unexpected page {path}"
        if data is None:
            self.gets += 1
            return self.page()
        self.posts.append((path, dict(data)))
        assert data.get("nonce") == "n0nce", "posted without the page nonce"
        for key in data:
            if key.startswith("Remove_"):
                self.hosted = [h for h in self.hosted if h[2] != key]
        if "Add" in data:
            dev = next(d for d in self.listed if d[0] == data["device"])
            self.hosted.append((data["service"], dev[1] or dev[2], f"Remove_{len(self.hosted) + 10}"))
        return self.page()

    def devices(self) -> list[dict]:
        return [{"mac": m, "name": n, "ip": ip} for m, n, ip in self.known]


def run(fake: FakeGateway, mac: str, service: str, **kw) -> tuple[int, str]:
    gw.get, gw.login, gw.devices = fake.get, (lambda: True), fake.devices
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = gw.pinhole(mac, service, **kw)
    return rc, out.getvalue()


def services_left(fake: FakeGateway) -> list[str]:
    return sorted(svc for svc, _, _ in fake.hosted)


BASE = [("HTTPS", MINI), ("HTTP", MINI), ("SMTP", BOOK)]
failures: list[str] = []
print("gateway self-test: a rule that exists must be removable\n")


def case(label: str, fake: FakeGateway, mac: str, service: str, kw: dict, *,
         rc: int, posts: list[dict], left: list[str], says: str = "", never: str = "") -> None:
    got_rc, out = run(fake, mac, service, **kw)
    sent = [{k: v for k, v in d.items() if k != "nonce"} for _, d in fake.posts]
    bad = []
    if got_rc != rc:
        bad.append(f"rc={got_rc} want {rc}")
    if sent != posts:
        bad.append(f"posted {sent} want {posts}")
    if services_left(fake) != sorted(left):
        bad.append(f"table now {services_left(fake)} want {sorted(left)}")
    if says and says not in out:
        bad.append(f"did not say {says!r}")
    if never and never in out:
        bad.append(f"said {never!r}")
    print(f"  {'ok ' if not bad else '✗  '}{label}")
    print(f"       -> rc={got_rc} posts={sent} said={out.strip().splitlines()[0][:90] if out.strip() else ''!r}")
    if bad:
        failures.append(f"{label}: " + "; ".join(bad))


# The bug itself: SMTP is in the table, so the gateway left it out of the dropdown.
case("remove a service that is in use (gone from the dropdown)",
     FakeGateway(BASE), BOOK[0], "SMTP", {"remove": True},
     rc=0, posts=[{"Remove_3": "Delete"}], left=["HTTP", "HTTPS"],
     says="saved", never="not a predefined service")

case("remove --dry-run names the rule and posts nothing",
     FakeGateway(BASE), BOOK[0], "SMTP", {"remove": True, "dry": True},
     rc=0, posts=[], left=["HTTP", "HTTPS", "SMTP"], says="dry run: not removing")

case("remove picks the row of that service, not another rule of the same device",
     FakeGateway(BASE), MINI[0], "HTTP", {"remove": True},
     rc=0, posts=[{"Remove_2": "Delete"}], left=["HTTPS", "SMTP"])

case("remove accepts the MAC in any case",
     FakeGateway(BASE), BOOK[0].upper(), "SMTP", {"remove": True},
     rc=0, posts=[{"Remove_3": "Delete"}], left=["HTTP", "HTTPS"])

case("remove when the device is missing from the device dropdown: devices() names it",
     FakeGateway(BASE, listed=[MINI, PI1]), BOOK[0], "SMTP", {"remove": True},
     rc=0, posts=[{"Remove_3": "Delete"}], left=["HTTP", "HTTPS"])

case("remove when the gateway has no name for the device: its address identifies the row",
     FakeGateway([("HTTPS", MINI), ("FTP", BLANK)]), BLANK[0], "FTP", {"remove": True},
     rc=0, posts=[{"Remove_2": "Delete"}], left=["HTTPS"])

case("remove refuses a rule that belongs to another device",
     FakeGateway(BASE), BOOK[0], "HTTPS", {"remove": True},
     rc=1, posts=[], left=["HTTP", "HTTPS", "SMTP"], says="lab-mini")

case("a nameless device never matches someone else's row",
     FakeGateway(BASE, listed=[MINI, BOOK], known=[MINI, BOOK, ("02:00:00:00:00:05", "", "")]),
     BLANK[0], "HTTPS", {"remove": True},
     rc=1, posts=[], left=["HTTP", "HTTPS", "SMTP"])

case("a name that is a prefix of the row's device does not match (pi-zero-1 vs pi-zero-10)",
     FakeGateway([("FTP", PI10)]), PI1[0], "FTP", {"remove": True},
     rc=1, posts=[], left=["FTP"])

case("an address that is a prefix of the row's address does not match (.24 vs .240)",
     FakeGateway([("FTP", BLANK)], known=ALL + [("02:00:00:00:00:06", "", "192.168.1.24")]),
     "02:00:00:00:00:06", "FTP", {"remove": True},
     rc=1, posts=[], left=["FTP"])

case("remove a rule that is not there",
     FakeGateway([("HTTPS", MINI)]), BOOK[0], "SMTP", {"remove": True},
     rc=1, posts=[], left=["HTTPS"], says="no rule SMTP", never="not a predefined service")

case("add a service the device already hosts: already there, nothing posted",
     FakeGateway(BASE), BOOK[0], "SMTP", {},
     rc=0, posts=[], left=["HTTP", "HTTPS", "SMTP"],
     says="already there", never="not a predefined service")

case("add a service another device hosts: says who holds it",
     FakeGateway(BASE), BOOK[0], "HTTPS", {},
     rc=1, posts=[], left=["HTTP", "HTTPS", "SMTP"], says="lab-mini", never="define it on services.ha")

case("add a free service still posts service + device + Add",
     FakeGateway([("HTTPS", MINI)]), BOOK[0], "SMTP", {},
     rc=0, posts=[{"service": "SMTP", "device": BOOK[0], "Add": "Add"}], left=["HTTPS", "SMTP"], says="saved")

case("add --dry-run posts nothing",
     FakeGateway([("HTTPS", MINI)]), BOOK[0], "SMTP", {"dry": True},
     rc=0, posts=[], left=["HTTPS"], says="dry run: not adding")

case("add a service the gateway does not define: still refused",
     FakeGateway([("HTTPS", MINI)]), BOOK[0], "GOPHER", {},
     rc=1, posts=[], left=["HTTPS"], says="not a predefined service")

case("add for a device the gateway does not list: still refused",
     FakeGateway([("HTTPS", MINI)], listed=[MINI]), BOOK[0], "SMTP", {},
     rc=1, posts=[], left=["HTTPS"], says="not in the gateway's device list")

print()
if failures:
    print(f"FAILED {len(failures)}:")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("all cases hold")

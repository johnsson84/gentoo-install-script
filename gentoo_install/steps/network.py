"""Handbook chapter: Configure the network (Round 3, verification only).

This step is **check-only**. It verifies that the live image's automatic
network configuration (DHCP via NetworkManager) already worked: an IPv4
address on a non-loopback interface, a default route, and reachability of
``1.1.1.1`` (which gates the step) plus ``gentoo.org`` (DNS, warning only).

It never configures anything: no ``dhcpcd``/``nmcli``/``nmtui`` invocation
and no edits to ``/etc`` or any system file. On failure the user fixes the
problem manually in the shell (check the cable, ``nmtui``) and retries.

Ethernet is assumed; Wi-Fi handling is deferred (see SPEC.md).

The ``ip`` checks need their output text to parse, so they go through
:func:`gentoo_install.runner.capture_command` (TUI suspended via
``ctx.suspended``); the pings stream to the real terminal via
:func:`gentoo_install.runner.run_command`. In ``--dry-run`` mode both
helpers print instead of executing and the step reports success without
claiming the network was verified.
"""

from __future__ import annotations

import ipaddress

from .. import runner
from ..runner import RunResult
from ..wizard import Step, StepContext

IP_ADDR_CMD: tuple[str, ...] = ("ip", "-brief", "addr")
IP_ROUTE_CMD: tuple[str, ...] = ("ip", "route")
PING_IP_CMD: tuple[str, ...] = ("ping", "-c", "3", "-W", "3", "1.1.1.1")
PING_DNS_CMD: tuple[str, ...] = ("ping", "-c", "3", "-W", "3", "gentoo.org")

FAILURE_HINT = (
    "Fix manually in the shell (check the cable, run nmtui), then retry."
)

_LOOPBACK_NETWORK = ipaddress.ip_network("127.0.0.0/8")


def _is_ipv4(text: str) -> bool:
    try:
        ipaddress.IPv4Address(text)
    except ValueError:
        return False
    return True


def parse_ipv4_addresses(text: str) -> dict[str, list[str]]:
    """Parse ``ip addr`` output into ``{interface: [ipv4, ...]}``.

    Handles both formats. ``ip -brief addr`` has one line per interface
    -- the interface, flags, then addresses as ``addr/prefix`` (e.g.
    ``enp0s3 UP 192.168.1.42/24 fe80::1/64``) -- so every token after
    the interface name that is a valid IPv4 address (prefix stripped)
    is collected; IPv6 addresses are ignored. Full ``ip addr`` output
    instead has a header line per interface (``2: enp0s3: <...>``) and
    indented ``inet addr/prefix ...`` lines; only the single token
    immediately after ``inet`` is collected, so trailing fields such as
    ``brd 192.168.1.255`` are not mistaken for an address. ``inet6``
    lines are ignored. Loopback addresses are kept here (the ``lo``
    interface and 127.0.0.0/8 are filtered by
    :func:`non_loopback_addresses`). Interface and address order follow
    the input; lines without a valid IPv4 address contribute nothing.
    """
    parsed: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        tokens = line.split()
        if not tokens:
            continue
        if not line[0].isspace():
            # Top-level line: either a full-output header
            # (``2: enp0s3: <...>``) or a brief-output interface line.
            if len(tokens) >= 2 and tokens[0].endswith(":") and \
                    tokens[0][:-1].isdigit():
                current = tokens[1].rstrip(":")
                continue
            current = tokens[0]
            for token in tokens[1:]:
                address = token.split("/", 1)[0]
                if _is_ipv4(address):
                    parsed.setdefault(current, []).append(address)
        elif len(tokens) >= 2 and tokens[0] == "inet" and current:
            address = tokens[1].split("/", 1)[0]
            if _is_ipv4(address):
                parsed.setdefault(current, []).append(address)
    return parsed


def non_loopback_addresses(
    parsed: dict[str, list[str]],
) -> dict[str, list[str]]:
    """Drop loopback entries from ``parse_ipv4_addresses`` output.

    Excludes the ``lo`` interface and any address in 127.0.0.0/8 (in case
    one appears on a non-``lo`` interface).
    """
    result: dict[str, list[str]] = {}
    for interface, addresses in parsed.items():
        if interface == "lo":
            continue
        kept = [addr for addr in addresses
                if ipaddress.IPv4Address(addr) not in _LOOPBACK_NETWORK]
        if kept:
            result[interface] = kept
    return result


def parse_default_route(text: str) -> tuple[str | None, str | None] | None:
    """Parse ``ip route`` output for a default route.

    Returns ``(gateway, interface)`` for the first ``default`` line, or
    ``None`` when there is none. ``gateway`` is ``None`` for a default
    route without ``via`` (e.g. point-to-point); ``interface`` is
    ``None`` only if no ``dev`` token is present.
    """
    for line in text.splitlines():
        tokens = line.split()
        if not tokens or tokens[0] != "default":
            continue
        gateway: str | None = None
        interface: str | None = None
        for i, token in enumerate(tokens[:-1]):
            if token == "via" and gateway is None:
                candidate = tokens[i + 1]
                if _is_ipv4(candidate):
                    gateway = candidate
            elif token == "dev" and interface is None:
                interface = tokens[i + 1]
        return gateway, interface
    return None


class NetworkStep(Step):
    id = "network"
    title = "Configure the network"
    description = (
        "Check-only: verifies an ethernet connection was configured "
        "automatically (IPv4 address, default route, ping 1.1.1.1; DNS "
        "via gentoo.org is a warning only). It never starts, restarts or "
        "configures anything -- on failure, fix it manually in the shell "
        "(check the cable, run nmtui), then retry."
    )

    def run(self, ctx: StepContext) -> RunResult:
        dry_run = ctx.dry_run
        # One log per step run: the wizard opens it (or
        # ``ensure_step_log`` opens one for direct invocations); every
        # check and the summary below append to this same file.
        log_path = runner.ensure_step_log(ctx, self.id)

        # 1. IPv4 address on a non-loopback interface?
        addr_capture = runner.capture_command(
            IP_ADDR_CMD, log_path=log_path, dry_run=dry_run,
            suspend=ctx.suspended)
        addresses = ({} if dry_run
                     else non_loopback_addresses(
                         parse_ipv4_addresses(addr_capture.stdout)))
        if not dry_run:
            if addr_capture.returncode != 0:
                return self._finish(
                    ctx, addr_capture, addr_capture.returncode, [
                        "FAIL: 'ip -brief addr' exited with "
                        f"{addr_capture.returncode}; could not read "
                        "interface addresses.",
                        FAILURE_HINT,
                    ])
            if not addresses:
                return self._finish(ctx, addr_capture, 1, [
                    "FAIL: no IPv4 address on any non-loopback interface "
                    "(only loopback addresses were found, or none at all). "
                    "The DHCP lease may not have been obtained yet.",
                    FAILURE_HINT,
                ])

        # 2. Default route?
        route_capture = runner.capture_command(
            IP_ROUTE_CMD, log_path=log_path, dry_run=dry_run,
            suspend=ctx.suspended)
        default = None if dry_run else parse_default_route(route_capture.stdout)
        if not dry_run:
            if route_capture.returncode != 0:
                return self._finish(
                    ctx, route_capture, route_capture.returncode, [
                        "FAIL: 'ip route' exited with "
                        f"{route_capture.returncode}; could not read routes.",
                        FAILURE_HINT,
                    ])
            if default is None:
                return self._finish(ctx, route_capture, 1, [
                    "FAIL: no default route found (an IPv4 address was "
                    "present but no 'default' entry in the routing table).",
                    FAILURE_HINT,
                ])

        # 3. Internet reachable by IP? (gates the step)
        ping_result = runner.run_command(
            PING_IP_CMD, log_path=log_path, dry_run=dry_run,
            suspend=ctx.suspended)
        if not dry_run and ping_result.returncode != 0:
            return self._finish(ctx, ping_result, ping_result.returncode, [
                f"FAIL: ping 1.1.1.1 exited with "
                f"{ping_result.returncode}; the internet is not "
                "reachable by IP.",
                FAILURE_HINT,
            ])

        # 4. DNS check (warning only -- never blocks).
        dns_result = runner.run_command(
            PING_DNS_CMD, log_path=log_path, dry_run=dry_run,
            suspend=ctx.suspended)
        summary: list[str] = []
        if dry_run:
            summary.append(
                "[dry-run] network checks were printed, not executed; "
                "the network was not verified.")
        else:
            gateway, route_iface = default if default is not None else (None, None)
            # Prefer the interface carrying the default route (it is the
            # one actually used); only fall back to the first
            # non-loopback interface if the route interface has no
            # address in ``addresses``.
            if route_iface is not None and addresses.get(route_iface):
                interface = route_iface
                address = addresses[route_iface][0]
            else:
                interface, interface_addresses = next(iter(addresses.items()))
                address = interface_addresses[0]
            summary.append(
                f"Network OK: interface {interface}, IPv4 {address}, "
                f"default route via {gateway or '(none)'} "
                f"on {route_iface or interface}.")
            if dns_result.returncode == 0:
                summary.append(
                    "DNS OK: ping gentoo.org succeeded.")
            else:
                summary.append(
                    f"WARNING: DNS check failed: ping gentoo.org exited "
                    f"with {dns_result.returncode}. IP connectivity works, "
                    "but DNS resolution may be broken -- not blocking; "
                    "investigate manually if name lookups fail.")
        return self._finish(ctx, dns_result, 0, summary)

    def _finish(self, ctx: StepContext, last, returncode: int,
                summary: list[str]) -> RunResult:
        """Append ``summary`` to the last command's log and return the result.

        The summary (interface/IP/gateway, diagnostics, DNS warning) is
        both appended to the log file and carried on the returned
        :class:`RunResult` as ``summary``, so the result screen shows it
        without the user having to open the log.
        """
        if last.log_path is not None:
            try:
                with last.log_path.open("a", encoding="utf-8",
                                        errors="replace") as log:
                    log.write("\n# network step summary\n")
                    for line in summary:
                        log.write(line + "\n")
            except OSError:
                pass  # Log is best-effort; the exit code still reports.
        return RunResult(command=list(last.command), returncode=returncode,
                         log_path=last.log_path, dry_run=ctx.dry_run,
                         summary="\n".join(summary) if summary else None)


__all__ = [
    "FAILURE_HINT",
    "IP_ADDR_CMD",
    "IP_ROUTE_CMD",
    "NetworkStep",
    "PING_DNS_CMD",
    "PING_IP_CMD",
    "non_loopback_addresses",
    "parse_default_route",
    "parse_ipv4_addresses",
]

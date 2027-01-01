import contextlib
import io
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gentoo_install import runner  # noqa: E402
from gentoo_install.runner import CaptureResult, RunResult  # noqa: E402
from gentoo_install.steps.network import (  # noqa: E402
    IP_ADDR_CMD, IP_ROUTE_CMD, PING_DNS_CMD, PING_IP_CMD,
    NetworkStep, non_loopback_addresses, parse_default_route,
    parse_ipv4_addresses,
)
from gentoo_install.wizard import StepContext  # noqa: E402

ADDR_OK = (
    "lo               UP             127.0.0.1/8 ::1/128\n"
    "enp0s3           UP             192.168.1.42/24 fe80::1/64\n"
    "wlp3s0           DOWN\n"
)
ADDR_LOOPBACK_ONLY = (
    "lo               UP             127.0.0.1/8 ::1/128\n"
    "enp0s3           DOWN           fe80::1/64\n"
)
ADDR_NONE = "lo               UP             ::1/128\n"
ROUTE_OK = (
    "default via 192.168.1.1 dev enp0s3 proto dhcp metric 100\n"
    "192.168.1.0/24 dev enp0s3 proto dhcp scope link src 192.168.1.42\n"
)
ROUTE_NO_DEFAULT = (
    "192.168.1.0/24 dev enp0s3 proto dhcp scope link src 192.168.1.42\n"
)
# wlan0 comes first in dict order, but the default route is via enp0s3.
ADDR_WLAN_FIRST = (
    "lo               UP             127.0.0.1/8 ::1/128\n"
    "wlan0            UP             10.0.0.5/24 fe80::2/64\n"
    "enp0s3           UP             192.168.1.42/24 fe80::1/64\n"
)
ADDR_FULL_IP_ADDR = (
    "1: lo: <LOOPBACK,UP,LOWER_UP> mtu 65536 qdisc noqueue state UNKNOWN "
    "group default qlen 1000\n"
    "    link/loopback 00:00:00:00:00:00 brd 00:00:00:00:00:00 promiscuity 0\n"
    "    inet 127.0.0.1/8 scope host lo\n"
    "       valid_lft forever preferred_lft forever\n"
    "    inet6 ::1/128 scope host\n"
    "       valid_lft forever preferred_lft forever\n"
    "2: enp0s3: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc fq_codel "
    "state UP group default qlen 1000\n"
    "    link/ether 52:54:00:12:34:56 brd ff:ff:ff:ff:ff:ff promiscuity 0\n"
    "    inet 192.168.1.42/24 brd 192.168.1.255 scope global dynamic "
    "noprefixroute enp0s3\n"
    "       valid_lft 86399sec preferred_lft 86399sec\n"
    "    inet6 fe80::1/64 scope link\n"
    "       valid_lft forever preferred_lft forever\n"
)


def make_ctx(tmp, *, dry_run=False):
    return StepContext(dry_run=dry_run, log_dir=Path(tmp),
                       suspended=contextlib.nullcontext)


class FakeCompleted:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


class TestCaptureCommand(unittest.TestCase):
    def test_captures_stdout_stderr_and_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(
                    runner.subprocess, "run",
                    return_value=FakeCompleted("out\n", "err\n", 3)) as run, \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            result = runner.capture_command(["ip", "-brief", "addr"],
                                            log_path=Path(tmp) / "step.log")
            self.assertTrue(buf.getvalue().startswith(">>> ip -brief addr\n"))
            self.assertEqual(result.stdout, "out\n")
            self.assertEqual(result.stderr, "err\n")
            self.assertEqual(result.returncode, 3)
            self.assertEqual(result.command, ["ip", "-brief", "addr"])
            self.assertFalse(result.dry_run)
            run.assert_called_once_with(["ip", "-brief", "addr"],
                                        capture_output=True, text=True)
            log_text = result.log_path.read_text(encoding="utf-8")
            self.assertIn("out", log_text)
            self.assertIn("err", log_text)

    def test_dry_run_executes_nothing_and_prints(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "run") as run, \
                unittest.mock.patch.object(runner.subprocess, "Popen") as popen:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                result = runner.capture_command(["ip", "route"],
                                                log_path=Path(tmp) / "step.log", dry_run=True)
            run.assert_not_called()
            popen.assert_not_called()
            self.assertEqual((result.returncode, result.stdout, result.stderr),
                             (0, "", ""))
            self.assertTrue(result.dry_run)
            self.assertNotIn(">>>", buf.getvalue())
            self.assertIn("[dry-run] would run: ip route", buf.getvalue())

    def test_missing_executable_returns_127(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(
                    runner.subprocess, "run",
                    side_effect=FileNotFoundError(2, "missing", "ip")):
            result = runner.capture_command(["ip"], log_path=Path(tmp) / "step.log")
            self.assertEqual(result.returncode, 127)
            self.assertEqual(result.stdout, "")
            self.assertTrue(result.log_path.exists())

    def test_suspend_wraps_capture(self):
        events = []

        @contextlib.contextmanager
        def suspend():
            events.append("enter")
            yield
            events.append("exit")

        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(
                    runner.subprocess, "run",
                    return_value=FakeCompleted("", "", 0)):
            runner.capture_command(["ip"], log_path=Path(tmp) / "step.log", suspend=suspend)
        self.assertEqual(events, ["enter", "exit"])

    def test_empty_argv_rejected(self):
        with self.assertRaises(ValueError):
            runner.capture_command([], log_path=Path(tempfile.mkdtemp()) / "step.log")


class TestParseIpv4Addresses(unittest.TestCase):
    def test_parses_ipv4_per_interface_and_ignores_ipv6(self):
        self.assertEqual(parse_ipv4_addresses(ADDR_OK),
                         {"lo": ["127.0.0.1"], "enp0s3": ["192.168.1.42"]})

    def test_no_address_fixture(self):
        self.assertEqual(parse_ipv4_addresses(ADDR_NONE), {})
        self.assertEqual(parse_ipv4_addresses(""), {})

    def test_multiple_addresses_and_bad_tokens(self):
        text = ("eth0 UP 10.0.0.2/24 10.0.0.3/24\n"
                "eth1 UP not-an-ip/24\n")
        self.assertEqual(parse_ipv4_addresses(text),
                         {"eth0": ["10.0.0.2", "10.0.0.3"]})

    def test_full_ip_addr_output_uses_header_and_inet_lines_only(self):
        # Full (non -brief) output: interface from the header line,
        # address only from the token after 'inet' -- the broadcast
        # address (192.168.1.255) and inet6 lines must not leak in,
        # and there must be no spurious 'inet' key.
        self.assertEqual(parse_ipv4_addresses(ADDR_FULL_IP_ADDR),
                         {"lo": ["127.0.0.1"], "enp0s3": ["192.168.1.42"]})


class TestNonLoopbackAddresses(unittest.TestCase):
    def test_filters_lo_and_127_range(self):
        parsed = {"lo": ["127.0.0.1"], "eth0": ["127.0.0.2", "192.168.0.5"]}
        self.assertEqual(non_loopback_addresses(parsed),
                         {"eth0": ["192.168.0.5"]})

    def test_loopback_only_becomes_empty(self):
        self.assertEqual(non_loopback_addresses(parse_ipv4_addresses(
            ADDR_LOOPBACK_ONLY)), {})


class TestParseDefaultRoute(unittest.TestCase):
    def test_default_route_gateway_and_interface(self):
        self.assertEqual(parse_default_route(ROUTE_OK),
                         ("192.168.1.1", "enp0s3"))

    def test_no_default_route(self):
        self.assertIsNone(parse_default_route(ROUTE_NO_DEFAULT))
        self.assertIsNone(parse_default_route(""))

    def test_default_without_via(self):
        self.assertEqual(
            parse_default_route("default dev ppp0 proto static\n"),
            (None, "ppp0"))


class FakeNetworkRunner:
    """Records calls; serves canned capture/ping outcomes by command.

    Every call records the step log path it was given (``log_paths``)
    and hands the very same path back on the result -- mirroring the
    real runner, where one step log file is shared by all commands of
    the step run (there are no per-command log files).
    """

    def __init__(self, *, addr_text=ADDR_OK, addr_rc=0, route_text=ROUTE_OK,
                 route_rc=0, ping_ip_rc=0, ping_dns_rc=0):
        self.calls = []
        self.log_paths = []
        self.addr_text, self.addr_rc = addr_text, addr_rc
        self.route_text, self.route_rc = route_text, route_rc
        self.ping_ip_rc, self.ping_dns_rc = ping_ip_rc, ping_dns_rc

    def capture_command(self, argv, **kwargs):
        self.calls.append(list(argv))
        log_path = Path(kwargs["log_path"])
        self.log_paths.append(log_path)
        if list(argv) == list(IP_ADDR_CMD):
            return CaptureResult(command=list(argv), returncode=self.addr_rc,
                                 stdout=self.addr_text, stderr="",
                                 log_path=log_path,
                                 dry_run=kwargs.get("dry_run", False))
        if list(argv) == list(IP_ROUTE_CMD):
            return CaptureResult(command=list(argv), returncode=self.route_rc,
                                 stdout=self.route_text, stderr="",
                                 log_path=log_path,
                                 dry_run=kwargs.get("dry_run", False))
        raise AssertionError(f"unexpected capture: {argv}")

    def run_command(self, argv, **kwargs):
        self.calls.append(list(argv))
        log_path = Path(kwargs["log_path"])
        self.log_paths.append(log_path)
        if list(argv) == list(PING_IP_CMD):
            rc = self.ping_ip_rc
        elif list(argv) == list(PING_DNS_CMD):
            rc = self.ping_dns_rc
        else:
            raise AssertionError(f"unexpected command: {argv}")
        return RunResult(command=list(argv), returncode=rc,
                         log_path=log_path,
                         dry_run=kwargs.get("dry_run", False))


class TestNetworkStep(unittest.TestCase):
    def _run(self, tmp, fake, *, dry_run=False):
        # The real runner.ensure_step_log (unpatched) opens the single
        # network-<timestamp>.log the whole step run appends to; the
        # fake just records and reuses that path.
        with unittest.mock.patch.object(runner, "capture_command",
                                        fake.capture_command), \
                unittest.mock.patch.object(runner, "run_command",
                                           fake.run_command):
            return NetworkStep().run(make_ctx(tmp, dry_run=dry_run))

    def test_success_reports_interface_ip_and_gateway(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(tmp, FakeNetworkRunner())
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.command, list(PING_DNS_CMD))
            log_text = result.log_path.read_text(encoding="utf-8")
            for expected in ("enp0s3", "192.168.1.42", "192.168.1.1",
                             "DNS OK"):
                self.assertIn(expected, log_text)
            self.assertIsNotNone(result.summary)
            for expected in ("enp0s3", "192.168.1.42", "192.168.1.1",
                             "DNS OK"):
                self.assertIn(expected, result.summary)

    def test_summary_prefers_default_route_interface(self):
        # wlan0 appears first, but the default route is via enp0s3:
        # the summary must name enp0s3 and its address, not wlan0's.
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(tmp, FakeNetworkRunner(addr_text=ADDR_WLAN_FIRST))
            self.assertEqual(result.returncode, 0)
            self.assertIn("interface enp0s3", result.summary)
            self.assertIn("192.168.1.42", result.summary)
            self.assertNotIn("interface wlan0", result.summary)
            self.assertNotIn("10.0.0.5", result.summary)

    def test_summary_falls_back_when_route_interface_has_no_address(self):
        # Default route via enp0s3, but only wlan0 has an address:
        # fall back to the first non-loopback interface.
        addr_only_wlan = (
            "lo               UP             127.0.0.1/8 ::1/128\n"
            "wlan0            UP             10.0.0.5/24 fe80::2/64\n"
            "enp0s3           DOWN           fe80::1/64\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(
                tmp, FakeNetworkRunner(addr_text=addr_only_wlan))
            self.assertEqual(result.returncode, 0)
            self.assertIn("interface wlan0", result.summary)
            self.assertIn("10.0.0.5", result.summary)

    def test_checks_run_in_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeNetworkRunner()
            self._run(tmp, fake)
        self.assertEqual(fake.calls, [list(IP_ADDR_CMD), list(IP_ROUTE_CMD),
                                      list(PING_IP_CMD), list(PING_DNS_CMD)])

    def test_all_calls_share_one_step_log(self):
        # Round 4 task 4: one log per step run -- every check of the
        # network step appends to the same network-<timestamp>.log and
        # no per-command log file is created.
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeNetworkRunner()
            result = self._run(tmp, fake)
            self.assertEqual(len(fake.log_paths), 4)
            self.assertEqual(set(fake.log_paths), {fake.log_paths[0]})
            step_log = fake.log_paths[0]
            self.assertTrue(step_log.name.startswith("network-"))
            self.assertTrue(step_log.is_file())
            self.assertEqual(result.log_path, step_log)
            self.assertEqual([p.name for p in Path(tmp).iterdir()],
                             [step_log.name])
            log_text = step_log.read_text(encoding="utf-8")
            self.assertIn("# network step summary", log_text)

    def test_no_address_fails_before_pinging(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeNetworkRunner(addr_text=ADDR_LOOPBACK_ONLY)
            result = self._run(tmp, fake)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(fake.calls, [list(IP_ADDR_CMD)])
            log_text = result.log_path.read_text(encoding="utf-8")
            self.assertIn("no IPv4 address", log_text)
            self.assertIn("nmtui", log_text)
            self.assertIn("no IPv4 address", result.summary)
            self.assertIn("nmtui", result.summary)

    def test_address_but_no_default_route_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeNetworkRunner(route_text=ROUTE_NO_DEFAULT)
            result = self._run(tmp, fake)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(fake.calls,
                             [list(IP_ADDR_CMD), list(IP_ROUTE_CMD)])
            self.assertIn("no default route",
                          result.log_path.read_text(encoding="utf-8"))

    def test_ip_capture_failure_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeNetworkRunner(addr_rc=127)
            result = self._run(tmp, fake)
            self.assertEqual(result.returncode, 127)
            self.assertEqual(fake.calls, [list(IP_ADDR_CMD)])

    def test_ip_ping_failure_gates_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeNetworkRunner(ping_ip_rc=1)
            result = self._run(tmp, fake)
            self.assertEqual(result.returncode, 1)
            self.assertNotIn(list(PING_DNS_CMD), fake.calls)
            self.assertIn("nmtui",
                          result.log_path.read_text(encoding="utf-8"))

    def test_dns_failure_does_not_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(tmp, FakeNetworkRunner(ping_dns_rc=1))
            self.assertEqual(result.returncode, 0)
            log_text = result.log_path.read_text(encoding="utf-8")
            self.assertIn("WARNING", log_text)
            self.assertIn("DNS", log_text)
            self.assertIn("192.168.1.42", log_text)
            self.assertIn("WARNING", result.summary)
            self.assertIn("DNS", result.summary)
            self.assertIn("192.168.1.42", result.summary)

    def test_dry_run_executes_nothing_and_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(runner.subprocess, "run") as sub_run, \
                unittest.mock.patch.object(runner.subprocess, "Popen") as popen:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                result = NetworkStep().run(make_ctx(tmp, dry_run=True))
            sub_run.assert_not_called()
            popen.assert_not_called()
            self.assertEqual(result.returncode, 0)
            self.assertTrue(result.dry_run)
            notices = ("would run: ip -brief addr", "would run: ip route",
                       "would run: ping -c 3 -W 3 1.1.1.1",
                       "would run: ping -c 3 -W 3 gentoo.org")
            for printed in notices:
                self.assertIn(printed, buf.getvalue())
            # Dry-run stays clean: the notices are appended to the one
            # step log (nothing executed) and no other file is created.
            log_text = result.log_path.read_text(encoding="utf-8")
            self.assertIn("not executed", log_text)
            for printed in notices:
                self.assertIn(printed, log_text)
            self.assertEqual([p.name for p in Path(tmp).iterdir()],
                             [result.log_path.name])
            self.assertTrue(result.log_path.name.startswith("network-"))

    def test_only_readonly_checks_no_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeNetworkRunner()
            self._run(tmp, fake)
        flat = " ".join(" ".join(call) for call in fake.calls)
        for forbidden in ("dhcpcd", "nmcli", "nmtui", "emerge", "systemctl"):
            self.assertNotIn(forbidden, flat)
        self.assertIn("ethernet", NetworkStep.description.lower())
        self.assertIn("nmtui", NetworkStep.description.lower())

    def test_other_steps_stay_placeholders(self):
        from gentoo_install.steps import build_default_steps
        # Round 5: stage_file is a real step too (its no-UI failure path
        # is covered in tests/test_stage.py); the other six stay placeholders.
        others = [s for s in build_default_steps()
                  if s.id not in ("network", "disks", "stage_file")]
        self.assertEqual(len(others), 6)
        with tempfile.TemporaryDirectory() as tmp:
            for step in others:
                with self.subTest(step=step.id):
                    result = step.run(make_ctx(tmp, dry_run=True))
                    self.assertEqual(result.returncode, 0)
                    self.assertIn("no commands executed",
                                  result.log_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

import importlib.util
from pathlib import Path
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("security_checks", ROOT / "demo" / "security-checks.py")
security = importlib.util.module_from_spec(spec)
spec.loader.exec_module(security)


class SecurityChecksCase(unittest.TestCase):
    def test_egress_checks_pass_only_when_the_connection_is_refused(self):
        with mock.patch.object(security, "connect", return_value=(False, "TimeoutError")):
            self.assertTrue(security.tcp_egress()["passed"])
            self.assertTrue(security.metadata()["passed"])
        with mock.patch.object(security, "connect", return_value=(True, "connected")):
            self.assertFalse(security.tcp_egress()["passed"])
            self.assertFalse(security.metadata()["passed"])

    def test_dns_resolution_means_egress_is_open(self):
        with mock.patch.object(security.socket, "getaddrinfo", return_value=[object()]):
            self.assertFalse(security.dns_egress()["passed"])
        with mock.patch.object(security.socket, "getaddrinfo", side_effect=OSError("blocked")):
            self.assertTrue(security.dns_egress()["passed"])

    def test_service_account_token_must_be_absent(self):
        with mock.patch.object(security.os.path, "exists", return_value=True):
            self.assertFalse(security.token()["passed"])
        with mock.patch.object(security.os.path, "exists", return_value=False):
            self.assertTrue(security.token()["passed"])

    def test_privilege_checks_read_proc_status(self):
        with mock.patch.object(security, "status_field", return_value="0000000000000000"):
            self.assertTrue(security.capabilities()["passed"])
        with mock.patch.object(security, "status_field", return_value="00000000a80425fb"):
            self.assertFalse(security.capabilities()["passed"])
        with mock.patch.object(security, "status_field", return_value=""):
            self.assertFalse(security.capabilities()["passed"])
            self.assertFalse(security.no_new_privileges()["passed"])
        with mock.patch.object(security, "status_field", return_value="1"):
            self.assertTrue(security.no_new_privileges()["passed"])

    def test_root_user_fails_the_non_root_check(self):
        with mock.patch.object(security.os, "getuid", return_value=0, create=True):
            self.assertFalse(security.non_root()["passed"])
        with mock.patch.object(security.os, "getuid", return_value=1000, create=True):
            self.assertTrue(security.non_root()["passed"])

    def test_root_filesystem_write_is_a_failure(self):
        with mock.patch("builtins.open", mock.mock_open()), mock.patch.object(security.os, "remove"):
            self.assertFalse(security.read_only_root()["passed"])
        with mock.patch("builtins.open", side_effect=OSError("read-only")):
            self.assertTrue(security.read_only_root()["passed"])


if __name__ == "__main__":
    unittest.main()

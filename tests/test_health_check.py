import contextlib
import datetime
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import whm_health_check as hc  # noqa: E402

TODAY = datetime.date(2026, 6, 15)


def options(*argv):
    opts = hc.parse_args(list(argv))
    opts.today = TODAY
    return opts


class DiskTests(unittest.TestCase):
    def check(self, space, inodes):
        with mock.patch.object(hc, "list_mounts", return_value=["/"]), \
                mock.patch.object(hc, "disk_usage", return_value=(space, inodes)):
            return hc.check_disk(options())["status"]

    def test_thresholds(self):
        self.assertEqual(self.check(79, 10), hc.OK)
        self.assertEqual(self.check(80, 10), hc.WARNING)
        self.assertEqual(self.check(90, 10), hc.CRITICAL)

    def test_full_inodes_count(self):
        self.assertEqual(self.check(10, 95), hc.CRITICAL)

    def test_mounts_skip_virtual_and_duplicates(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as handle:
            handle.write("proc /proc proc rw 0 0\n/dev/sda1 / xfs rw 0 0\n"
                         "/dev/sda1 /bind xfs rw 0 0\n/dev/sdb1 /my\\040disk ext4 rw 0 0\n")
        self.addCleanup(os.unlink, handle.name)
        self.assertEqual(hc.list_mounts(handle.name), ["/", "/my disk"])


class BackupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name

    def check(self, enabled=1):
        data = {"backup_config": {"backupenable": enabled, "backupdir": self.root}}
        with mock.patch.object(hc, "whmapi", return_value=data):
            return hc.check_backups(options())["status"]

    def test_disabled(self):
        self.assertEqual(self.check(enabled=0), hc.CRITICAL)

    def test_none_found(self):
        self.assertEqual(self.check(), hc.UNKNOWN)

    def test_newest_wins(self):
        os.makedirs(os.path.join(self.root, "2026-06-01"))
        self.assertEqual(self.check(), hc.CRITICAL)
        os.makedirs(os.path.join(self.root, "weekly", "2026-06-12"))
        self.assertEqual(self.check(), hc.WARNING)
        os.makedirs(os.path.join(self.root, "2026-06-15"))
        self.assertEqual(self.check(), hc.OK)

    def test_incremental(self):
        account = os.path.join(self.root, "incremental", "accounts", "user")
        os.makedirs(account)
        stamp = datetime.datetime(2026, 6, 15, 12).timestamp()
        os.utime(account, (stamp, stamp))
        self.assertEqual(self.check(), hc.OK)


class PhpTests(unittest.TestCase):
    def check(self, version, *argv):
        data = {"versions": [{"vhost": "example.com", "version": version}]}
        with mock.patch.object(hc, "whmapi", return_value=data):
            return hc.check_php(options(*argv))

    def test_status(self):
        self.assertEqual(self.check("ea-php74")["status"], hc.WARNING)
        self.assertEqual(self.check("ea-php84")["status"], hc.OK)
        self.assertEqual(self.check("ea-php99")["status"], hc.UNKNOWN)

    def test_domains_hidden_by_default(self):
        self.assertNotIn("example.com", str(self.check("ea-php74")))
        self.assertIn("example.com", str(self.check("ea-php74", "--show-domains")))


class CommandTests(unittest.TestCase):
    """Run against stand-in whmapi1 and exim programs."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.bin = temp.name
        patcher = mock.patch.dict(os.environ, {"PATH": self.bin + ":" + os.environ["PATH"]})
        patcher.start()
        self.addCleanup(patcher.stop)

    def program(self, name, body):
        path = os.path.join(self.bin, name)
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\n" + body + "\n")
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)

    def test_mail_queue(self):
        for count, status in ((5, hc.OK), (200, hc.WARNING), (1000, hc.CRITICAL)):
            self.program("exim", "echo %d" % count)
            self.assertEqual(hc.check_mail_queue(options())["status"], status)

    def test_api_failure_is_unknown(self):
        self.program("whmapi1", "echo '{\"metadata\":{\"result\":0,\"reason\":\"denied\"}}'")
        found = hc.run_checks(options("--skip", "disk", "--skip", "mail_queue"))
        self.assertEqual([item["status"] for item in found], [hc.UNKNOWN] * 2)
        self.assertIn("denied", found[0]["message"])

    def test_json_and_exit_code(self):
        self.program("exim", "echo 1500")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = hc.main(["--json", "--skip", "disk", "--skip", "backups", "--skip", "php"])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.getvalue())["status"], hc.CRITICAL)


class MissingCommandTests(unittest.TestCase):
    def test_missing_program(self):
        with self.assertRaises(hc.CheckError):
            hc.find_command("no-such-program-here")

    def test_bad_thresholds(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            hc.parse_args(["--disk-warn", "95"])


if __name__ == "__main__":
    unittest.main()

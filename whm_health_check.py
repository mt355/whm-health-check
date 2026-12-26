#!/usr/bin/env python3
"""Read-only health check for WHM/cPanel servers.

Reports full disks, old backups, mail queue spikes and end-of-life PHP.
It never changes anything on the server. Standard library only, Python 3.6+.

Exit codes follow the Nagios convention:
0 = OK, 1 = WARNING, 2 = CRITICAL, 3 = UNKNOWN
"""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys

__version__ = "0.1.0"

OK, WARNING, CRITICAL, UNKNOWN = "OK", "WARNING", "CRITICAL", "UNKNOWN"
EXIT_CODES = {OK: 0, WARNING: 1, CRITICAL: 2, UNKNOWN: 3}
# Which status wins when several are combined.
SEVERITY = {OK: 0, UNKNOWN: 1, WARNING: 2, CRITICAL: 3}

REAL_FILESYSTEMS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "nfs", "nfs4"}

# Last day of security support, from https://www.php.net/supported-versions.php
# and https://www.php.net/eol.php
PHP_EOL = {
    "5.6": "2018-12-31",
    "7.0": "2019-01-10",
    "7.1": "2019-12-01",
    "7.2": "2020-11-30",
    "7.3": "2021-12-06",
    "7.4": "2022-11-28",
    "8.0": "2023-11-26",
    "8.1": "2025-12-31",
    "8.2": "2026-12-31",
    "8.3": "2027-12-31",
    "8.4": "2028-12-31",
    "8.5": "2029-12-31",
    "8.6": "2030-12-31",
}

DATED_DIR = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class CheckError(Exception):
    """A check could not be completed."""


def result(name, status, message, details=None):
    return {"check": name, "status": status, "message": message,
            "details": details or []}


def worst(statuses):
    return max(statuses, key=lambda s: SEVERITY[s]) if statuses else OK


def grade(value, warn, crit):
    if value >= crit:
        return CRITICAL
    return WARNING if value >= warn else OK


def find_command(name, *fallbacks):
    """Locate a program, since cron often has a very short PATH."""
    found = shutil.which(name)
    if found:
        return found
    for path in fallbacks:
        if os.access(path, os.X_OK):
            return path
    raise CheckError("%s not found" % name)


def run(args, timeout=60):
    try:
        proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CheckError("%s failed: %s" % (os.path.basename(args[0]), exc))
    if proc.returncode != 0:
        lines = proc.stderr.strip().splitlines()
        raise CheckError("%s exited with %d%s" % (
            os.path.basename(args[0]), proc.returncode,
            ": " + lines[-1] if lines else ""))
    return proc.stdout


def whmapi(function):
    """Call a read-only WHM API 1 function and return its data."""
    command = find_command("whmapi1", "/usr/local/cpanel/bin/whmapi1",
                           "/usr/sbin/whmapi1")
    try:
        reply = json.loads(run([command, "--output=json", function]))
    except ValueError:
        raise CheckError("whmapi1 %s returned invalid JSON" % function)
    meta = reply.get("metadata") or {}
    if str(meta.get("result")) != "1":
        raise CheckError("whmapi1 %s: %s" % (function, meta.get("reason", "failed")))
    return reply.get("data") or {}


def list_mounts(path="/proc/mounts"):
    """Return the mount points of real filesystems, one per device."""
    seen, mounts = set(), []
    with open(path) as handle:
        for line in handle:
            fields = line.split()
            if len(fields) < 3 or fields[2] not in REAL_FILESYSTEMS:
                continue
            if fields[0] in seen:
                continue
            seen.add(fields[0])
            # The kernel writes a space in a mount point as \040.
            mounts.append(fields[1].replace("\\040", " "))
    return mounts


def disk_usage(mount):
    """Return (space used %, inodes used %) the way df calculates them."""
    stat = os.statvfs(mount)
    used = stat.f_blocks - stat.f_bfree
    usable = used + stat.f_bavail
    space = 100.0 * used / usable if usable else 0.0
    inodes = (100.0 * (stat.f_files - stat.f_ffree) / stat.f_files
              if stat.f_files else 0.0)
    return space, inodes


def check_disk(opts):
    try:
        mounts = list_mounts()
    except OSError as exc:
        raise CheckError("cannot read mounts: %s" % exc)
    if not mounts:
        raise CheckError("no supported filesystems found")
    statuses, details, fullest = [], [], 0.0
    for mount in mounts:
        try:
            space, inodes = disk_usage(mount)
        except OSError as exc:
            statuses.append(UNKNOWN)
            details.append("%s: %s" % (mount, exc))
            continue
        fullest = max(fullest, space, inodes)
        status = grade(max(space, inodes), opts.disk_warn, opts.disk_crit)
        statuses.append(status)
        if status != OK:
            details.append("%s: %.0f%% space, %.0f%% inodes" % (mount, space, inodes))
    return result("disk", worst(statuses),
                  "%d filesystem(s), fullest at %.0f%%" % (len(mounts), fullest), details)


def newest_backup(root):
    """Return the date of the newest local backup under root, or None."""
    dates = []
    for sub in ("", "weekly", "monthly"):
        folder = os.path.join(root, sub)
        if not os.path.isdir(folder):
            continue
        for name in os.listdir(folder):
            if DATED_DIR.match(name) and os.path.isdir(os.path.join(folder, name)):
                try:
                    dates.append(datetime.datetime.strptime(name, "%Y-%m-%d").date())
                except ValueError:
                    pass
    # Incremental backups reuse one folder, so go by the account folders' times.
    accounts = os.path.join(root, "incremental", "accounts")
    if os.path.isdir(accounts):
        for name in os.listdir(accounts):
            stamp = os.stat(os.path.join(accounts, name)).st_mtime
            dates.append(datetime.date.fromtimestamp(stamp))
    return max(dates) if dates else None


def check_backups(opts):
    config = whmapi("backup_config_get").get("backup_config") or {}
    if str(config.get("backupenable")) != "1":
        return result("backups", CRITICAL, "WHM backups are turned off")
    root = config.get("backupdir") or "/backup"
    try:
        newest = newest_backup(root)
    except OSError as exc:
        raise CheckError("cannot read %s: %s" % (root, exc))
    if newest is None:
        return result("backups", UNKNOWN, "no local backups found in %s" % root,
                      ["If you only keep remote backups, check them at the destination."])
    age = (opts.today - newest).days
    return result("backups", grade(age, opts.backup_warn, opts.backup_crit),
                  "newest local backup is %d day(s) old (%s)" % (age, newest))


def check_mail_queue(opts):
    output = run([find_command("exim", "/usr/sbin/exim"), "-bpc"]).strip()
    if not output.isdigit():
        raise CheckError("unexpected output from exim -bpc")
    count = int(output)
    return result("mail_queue", grade(count, opts.queue_warn, opts.queue_crit),
                  "%d message(s) queued" % count)


def php_label(package):
    """Turn a package name such as ea-php81 or alt-php74 into 8.1 or 7.4."""
    match = re.search(r"php(\d)(\d+)$", package or "")
    return "%s.%s" % match.groups() if match else None


def check_php(opts):
    sites = {}
    for vhost in whmapi("php_get_vhost_versions").get("versions") or []:
        label = php_label(vhost.get("version")) or "unrecognized"
        sites.setdefault(label, []).append(vhost.get("vhost", "?"))
    statuses, details = [], []
    for label in sorted(sites):
        domains = sorted(sites[label])
        end = PHP_EOL.get(label)
        if end is None:
            status, note = UNKNOWN, "not in this tool's support table"
        else:
            left = (datetime.datetime.strptime(end, "%Y-%m-%d").date() - opts.today).days
            if left < 0:
                status, note = WARNING, "support ended %s" % end
            elif left <= opts.php_notice:
                status, note = WARNING, "support ends %s" % end
            else:
                continue
        statuses.append(status)
        line = "PHP %s: %d site(s), %s" % (label, len(domains), note)
        if opts.show_domains:
            line += " (%s)" % ", ".join(domains)
        details.append(line)
    total = sum(len(names) for names in sites.values())
    return result("php", worst(statuses), "%d site(s) checked" % total, details)


CHECKS = [("disk", check_disk), ("backups", check_backups),
          ("mail_queue", check_mail_queue), ("php", check_php)]


def run_checks(opts):
    results = []
    for name, check in CHECKS:
        if name in opts.skip:
            continue
        try:
            results.append(check(opts))
        except CheckError as exc:
            results.append(result(name, UNKNOWN, str(exc)))
    return results


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Read-only health check for WHM/cPanel servers.")
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--show-domains", action="store_true",
                        help="list affected domains (off by default, so output is safer to share)")
    parser.add_argument("--skip", action="append", default=[],
                        choices=[name for name, _ in CHECKS],
                        help="skip a check; can be repeated")
    for flag, default, text in (
            ("--disk-warn", 80, "disk or inode use, percent"),
            ("--disk-crit", 90, "disk or inode use, percent"),
            ("--backup-warn", 2, "age of newest backup, days"),
            ("--backup-crit", 7, "age of newest backup, days"),
            ("--queue-warn", 200, "queued messages"),
            ("--queue-crit", 1000, "queued messages"),
            ("--php-notice", 60, "warn this many days before PHP support ends")):
        parser.add_argument(flag, type=int, default=default, metavar="N",
                            help="%s (default: %d)" % (text, default))
    parser.add_argument("--version", action="version", version=__version__)
    opts = parser.parse_args(argv)
    for kind in ("disk", "backup", "queue"):
        if getattr(opts, kind + "_warn") > getattr(opts, kind + "_crit"):
            parser.error("--%s-warn must not be higher than --%s-crit" % (kind, kind))
    opts.today = datetime.date.today()
    return opts


def main(argv=None):
    opts = parse_args(argv)
    results = run_checks(opts)
    overall = worst([item["status"] for item in results])
    if opts.json:
        print(json.dumps({"status": overall, "checks": results}, indent=2))
    else:
        for item in results:
            print("[%-8s] %-10s %s" % (item["status"], item["check"], item["message"]))
            for line in item["details"]:
                print("             - %s" % line)
        print("\nOverall: %s" % overall)
    return EXIT_CODES[overall]


if __name__ == "__main__":
    sys.exit(main())

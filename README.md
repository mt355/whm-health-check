# whm-health-check

A read-only health check for WHM/cPanel servers. One Python file, no dependencies.

It reports:

| Check | Warning | Critical |
|---|---|---|
| Disk space and inodes | 80% | 90% |
| Age of the newest local backup | 2 days | 7 days, or backups turned off |
| Exim mail queue | 200 messages | 1000 messages |
| PHP versions in use | support ended, or ends within 60 days | - |

It changes nothing on the server and sends nothing over the network.

**Status:** early version. The automated tests use stand-in commands, so please
report anything that looks wrong on a real server.

## Use

You need root on the server and Python 3.6 or later.

```sh
git clone https://github.com/mt355/whm-health-check.git
cd whm-health-check
python3 whm_health_check.py
```

Example output (made-up values):

```
[WARNING ] disk       2 filesystem(s), fullest at 84%
             - /home: 84% space, 12% inodes
[OK      ] backups    newest local backup is 0 day(s) old (2026-12-26)
[OK      ] mail_queue 14 message(s) queued
[WARNING ] php        20 site(s) checked
             - PHP 7.4: 3 site(s), support ended 2022-11-28

Overall: WARNING
```

Domains are hidden unless you add `--show-domains`, so the output is safer to share.

## Options

- `--json` prints JSON
- `--skip disk` skips a check (`disk`, `backups`, `mail_queue`, `php`); can be repeated
- `--disk-warn`, `--disk-crit`, `--backup-warn`, `--backup-crit`, `--queue-warn`,
  `--queue-crit` and `--php-notice` change the limits

Exit codes are 0 (OK), 1 (warning), 2 (critical) and 3 (unknown), so it works with
Nagios-style monitoring and cron.

## Limits

- Backups kept only at a remote destination show as `UNKNOWN`.
- It checks how old a backup is, not whether it can be restored.
- PHP dates are php.net's. Vendor-patched builds, such as CloudLinux `alt-php`, may
  still get fixes after them.

## Contributing

Issues and pull requests are welcome. Keep checks read-only and free of dependencies,
add a test, and remove domains, IP addresses and account names from anything you post.

```sh
python3 -m unittest discover -s tests
```

## License

[MIT](LICENSE). Not affiliated with cPanel, L.L.C.

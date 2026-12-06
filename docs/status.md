# Current status

[Repository overview](../README.md)

Accepted state: **2026-11-19**; backup topology updated **2026-12-05**. This
summarizes recorded acceptance, not a new runtime health check or an observed
subsequent scheduled night.
The complete original dated record is preserved in
[migration checkpoints](archive/migration-checkpoints.md).

## Accepted production state

| Area | Accepted state |
| --- | --- |
| Hypervisor | PVE `great-hornbill`; management SSH/8006 tailnet-only |
| Docker | VM100 `docker-1`; 13 production stacks / 40 containers; timezone `Asia/Yerevan`; configured healthchecks healthy at acceptance |
| PBS | CT101; B authoritative primary; A disabled/untrusted after failed verify; no off-site copy |
| Router | Physical `router-trvl`; exit/DNS `router-srt`; no router VM on `great-hornbill` |
| Storage | SSD root/appdata; guest-local ext4 photos/files on `tank` ZFS mirror; replaceable media on private NFS |
| Access | Public HTTPS/game ingress targets VM100; manual-client `home.arpa` DNS works |
| Power | Populated physical UPS shutdown/output-cut and automatic power-return recovery passed |
| Monitoring | Local Grafana/Prometheus/Loki, six scrape targets and ntfy alert delivery accepted; external Kuma retained |

Sure was added on 2026-11-18, including web, Sidekiq, PostgreSQL16 and Redis8.
Its public route is `https://budget.han-diatonic.uk`; onboarding is closed and
the first super-admin exists. Other migrated application data and bounded
GPU/client paths passed their recorded acceptance checks.

FreshRSS was added on 2026-11-30 as a single SQLite container. Caddy serves the
internal `http://rss.home.arpa`; there is no public route. The container was
healthy after deployment with about31 MiB RSS; appdata and extensions live under
`/mnt/appdata/freshrss` with `33:33` ownership. Mobile clients use the Google
Reader API, and LAN clients need Technitium (`192.168.15.49`) as DNS for
`home.arpa`.

On 2026-12-02 the TR3000 was restored as `router-trvl` for the work laptop.
Its live configuration matched the last pre-reset archive; a cold-boot clock
that predated the Tailscale control-plane certificate was corrected, IP-based
NTP was added, and the `trvl` LAN was verified with the kill switch intact.
The exit node and DNS were then switched from `router-krm` to `router-srt`,
which presents a Rostelecom residential St Petersburg address; a wired-equivalent
client check showed RU geo, Russian DNS answers, no global IPv6 leak and
Fastly-hosted `downloads.openwrt.org` reachable. `router-evn` remains a
deferred role for the same hardware and is not enabled concurrently. The former
`router-gw` VM102 on `great-hornbill` was removed with its disk, config and
`vmbr2` laptop bridge on 2026-12-02; it had no snapshots or PBS backups.

Grafana alerting was audited on 2026-12-02. A test webhook to the `ntfy-alerts`
contact point returned HTTP 200 and delivered a test message. The
container-log-spike rule now fires after 2 minutes above 10x its one-hour
baseline or above 100000 lines in 5 minutes. Two transient Prometheus rule
evaluation errors (`SQLITE_BUSY`) were observed during the audit; rule health was
otherwise OK.

The current LAN remains `192.168.15.x`; VM100's DHCP lease is not reserved.
The future home-network/router cutover is separate deferred work, not an
already-applied address change.

On 2026-11-23 the LAN-only guest SMB share `files` was restored on `docker-1`
(`/mnt/files`, `smb://192.168.15.49/files`). SMB2/SMB3 listens on TCP445 only;
NetBIOS/139 and the PVE host's SMB ports remain closed. Allowed clients are
`192.168.15.0/24` and the planned `192.168.102.0/24`. Guest write, read, delete
and the root-only `homelab-backups` denial were verified from `starling`.
The files disk was also grown online from 64 to 256 GiB (252 GiB visible to
ext4) without stopping Docker or SMB.

## Backup coverage and schedules

**B is the authoritative local primary. A is disabled and untrusted, and is not
a second accepted copy. There is no off-site copy and no host/site-loss
protection.**

- B: 10 TB Toshiba, serial `19L0A0EDFHLG`,
  XFS UUID `d0347cdb-9c3b-41e8-88ce-498367a6f038`.
- A: 10 TB Toshiba, serial `28W0A2QGFKQE`, XFS UUID
  `c18993e3-fdb2-412f-afaa-ea784b28a8fc`, at `/mnt/backup-a`. On 2026-12-05 A
  was temporarily enabled as the native B→A local pull replica. On 2026-12-06
  the Sunday verify ran for 11.5 hours; the SATA link dropped to 1.5 Gbps,
  hardware resets rose to 486 and command resets to 223, with `READ DMA EXT`,
  hard resets and I/O errors. The verify was stopped. A's datastore is offline;
  its sync job is removed, its verify/prune schedules are removed or disabled
  and its GC schedule is removed; its bind, fstab and mount are disabled and the
  disk is standby. The A copy is unverified. A's old Restic/PBS data was wiped
  during the 2026-12 disk test; clean SMART counters do not certify the SATA
  path. Do not restore from A.
- The 2026-12-05 13:47 +04 initial B→A sync was OK, but it did not establish a
  reliable second copy; A was disabled after the failed verify.
- Legacy tank copies remain offline. Only B is a required CT101 mount; A's bind
  is removed. B-only startup is the current state.
- Native PBS protects VM100's OS, appdata and managed photos/files disks.
  Routine backups use `snapshot` mode and QGA filesystem freeze/thaw, without
  stopping containers or rebooting/stopping the VM. Database recovery replays
  WAL/journals; the cold SQL comparisons were acceptance work, not nightly jobs.
- The filesystem job protects host/PBS recovery configuration and collected
  VPN/HA, `router-srt` and `router-krm` archives, with source-age checks.
  Travel `router-trvl` / planned `router-evn` collection remains excluded by
  explicit owner approval; the device is reachable again as of 2026-12-02.
  Its old archives remain; no current coverage is claimed.
- Replaceable media is outside this coverage. Original photos/files datasets,
  B migration copies, PBS history and the Unraid USB remain preserved.
  The old `/mnt/vault/restic` path is no longer present after A was recreated;
  `vault_restic_password` alone is not a repository or recovery protection.
  Historical staging is not live authority.
- Restic is not part of routine backup operation. Google Drive was abandoned
  after account loss; its incomplete seed is not recoverable protection.
  Backup encryption is not enabled by owner decision.

Enabled schedules, all **Asia/Yerevan**:

| Job | Schedule |
| --- | --- |
| VM100 native PBS snapshot | Daily 02:00 |
| PBS prune | Daily 07:00 |
| Filesystem backup / collector | Daily 07:15 |
| PBS garbage collection | Daily 08:00 |
| PBS verification | Sunday 10:00 |

The local target RPO is 24 hours. Enabled timers and accepted manual points do
not establish that a later scheduled cycle has run successfully.

## Verified acceptance

The latest recorded manual acceptance is **2026-11-19**:

- VM point: `vm/100/2026-11-19T11:32:30Z`.
- Host/collector point: `host/pve-recovery/2026-11-19T11:39:20Z`.
- Full B native image restoration and isolated boot/data recovery passed.
  Three real files, Vaultwarden SQLite, four PostgreSQL clusters / 305 tables,
  and CouchDB database/document counts matched their captured references.
  The clone had no NIC or GPU passthrough; production's 39 containers stayed up.
- Host bootstrap extraction, pmxcfs integrity, PBS credential identity and full
  collector checksum/metadata comparisons passed, including current-source
  freshness. All 25 inactive-router archives retained their hashes/metadata.
- B's persisted 120-minute idle policy reached natural standby and woke through
  a real live backup without observed SATA/I/O errors or production reboot/
  container-start changes. Native PBS maintenance alert delivery passed.
- Owned test VMs900/901/902 and their proof fixtures were removed after recovery
  acceptance. Original datasets and backup histories were not deleted.

Evidence root: `/root/migration-pbs-b-primary-20261117T212001Z`, including
`restore-b-boot.COMPLETE.json`, `idle-wake.COMPLETE.json` and
`final-acceptance.COMPLETE.json`. Private SQL/CouchDB receipts are retained.
Earlier failed attempts, historical schedules, measured outputs and offline
gate results remain in the [checkpoint archive](archive/migration-checkpoints.md).

The obsolete Unraid deployer/templates and empty inventory group are retired.
Detailed migration records are archived; keys and the legacy Restic password
remain. This repository cleanup does not deploy, revoke keys or delete data.

## Remaining risks and next actions

1. Establish an off-site copy. A is disabled and its PBS copy is unverified;
   its recurring ATA link resets and the failed 2026-12-06 verify mean B remains
   the only accepted restore source. Preserve existing copies, old recovery
   history and the Unraid USB.
2. Observe subsequent scheduled VM/file and maintenance cycles; monitor backup
   age, source-archive generation/freshness, capacity and alert delivery. The
   Nov19 manual acceptance is not a claim about the next scheduled night.
3. Restore inactive-router collection only when the source is available and
   owner-approved; retain its historical exports until then.
4. Complete the separately planned router/LAN cutover and stable VM reservation.
   Until then, local DNS is manual-client only; do not claim whole-LAN DHCP/DNS
   forwarding or move management exposure to the LAN.
5. Personal sign-ins, 2FA/Telegram/LiveSync clients, playback/HDR quality, peak
   load and low-battery reserve discharge remain unproved. Availability-only
   cutover acceptance was explicit; external MQTT remains unavailable. Do not
   reset credentials or enable recording/detection/HWA to bypass these limits.

## Guides and historical evidence

- Current operation: [host](pve-host.md), [Docker](docker-stacks.md),
  [backups/recovery](backups-proxmox.md), [monitoring](monitoring.md),
  [OpenWrt](openwrt.md).
- Dated evidence: [complete status history](archive/migration-checkpoints.md),
  [migration/cutover](archive/proxmox-migration.md),
  [backup cutover](archive/backup-cutover.md),
  [legacy Unraid backups](archive/backups-unraid.md).

Historical commands and gate counts describe their recorded checkpoints only.
They are not deployment instructions or newly executed verification.

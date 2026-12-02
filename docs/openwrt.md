# OpenWrt routers

[Repository overview](../README.md)

Sources: [playbooks/openwrt.yml](../playbooks/openwrt.yml), [router variables](../inventory/group_vars/routers/).

Run commands from the repository root.

The `routers` group contains hardware site routers (`router-krm`, `router-srt`) and the travel router `router-trvl`, all managed end-to-end by `playbooks/openwrt.yml` over the tailnet. `router-evn` is the deferred home-router role for the same TR3000 hardware and is commented out in inventory while that device travels. Config is authoritative — roles deploy whole `/etc/config/*` files, manual `uci` edits get overwritten. Per-host deltas (LAN IP, exit-node flags) live in `inventory/host_vars/router-*.yml`.

Day-0 for a hardware router (manual, over LAN — no tailnet yet):

1. Flash OpenWrt, set root password.
2. Set the hostname to the inventory name (`router-srt`) and the LAN IP/subnet from the host's `host_vars` (`owrt_lan_ip`) — LuCI or `uci`, your choice. The roles will re-apply both authoritatively, but a correct hostname now means the tailnet node gets the right name on first join.
3. Add your SSH key to dropbear (`/etc/dropbear/authorized_keys`).
4. Drop the same public key into `files/ssh/` and reference it in `ssh_authorized_keys` (`inventory/group_vars/routers/ssh.yml`) — the role takes over `authorized_keys` authoritatively.
5. Check `owrt_lan_bridge_ports` (`inventory/group_vars/routers/network.yml`) against the hardware (`ip link` — DSA port names vary).
6. Point the inventory at the LAN directly, temporarily: `router-srt ansible_host=192.168.103.1 ansible_user=root`.
7. `ansible-playbook playbooks/openwrt.yml --limit router-srt` — the `openwrt_tailscale` role installs tailscale and joins the tailnet itself (auth key from the vault); no manual `tailscale up`.
8. In the Tailscale admin console: disable key expiry, approve the subnet route and exit node.
9. Switch the inventory line back to the MagicDNS form (`router-srt ansible_host="router-srt.{{ tailnet_domain }}" ...`) — from now on management is tailnet-only.

A fresh router has no Python: the play starts with `gather_facts: false` and `openwrt_common` installs full `python3` via `raw` (apk), then gathers facts.

**Exit nodes:** set `tailscale_advertise_exit_node: true` in the router's `host_vars` and re-run `playbooks/openwrt.yml` (role passes `--advertise-exit-node`, firewall gets `tailscale → wan` forwarding). Two one-time admin-console steps remain: approve the exit route and disable key expiry. No automatic failover — clients pick a node explicitly; place nodes at different sites for real redundancy.

**Exit-node client gateway** (inverse: a whole LAN behind an OpenWrt box exits via a chosen node): set `tailscale_exit_node: <node>` (+ `tailscale_exit_node_allow_lan_access: true`). The firewall role renders `lan → tailscale` masquerade automatically. Switch nodes by changing the var and re-running, or ad hoc: `tailscale set --exit-node=...`.

## Travel router (router-trvl)

`router-trvl` is the Cudy TR3000 v1 restored to travel service for the work laptop on 2026-12-02. The last pre-reset archive matches the restored configuration in `inventory/host_vars/router-trvl.yml`; the same hardware remains the planned `router-evn` home router, and only one of those roles may be active at a time.

- LAN `192.168.102.0/24`, gateway/DHCP/DNS `192.168.102.1`; SSID `trvl` on both MT7981 radios, PSK from the vault. The regulatory domain is left unset, so set `owrt_wireless_country` for the current site before relying on 5 GHz/DFS.
- The whole LAN exits through `router-srt` (`tailscale_exit_node`), and DNS is router-srt's dnsmasq (`100.77.53.118`) so resolver egress and CDN localization match the srt site. This is the work laptop's physical path; the former `router-gw` VM and its `vmbr2` bridge were removed on 2026-12-02. `router-srt` presents a Rostelecom residential St Petersburg address; in the 2026-12-02 check, Fastly-hosted `downloads.openwrt.org` was reachable through it.
- Keep at least one IP-based NTP server in `owrt_ntp_servers`. After a cold boot the clock can predate the Tailscale control-plane certificate while DNS still depends on the tailnet; hostname-only NTP then cannot break the login loop.
- Kill switch: `owrt_firewall_lan_wan_forwarding: false`. If tailscaled or the exit node dies, the LAN has no internet. The router's own management traffic is pinned to the direct WAN with `owrt_network_rules`, so apk/NTP/Tailscale do not depend on the exit node.
- Tailnet: advertise `192.168.102.0/24` (approve once) and Tailscale SSH is enabled. Use `-e owrt_update_check=false` for the first run so the SSH host-key change is isolated.
- Deploy: `ansible-playbook playbooks/openwrt.yml --limit router-trvl -e owrt_update_check=false`. For a reset device, complete the LAN day-0 procedure above (hostname, `192.168.102.1`, SSH key) and use a temporary `-e ansible_host=192.168.102.1` override. Afterwards, approve the subnet route and disable key expiry in the admin console.
- Verify from the laptop: `curl -s https://ifconfig.co/json` shows the srt egress, `ping -c1 192.168.102.1` succeeds, and a large `speed.cloudflare.com` transfer completes. If small requests work but bulk transfers stall, add MSS clamping (`mtu_fix`) to the `lan` zone in the shared firewall template rather than an ad-hoc rule.

## Home router (router-evn)

`router-evn` is the deferred home-router role for the same Cudy TR3000 while it travels as `router-trvl`; it is not an active inventory host. No exit-node client and no kill switch — it is the ordinary gateway for the home LAN when the device is finally cut over at the `great-hornbill` site.

- LAN `192.168.102.0/24`, gateway/DHCP/DNS `192.168.102.1`. `100` is the krm site, `101` the `router-alm` reserve image, `103` `router-srt`'s advertised LAN — never reuse them.
- Reservation: `docker-1` `.49` (MAC `BC:24:11:36:00:01`); the PVE host keeps its own static `.36`.
- DNS: dnsmasq forwards everything to Technitium on `docker-1` (`.49`), which owns `home.arpa`; the router only claims `evn.lan` for DHCP names. LAN DNS therefore depends on `docker-1` being up.
- Tailnet: advertise `192.168.102.0/24` (approve the route once), no exit-node advertisement.
- Wi-Fi: the same MT7981 radios and the existing SSID/PSK; regulatory domain `AM`. Change the SSID in `host_vars` if the home AP should not be called `trvl`.
- The ISP router stays in front (bridge mode when it supports it); a double NAT does not change the rest of the scheme.

Day-0 is the hardware procedure above, with the reset as the flash step:

1. Reset the TR3000, set hostname `router-evn`, LAN `192.168.102.1/24`, add the SSH key.
2. Delete the stale `router-trvl` node in the Tailscale admin console before joining, otherwise MagicDNS registers the new install as `router-evn-1`.
3. `ansible-playbook playbooks/openwrt.yml --limit router-evn -e owrt_update_check=false`, then approve the subnet route in the console.
4. A re-flash creates a new tailnet node and IP — update any enabled collector entry in `roles/pve_backup/defaults/main.yml` and reapply the backup role. Planned/offline routers remain excluded until explicitly enabled.
5. Move the PVE host to `192.168.102.36/24`, gateway `.1`. Management is tailnet-only, so a wrong LAN address cannot lock you out; verify with `ip -br a` and the tailnet. VM100 keeps `.49` through the new reservation; update its authoritative `A` record in Technitium if it still carries the old address.

**Upgrades:** daily checks are notify-only (`openwrt_upgrades` → ntfy). Normal deployment and `--tags all` do not run maintenance upgrades. There is **one** upgrade path: `ansible-playbook playbooks/openwrt.yml --tags upgrade`. It resolves the installed package manifest with `owut check`, then has the Attended Sysupgrade server build a complete image and installs it with `sysupgrade` — kernel, kmods, base system and your packages all from one build. `apk upgrade` is deliberately not used: it mutates the running system package by package and can leave core daemons (tailscale, netifd, ucode/libubox) half-upgraded, which is how `router-krm` lost its IP stack. For a single leaf package, `apk add -u <pkg>` on the router is acceptable; never blanket-upgrade. The play is fire-and-forget: when a different version is available it starts `owut upgrade` asynchronously and returns; the router **reboots** and the **SSH session drops**. The new image can change netifd, firewall or tailscale behaviour, so **re-run `playbooks/openwrt.yml --limit <router>` once the node rejoins the tailnet** — skipping that leaves an exit-node client LAN without internet (the kill switch has no fallback). See the explicit maintenance play in the [canonical playbook](../playbooks/openwrt.yml).

**Remote recovery (Tailscale SSH):** `tailscale_ssh: true` in a host's vars makes tailscaled terminate port 22 on the tailnet in userspace. Unlike dropbear it survives a broken `tailscale0`, broken kernel policy rules or a firewall that failed to load — the 2026-11-06 `router-krm` lockout. It requires the `ssh` block in `files/tailscale/policy.json` (without it every connection is denied; `dst` cannot be a wildcard, so it uses `autogroup:self`) and replaces key-based dropbear for tailnet clients, changing the node's SSH host key. Enable one router at a time with `-e owrt_update_check=false` — `tailscale set --ssh` takes over port 22 immediately, so any task after the tailscale role would hit the new host key — then `ssh-keygen -R <tailscale-hostname>.<tailnet_domain>` before the next run. LAN SSH keeps using dropbear. Order matters: apply the policy first, then enable the flag.

**Wi-Fi:** opt-in per host via `owrt_wireless_radios` (`inventory/group_vars/routers/wireless.yml` documents the format; radio `path` values are device-specific — copy them from the stock `/etc/config/wireless`). The PSK lives in the vault (`vault_wireless_psk`). The deploy is authoritative: uplink or test interfaces added by hand get wiped on the next run — keep those ad hoc.

| Role              | Configures                                                                                    |
| ----------------- | --------------------------------------------------------------------------------------------- |
| openwrt_common    | python3 bootstrap (via `raw`), hostname, timezone, NTP, sysctl                                |
| openwrt_packages  | extra apk packages (`owrt_packages`)                                                          |
| openwrt_ssh       | dropbear (key-only), root `authorized_keys`                                                   |
| openwrt_network   | `/etc/config/network` + `/etc/config/dhcp` (LAN bridge, WAN, DHCP, DNS)                       |
| openwrt_wireless  | `/etc/config/wireless` (radios + AP SSIDs, PSK from vault); opt-in per host                   |
| openwrt_firewall  | `/etc/config/firewall`, tailscale zone + subnet/exit forwarding, flow offloading, extra rules |
| openwrt_tailscale | tailscale via apk, tailnet auth, exit node (same var names as the Debian role)                |
| openwrt_upgrades  | daily notify-only update check (apk + owut) → ntfy                                            |

Notes: changing `owrt_lan_ip` drops a LAN-based SSH session mid-run — manage over the tailnet. For Gatus DNS checks, use the router's LAN IP through its advertised subnet route (approve the route in the admin console), and set `owrt_dns_localservice: false` to allow queries from non-local clients.

Dropbear is configured to listen on all interfaces for tailnet management, not only LAN; WAN access is controlled by the firewall. Its binding is defined by `ssh_dropbear_interface` in [router SSH variables](../inventory/group_vars/routers/ssh.yml). DNS listener settings are defined in the [dnsmasq template](../roles/openwrt_network/templates/dhcp.j2); do not infer them from the SSH binding.

## Reserve SD card

`router-alm` names an image written to a reserve SD card with day-0 setup, kept for use if `router-srt`'s active SD card fails. Its reserved LAN address is `192.168.101.1`. It is a bootstrap starting point, not a copy of `router-srt`'s current configuration or a fully managed spare.

The image remains outside the active inventory and backup collection; no desired-state overrides are defined in `inventory/host_vars/router-alm.yml`. Booting it does not automatically restore the current deployment. Use the day-0 procedure above and the current `router-srt` configuration to prepare the replacement; merely uncommenting `router-alm` in inventory is not a recovery procedure.

Related guides: [Tailscale](tailscale.md), [monitoring](monitoring.md), and [router backup collection and restore](backups-proxmox.md).

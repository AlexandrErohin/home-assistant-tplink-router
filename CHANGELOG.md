# Changelog

## [UNRELEASED]

### Added

- Opt-in "Stay logged in to the router between updates" option. One login is reused by later polls instead of a login and logout on every poll. A lost session is replaced within the same poll. Actions such as reboot, SMS and Wi-Fi switches still start with a new login and are never repeated. Turning "Router data fetching" off, submitting Configure, unloading, reloading and stopping Home Assistant log out. A failed logout is tried again before the next login ([#481](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/481)).

## [2.56.0] - 2026-12-30

### Added
- Added Archer GE650 v1.0 (firmware 1.3.0 Build 20260331 Rel. 26942(5553)) to supported list
- Optional cleanup of obsolete locally administered client MAC addresses from Home Assistant, with configurable offline delay, simulation, manual/automatic batch execution, persistent exclusions, controlled rediscovery and diagnostic entities. Real deletion requires explicit observed-absence opt-in and fresh router/registry checks. See [Automatic client cleanup](README.md#automatic-client-cleanup) ([#501](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/501)).
- `tplink_router.get_sms` response-only action for retrieving a selected LTE router's SMS inbox, with optional unread-only filtering and router-scoped message IDs derived from sender, content, and received time. Inbox retrieval can recover messages received while Home Assistant was offline. EX / NX routers return every inbox page; MR routers still return only the first page, and `unread_only` filters that page ([#499](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/499))
- Added Archer GE650 v1.0 (firmware 1.3.0 Build 20260331 Rel. 26942(5553)) to supported list.
- Per-node Connected clients diagnostic sensor when a mesh node reports `client_num`. Zero is a valid count. The sensor is skipped when the field is missing (for example Deco) and when device tracking is disabled ([#498](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/498))

### Fixed
- Setup re-runs full client detection when the stored `client_class` is missing from the installed `tplinkrouterc6u` registry, then stores the newly detected class. Entries that still name a removed class such as `TplinkMR515Router` no longer fail lookup ([TP-Link-Archer-C6U#335](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/issues/335)).
- **Provider / Deco / C6U / RE235BE / XDR / C3200:** `get_client()` keeps trying later clients when `supports()` raises a transport error. A failed LuCI `login?form=keys` probe no longer stops detection before `TplinkRE330Router`. Those `supports()` methods now return `False` on the same errors. Seen on RE330 v1.0 when that CGI path answers with a malformed status line ([#314](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/issues/314)).
- **RE330 / C80:** HTTPS sessions enable legacy TLS renegotiation through the requests adapter. The TLS context is no longer assigned to `Session.verify`, which requests rejects before the handshake ([#314](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/issues/314)).
- **C6U / SG / AX72 / V1_11 / C5400X / C1200:** `get_mesh_nodes()` / `get_mesh_clients()` fall back to `admin/easymesh_network?form=mesh_sclient_list_all` when `get_mesh_device_list_all` is missing. Archer AXE75 v1.0 firmware 1.5.6 answers the old form with `no such callback`, so the client previously treated the mesh as OneMesh and listed only the main router. The fallback list has satellites only; the controller is added from `mesh_topology`. A successful `get_mesh_device_list_all` still skips the fallback. Confirmed from AXE75 captures ([HA #495](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/495)).
- **C80 / MR515:** `get_lte_status()` now lives on `TplinkC80Router`, so Archer MR515 keeps LTE sensors when auto-detection selects the C80-family client. C80 / C24 / TL-WR844N raise `NotImplementedError` when the LTE traffic block is absent. `TplinkMR515Router` is removed. ([#335](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/issues/335)).
- **MR:** a negative return code (`$.ret=-1;` or `{"ret":-1}`) raises `ClientException` with the code. Login previously failed with a bare `AssertionError` that had no message. `logout()` on the MR and MR200 clients raises on a negative code and keeps the session. Seen on Archer MR200 v5 (firmware 1.0.0 0.9.1 v0001.0 Build 220318 Rel.41803n), which answers `/cgi/login` with `-1` while `/cgi/getParm` reports `userSetting=0`. ([#334](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/334)).
- **EX:** `get_status()` opens `main/wirelessStat.htm` when `DEV2_ADT_WIFI_CLIENT` returns no data, so HX510 v2.0 firmware 0.19.0 again fills Wi-Fi `signal` and `packets_sent` / `packets_received`. Association-table rates are read first. After that page has returned stats once, a later miss is retried; a timeout or HTTP 5xx on the page does not disable the probe. The session is restored to `networkMap.htm` after the stats page. Verified on HX510 v2.0 firmware 0.19.0. ([#332](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/332)).

## [2.55.0] - 2026-12-28

### Added
- Basque (`eu`) UI translations for config flow, options, services, and entity names ([#492](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/492))
- Archer AX23 v2.0 to the supported router list ([TP-Link-Archer-C6U#317](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/317))
- NR PCI and Cell ID serving-cell sensors (`cell_nr_pci`, `cell_nr_cell_id`). They stay unavailable when `ServingCell` has no `pci` / `cell_id` (older `tplinkrouterc6u` or routers that do not report them) ([#318](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/318))
- **EX:** LTE Anchor and NR PCI / Cell ID sensors can show values when the firmware reports `PCI` and `cid`. LTE `cell_id` is the decimal ECI; NR `cell_id` is the NCI. Empty strings stay unavailable. If those identity attributes are missing, radio serving-cell fields still update. Attribute names come from an Archer NX200 sample; NE200 was not checked on hardware ([#318](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/318))
- **Deco / Halo:** opt-in EasyMesh client collection can fill `ap_name` on client trackers. Each mesh unit is asked for its own client list; a failed unit is skipped. Deco client rows have no RSSI, so satellite signal stays empty. Per-node lists were confirmed on a Mercusys Halo mesh (H80X / H85X, firmware 1.2.1) and Deco X50 ([#478](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/478), [TP-Link-Archer-C6U#272](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/issues/272))
- **C6U / SG / AX72 / V1_11:** LED Enable/Disable switch when the router answers the LED setting. Verified on Archer AX23 v2.0 (firmware 1.1.2 Build 20250814). C5400X / C1200 keep their existing LED methods ([TP-Link-Archer-C6U#318](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/318))

### Fixed
- **SG:** client detection keeps `TplinkRouterSG` after a successful login even if logout fails. A logout error previously fell through to `TplinkRouter`, whose login then failed ([#491](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/491))
- **V1_11:** VPN Client entities can appear on Archer AX73 V2.0 firmware 1.3.1. VPN client forms retry as a form-urlencoded body when the JSON transport fails; later VPN client calls on that client stay on the form body ([#494](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/494))
- **C6U / SG / AX72 / V1_11 / C5400X / C1200:** VPN device switches send the flat `vpn_user_list` fields first, then retry the LuCI `old`/`new` envelope if that write fails. Archer AX73 V2.0 firmware 1.3.1 rejected the flat write; Archer BE550 v1.0 still needs the flat fields ([#494](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/494))
- **SG:** `add_reservation` works on Archer BE550 v2.0. The insert is sent as JSON when the firmware answers a JSON `load` of the same endpoint; an empty `{}` table is treated as an empty list so the first add still uses the JSON insert. Other firmwares keep the form insert. Live add/delete was verified on firmware 1.3.3 ([#469](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/469), [TP-Link-Archer-C6U#321](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/321))
- **SG:** LuCI mutations such as reboot and reservation add/delete use the BE-series write body, so Archer BE550 v2.0 stores the change instead of answering a non-JSON body ([#469](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/469))
- **C6U / SG / AX72 / V1_11 / C5400X / C1200:** the LAN IPv4 DHCP Server switch re-reads the DHCP form after the write and raises if the flag was not stored. A form without the address pool is not written ([TP-Link-Archer-C6U#159](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/issues/159))

## [2.54.0] - 2026-12-25

### Added
- Added support for TP-Link TL-WA850RE v5.0 (firmware 1.0.0 Build 20181107 Rel. 73626). Same cookie/nonce MD5 login as RE365, served from `/data/`. Detection uses the inherited login-based `supports()`. `get_status()` reports firmware, LAN MAC and Wi-Fi associations; `wifi_5g_enable` stays `None` because the model is 2.4 GHz only. Live tests confirmed login, firmware and LAN MAC; the Wi-Fi client list follows the firmware sample `status.json` and was not confirmed on hardware. `reboot` / `set_wifi` / `get_ipv4_status` raise `NotImplementedError`. ([#310](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/310)).

### Fixed

- **EX:** `get_sms()` / `set_sms_read()` / `delete_sms()` select the first inbox page before reading `totalNumber`. Archer NX500 v1.0 (firmware 1.2.0) reports `0` until a page is selected, so `get_sms()` returned an empty list. A missing GO slot is treated as an empty inbox. Login, firmware, status and SMS listing were confirmed on that hardware. README documents that EX reads every inbox page, while MR still returns the first page. ([#315](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/315)).
- **C6U / SG / AX72 / V1_11 / C5400X / C1200:** `request(..., ignore_errors=True)` raises `SessionExpired` when the router answers `errorcode=timeout`, instead of returning the answer as-is. This covers a top-level or nested `errorcode`, an encrypted envelope with an empty `data` block (decrypted to `{}`), and on SG a plaintext answer without encrypted data (previously a `KeyError` turned into `ClientError`). Other error answers are still returned as-is; on AES clients an error envelope with an empty `data` block is returned whole instead of the `{}` it decrypts to. Encrypted-mode SG never accepts an unauthenticated plaintext answer as data: with `ignore_errors` only a plaintext error envelope (`success: false` or an `errorcode`, with missing or empty `data`) is returned; any other plaintext answer still raises `ClientError`. `get_device_isolation()` / `set_device_isolation()` therefore raise `SessionExpired` instead of `ClientError` or a silent `enable=None` on an expired session, and `ClientError` on an answer of `success: false` without an `errorcode` instead of treating it as data. `set_parental_control_internet_blocked()` likewise raises `SessionExpired` when the write answers `errorcode=timeout`, including when a later readback already shows the new flag. ([#313](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/313)).
- **C6U / SG / AX72 / V1_11 / C5400X / C1200:** `set_vpn_client_device()` sends the web UI flat fields (`name`, `mac`, `access`, `client_type`, `server_des`, `server_key`) instead of the `old`/`new` JSON envelope. The previous payload returned HTTP 500 on Archer BE550 v1.0. JSON-family transports keep explicit blank VPN metadata, percent-encode query values, and still omit empty keys on other writes such as `set_vpn()`. Firmware `null` metadata is sent as an empty string. ([#311](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/311)).
- **RE365 / TL-WA850RE:** `get_status()` and `get_firmware()` no longer call `authorize()` themselves; the caller must log in first, as with the other clients. `get_firmware()` uses `firmware.set.json` `model` when present and otherwise the model cached at login (`lang.json` on TL-WA850RE).
- **EX:** `get_status()` keeps EasyMesh client fallback and UI page retries after they have already returned data. A later empty host table, missing association block, or dropped association request no longer latches those paths off for the rest of the client lifetime (VX800v). The first conclusive miss still latches so firmwares without the OIDs (EX920) are not re-probed every poll; timeout / connection error / `ClientError` on the association probe are retried. The same proven-path rule applies to `get_ipv4_reservations()` and `get_ipv4_dhcp_leases()` page retries. ([#293](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/293)).
- **C6U / SG / AX72 / V1_11 / C5400X / C1200:** `get_mesh_nodes()` / `get_mesh_clients()` keep known EasyMesh/OneMesh support after a later timeout or `ClientError`. The first failed probe still returns `[]` and latches that form off until a new client; a successful empty EasyMesh list still skips OneMesh. `request()` raises `SessionExpired` when the router reports `errorcode=timeout`, so session expiry does not decide mesh support. After known support, scan errors propagate. ([#304](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/304)).

## [2.53.0] - 2026-12-18

### Added

- LTE Anchor PCI and Cell ID serving-cell sensors (`cell_lte_anchor_pci`, `cell_lte_anchor_cell_id`). They stay unavailable when `ServingCell` has no `pci` / `cell_id` (older `tplinkrouterc6u` or routers that do not report them) ([#484](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/484))
- Wi-Fi clients on the router get a `channel` attribute: the channel of the router radio for their band (2.4 / 5 / 6 GHz). It comes from the `get_wifi` read the Wi-Fi password sensors already make, so there are no extra router requests, and it needs that option on. Password sensors show the same channel (from the main network of that band, including guest/IoT). Left out when the band is set to Auto (the router reports the configured channel, not the one picked automatically), for wired/MLO clients, and for mesh-satellite clients only when EasyMesh client collection has filled `ap_name` and the name does not start with `*` ([#485](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/485))
- **EX:** `get_status()` fills per-client metrics when the firmware has the objects (HX510 v2.0): Wi-Fi `signal` (dBm) and `packets_sent` / `packets_received` from `DEV2_ADT_WIFI_CLIENT`; `tx_rate` / `rx_rate` in kbit/s from `DEV2_WIFI_APDEV_ASSOCDEV` (`lastDataDownlinkRate` is the router transmit toward the client); wired `online_time` from `DEV2_WIFI_APDEV_ETHASSOCDEV.associationTime`. Wired packet and speed counters stay unset (on HX510 they are shared across clients). Wi-Fi `associationTime` is not used. The probe never adds devices. Each source latches off when the reply has no data block; a timeout or `ClientError` is retried on the next poll, and an empty list stays enabled. Inactive rows are ignored, and a later row does not clear a value already parsed. On the EasyMesh fallback the association tables already read in that poll are reused. ([#300](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/300)).
- **C80 / C24 / MR515:** `get_mesh_nodes()` / `get_mesh_clients()` for EasyMesh. The firmware exposes the agent list on its plain-instruction channel (`?code=0&asyn=0`) as `mesh get_dev_list_all`, answered with a JSON payload behind the usual `00000` status header. The router itself is prepended as the `main_router` entry (LAN MAC/IP from the regular data blocks); agents use role `satellite_router` and fill `connect_type` (`wired`/`wireless` from `bridge_type`), `signal_level` (bar level), `client_num`, `web_access` (is the agent's own web UI reachable) and percent-decoded names. No `parent_macaddr` in this payload. `get_mesh_clients()` prepends the same controller AP (empty `clients` — not in this payload) and needs no per-AP round trip - the device list carries every agent's clients inline in `mesh_nclient_list`, and `MeshApClients.link_speed_24g/5g` keep the firmware integer (same field as C6U / MR; wired `link_speed_wire` is not mapped). A bare firmware error code returns `[]` and latches `_easymesh` off; a successful empty agent list still returns the controller; network errors propagate. ([#301](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/301)).
- **C6U / SG / AX72 / V1_11:** EasyMesh `MeshNode.connect_type` maps firmware `wire` → `wired` (same vocabulary as C80).
- **RE300 / RE315 (TplinkRE330Router):** `get_repeater_status()` reading the extender's own EasyMesh instruction channel: `wlan emesh get meshEnable` (mesh enable), `wlan emesh get status` (sync state and backhaul medium, mapped to the new `RepeaterStatus.backhaul_type`), `wlan getRootApRssi 2g/5g` (upstream AP signal per band, normalized to dBm; firmware `0` stays `None`), `main lan -gwlinkstatus` (internet reachability), `wlan getWirelessMac 2g/5g` and `wlan channel 2g/5g` (own radio identity per band; missing answers stay `None`) and `wlan emesh get frontNodeInfo` (upstream node IP/MAC when the backhaul is wired; wireless answers stay empty). The uplink identity is read from data block `32|N,0,0` (web UI: Network Map -> the connected-router icon): `RepeaterStatus.ssid_2g/5g` (full value after the first space, percent-decoded), `bssid_2g/5g` and the new `upstream_node_id`. Backhaul PSKs in the same block are deliberately not surfaced. A bare error on `wlan emesh` latches that group off; a unit with no emesh, RSSI or block 32 (e.g. TL-WR844N) latches the whole method. Older firmware (RE315 1.0.10 Build 220531) keeps RSSI / block 32 / radio after the emesh latch. ([#302](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/302)).
- **MR:** `get_lte_serving_cells()` from `WAN_LTE_LINK_CFG` + `LTE_NET_STATUS` (same stacks as `get_lte_status`). Band is the modem QMI NAS active-band value mapped to a 3GPP number (122 → B3). Returns the serving LTE anchor (`network_type` 3, including when the link reports LTE+); `[]` when not on LTE, the band is unknown, the channel is 0, or the act reply has no objects. RSRP / RSRQ / RSSI treat firmware `0` as unset. PCI and hex cell ID come from `LTE_CELL_LOCK` only while the lock is off and its EARFCN matches the serving channel; a missing object, empty reply, or HTTP error (incl. 500) latches that probe off for the client lifetime. C3200 / C50 / WR841 raise `NotImplementedError`. ([#303](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/303)).

### Fixed

- Wi-Fi client diagnostic sensors no longer pass deprecated `DeviceInfo.via_device`; they join the client device by MAC connection only, same as the tracker ([#486](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/486))
- Saving a client MAC allowlist no longer warns that `remove_config_entry_id` is deprecated. An empty client device is removed directly ([#487](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/487))
- **C6U / SG / AX72 / V1_11 / C5400X / C1200:** `get_vpn_status()` parses OpenVPN/PPTP `enabled` with the same `_status_flag` helper as Access Control / DHCP (synonyms like `enable`/`disable`, not only `on`). Missing, empty, null or unknown flags raise `ClientError` instead of reporting the service as off. `get_device_isolation().enable` stays `None` for an unreadable optional flag; `set_device_isolation()` raises `ClientError` on an unreadable write readback (so a disable can no longer look successful on `""` / `unknown`) and still raises `ClientException` when a valid stored flag does not match. ([#307](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/307)).
- **C6U / SG / AX72 / V1_11 / C5400X / C1200:** `get_vpn_status()` counts OpenVPN and PPTP clients independently and accepts bare lists, empty `{}`, and `{"list": [...]}` envelopes (same `_as_list` helper as reservations / VPN client tables). A missing or non-list `list` key raises `ClientError` instead of zeroing both protocols or counting dict keys. ([#308](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/308)).
- **C6U / SG / AX72 / V1_11:** `get_ipv4_status().lan_ipv4_dhcp_enable` stays `None` when the key is absent, empty, null or unrecognized (no longer `False` from a default `''`). Present `on`/`off`/`enable`/`disable` (and the usual yes/true/1 synonyms) parse to bool. Incomplete Access Control enable/mode and incomplete VPN client status (missing required flags, invalid MAC, `None` table, non-object row) raise `ClientError` instead of guessing disabled/blacklist/zero-MAC. VPN get/set accept bare lists and `{"list": [...]}` envelopes; access mode is case-insensitive. ([#305](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/305)).

## [2.52.1] - 2026-12-16

### Fixed

- Config and options flows no longer crash with `ValueError: unable to serialize schema` before the customization panel. `tracker_allowlist` is a normal string field; MAC parsing runs after submit ([#482](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/482))
- Offline client and mesh trackers no longer restore `in_zones` / `source_type` / `tracking_type` from the last state. Those belong to `ScannerEntity`; keeping a stale `in_zones: [zone.home]` made `person` prefer the router tracker over GPS after a restart ([#483](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/483))

## [2.52.0] - 2026-12-14

### Added

- Arabic (`ar`) UI translations for config flow, options, services, and entity names ([#480](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/480))
- Device page Delete removes a client the router no longer reports. The router, clients still in the host list, blocked clients, and mesh nodes from the last successful node list stay. After a failed mesh fetch, a satellite that still has a tracker stays until the next poll ([#229](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/229), [#414](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/414), [#479](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/479))
- Optional client MAC allowlist (`tracker_allowlist`). Leave it empty to create a device for every client. When it lists addresses, only those clients get a device tracker, Wi-Fi client diagnostic sensors, and a Blocked switch, and other client devices are removed on reload. A client on the blacklist keeps its Blocked switch. Use a stable MAC on this network, because a private or random address changes ([#472](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/472))
- **EX:** `get_status()` fills `internet_status` (lowercased `connStatusV4`), `conn_type`, `wan_ipv6_enabled`, and `wan_ipv6_addr` from `DEV2_ADT_WAN`. `get_ipv6_status()` is implemented on the EX JSON act path (no longer inherits the MR `WAN_IP_CONN` list crash). IPv6 / `connType` use a separate probe latched by `_ipv6_support` so a missing IPv6 attr does not disable multi-WAN `serviceType` selection. Verified against EX520v field names ([#298](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/298), [#295](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/issues/295)).

### Fixed

- **V1_11:** `authorize()` fetches the RSA public key on every login. These firmwares (Archer AXE75, AX55) generate a new key pair on boot, so a cached key made every later poll fail and counted toward the web UI lockout. Login errors now report a top-level `errorcode` plus `failureCount` / `attemptsAllowed` / `remainTime` when the firmware sends them ([#296](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/issues/296)).
- **SG:** over HTTPS, a firmware that rejects the encrypted login with `no such callback` and reports `SG CLS L1 STAGE2` / `EU CE RED` (Archer AX72 v1.0 1.4.5) switches that client to a plain form body. HTTP, and certified devices whose encrypted login succeeds, stay on `sign`/`data` ([#267](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/issues/267)).

## [2.51.0] - 2026-12-12

### Added

- Support for Mercusys Halo H50G ([#290](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/290)).
- Wireless repeater backhaul sensors (`get_repeater_status`): 2.4/5 GHz RSSI and RX/TX rates on the extender device; last successful reading kept across transient poll failures ([#467](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/467))
- Opt-in Wi-Fi password sensors (`support_wifi_passwords`): one diagnostic sensor per main / guest / IoT network and band from `get_wifi()`, state = last time the name or password changed (the stored time is kept across restarts; a state trigger still sees the sensor appear), attributes `ssid`, `password`, `wifi_qr` (`T:SAE` for WPA3-only). Password and QR stay out of the recorder, the restore state and backups, and remain in the live entity state. A blank key on an encrypted network keeps the last reading. If `get_wifi` is missing or raises, no sensors are added and the method is not polled again; a band that raises on its own is skipped the same way. Read every 10th poll in the regular login session ([#476](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/476))
- Wi-Fi client diagnostics when `status.devices` reports link fields (band, rates, RSSI, packets, online time): summary count plus opt-in per-client sensors, gated by capability rather than model name ([#467](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/467))
- `device_id` and `config_entry_id` in the `tplink_router_new_sms` event, so automations can tell which router received an SMS when several are configured ([#434](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/434), [#477](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/477))

### Changed

- Entity display names come from `translation_key` + `translations/*.json` (`entity` section in all locales: ar, en, bg, cs, es, fr, it, ja, nl, pl, pt, sk, sv, tr); hardcoded `name=` / `_attr_name` removed so locales can translate UI names without touching code ([#471](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/471) follow-up)
- Entity IDs stay English: `suggested_object_id` is pinned to the historical English labels (Flightradar24 [#265](https://github.com/AlexandrErohin/home-assistant-flightradar24/issues/265) pattern). Home Assistant does not rename existing entities; only new registrations use the pinned suggestion
- Port and VPN client switches use translation placeholders (`{port}`, `{name}`); shared keys (`port_connectivity`, `blocked`, `vpn_server`, …) identify the kind of entity, not a single instance

## [2.50.0] - 2026-12-02

### Added

- Optional EasyMesh client collection (`support_mesh_clients`): poll `get_mesh_clients()` and merge `ap_name` / `signal` onto tracked clients by MAC. Off by default because it costs an extra HTTP request per mesh AP each scan interval ([#468](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/468), [TP-Link-Archer-C6U#286](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/286), [TP-Link-Archer-C6U#270](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/270))
- Diagnostic `Internet status` sensor from `Status.internet_status` when the router reports it (C6U / SG / AX72 / V1_11 Network Map, C80/MR515 DNS detect, …); created only if non-`None` at setup ([#470](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/470), [TP-Link-Archer-C6U#287](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/287), [TP-Link-Archer-C6U#288](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/288))

### Fixed

- Options flow no longer crashes when opening Configure (`support_mesh_clients` default used missing `data_initial`)
- Mesh client polling is independent of mesh node polling; uses `MeshApClients` and the same None/list + safe-fetch contract as other optional payloads
- Setup enriches `status.devices` from the first `get_mesh_clients()` probe so `ap_name`/`signal` appear before the first interval
- Status sensor tests cover `internet_status` (helper field + include-when-present) so `_status_sensor_types` no longer AttributeErrors after [#470](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/470)
- **C6U / SG / AX72 / V1_11:** `get_status()` skips BE-series MLO secondary radio rows from `admin/wireless?form=statistics` (locally administered MAC + `UNKNOWN` type while MLO is active), so they no longer inflate `wifi_clients_total` or spawn rotating-MAC trackers; MAC keys are normalized across access-device / game_accelerator / statistics sources; `_map_wire_type` uses `elif` for the `wired` branch. ([HA #416](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/416)).
- **C5400X:** `TplinkC5400XRouter` accepts a plain local password (RSA PKCS#1 v1.5 via `login?form=login`, like the web UI); web-encrypted values (>= 200 chars) still pass through. `get_client()` after a PKCS#1 C1200 login turns on Traffic Monitor enrich when firmware model/hardware looks like C5400X. ([#252](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/issues/252)).
- **Provider:** `get_client()` raises `AuthorizeError` when `username` contains `@` (TP-Link ID email), with a hint to use `admin`/`user` and the local password.
- **C6U / C5400X / C1200:** `request()` reports plain LuCI answers with `errorcode` / `success: false` and no `data` block as `Response with error` (including the `errorcode`), instead of the misleading `Router didn't respond with JSON` ([#159](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/issues/159)).

## [2.49.0] - 2026-11-26

### Added

- Polish (`pl`) UI translations for config flow, options, and services ([#462](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/462))
- Added LTE info for Archer MR515 1.0 ([HA #437](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/437)).
- Added support for new firmware  for Archer MR600 v5 ([#281](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/281)).
- Added Archer NX500 v2.0 to the support list

### Fixed

- LTE RSRQ and SNR units are dB (not dBm); same for serving-cell RSRQ ([#464](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/464))
- Build `DeviceInfo` without dict-style access (HA 2026.11 dataclass / deprecation in 2026.12) ([#461](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/461))
- Fixes support for Mercusys MR60X v2.0 ([#460](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/460))
- Fixes for worker thread ([#459](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/459))
- Fix for Deco X50-5G Periodic unavailable entities ([#458](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/458))
- **C6U / SG:** when merging `smart_network` / `game_accelerator` onto a client already present in the primary access-device lists, `onlineTime` / `online_time` of `0` sets `Device.active = False` (stale wired rows after disconnect via AP, e.g. Archer AX53). ([HA #449](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/449)).

## [2.48.0] - 2026-11-22

### Fixed

- **C6U / AX72 / SG / V1_11:** `get_status()` parses `wan_ipv4_uptime` to `int | None` (empty / non-numeric become `None`), so a down WAN that answers `""` no longer breaks Home Assistant duration sensors. ([#279](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/279)).
- **C6U (TplinkRouter):** EasyMesh URLs match the other shortened `TplinkRouter` paths (`_url_easymesh_device_list` / `_url_easymesh_sclient_detail` without `operation=`; request data still carries it). When the stored URL already has `operation=read` (base / SG / V1_11), `mac=` is appended to the path as well. Tests: `TplinkRouter` / AX72 mocks expect paths without `&operation=read`; SG / V1_11 keep the embedded form. ([#277](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/277), [HA #447](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/447)).
- **Provider:** `get_client()` no longer returns `TplinkC1200Router` just because its `supports()` could read the RSA key. The check meant to skip it in the auto-detection loop never matched, so any router not claimed by an earlier client got an unverified C1200 client, and the login-checked C1200 fallback and the VR / XDR hint were never reached. ([#276](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/276)).
- **Deco:** `_retry_request()` now retries on any `requests.exceptions.Timeout` (connect *and* read), with exponential backoff, instead of only `ConnectTimeout`. `authorize()` refreshes RSA keys/session state on every attempt and, after exhausted retries, raises `ClientException` with a reboot hint (hung login while the web UI still works is a known Deco firmware stall). Default request timeout is 60s. After a `ClientError` (e.g. session evicted by another admin login), the next request re-authorizes once and retries. Same resilience applied to Deco E4R. ([HA #366](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/366)).

### Added

- Support for Mercusys Halo H60XR new Deco SG firmware ([#278](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/278), [HA #437](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/437)).

## [2.47.0] - 2026-11-18

### Added

- Access Control: an "Access Control" switch, a "Blocked" switch per client device (disabled by default) and the `block_device` / `unblock_device` services, on Archer C80 / C24 and the C6U / SG family (`tplinkrouterc6u` 5.41.0). Blocking only edits the blacklist and never turns Access Control on or changes its mode ([#417](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/417)) ([#452](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/452), [TP-Link-Archer-C6U#271](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/271), [#273](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/273), [#275](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/275))
- WAN/LAN port link sensors via `get_port_status()` → `RouterPortStatus` on C6U / SG / V1_11 firmwares (e.g. Archer BE230) ([TP-Link-Archer-C6U#274](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/274))
- Added support for TP-Link PGW2440 v1.0
- Added support for TP-Link RE235BE v1.0
- Added support for TP-Link RE365 v1.0

### Fixed

- Provide `DeviceInfo` with MAC connection for client trackers (HA 2026.11 `ScannerEntity` changes); `tracker_as_device` now only nests clients under the router ([#440](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/440))
- Complete missing `send_sms` service translations (`bg`, `cs`, `fr`, `it`, `ja`, `pt`, `sk`)
- **EX EasyMesh:** restore Wi‑Fi/wired clients and LAN MAC/IP on controller firmwares where `DEV2_HOST_ENTRY` / `DEV2_ADT_LAN` are empty (e.g. VX231v); stop re-probing missing association OIDs on every poll (e.g. EX920) ([TP-Link-Archer-C6U#265](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/265), [#264](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/264))

## [2.46.0] - 2026-11-13

### Added

- Added TP-LINK RE705X v1.0 to supported router list
- Added TP-LINK TL-WDR7660 3.0.10 to supported router list

### Fixed

- Port link speed sensor attributes for router ports (`RouterPortStatus`, e.g. Archer C5400X); switch ports (`PortStatus`) unchanged ([#439](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/439))

## [2.45.0] - 2026-10-31

### Added

- TP-LINK RE505X v1.0 to supported list
- TP-LINK XGB834v v1.1 to supported list

### Fixed

- Replace deprecated `DeviceRegistry.async_get_device` with config-entry-scoped lookups for `via_device_id` ([#438](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/438))
- Resolve service target devices without deprecated `DeviceEntry.config_entries`
- Retry setup with `ConfigEntryNotReady` when the router is temporarily unreachable (e.g. after a power cut); bad credentials still fail without retry ([#433](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/433))

## [2.44.0] - 2026-10-17

### Added

- WAN Uptime sensor (`wan_ipv4_uptime` / Internet Uptime from the router UI), created only when the device reports the value ([#429](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/429))
- **RE500X / RE505X / RE813XE / RE700X:** routers RE500X/RE505X/RE813XE/RE700X family now accept the **plaintext** password directly ([#245](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/245)).
- **MR / VR:** added `cpu_usage` and `mem_usage` ([#242](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/242)).

### Fixed

- **RE813XE / RE700X:** CPU/memory polling recovers after transient failures ([#244](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/244)).

## [2.43.0] - 2026-10-06

### Added

- LED Enable/Disable switch for TL-SG family ([#419](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/419))
- Added Mercusys MB118-4G v1.0 and TP-LINK Archer BE450 v1.0 to supported list
- Added TP-LINK EX220-G2u v1 to supported list
- Option `support_serving_cells` (default on) to enable/disable LTE serving cells probing, like `support_vpn`

### Fixed

- Replace deprecated `DeviceInfo.via_device` with `via_device_id` for mesh satellites and `tracker_as_device` clients ([#423](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/423))
- Show the router username on the first setup form so non-admin accounts can authenticate without a failed admin login first ([#408](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/408), [#422](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/422))

## [2.42.0] - 2026-10-02

### Added

- Supports for extenders RE700X and RE813XE v1.6

### Changed

- Create status sensors and Wi‑Fi/MLO switches only when the device reports a non-`None` value for that field (avoids forever-unavailable entities on devices that lack Wi‑Fi/WAN/CPU metrics)

## [2.41.0] - 2026-09-28

### Added

- EasyMesh: one `device_tracker` per mesh node (main router included), with a Home Assistant device per satellite linked through `via_device` / `parent_mac`; deco-compatible attributes (`device_type`, `device_model`, `connection_type`) and `signal_level` (bar level, not dBm `signal`) ([#402](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/402), [#212](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/212))
- Mesh node backhaul sensors (signal 2.4/5 GHz, RX/TX 2.4/5 GHz, internet status) on the #402 node devices; created only when a node reports that metric ([#403](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/403))
- Per-band host MLO wifi switches (2.4G / 5G / 6G) via `Status.wifi_mlo_*_enable` and `Connection.HOST_MLO_*` — for EX-family routers that expose `mloEnable` ([#412](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/412), [TP-Link-Archer-C6U#226](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/226))
- Added Archer GE800 v1.0, Archer VR1600v v1, and EX920 v1.0 to supported list

### Fixed

- Probe `get_mesh_nodes` during setup so mesh trackers appear immediately, not after the first poll interval
- Restore mesh trackers from the entity registry after a Home Assistant restart
- Keep last-known mesh attributes (and mark `status` disconnected) when a node drops out of the list
- Align satellite `connections` MAC format with the coordinator; stop mutating state inside `ip_address`
- Mesh backhaul sensor `unique_id` includes the config-entry unique id (safe with multiple routers); skip nodes without a MAC; skip backhaul sensors when device tracking is disabled

## [2.40.0] - 2026-09-16

### Added

- **EX:** IoT / 6G / MLO support — `CLIENT_TYPES` for `X_TP_LanConnType` 5–6/8–10, `Status` band enables (`iot_*`, `wifi_6g_*`, `wifi_mlo_*`), `Connection.HOST_MLO*`, and `set_wifi` via `ioTssidEnable` / `mloEnable`; unknown conn types map to `Connection.UNKNOWN` and still count ([#226](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/226), [HA #362](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/362)).
- **C6U / LuCI:** `set_ewan_connect(enable)` renews/releases the Ethernet WAN DHCP lease via `wan_ipv4_dynamic` (`operation=renew` / `release`); `Status.ewan_connected` from `conn_status` when `wan_ipv4_conntype` is `dhcp` ([#230](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/230)).
- **C80:** `set_ewan_connect(enable)` brings Ethernet WAN up/down via `wan -linkUp` / `wan -linkDown` (`code=0`); `Status.ewan_connected` from WAN block `status` (`None` if the field is absent) ([#227](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/227)).
- Added MR60X 2.0 to supported list

### Fixed

- **MR / VR:** `_merge_response` keeps values that contain `=` (e.g. SMS `content` with a URL query) by splitting each line on the first `=` only ([#231](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/231)).
- **TL-SG108E:** `get_status()` fills `lan_ipv4_addr` from IP settings (`ipStr` / `ip`); lookup is best-effort so a failed IP page does not break port aggregates ([#229](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/229)).
- **RE330 / C80:** when a router rejects an encrypted data body with `00006` (TL-WR844N and similar), retry the same request as plaintext and keep using plaintext for later calls; RE330 also falls back to DHCP-based status when device block `13` is absent ([#59](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/issues/59)).

## [2.39.0] - 2026-09-08

### Added
- Two-step config flow: host/credentials first, then optional features (VPN, trackers, DHCP reservations, and related settings) on a second step; credentials are validated before the custom step ([#404](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/404))
- Option to give each tracked client its own device entry (`tracker_as_device`, off by default) - tracked clients currently only get a device card if another integration already registered a device sharing their MAC, otherwise they're bare entities easy to overlook. Disabling the option later does not delete existing device-registry entries ([#397](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/397))
- DHCP reservations diagnostic sensor and `add_reservation` / `delete_reservation` services for supported c6u-family routers, with opt-in `support_dhcp_reservations` (default on) ([#405](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/405))
- E-WAN connect switch (DHCP Renew/Release) for MR/EX-family routers that report Ethernet WAN status ([#407](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/407))

## [2.38.0] - 2026-09-02

### Added
- TL-SG108E (and other clients with `get_port_status`) port monitoring: per-port link binary sensors and negotiated speed sensors with diagnostic attributes ([#394](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/394))
- Resilient data polling: configurable `scan_retries` / `scan_backoff`, async retries that do not hold the router lock during backoff, and non-fatal SMS inbox fetch ([#384](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/384))
- Switch to enable/disable the LAN IPv4 DHCP server on supported c6u-family routers ([#395](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/395))
- Configurable `scan_pause` (minutes; `0` = never auto re-enable) for the "Router data fetching" switch ([#139](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/139), [#400](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/400))
- Configurable `offline_timeout` grace period for device trackers when a client disappears from the router list ([#215](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/215), [#400](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/400))

### Fixed
- An offline/unreachable router no longer aborts setup of other TP-Link Router config entries; client discovery failures are isolated the same way ([#386](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/386), [#400](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/400))
- Device trackers keep last-known hostname/IP (and restored attributes) so events and entity names stay meaningful when the router reports blank values
- Port status refresh is gated like LTE (`port_status is not None`); shared port helpers and diagnostic entity metadata
- Permanent auth failures are not retried; session timeouts and similar transient errors are

## [2.37.0] - 2026-08-29

### Added
- Option to enable/disable device trackers per router (`support_tracker`) for setups with multiple routers (e.g. WAN router + separate AP), to avoid duplicate device entries ([#390](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/390))
- Async lock so switch actions, reboot, SMS send, and coordinator polling do not race on the same router session ([#392](https://github.com/AlexandrErohin/home-assistant-tplink-router/pull/392))

### Fixed
- Device trackers default to enabled when the option is missing (existing installs keep trackers) after the non-AP customisation work
- `send_sms` service now uses the same locked request path as other router actions
- Fixed MR / EX SMS (and USSD on MR): embedded `\n` / `\r` no longer corrupt the wire format; invalid newlines in phone numbers raise `ClientException` ([home-assistant-tplink-router#389](https://github.com/AlexandrErohin/home-assistant-tplink-router/issues/389))
- Fixed MR200 LTE: `get_lte_status()` correctly casts CGI string fields so LTE sensors (`network_type`, `sim_status`, signal level, statistics) work as expected ([TP-Link-Archer-C6U#214](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/214))
- Fixed C6U wifi: `get_wifi()` no longer crashes when firmware reports channel as `'auto'` ([TP-Link-Archer-C6U#202](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/pull/202), [#201](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/issues/201))

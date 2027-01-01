# Tp-Link router integration for Home Assistant (supports also Mercusys router)
[![version](https://img.shields.io/github/manifest-json/v/AlexandrErohin/home-assistant-tplink-router?filename=custom_components%2Ftplink_router%2Fmanifest.json&color=slateblue)](https://github.com/AlexandrErohin/home-assistant-tplink-router/releases/latest)
[![Marketplace](https://img.shields.io/badge/Marketplace-Default-orange.svg?logo=HomeAssistantCommunityStore&logoColor=white)](https://www.home-assistant.io/integrations/marketplace/)
[![Community Forum](https://img.shields.io/static/v1.svg?label=Community&message=Forum&color=41bdf5&logo=HomeAssistant&logoColor=white)](https://community.home-assistant.io/t/custom-component-tp-link-router-integration)
![Stars](https://img.shields.io/github/stars/AlexandrErohin/home-assistant-tplink-router?style=social)
![Downloads](https://img.shields.io/github/downloads/AlexandrErohin/home-assistant-tplink-router/total)

Home Assistant component for TP-Link and Mercusys routers administration based on the [TP-Link Router API](https://github.com/AlexandrErohin/TP-Link-Archer-C6U)

> [!WARNING]
> A router firmware update can break the integration. First try [re-detecting the API client](#after-firmware-update). If that still fails, open an issue with the router model, hardware and firmware versions. 

> [!WARNING]
> Please temporarily disable the integration before accessing the router admin page. TP-Link admin page only allows one user at a time. This integration will log you out of the admin page every time it scans for updates (every 30s by default).

See [Supported routers](#supports)

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="https://raw.githubusercontent.com/AlexandrErohin/home-assistant-tplink-router/master/docs/media/sensors.jpg" alt="Flightradar24 map card" width="100%">
    </td>
    <td width="50%" valign="top">
      <img src="https://raw.githubusercontent.com/AlexandrErohin/home-assistant-tplink-router/master/docs/media/configuration.jpg" alt="Flightradar24 tracking card" width="100%">
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="https://raw.githubusercontent.com/AlexandrErohin/home-assistant-tplink-router/master/docs/media/diagnostic.jpg" alt="Flightradar24 sensors" width="100%">
    </td>
  </tr>
</table>

## Components
### Events
 - tplink_router_new_device: Fired when a new device appears in your network
 - tplink_router_device_offline: Fired when a device becomes offline
 - tplink_router_device_online: Fired when a device becomes online
 - tplink_router_new_sms: Fired when a new sms received by LTE router
### Buttons
 - Router Reboot
 - Clean up clients — run a manual cleanup or simulation for this router (see [Automatic client cleanup](#automatic-client-cleanup)).

### Switches
 - Router data fetching - you may disable router data fetching before accessing the router, so it wont logging your out.
If you forget to enable it back - it would be automatically enable after the configured `scan_pause` minutes (default 20; set to `0` to keep fetching disabled until you turn the switch on again)
 - 2.4Ghz host wifi Enable/Disable
 - 5Ghz host wifi Enable/Disable
 - 6Ghz host wifi Enable/Disable
 - 2.4Ghz / 5Ghz / 6Ghz host MLO wifi Enable/Disable (EX-family with `mloEnable`; 5G/6G entities are created only when `get_status` reports `wifi_mlo_5g_enable` and `wifi_mlo_6g_enable`)
 - 2.4Ghz guest wifi Enable/Disable
 - 5Ghz guest wifi Enable/Disable
 - 6Ghz guest wifi Enable/Disable
 - 2.4Ghz IoT wifi network Enable/Disable
 - 5Ghz IoT wifi network Enable/Disable
 - 6Ghz IoT wifi network Enable/Disable
 - Automatic client cleanup (off by default) — enable scheduled cleanup without reloading the integration.
 - Allow rediscovery of removed clients (on by default) — allow previously removed MAC addresses to be rediscovered when reported online again.
 - VPN Client (for some routers)
 - Control VPN Server List (for some routers)
 - LAN IPv4 DHCP Server Enable/Disable (for some routers)
 - E-WAN connect (for MR/EX-family routers with Ethernet WAN) — on = DHCP Renew, off = DHCP Release; useful to reset a stuck WAN link after reboot
 - LED Enable/Disable (for TL-SG family)
 - Access Control Enable/Disable (Archer C80 / C24 and the C6U / SG family) — turns the router's Access Control on or off and keeps its blacklist/whitelist mode as set on the router
 - Blocked, one per client device (disabled by default; enable the ones you need on the client's device page) — on adds the device to the Access Control blacklist, off removes it. It only edits the blacklist: the router blocks listed devices while Access Control is on and in blacklist mode

Wi‑Fi, VPN, DHCP, E-WAN, LED and Access Control switches are created only when the device supports them (status field / API method present). Access Control is checked once at setup: if the router does not answer it, the switches and services are not created. The Blocked switches need the device tracker (option "Support device tracker").

> [!WARNING]
> The Access Control switch keeps the router's mode. If the router is in whitelist mode, turning it on blocks every device that is not on the whitelist, which can include the Home Assistant host. A Blocked switch can also block the Home Assistant host itself, so the integration loses the router until you unblock it in the router's web page.

> [!WARNING]
> Disabling the LAN IPv4 DHCP server can leave clients without an IP address (including the Home Assistant host, if it uses DHCP). Prefer static addresses or another DHCP server before turning this switch off.

### Sensors
Status sensors (client counts, CPU/memory, WAN/LAN addresses, …) are created only when the device reports a non-`None` value for that metric:
 - Total amount of wired clients
 - Total amount of IoT clients
 - Total amount of host wifi clients
 - Total amount of guest wifi clients
 - Total amount of all connected clients
 - CPU used
 - Memory used
 - Connection Type
 - WAN Uptime (Internet connection duration in seconds; useful to detect WAN reconnects)
 - WAN IPv4 Address
 - LAN IPv4 Address
 - DHCP Reservations (count; full lease list in attributes — on routers with `get_ipv4_reservations`, when enabled in options)
 - Wireless repeater backhaul: 2.4/5 GHz RSSI and RX/TX PHY rates on the extender's own device when reported
 - Wi-Fi client count and opt-in per-client link diagnostics (band, RX/TX rate, RSSI, packets, online time) when the router reports those fields on `status.devices` (any model; no model hardcode)
 - Mesh node backhaul (Deco / EasyMesh with backhaul metrics): signal 2.4/5 GHz, RX/TX rate 2.4/5 GHz, internet status — one diagnostic sensor per reported metric, on the mesh node device from the tracker platform (only when device tracking is enabled)
 - Mesh node connected clients: diagnostic `Connected clients` sensor on each mesh node device when that node reports `client_num`. Zero is a valid count. The sensor is skipped when the router omits the field (for example Deco). Requires device tracking
 - Wi-Fi password (opt-in, routers with `get_wifi`): one diagnostic sensor per main, guest and IoT network, per band. The state is the time the network name or password last changed. Attributes: `ssid`, `password`, `wifi_qr` (`WIFI:T:SAE` for WPA3-only, `WIFI:T:WPA` for WPA2 and mixed WPA2/WPA3, `WIFI:T:WEP` for WEP), `network`, `band`, `enabled`, `hidden`, `channel` (the main-network radio channel for that band, including on guest/IoT sensors; empty when the band is on Auto). `password` and `wifi_qr` are in the live entity state, so a dashboard can show them, and they go out on `state_changed`. They are not in the recorder, not in the restore state (`.storage/core.restore_state`) and not in backups. The change time and a salted hash of name and password are stored (`.storage/tplink_router.wifi_password_changes.<entry_id>`, deleted with the integration entry) so a restart still shows the original time. A state trigger still fires when the sensor first appears; ignore `from_state is none` (see the example below). A blank key on an encrypted network keeps the last reading. Sensors are added, and `get_wifi` is called, only when the method exists and the setup read does not raise; if it raises, the method is not polled again. A band that raises on its own is skipped the same way, and the bands that answered stay. Read every 10th poll (~5 minutes at the default 30 s interval) in the same login session as the regular poll. MLO enable switches have no separate `get_wifi` form, so they do not get a password sensor.

The following router-scoped diagnostic sensors are available when the cleanup runtime is initialized (see [Automatic client cleanup](#automatic-client-cleanup)):
 - Cleaned clients — distinct MAC addresses with confirmed Home Assistant removals.
 - Excluded clients — removed MAC addresses currently excluded from rediscovery.
 - Excluded clients currently online — excluded addresses reported online; unavailable when the required observation is unreliable.

For LTE Routers
- LTE Enabled
- LTE Connection Status
- LTE Network Type
- LTE SIM Status
- LTE Total Statistics
- LTE Current RX Speed
- LTE Current TX Speed
- Unread SMS
- LTE Signal Level
- LTE RSRP
- LTE RSRQ
- LTE SNR
- LTE ISP Name

LTE serving cell, when "Include LTE serving cells sensors" is on (routers with `get_lte_serving_cells`; currently EX/NX in the pinned library)
- Active Bands
- LTE Anchor Band, E-ARFCN, RSRP, RSRQ; DL bandwidth and frequency where the router reports them
- LTE Anchor PCI and Cell ID (decimal ECI: eNodeB ID × 256 + cell). Unavailable when the library does not fill `pci` / `cell_id`
- NR PCI and Cell ID (NCI). Unavailable when the library does not fill `pci` / `cell_id`
- 5G NR and LTE CA cell sensors

### Binary Sensors
For devices with `get_port_status` (e.g. TL-SG108E, Archer C5400X):
 - Per-port connectivity (link up/down)

### Port Sensors
For devices with `get_port_status` (e.g. TL-SG108E, Archer C5400X):
 - Per-port negotiated link speed (Mbps). Switch ports (`PortStatus`, e.g. TL-SG108E) keep attributes for duplex, enabled, auto-negotiation, configured speed/duplex, flow control, LAG and TX/RX packet counters; router ports (`RouterPortStatus`, e.g. Archer C5400X) expose `negotiated_duplex` only

### Device Tracker
 - Track connected to router devices by MAC address with connection information
 - On EasyMesh networks, one tracker per mesh node (the main router included), carrying the node's model, role, uplink type, client count and the MAC of the node it uplinks through

Mesh node trackers appear only when the router reports an EasyMesh (or Deco mesh) network and the installed `tplinkrouterc6u` exposes `get_mesh_nodes`; otherwise nothing is created and nothing is logged. Their attributes reuse the names `ha-tplink-deco` publishes (`device_type`, `device_model`, `connection_type`), so a dashboard or card written for one works for the other. The uplink quality is published as `signal_level`, a 1 to 3 bar level, rather than as `signal`, which for clients is a dBm value.

Extenders with the repeater status API report RSSI in dBm and RX/TX PHY rates in Mbit/s from the extender's perspective. These sensors are independent of EasyMesh and device tracking. Each sensor is added when its metric is first reported and becomes unavailable if the band disconnects or the reading is missing. A transient poll failure keeps the last successful reading.

Routers that fill per-client Wi-Fi link fields on the device list expose a Wi-Fi client count (with a live `clients` attribute) and optional per-client diagnostic sensors. Sensors appear when any client reports diagnostics — not by model name. Per-client sensors need device tracking enabled; enable them from the client device's settings. Link rates are in Mbit/s, RSSI in dBm, and online time in seconds. Per-client sensors become unavailable when the router drops the client from its Wi-Fi list. The reported list can include clients reached through an extender.

On Deco meshes that report per-band backhaul, diagnostic sensors are added to each satellite (and internet status to any node that reports it) for signal and RX/TX rates on 2.4/5 GHz. A sensor is created only after that node reports the metric, so EasyMesh nodes and the main router's empty backhaul fields do not produce always-`unknown` entities. When a node reports `client_num`, a Connected clients sensor is added on that node device, including a count of zero. Deco currently omits `client_num`, so those nodes do not get this sensor. These sensors share the mesh node devices created by the trackers and are skipped when device tracking is disabled in the integration options.

When using multiple routers (for example, a WAN router and a separate access point), you can disable device trackers for the non-AP router in the integration options to avoid duplicate device entries.

`offline_timeout` (seconds, default `0`) keeps a device marked home for a grace period after it disappears from the router's client list, which reduces false "not home" flips for phones that briefly drop Wi‑Fi to save battery. `0` means mark offline immediately (previous behavior). The grace period applies only when the MAC leaves the client list; if the router still lists the device with `active=false`, it is marked offline immediately.

To find your device - Go to `Developer tools` and search for your MAC address - you’ll find sensor like `device_tracker.YOUR_MAC` or `device_tracker.YOUR_PHONE_NAME`.

Each tracked client gets a device entry linked by MAC (so it can merge with devices from other integrations). Enable "Nest each tracked client under the router device" in the integration options if you also want those client devices nested under the router via `via_device_id`; it's off by default. Turning the option off later does not delete already-created device-registry entries — remove them manually in Devices if you no longer want them.

Optional client MAC allowlist (empty by default) creates a client device, Wi‑Fi client diagnostics and a Blocked switch only for the listed addresses. Leave it empty to track every client. After you save a non-empty list, other client devices from this integration are removed on reload. A client already on the Access Control blacklist keeps its Blocked switch so you can unblock it. Mesh nodes and the router itself are not filtered. Use a stable MAC on this network: a private or random address will change and fall out of the list.

It will also fire Home Assistant event when a device connects to router

### Services
 - Send SMS message - Available for MR and EX LTE routers
 - Read SMS inbox (`tplink_router.get_sms`) — same LTE routers; response-only action
 - Add DHCP Reservation (`tplink_router.add_reservation`) — available on c6u-family routers that implement `add_ipv4_reservation` (when enabled in options)
 - Delete DHCP Reservation (`tplink_router.delete_reservation`) — same routers with `delete_ipv4_reservation`
 - Block device (`tplink_router.block_device`) — adds a MAC address (and an optional name) to the Access Control blacklist; it does not turn Access Control on or change its mode
 - Unblock device (`tplink_router.unblock_device`) — removes a MAC address from the Access Control blacklist

Many router models expose a read-only DHCP reservations sensor via `get_ipv4_reservations` even when add/delete actions are not supported. Disable "Include DHCP reservations..." in the integration options to skip polling and hide the sensor/services.
### Notification
#### Device events
To receive notifications of appearing a new device in your network, or becoming device online\offline add following lines to your `configuration.yaml` file:
```yaml
automation:
  - alias: "New network device"
    trigger:
      platform: event
      event_type: tplink_router_new_device
    action:
      service: notify.mobile_app_<device_name>
      data:
        content: >-
          New device appear {{ trigger.event.data.hostname }} with IP {{ trigger.event.data.ip_address }}
```
Available events:
 - tplink_router_new_device: Fired when a new device appears in your network
 - tplink_router_device_offline: Fired when a device becomes offline
 - tplink_router_device_online: Fired when a device becomes online

All available fields in `trigger.event.data`:
- hostname
- ip_address
- mac_address
- connection
- band
- packets_sent
- packets_received
- up_speed
- down_speed
- tx_rate
- rx_rate
- online_time
- traffic_usage
- signal
- channel (Wi-Fi clients on the router itself, when the Wi-Fi password sensors are on and the band has a fixed channel; mesh-satellite clients are omitted only when EasyMesh client collection has filled `ap_name` without a leading `*`)

#### Wi-Fi password changed
```yaml
triggers:
  - trigger: state
    entity_id: sensor.tp_link_router_guest_2_4ghz_wi_fi_password
    not_from: [unavailable, unknown]
conditions:
  - condition: template
    value_template: "{{ trigger.from_state is not none }}"
actions:
  - action: notify.mobile_app_phone
    data:
      title: Guest Wi-Fi password changed
      message: "{{ state_attr(trigger.entity_id, 'ssid') }} got a new password at {{ as_local(as_datetime(trigger.to_state.state)).strftime('%H:%M') }}."
```
The condition skips the first state after a restart or reload, when Home Assistant has no previous state. `not_from` does not cover that case: the old state is `none`, not `unavailable` or `unknown`. The message leaves the password out on purpose: a push notification passes through an outside service.

#### SMS events for MR and EX LTE routers
To receive notifications of receiving a new sms add following lines to your `configuration.yaml` file:
```yaml
automation:
  - alias: "New sms"
    trigger:
      platform: event
      event_type: tplink_router_new_sms
    condition:
      - condition: template
        value_template: "{{ trigger.event.data.device_id == 'your_router_device_id' }}"
    action:
      service: notify.mobile_app_<device_name>
      data:
        content: >-
          A new SMS from {{ trigger.event.data.sender }} wth text: {{ trigger.event.data.content }}
```
Available events:
 - tplink_router_new_sms: Fired when a new sms received by LTE router

All available fields in `trigger.event.data`:
- sender
- content
- received_at
- device_id: registry id of the router that received the SMS, the same id the `send_sms` action takes in `device`. `null` when that router is not in the device registry
- config_entry_id: config entry id of that router

### Send SMS for MR and EX LTE routers
To send SMS add following lines to your automation in yaml:
```yaml
...
action:
  - service: tplink_router.send_sms
    data:
      number: "+1234567890"
      text: "Hello World"
      device: pass_tplink_router_device_id_here
```

Device id is required because user may have several routers that could send SMS - so you need to select the needed router.
You can get the ID from the URL when you visit the tplink device page

### Read SMS inbox for MR and EX LTE routers
`tplink_router.get_sms` returns the messages the library can list from the selected router, as a response-only action. The `device` field is required to choose the router; `unread_only` is optional and defaults to `false`. Each message includes a `message_id` derived from that router, sender, content, and received time. Marking a message read does not change `message_id`. The id is a content fingerprint, not a unique mailbox key: two messages with the same sender, time, and text share an id. Inbox retrieval also lets automations recover messages received while Home Assistant was stopped.

EX / NX routers return every inbox page. MR routers still return only the first inbox page, and `unread_only` filters that page. An unread message on a later MR page is omitted. A failed lookup or a router that cannot read SMS raises an error; an empty `messages` list means the listed inbox (or the unread subset of it) was empty.

Turning off **Router data fetching** pauses polling only. This action still logs in to the router, so pause automations that call it before opening the router admin page.

```yaml
actions:
  - action: tplink_router.get_sms
    data:
      device: your_router_device_id
      unread_only: true
    response_variable: sms_inbox
```

The response has a `messages` list. Each record contains `message_id`, `sender`, `content`, `received_at`, and `unread`.

## Installation

### Marketplace (recommended)

Starting with Home Assistant 2026.11, the Home Assistant Community Store (HACS) is built into Home Assistant as the [Marketplace](https://www.home-assistant.io/integrations/marketplace/). Nothing needs to be downloaded or installed first. On earlier Home Assistant versions, the same store is still provided by [HACS](https://hacs.xyz/), which must be installed first, or the integration can be installed [manually](#manual).

Installing via the Marketplace (or HACS) is recommended because it tracks new releases and shows them in the Home Assistant Updates dashboard.

<a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=AlexandrErohin&repository=home-assistant-tplink-router&category=integration" target="_blank"><img src="https://my.home-assistant.io/badges/hacs_repository.svg" alt="Open your Home Assistant instance and open a repository inside the Marketplace." /></a>

Or install from the UI:

1. Go to <b>Settings</b> → <b>Marketplace</b> (on Home Assistant 2026.10 or older: open <b>HACS</b>).
2. Search for `TP-Link Router` and open it.
3. Click <b>Install</b> (or <b>Download</b> in HACS), then restart Home Assistant if prompted.

### Manual

1. Locate the `custom_components` directory in your Home Assistant configuration directory. It may need to be created.
2. Copy the `custom_components/tplink_router` directory into the `custom_components` directory.
3. Restart Home Assistant.

## Configuration
TP-Link Router is configured via the GUI. See [the HA docs](https://www.home-assistant.io/getting-started/integration/) for more details.

The default data is preset already.

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="https://raw.githubusercontent.com/AlexandrErohin/home-assistant-tplink-router/master/docs/media/config_flow_step_1.jpg" alt="Flightradar24 map card" width="100%">
    </td>
    <td width="50%" valign="top">
      <img src="https://raw.githubusercontent.com/AlexandrErohin/home-assistant-tplink-router/master/docs/media/config_flow_step_2.jpg" alt="Flightradar24 tracking card" width="100%">
    </td>
  </tr>
</table>

1. Go to the <b>Settings</b>-><b>Devices & services</b>.
2. Click on `+ ADD INTEGRATION`, search for `TP-Link Router`.
3. Fill Login (default `admin`; some routers use `user`) and Password.
4. Click `SUBMIT`

If you got an error please try to use HTTPS connection first

NOTE!
1. If you use `https` connection - for most routers turn on "Local Management via HTTPS" (advanced->system->administration). Some models (e.g. Archer NX200) already accept local HTTPS without enabling Remote Management via HTTPS.
2. If you use `https` connection to your router you may get error `certificate verify failed: EE certificate key too weak`. To fix this - unset `Verify ssl`
3. Use Local Password which is for Log In with Local Password. Login with TP-LINK ID doesnt work

<img src="https://raw.githubusercontent.com/AlexandrErohin/home-assistant-tplink-router/master/docs/media/router.png" width="30%">

4. If you got error - `check if the default router username is correct` The default username for most routers is `admin`. Some routers (e.g. Archer NX200) use `user` instead — try Login `user` with your normal Local Password.
5. If you got error - `use web encrypted password instead` Read [web encrypted password](#encrypted_pass)
6. The TP-Link Web Interface only supports upto 1 user logged in at a time (for security reasons, apparently). So you will be logged out from router web interface when the integration updates data

### Archer NX200 (and similar EX / 5G routers)
If setup fails with HTML/welcome-page responses or login errors while the router is reachable:

1. Host: `https://192.168.x.1` (not `http://`)
2. Login: `user` (not `admin`)
3. Password: normal Local Password (web encrypted password is not needed)
4. Verify SSL: off

Remote Management via HTTPS can stay off — local HTTPS access is enough.

### <a id="encrypted_pass">Web Encrypted Password</a>
If you got error - `use web encrypted password instead. Check the documentation!`
1. Go to the login page of your router. (default: 192.168.0.1).
2. Type in the password you use to login into the password field.
3. Click somewhere else on the page so that the password field is not selected anymore.
4. Open the JavaScript console of your browser (usually by pressing F12 and then clicking on "Console").
5. Type `document.getElementById("login-password").value;`
6. Copy the returned value as password and use it.

### Edit Configuration
You may edit configuration data like:
1. Router url
2. Password
3. Scan interval
4. Scan retries (1–10; default 3) — how many times a failed data poll is retried
5. Scan backoff (0.1–30s; default 1.0) — delay between retries, grows with each attempt
6. Scan pause (0–1440 minutes; default 20) — how long "Router data fetching" stays off before auto re-enable (`0` = never auto re-enable)
7. Offline timeout (0–86400 seconds; default 0) — grace period before a missing device tracker goes offline
8. Verify https
9. Include support for VPN server/client (enable/disable VPN status polling and related VPN entities)
10. Include device trackers (disable for non-AP routers to avoid duplicate entries)
11. Nest each tracked client under the router device (off by default; clients always get a MAC-linked device; disabling later does not remove already-created device cards)
12. Client MAC allowlist (empty = every client) — only listed MACs get a client device, Wi‑Fi client diagnostics and a Blocked switch; other client devices from this integration are removed on reload; a blacklisted client keeps its Blocked switch; use a stable MAC on this network
13. Include DHCP reservations sensor and add/delete services (default on)
14. Include LTE serving cells sensors (default on; disable to skip probing/polling on routers without this feature)
15. Read Wi-Fi network names and passwords (default off) — adds the Wi-Fi password sensors above
16. Clean up offline clients with locally administered MAC addresses (Home Assistant only) — off by default
17. Allow cleanup based on observed absence (list completeness and dynamic references not guaranteed) — off by default
18. Simulation mode — on by default
19. Offline delay in seconds (86400 = 24 hours) — must be positive
20. Stay logged in to the router between updates (default off) — one login is reused by later polls instead of a login and logout every time. Try it if the router's memory use grows or it becomes unreachable while the integration is polling. Home Assistant then counts as the logged-in user all the time; turn "Router data fetching" off to log it out before you open the web interface

See [Automatic client cleanup](#automatic-client-cleanup) for activation and safety details.

Transient poll failures (timeouts, dropped connections, session expiry) are retried automatically. Authorization failures (wrong password / HTTP 401) are not retried. A failing SMS mailbox fetch does not fail the whole update.
An unreachable router during setup fails only that config entry (`Failed to set up`) and does not block other TP-Link Router entries.

To do that:

1. Go to the <b>Settings</b>-><b>Devices & services</b>.
2. Search for `TP-Link Router`, and click on it.
3. Click on `CONFIGURE`
4. Edit the options you need and click `SUBMIT`

### Automatic client cleanup

Phones and other clients may create multiple locally administered MAC addresses (for example through Wi-Fi privacy features). Their old Home Assistant devices and entities can remain after the addresses are no longer used. Optional cleanup removes eligible obsolete client devices and their associated entities **from Home Assistant only**. It does not delete router records, change the router blacklist, or disconnect devices from the network. Globally administered MAC addresses are not cleanup candidates.

#### Configuration

Find these options under the router's **Configure** dialog:

| Option | Default | Description |
| --- | --- | --- |
| Clean up offline clients with locally administered MAC addresses (Home Assistant only) | Off | Enable the cleanup rule and its observation timers. |
| Allow cleanup based on observed absence (list completeness and dynamic references not guaranteed) | Off | Explicitly accept the assumption that a client absent from the reported active-client list may be offline, and the limitations of static reference checks. Without this opt-in, real deletion stays disabled. |
| Simulation mode | On | Calculate candidates without deleting devices. |
| Offline delay in seconds | 86400 (24 hours) | Require a continuously observed offline interval strictly longer than this positive duration. This is independent of the device tracker's `offline_timeout` grace period. |

The mechanism needs ordinary client tracker records and a valid router status. Keep device tracking enabled. Mesh, DHCP reservation and blocked-client lists are used as protections when the router client implements those APIs. A missing API is treated as an empty protection list. A failed read of a supported API suspends deletion and is not treated as empty. Keep DHCP reservation support enabled so reserved clients stay protected. An empty online-client list does not reset already accumulated offline timers and does not authorize deletion on that poll.

First enable **Clean up offline clients with locally administered MAC addresses (Home Assistant only)**, keep **Simulation mode** on and leave **Automatic client cleanup** off. Allow successful polling to establish an offline interval longer than the configured delay, then press **Clean up clients** to inspect the proposed count. Without the observed-absence opt-in, this is only an indicative estimate. If the limitations are acceptable, enable the observed-absence option and keep simulation enabled while reviewing the resulting diagnostics. Changing that option resets simulation to on and automatic execution to off. Disable simulation only when actual deletion is intended, then press the button for a manual run or turn on automatic cleanup. Changing the observed-absence or simulation option reloads the entry and always restarts the offline timers. A restart or lost observation continuity also restarts them; the delay is not inferred from recorder history. Cleanup diagnostic entities appear only while the cleanup rule is enabled.

> [!WARNING]
> Real cleanup removes the Home Assistant device and its integration-owned entities. An active-client list may be incomplete on some firmware or mesh installations. Available static checks cannot establish the absence of all dashboard, template or dynamically constructed references. Review the simulation and retain important clients by using a globally administered MAC address or an independent protection such as a DHCP reservation or a detected device/entity customization. A stable locally administered MAC address is still eligible for cleanup if it remains absent beyond the configured delay and no other protection applies. Non-default entity IDs are conservatively protected using Core's default-ID generation; some historical default IDs may also be retained. Do not rely on cleanup for reconciling the complete router inventory.

#### Diagnostic controls and sensors

All of these entities belong to the router device. Their names are localized; actual entity IDs depend on the existing registry and the device name.

| Entity | Type | Behavior |
| --- | --- | --- |
| Clean up clients | Button | Requests a serialized manual cleanup or simulation, even if automatic execution is off. Respects the rule, delay, policy and protection checks. |
| Automatic client cleanup | Switch (default off) | Enables deletion during ordinary polls when all other requirements are met. Turning it off leaves manual cleanup available. Changes do not require a reload; an active serialized cycle finishes before the preference is applied. |
| Allow rediscovery of removed clients | Switch (default on) | Releases a previously removed MAC on a fresh reliable online observation when enabled. When off, ordinary reconnection alone does not release the exclusion. Positive independent protections (such as a reservation) override exclusion. A different MAC is a new client, not a rediscovery of the old one. |
| Cleaned clients | Sensor | Number of distinct MAC addresses with confirmed removals. History survives reloads/restarts; a repeat removal of the same MAC is not a new distinct identity. Attributes include `cleanup_status`, `simulation_requested`, `simulation_effective`, `observed_absence_policy`, `automatic_enabled`, `live_qualified` and `field_preview`. |
| Excluded clients | Sensor | Number of currently suppressed MAC addresses. This can decrease when an excluded client is rediscovered. |
| Excluded clients currently online | Sensor | Number of excluded MACs reported online; unavailable when reliable online evidence is not established. |

The `field_preview` attribute contains raw reported client/protection counts. Under the accepted observed-absence policy, `generalized_cleanup` reports eligible candidates, waiting, protected and unknown counts when available. `live_qualified` distinguishes semantic qualification from user acceptance of the operational policy; enabling that policy does not prove complete coverage.

Cleanup protects the router, mesh nodes, reserved/blocked clients, devices shared with another integration, detected customizations and references, non-default entity IDs and ambiguous identities. Before each deletion, it re-reads router evidence and checks that the exact device and entity set remain eligible. If a candidate is reported online during any transaction refresh, its offline interval and existing removal decision are reset. The batch is serial and journalled; a veto, failed read or expired observation stops remaining work without undoing confirmed removals. Manual runs report their outcome in a persistent notification; automatic runs report confirmed removals and newly suspended states, replacing the previous cleanup notification.

Confirmed history and exclusions are stored per config entry and survive normal reloads and restarts. Reliable positive rediscovery/protection observations can release exclusions even if unrelated deletion evidence is incomplete. Unresolved registry conflicts or ambiguous journal transactions suspend deletion; a conflict can recover only after positive evidence reconciles the saved exclusion. Inventory reconciliation (including clients removed manually from the router) is not part of this feature.

### <a id="after-firmware-update">After a router firmware update</a>

If the integration stops working after a firmware update (`Failed to set up`, `setup_retry`, authorize / RSA / ECC errors), a reload alone is not enough: the config entry keeps the previously stored API client class.

1. Go to <b>Settings</b> → <b>Devices & services</b> → `TP-Link Router` → <b>Configure</b>.
2. Click <b>Submit</b> without changing anything (or only fix host / password if needed).
3. That re-runs auto-detection, writes the new client class and reloads the entry.

Alternatively remove the integration entry, then add the router again. While the old entry still exists, Add aborts as already configured.

If login still fails after that, the library may not support this firmware yet — open an issue with model, hardware and firmware versions (or try rolling the router firmware back when the vendor allows it).

## <a id="supports">Supported routers</a>
- [TP-LINK routers](#tplink)
- [MERCUSYS routers](#mercusys)
### <a id="tplink">TP-LINK routers</a>
- Archer A10 v1
- Archer A20 v1.0
- Archer A6 (2.0, 4.0)
- Archer A7 V5
- Archer A8 (1.0, 2.20)
- Archer A9 V6
- Archer AX10 v1.0
- Archer AX11000 V1
- Archer AX12 v1.0
- Archer AX17 v1.0
- Archer AX1800 v1.20
- Archer AX20 (v1.0, v3.0)
- Archer AX21 (v1.20, v3.0, v4.6)
- Archer AX23 (v1.0, v1.2, v2.0)
- Archer AX3000 V1
- Archer AX50 v1.0
- Archer AX53 (v1.0, v2)
- Archer AX55 (v1.0, V1.60, v4.0)
- Archer AX55 Pro v1.0
- Archer AX58 v1.0
- Archer AX6000 V1
- Archer AX72 V1
- Archer AX73 (V1, V2.0)
- Archer AX75 V1
- Archer AX90 V1.20
- Archer AX95 v1.0
- Archer AXE16000
- Archer AXE5400 v1.0
- Archer AXE75 V1
- Archer BE220 v1.0
- Archer BE230 (v1.0, v2.0)
- Archer BE3600 (v1.0, v1.2, v1.6, v2.0)
- Archer BE400 v1.0
- Archer BE450 v1.0
- Archer BE550 (v1.0, V2)
- Archer BE600 v1.0
- Archer BE800 v1.0
- Archer BE805 (v1.0, v1.20)
- Archer BE9300
- Archer C1200 (v1.0, v2.0)
- Archer C2300 (v1.0, v2.0)
- Archer C24 (1.0, 2.0)
- Archer C3200 v1
- Archer C5400X V1
- Archer C6 (v2.0, v3.0, v3.20, 4.0)
- Archer C50 v4
- Archer C60 v2.0
- Archer C64 1.0
- Archer C6U v1.0
- Archer C7 (v4.0, v5.0)
- Archer C80 (1.0, 2.20)
- Archer GE650 v1.0
- Archer GE800 v1.0
- Archer GX90 v1.0
- Archer MR200 (v2, v5, v5.3, v6.0)
- Archer MR400 V.4.3
- Archer MR515 1.0
- Archer MR550 v1
- Archer MR600 (v1, v2, v3, v5.0)
- Archer NX500 (v1.0, v2.0)
- Archer NX200 (v1.0, v2.0)
- Archer VR1200v (v1, v2)
- Archer VR1600v v1
- Archer VR2100v v1
- Archer VR2800 v1
- Archer VR400 (v2, v3)
- Archer VR600 v3
- Archer VR900v
- Archer VX1800v v1.0
- Archer VX231v v1.0
- BE11000 2.0
- CPE210 v2.0
- CPE220 v3.0
- Deco BE25 1.0
- Deco BE65
- Deco E4R 4.0
- Deco M4 2.0
- Deco M4R 2.0
- Deco M5 v3
- Deco M9 Plus 1.0
- Deco M9 Pro
- Deco P7
- Deco X20 v1.0
- Deco X50 v1.3
- Deco X50-5G (1.20, 2.0)
- Deco X55 1.0
- Deco X58-4G
- Deco X60 V3
- Deco X90
- Deco XE75 (v1.0, v2.0)
- Deco XE75PRO (v3.0)
- EAP115 v2.0
- EX220-G2u v1
- EX511 v2.0
- EX920 v1.0
- HB810 v2.6
- HX510 (v1.0, v2.0)
- M8550 v1
- NE200-Outdoor v1.0
- NE211-Outdoor v1.0
- NX510v v1.0
- NX600 v2.0
- PGW2440 v1.0
- RE200 v3.0
- RE235BE v1.0
- RE305 4.0
- RE300 2.0
- RE315 1.0
- RE330 v1
- RE365 v1.0
- RE505X v1.0
- RE605X v2.0
- RE700X
- RE705X v1.0
- RE813XE v1.6
- TD-W9960 (v1, V1.20)
- TL-7DR6430 1.0
- TL-7DR7270 1.0 (firmware 1.0.18+, new auth)
- TL-MR100 (v2.0, v3.0)
- TL-MR100-Outdoor v1.0
- TL-MR105
- TL-MR110 v3.0
- TL-MR110-Outdoor v1.0
- TL-MR150 v2
- TL-MR6400 (v5, v5.3, v7)
- TL-MR6500v
- TL-R470GP-AC (4.0, 6.0)
- TL-R488GPM-AC 2.0
- TL-SG108E v6.0
- TL-WA1201 3.0
- TL-WA3001 v1.0
- TL-WA850RE v5.0
- TL-WR841N v14
- TL-WR844N v1.0
- TL-WR3002X v1.0
- TL-WDR3600 V1
- TL-WDR7660 3.0.10
- TL-XDR3010 V2
- TL-XDR5410 1.0
- TL-XDR6010
- TL-XDR6088 v1.0.30
- VX420-G2h v1.1
- VX800v v1
- XC220-G3v v2.30
- XGB834v v1.1
### <a id="mercusys">MERCUSYS routers</a>
- AC10 1.20
- Halo H25BE 1.0
- Halo H3000x 1.0
- Halo H47BE 2.0
- Halo H50G 1.0
- Halo H60XR 1.0
- Halo H80X 1.0
- MB118-4G v1.0
- ME30 1.0
- MR47BE v1.0
- MR50G 1.0
- MR60X 2.0
- MR80X v2.0

Please let me know if you have tested integration with any other model. Open an issue with info about router's model, hardware and firmware versions.

## <a id="add_support">Adding Support For More Models</a>
Guidelines [CONTRIBUTING.md](https://github.com/AlexandrErohin/TP-Link-Archer-C6U/blob/master/CONTRIBUTING.md)

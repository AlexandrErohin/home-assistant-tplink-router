# AGENTS.md

Home Assistant custom integration `tplink_router` for TP-Link and Mercusys routers. Domain code lives in `custom_components/tplink_router/`. Router protocol work belongs in the library [TP-Link-Archer-C6U](https://github.com/AlexandrErohin/TP-Link-Archer-C6U) (`tplinkrouterc6u`), not in this repo.

User-facing install, config, and supported models are in `README.md`. Record user-visible changes in `CHANGELOG.md`. After a version is released, put new notes under `## [UNRELEASED]` and leave the shipped section alone.

## Commands

CI (Python 3.14) installs `requirements_test.txt` and runs `python -m pytest`. The codechecker job is flake8 only (`.flake8`, max line length 120).

```bash
./venv/bin/flake8 custom_components/tplink_router tests
./venv/bin/python -m pytest tests/test_utils.py tests/test_entity_ids.py tests/test_sensor.py
```

Local `./venv` is Python 3.12 with Home Assistant 2025.1.4. `pytest-homeassistant==2026.11.1` needs Python >= 3.14.2, so these files fail collection locally: `tests/test_access_control.py`, `tests/test_config_flow.py`, `tests/test_remove_device.py`, `tests/test_wifi_password.py`. `.venv` is a separate environment and may lack Home Assistant.

`manifest.json` pins `tplinkrouterc6u` for installs. `requirements_test.txt` pins the library used in CI. Those pins can differ; check both before assuming a library API is available. `hacs.json` sets the minimum Home Assistant version.

## Layout

| Path | Role |
|------|------|
| `custom_components/tplink_router/__init__.py` | Setup, services, device removal, SMS events |
| `coordinator.py` | Polling and optional payload collection |
| `config_flow.py` | Config and options forms |
| `sensor.py`, `switch.py`, `binary_sensor.py`, `button.py`, `device_tracker.py` | Entity platforms |
| `access_control.py`, `vpn_client.py`, `mesh.py`, `port.py`, `wifi_password.py` | Feature helpers used by platforms |
| `entity_ids.py` | Stable English `suggested_object_id` map |
| `translations/*.json` | UI strings for 15 locales |
| `utils.py`, `const.py` | MAC/allowlist helpers, config keys |

Platforms: `device_tracker`, `sensor`, `binary_sensor`, `switch`, `button`. `support_tracker=False` skips the tracker platform and also gates blocked switches and per-client Wi-Fi sensors.

## Conventions

**Capability gates, not model strings.** Create entities when the coordinator has the data or the client exposes the method (`hasattr`, non-`None` status fields, probe at setup). Do not branch on router model names or add model-specific modules.

**Optional client reads.** Probe a new optional `tplinkrouterc6u` method once in `async_setup_entry`, following `get_port_status`: start from `None`, call it only after `hasattr` (and any feature flag), wrap the call in `try`/`except Exception`, log at debug with the client class name, and leave `None` if it fails. Setup still succeeds. Store that value on the coordinator. In `collect_status`, call the method again only while the stored value is not `None`. Keep `get_firmware()` and `get_status()` required. Use an existing helper when it already matches: `collect_mesh_nodes` / `collect_mesh_clients` for the `None` vs list contract, `safe_call` when a later poll should keep the last reading, `collect_wifi_passwords` for per-band skip. Cover a failed setup probe in `tests/test_setup_isolation.py`.

**Optional payloads.** `None` means unsupported: stop polling. A list, including `[]`, means keep asking each poll. A transient fetch failure should return `[]` (or keep the last successful reading), not `None`.

**Feature flags live on `ConfigEntry.data`.** OptionsFlow writes them with `async_update_entry(data=user_input)`. Read with `entry.data.get(...)`. `CONF_CLIENT_CLASS` is sticky when the stored name is still in `TplinkRouterProvider.get_clients()`: setup then uses `get_client_by_class`. A missing or unknown stored name re-runs full `get_client()` and stores the detected class. Options Configure re-detects the client and stores a new class only after a successful `get_status`.

**Config schemas must serialize.** Use known validators such as `cv.string`. Do not put a Python callable, or `vol.All(cv.string, custom_fn)`, in a config/options schema: Home Assistant serializes the form with `probatio.to_field_list` and raises `ValueError: unable to serialize schema`. Parse `tracker_allowlist` after submit. Keep `hacs.json` minimum HA in mind and drop older-HA shims when that minimum already requires the new API.

**Entity names and IDs.** Display names come from `translation_key` plus the `entity` section in every `translations/*.json`. Do not set `EntityDescription.name` or `_attr_name`. Pin English object IDs with `TPLinkStableObjectIdMixin` and `STABLE_ENTITY_OBJECT_IDS`. Keep every locale file on the same key set and placeholders (`{port}`, `{network}`, `{name}`) as `en.json`. Home Assistant does not rename existing entities.

**Device registry.** Look up parents with `resolve_via_device_id` and set `via_device_id`. Do not pass deprecated `DeviceInfo.via_device`. Scope identifier and MAC lookups to `config_entry_id`. `coordinator.unique_id` is `ConfigEntry.entry_id`, not the flow unique id (LAN MAC). Client devices are MAC-connection only; the tracker owns the device name. Wi-Fi client diagnostic sensors join that device by the library MAC string and must not set `via_device_id`. Remove empty devices with `async_remove_device`, not `async_update_device(..., remove_config_entry_id=)`.

**Trackers.** `ScannerEntity` owns `in_zones`, `source_type`, and `tracking_type`. When restoring last state into `extra_state_attributes`, drop those keys. A non-empty `tracker_allowlist` limits client trackers, per-client Wi-Fi sensors, and Blocked switches; a currently blocked MAC keeps its Blocked switch.

**Library imports.** Import `MeshNode`, `MeshApClients`, `AccessControlStatus`, and `BlockedDevice` directly from `tplinkrouterc6u`. Do not restore optional `ImportError` stubs while the pin exports them.

**Tests.** Do not construct `OptionsFlow` or call `async_step_init` without `hass`. Allowlist schema tests should assert `probatio.to_field_list` serialization, then parse after submit.

## Style

- A comment must explain only the reasons for decisions and the constraints that affect the implementation.

## Git

`main` is the default branch. Do not commit unless asked.

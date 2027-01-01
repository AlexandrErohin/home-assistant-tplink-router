import asyncio
import inspect
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import probatio
import pytest
import voluptuous as vol
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import config_validation as cv

from custom_components.tplink_router.config_flow import (
    ConfigFlow,
    OptionsFlow,
    _tracker_allowlist_text,
)
from custom_components.tplink_router.const import (
    CONF_CLIENT_CLASS,
    CONF_SUPPORT_DHCP_RESERVATIONS,
    CONF_SUPPORT_MESH_CLIENTS,
    CONF_SUPPORT_SERVING_CELLS,
    CONF_KEEP_SESSION,
    CONF_SUPPORT_TRACKER,
    CONF_SUPPORT_VPN,
    CONF_TRACKER_ALLOWLIST,
    CONF_TRACKER_AS_DEVICE,
)
from custom_components.tplink_router.coordinator import TPLinkRouterCoordinator
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)


class FakeHass:
    def __init__(self):
        self.data = {}

    async def async_add_executor_job(self, fn, *args):
        return fn(*args)


def _user_input(**overrides):
    data = {
        CONF_HOST: "http://192.168.0.1",
        CONF_USERNAME: "admin",
        CONF_PASSWORD: "secret",
        CONF_SCAN_INTERVAL: 30,
        CONF_VERIFY_SSL: False,
    }
    data.update(overrides)
    return data


def _flow():
    flow = ConfigFlow()
    flow.hass = FakeHass()
    return flow


def _schema_field_names(schema: vol.Schema) -> list[str]:
    return [
        key.schema if hasattr(key, "schema") else key
        for key in schema.schema
    ]


def test_user_step_shows_form_without_input():
    flow = _flow()
    result = asyncio.run(flow.async_step_user())
    assert result["type"] == "form"
    assert result["step_id"] == "user"
    schema_keys = _schema_field_names(result["data_schema"])
    assert CONF_USERNAME in schema_keys
    assert schema_keys.index(CONF_USERNAME) < schema_keys.index(CONF_PASSWORD)
    assert CONF_SUPPORT_VPN not in result["data_schema"].schema


def test_user_step_success_validates_then_shows_custom():
    flow = _flow()
    router = Mock()
    router.__class__.__name__ = "MockRouter"
    status = SimpleNamespace(lan_macaddr="AA:BB:CC:DD:EE:FF")

    with patch.object(
        TPLinkRouterCoordinator, "get_client", new_callable=AsyncMock, return_value=router
    ), patch.object(
        TPLinkRouterCoordinator, "request", return_value=status
    ), patch.object(
        flow, "async_set_unique_id", new_callable=AsyncMock
    ) as set_uid, patch.object(
        flow, "_abort_if_unique_id_configured"
    ) as abort:
        result = asyncio.run(flow.async_step_user(_user_input()))

    set_uid.assert_awaited_once_with("aa:bb:cc:dd:ee:ff")
    abort.assert_called_once()
    assert result["type"] == "form"
    assert result["step_id"] == "custom"
    assert flow.data_initial[CONF_CLIENT_CLASS] == "MockRouter"
    schema_keys = set(_schema_field_names(result["data_schema"]))
    assert CONF_SUPPORT_VPN in schema_keys
    assert CONF_TRACKER_AS_DEVICE in schema_keys
    assert CONF_SUPPORT_MESH_CLIENTS in schema_keys
    assert CONF_SUPPORT_DHCP_RESERVATIONS in schema_keys
    assert CONF_SUPPORT_SERVING_CELLS in schema_keys


def test_user_step_connection_error_stays_on_user(caplog):
    flow = _flow()
    with patch.object(
        TPLinkRouterCoordinator,
        "get_client",
        new_callable=AsyncMock,
        side_effect=Exception("Cannot authorize!"),
    ):
        with caplog.at_level(logging.ERROR):
            result = asyncio.run(flow.async_step_user(_user_input()))

    assert result["type"] == "form"
    assert result["step_id"] == "user"
    assert result["errors"]["base"] == "Cannot authorize!"
    assert "TplinkRouter Integration Exception" in caplog.text


def test_user_step_abort_flow_is_not_swallowed():
    flow = _flow()
    router = Mock()
    router.__class__.__name__ = "MockRouter"
    status = SimpleNamespace(lan_macaddr="AA:BB:CC:DD:EE:FF")

    with patch.object(
        TPLinkRouterCoordinator, "get_client", new_callable=AsyncMock, return_value=router
    ), patch.object(
        TPLinkRouterCoordinator, "request", return_value=status
    ), patch.object(
        flow, "async_set_unique_id", new_callable=AsyncMock
    ), patch.object(
        flow,
        "_abort_if_unique_id_configured",
        side_effect=AbortFlow("already_configured"),
    ):
        with pytest.raises(AbortFlow):
            asyncio.run(flow.async_step_user(_user_input()))


def test_custom_step_creates_entry_with_merged_options():
    flow = _flow()
    flow.data_initial = {
        **_user_input(),
        CONF_CLIENT_CLASS: "MockRouter",
    }
    result = asyncio.run(
        flow.async_step_custom(
            {
                CONF_SUPPORT_VPN: False,
                CONF_SUPPORT_TRACKER: False,
                CONF_TRACKER_AS_DEVICE: True,
                CONF_SUPPORT_MESH_CLIENTS: True,
                CONF_SUPPORT_DHCP_RESERVATIONS: False,
                CONF_SUPPORT_SERVING_CELLS: False,
            }
        )
    )
    assert result["type"] == "create_entry"
    assert result["title"] == "http://192.168.0.1"
    assert result["data"][CONF_SUPPORT_VPN] is False
    assert result["data"][CONF_SUPPORT_TRACKER] is False
    assert result["data"][CONF_TRACKER_AS_DEVICE] is True
    assert result["data"][CONF_SUPPORT_MESH_CLIENTS] is True
    assert result["data"][CONF_SUPPORT_DHCP_RESERVATIONS] is False
    assert result["data"][CONF_SUPPORT_SERVING_CELLS] is False
    assert result["data"][CONF_CLIENT_CLASS] == "MockRouter"
    assert result["data"][CONF_TRACKER_ALLOWLIST] == []


def test_options_flow_reads_mesh_clients_default_from_entry_data():
    """OptionsFlow must use data.get(...), not ConfigFlow's data_initial (AttributeError)."""
    source = inspect.getsource(OptionsFlow.async_step_init)
    assert "data.get(CONF_SUPPORT_MESH_CLIENTS" in source
    assert "self.data_initial.get(CONF_SUPPORT_MESH_CLIENTS" not in source


def test_keep_session_is_off_by_default_and_keeps_the_submitted_value():
    flow = _flow()
    flow.data_initial = _user_input()
    schema = asyncio.run(flow.async_step_custom())["data_schema"]
    assert schema({})[CONF_KEEP_SESSION] is False

    flow.data_initial[CONF_KEEP_SESSION] = True
    schema = asyncio.run(flow.async_step_custom())["data_schema"]
    assert schema({})[CONF_KEEP_SESSION] is True

    assert "data.get(CONF_KEEP_SESSION, False)" in inspect.getsource(OptionsFlow.async_step_init)


def test_custom_step_schema_serializes_tracker_allowlist_as_string():
    flow = _flow()
    flow.data_initial = {}
    schema = asyncio.run(flow.async_step_custom())["data_schema"]
    serialized = probatio.to_field_list(schema, custom_serializer=cv.custom_serializer)
    allowlist = next(field for field in serialized if field["name"] == CONF_TRACKER_ALLOWLIST)
    assert allowlist["type"] == "string"
    assert allowlist["default"] == ""
    assert schema({})[CONF_TRACKER_ALLOWLIST] == ""


def test_custom_step_parses_tracker_allowlist_on_submit():
    flow = _flow()
    flow.data_initial = {
        **_user_input(),
        CONF_CLIENT_CLASS: "MockRouter",
    }
    result = asyncio.run(
        flow.async_step_custom(
            {
                CONF_SUPPORT_VPN: True,
                CONF_SUPPORT_TRACKER: True,
                CONF_TRACKER_AS_DEVICE: False,
                CONF_SUPPORT_MESH_CLIENTS: False,
                CONF_SUPPORT_DHCP_RESERVATIONS: True,
                CONF_SUPPORT_SERVING_CELLS: False,
                CONF_TRACKER_ALLOWLIST: (
                    "aa-bb-cc-dd-ee-ff, 11:22:33:44:55:66 AA-BB-CC-DD-EE-FF"
                ),
            }
        )
    )
    assert result["type"] == "create_entry"
    assert result["data"][CONF_TRACKER_ALLOWLIST] == [
        "aa:bb:cc:dd:ee:ff",
        "11:22:33:44:55:66",
    ]


def test_custom_step_rejects_invalid_tracker_allowlist():
    flow = _flow()
    flow.data_initial = {
        **_user_input(),
        CONF_CLIENT_CLASS: "MockRouter",
    }
    result = asyncio.run(
        flow.async_step_custom(
            {
                CONF_SUPPORT_VPN: True,
                CONF_SUPPORT_TRACKER: True,
                CONF_TRACKER_AS_DEVICE: False,
                CONF_SUPPORT_MESH_CLIENTS: False,
                CONF_SUPPORT_DHCP_RESERVATIONS: True,
                CONF_SUPPORT_SERVING_CELLS: False,
                CONF_TRACKER_ALLOWLIST: "not-a-mac",
            }
        )
    )
    assert result["type"] == "form"
    assert result["step_id"] == "custom"
    assert result["errors"][CONF_TRACKER_ALLOWLIST] == "invalid_mac"
    assert flow.data_initial[CONF_TRACKER_ALLOWLIST] == "not-a-mac"
    assert _tracker_allowlist_text(flow.data_initial) == "not-a-mac"


def test_options_schema_round_trips_stored_allowlist():
    """Stored list becomes form text; schema stays serializable string field.

    Avoid constructing OptionsFlow: newer Home Assistant raises until hass is attached.
    """
    data = {
        CONF_TRACKER_ALLOWLIST: ["aa:bb:cc:dd:ee:ff", "11:22:33:44:55:66"],
    }
    assert _tracker_allowlist_text(data) == "aa:bb:cc:dd:ee:ff, 11:22:33:44:55:66"
    schema = vol.Schema(
        {
            vol.Optional(
                CONF_TRACKER_ALLOWLIST,
                default=_tracker_allowlist_text(data),
            ): cv.string,
        }
    )
    assert schema({})[CONF_TRACKER_ALLOWLIST] == "aa:bb:cc:dd:ee:ff, 11:22:33:44:55:66"
    serialized = probatio.to_field_list(schema, custom_serializer=cv.custom_serializer)
    assert serialized[0]["type"] == "string"
    source = inspect.getsource(OptionsFlow.async_step_init)
    assert "_tracker_allowlist_text(data)" in source
    assert "CONF_TRACKER_ALLOWLIST" in source
    assert "_parse_tracker_allowlist_field(user_input)" in source
    assert "cv.string" in source


def test_tracker_allowlist_is_in_every_locale():
    root = Path("custom_components/tplink_router/translations")
    locales = sorted(root.glob("*.json"))
    assert [path.name for path in locales] == [
        "ar.json", "bg.json", "cs.json", "en.json", "es.json", "eu.json",
        "fr.json", "it.json", "ja.json", "nl.json", "pl.json", "pt.json",
        "sk.json", "sv.json", "tr.json",
    ]
    for path in locales:
        data = json.loads(path.read_text(encoding="utf-8"))
        custom = data["config"]["step"]["custom"]["data"]["tracker_allowlist"]
        options = data["options"]["step"]["init"]["data"]["tracker_allowlist"]
        assert custom
        assert custom == options
        assert data["config"]["error"]["invalid_mac"]
        assert data["options"]["error"]["invalid_mac"]
        assert data["config"]["error"]["invalid_mac"] == data["options"]["error"]["invalid_mac"]

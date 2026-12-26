"""Tests for the Netatmo climate entity mapping logic."""

from datetime import datetime
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

from homeassistant.components.climate.const import (
    PRESET_AWAY,
    PRESET_HOME,
    PRESET_NONE,
    HVACAction,
    HVACMode,
)
import pytest

from custom_components.netatmo_custom.climate import NetatmoThermostat, async_setup_entry
from custom_components.netatmo_custom.const import PRESET_FROST_GUARD


def _make_entity(home_status, homes_data, failures=0) -> NetatmoThermostat:
    coordinator = MagicMock()
    coordinator.data = {"home_status": home_status, "homes_data": homes_data}
    coordinator.consecutive_failures = failures
    room = {"id": "room-1", "name": "Living Room"}
    module = {"id": "therm-1", "type": "NATherm1", "name": "Living Room"}
    return NetatmoThermostat(coordinator, room, "home-1", "Test Home", module, "plug-1")


def _set_room_mode(home_status, mode):
    home_status["body"]["home"]["rooms"][0]["therm_setpoint_mode"] = mode
    return home_status


@pytest.fixture
def entity(home_status, homes_data) -> NetatmoThermostat:
    return _make_entity(home_status, homes_data)


def test_unique_id_is_stable(entity):
    """The unique_id scheme must remain netatmo_{home}_{room} (no orphaning)."""
    assert entity.unique_id == "netatmo_home-1_room-1"


def test_schedule_mode_maps_to_auto_home(entity):
    """Schedule mode -> AUTO / PRESET_HOME."""
    assert entity.hvac_mode == HVACMode.AUTO
    assert entity.preset_mode == PRESET_HOME


def test_temperatures(entity):
    """Current and target temperatures are read from room status."""
    assert entity.current_temperature == 19.5
    assert entity.target_temperature == 20.0


def test_hvac_action_heating(entity):
    """heating_power_request > 0 reports HEATING."""
    assert entity.hvac_action == HVACAction.HEATING


def test_off_mode(home_status, homes_data):
    """Off mode -> HVACMode.OFF and HVACAction.OFF."""
    _set_room_mode(home_status, "off")
    entity = _make_entity(home_status, homes_data)
    assert entity.hvac_mode == HVACMode.OFF
    assert entity.hvac_action == HVACAction.OFF


def test_manual_mode_heat_preset_none(home_status, homes_data):
    """Manual mode -> HEAT with PRESET_NONE."""
    _set_room_mode(home_status, "manual")
    entity = _make_entity(home_status, homes_data)
    assert entity.hvac_mode == HVACMode.HEAT
    assert entity.preset_mode == PRESET_NONE


def test_unavailable_after_too_many_failures(home_status, homes_data):
    """Entity becomes unavailable past the consecutive-failure threshold."""
    entity = _make_entity(home_status, homes_data, failures=99)
    assert entity.available is False


# --- Platform setup (reads entry.runtime_data) ---


async def test_setup_entry_creates_thermostat(hass, home_status, homes_data):
    """Setup creates a thermostat for each room with a setpoint mode."""
    coordinator = MagicMock()
    coordinator.data = {"home_status": home_status, "homes_data": homes_data}
    entry = MagicMock()
    entry.runtime_data = SimpleNamespace(coordinator=coordinator, home_id="home-1", api=MagicMock())
    added = []
    await async_setup_entry(hass, entry, added.extend)
    assert len(added) == 1
    assert added[0].unique_id == "netatmo_home-1_room-1"
    assert added[0].current_temperature == 19.5


async def test_setup_entry_skips_room_without_setpoint(hass):
    """A room without a setpoint mode yields no thermostat."""
    coordinator = MagicMock()
    coordinator.data = {
        "home_status": {
            "body": {
                "home": {
                    "rooms": [{"id": "room-1", "therm_measured_temperature": 19.0}],
                    "modules": [],
                }
            }
        },
        "homes_data": {
            "body": {"homes": [{"id": "home-1", "name": "Test Home", "rooms": [], "modules": []}]}
        },
    }
    entry = MagicMock()
    entry.runtime_data = SimpleNamespace(coordinator=coordinator, home_id="home-1", api=MagicMock())
    added = []
    await async_setup_entry(hass, entry, added.extend)
    assert added == []


# --- API actions resolve the client through coordinator.api ---


def _entity_with_api(home_status, homes_data, api=None, coordinator=None):
    """Build an entity whose coordinator carries the API client."""
    if coordinator is None:
        coordinator = MagicMock()
        coordinator.data = {"home_status": home_status, "homes_data": homes_data}
        coordinator.consecutive_failures = 0
        coordinator.api = api or MagicMock()
        coordinator.async_request_refresh = AsyncMock(return_value=None)
    room = {"id": "room-1", "name": "Living Room"}
    module = {"id": "therm-1", "type": "NATherm1", "name": "Living Room"}
    return NetatmoThermostat(coordinator, room, "home-1", "Test Home", module, "plug-1")


def _run_api_call_verification(entity):
    """Replace verification with a helper that executes the API call once."""

    async def fake_verify(api_call, verification_func, description, max_retries=4):
        await api_call()
        return True

    entity._async_call_api_with_verification = fake_verify


async def test_set_temperature_uses_coordinator_api(home_status, homes_data):
    """set_temperature drives the API client held by the coordinator."""
    api = MagicMock()
    api.async_set_room_thermpoint = AsyncMock(return_value=None)
    entity = _entity_with_api(home_status, homes_data, api=api)
    _run_api_call_verification(entity)

    await entity.async_set_temperature(temperature=21.0)

    kwargs = api.async_set_room_thermpoint.await_args.kwargs
    assert kwargs["mode"] == "manual"
    assert kwargs["temp"] == 21.0
    # An explicit endtime must be sent, otherwise Netatmo applies its own
    # (shorter, non-deterministic) default and the override silently reverts.
    assert kwargs["endtime"] > time.time()


@pytest.mark.parametrize(
    ("hvac_mode", "expected_mode"),
    [
        (HVACMode.OFF, "off"),
        (HVACMode.HEAT, "manual"),
        (HVACMode.AUTO, "home"),
    ],
)
async def test_set_hvac_mode_uses_coordinator_api(
    home_status, homes_data, hvac_mode, expected_mode
):
    """set_hvac_mode maps HA modes to Netatmo room modes via coordinator.api."""
    api = MagicMock()
    api.async_set_room_thermpoint = AsyncMock(return_value=None)
    entity = _entity_with_api(home_status, homes_data, api=api)
    _run_api_call_verification(entity)

    await entity.async_set_hvac_mode(hvac_mode)

    assert api.async_set_room_thermpoint.await_args.kwargs["mode"] == expected_mode


async def test_set_preset_mode_uses_coordinator_api(home_status, homes_data):
    """set_preset_mode maps presets to Netatmo home modes via coordinator.api."""
    api = MagicMock()
    api.async_set_therm_mode = AsyncMock(return_value=None)
    entity = _entity_with_api(home_status, homes_data, api=api)
    _run_api_call_verification(entity)
    # async_write_ha_state is called without await; a plain mock avoids warnings.
    entity.async_write_ha_state = MagicMock()

    await entity.async_set_preset_mode(PRESET_AWAY)

    api.async_set_therm_mode.assert_awaited_once_with("home-1", mode="away")
    # Optimistic state is cleared after the call.
    assert entity._optimistic_preset is None


# --- Verification helper (retry/backoff behaviour) ---


@pytest.fixture
def zero_delays():
    """Zero out all verification sleep constants for fast tests."""
    with (
        patch("custom_components.netatmo_custom.climate.VERIFY_PROPAGATION_DELAY", 0),
        patch("custom_components.netatmo_custom.climate.VERIFY_SETTLE_DELAY", 0),
        patch("custom_components.netatmo_custom.climate.VERIFY_RETRY_BASE_DELAY", 0),
    ):
        yield


async def test_verification_succeeds_first_attempt(home_status, homes_data, zero_delays):
    """A change verified on the first attempt returns True immediately."""
    entity = _entity_with_api(home_status, homes_data)
    api_call = AsyncMock(return_value=None)
    success = await entity._async_call_api_with_verification(api_call, lambda: True, "test")
    assert success is True
    assert api_call.await_count == 1


async def test_verification_retries_until_verified(home_status, homes_data, zero_delays):
    """A change verified on a later attempt returns True."""
    entity = _entity_with_api(home_status, homes_data)
    api_call = AsyncMock(return_value=None)
    attempts = {"n": 0}

    def verify():
        attempts["n"] += 1
        return attempts["n"] >= 2

    success = await entity._async_call_api_with_verification(
        api_call, verify, "test", max_retries=3
    )
    assert success is True
    assert api_call.await_count == 2


async def test_verification_gives_up_after_retries(home_status, homes_data, zero_delays):
    """An unverified change returns False after the retry budget is spent."""
    entity = _entity_with_api(home_status, homes_data)
    api_call = AsyncMock(return_value=None)
    success = await entity._async_call_api_with_verification(
        api_call, lambda: False, "test", max_retries=1
    )
    assert success is False
    assert api_call.await_count == 2


async def test_verification_retries_on_exception(home_status, homes_data, zero_delays):
    """An API exception is treated as a retryable attempt."""
    entity = _entity_with_api(home_status, homes_data)
    api_call = AsyncMock(side_effect=Exception("boom"))
    success = await entity._async_call_api_with_verification(
        api_call, lambda: True, "test", max_retries=1
    )
    assert success is False
    assert api_call.await_count == 2


# --- Remaining entity property edge cases ---


def test_icon_is_constant_regardless_of_preset(home_status, homes_data):
    """The icon is fixed at mdi:home-thermometer across every preset (#26)."""
    for mode, expected_preset in (
        ("schedule", PRESET_HOME),
        ("manual", PRESET_NONE),
        ("away", PRESET_AWAY),
        ("hg", PRESET_FROST_GUARD),
    ):
        _set_room_mode(home_status, mode)
        entity = _make_entity(home_status, homes_data)
        assert entity.preset_mode == expected_preset
        assert entity.icon == "mdi:home-thermometer"


def test_icon_independent_of_hvac_action(home_status, homes_data):
    """The icon is constant whether the room is heating or idle (#26)."""
    # Heating: the default fixture carries heating_power_request=50.
    entity = _make_entity(home_status, homes_data)
    assert entity.hvac_action == HVACAction.HEATING
    assert entity.icon == "mdi:home-thermometer"

    # Idle: no heating request.
    home_status["body"]["home"]["rooms"][0]["heating_power_request"] = 0
    entity = _make_entity(home_status, homes_data)
    assert entity.hvac_action == HVACAction.IDLE
    assert entity.icon == "mdi:home-thermometer"


def test_no_room_status_returns_off(home_status, homes_data):
    """Missing room status maps to OFF / OFF."""
    home_status["body"]["home"]["rooms"] = []
    entity = _make_entity(home_status, homes_data)
    assert entity.hvac_mode == HVACMode.OFF
    assert entity.hvac_action == HVACAction.OFF
    assert entity.current_temperature is None
    assert entity.target_temperature is None


def test_frost_guard_preset_mapping(home_status, homes_data):
    """Frost guard mode maps to the frost guard preset."""
    _set_room_mode(home_status, "hg")
    entity = _make_entity(home_status, homes_data)
    assert entity.preset_mode == PRESET_FROST_GUARD


def test_away_preset_mapping(home_status, homes_data):
    """Away mode maps to the away preset."""
    _set_room_mode(home_status, "away")
    entity = _make_entity(home_status, homes_data)
    assert entity.preset_mode == PRESET_AWAY


def test_optimistic_preset_takes_priority(entity):
    """An optimistic preset overrides the underlying room mode."""
    entity._optimistic_preset = PRESET_AWAY
    assert entity.preset_mode == PRESET_AWAY


def test_hvac_action_idle_when_not_heating(home_status, homes_data):
    """No heating request and no boiler firing reports IDLE."""
    home_status["body"]["home"]["rooms"][0]["heating_power_request"] = 0
    for module in home_status["body"]["home"]["modules"]:
        module["boiler_status"] = False
    entity = _make_entity(home_status, homes_data)
    assert entity.hvac_action == HVACAction.IDLE


def test_hvac_action_idle_when_other_room_fires_boiler(home_status, homes_data):
    """A boiler firing for another room must not mark this room as heating (#24)."""
    home_status["body"]["home"]["rooms"][0]["heating_power_request"] = 0
    home_status["body"]["home"]["modules"][0]["boiler_status"] = True
    entity = _make_entity(home_status, homes_data)
    assert entity.hvac_action == HVACAction.IDLE


async def test_multiple_rooms_keep_their_own_state(hass):
    """Each climate entity must expose only its own room's state (#24)."""
    rooms = [
        {"id": "room-1", "name": "Kitchen", "module_ids": ["therm-1"]},
        {"id": "room-2", "name": "Office", "module_ids": ["therm-2"]},
        {"id": "room-3", "name": "Bedroom", "module_ids": ["therm-3"]},
    ]
    room_status = [
        {
            "id": "room-1",
            "therm_setpoint_mode": "schedule",
            "therm_setpoint_temperature": 19.0,
            "therm_measured_temperature": 18.1,
            "heating_power_request": 0,
        },
        {
            "id": "room-2",
            "therm_setpoint_mode": "manual",
            "therm_setpoint_temperature": 22.0,
            "therm_measured_temperature": 20.5,
            "heating_power_request": 80,
        },
        {
            "id": "room-3",
            "therm_setpoint_mode": "schedule",
            "therm_setpoint_temperature": 17.5,
            "therm_measured_temperature": 17.9,
            "heating_power_request": 0,
        },
    ]
    modules = [
        {"id": "therm-1", "type": "NATherm1", "name": "Kitchen", "boiler_status": False},
        {"id": "therm-2", "type": "NATherm1", "name": "Office", "boiler_status": True},
        {"id": "therm-3", "type": "NATherm1", "name": "Bedroom", "boiler_status": False},
        {"id": "plug-1", "type": "NAPlug", "name": "Relay"},
    ]
    home_status = {
        "status": "ok",
        "body": {"home": {"id": "home-1", "rooms": room_status, "modules": modules}},
    }
    homes_data = {
        "status": "ok",
        "body": {
            "homes": [
                {
                    "id": "home-1",
                    "name": "Test Home",
                    "rooms": rooms,
                    "modules": [
                        {"id": "therm-1", "type": "NATherm1", "name": "Kitchen"},
                        {"id": "therm-2", "type": "NATherm1", "name": "Office"},
                        {"id": "therm-3", "type": "NATherm1", "name": "Bedroom"},
                        {"id": "plug-1", "type": "NAPlug", "name": "Relay"},
                    ],
                }
            ]
        },
    }
    coordinator = MagicMock()
    coordinator.data = {"home_status": home_status, "homes_data": homes_data}
    coordinator.consecutive_failures = 0
    entry = MagicMock()
    entry.runtime_data = SimpleNamespace(coordinator=coordinator, home_id="home-1", api=MagicMock())
    added = []
    await async_setup_entry(hass, entry, added.extend)

    assert len(added) == 3
    assert len({e.unique_id for e in added}) == 3
    by_room = {e.extra_state_attributes["room_id"]: e for e in added}
    assert set(by_room) == {"room-1", "room-2", "room-3"}

    assert by_room["room-1"].current_temperature == 18.1
    assert by_room["room-1"].target_temperature == 19.0
    assert by_room["room-1"].extra_state_attributes["heating_power_request"] == 0
    assert by_room["room-1"].hvac_action == HVACAction.IDLE

    assert by_room["room-2"].current_temperature == 20.5
    assert by_room["room-2"].target_temperature == 22.0
    assert by_room["room-2"].extra_state_attributes["heating_power_request"] == 80
    assert by_room["room-2"].hvac_action == HVACAction.HEATING
    assert by_room["room-2"].hvac_mode == HVACMode.HEAT

    assert by_room["room-3"].current_temperature == 17.9
    assert by_room["room-3"].target_temperature == 17.5
    assert by_room["room-3"].extra_state_attributes["heating_power_request"] == 0
    assert by_room["room-3"].hvac_action == HVACAction.IDLE


def test_extra_state_attributes(entity):
    """extra_state_attributes exposes room + coordinator health."""
    attrs = entity.extra_state_attributes
    assert attrs["room_id"] == "room-1"
    assert attrs["heating_power_request"] == 50
    assert attrs["netatmo_setpoint_mode"] == "schedule"
    assert attrs["data_stale"] is False
    assert attrs["last_update_successful"] is True
    assert attrs["consecutive_failures"] == 0


async def test_set_temperature_without_temp_returns(home_status, homes_data):
    """set_temperature without a temperature is a no-op."""
    api = MagicMock()
    api.async_set_room_thermpoint = AsyncMock()
    entity = _entity_with_api(home_status, homes_data, api=api)
    _run_api_call_verification(entity)
    result = await entity.async_set_temperature()
    assert result is None
    api.async_set_room_thermpoint.assert_not_awaited()


async def test_set_preset_unknown_preset_returns(home_status, homes_data):
    """An unmapped preset is a no-op (no API call)."""
    api = MagicMock()
    api.async_set_therm_mode = AsyncMock()
    entity = _entity_with_api(home_status, homes_data, api=api)
    _run_api_call_verification(entity)
    entity.async_write_ha_state = MagicMock()
    result = await entity.async_set_preset_mode("not-a-preset")
    assert result is None
    api.async_set_therm_mode.assert_not_awaited()


# --- Silver quality scale: PARALLEL_UPDATES + remaining coverage ---


def test_parallel_updates_declared_zero(entity):
    """Silver rule parallel-updates: the climate entity explicitly serialises updates."""
    assert NetatmoThermostat.PARALLEL_UPDATES == 0


def test_unknown_setpoint_mode_falls_back_to_auto(home_status, homes_data):
    """An unrecognised Netatmo setpoint mode maps to AUTO."""
    _set_room_mode(home_status, "boost")
    entity = _make_entity(home_status, homes_data)
    assert entity.hvac_mode == HVACMode.AUTO


def test_extra_state_attributes_include_last_error(entity):
    """A coordinator-reported error is surfaced in extra attributes."""
    entity.coordinator.data["last_error"] = "boom"
    attrs = entity.extra_state_attributes
    assert attrs["last_error"] == "boom"


def test_available_reflects_coordinator_health(home_status, homes_data):
    """Below the failure threshold availability follows the coordinator."""
    entity = _make_entity(home_status, homes_data, failures=1)
    entity.coordinator.last_update_success = False
    assert entity.available is False


async def test_set_temperature_verifies_applied_value(home_status, homes_data, zero_delays):
    """set_temperature runs the full verify cycle and succeeds when the target matches."""
    api = MagicMock()
    api.async_set_room_thermpoint = AsyncMock(return_value=None)
    entity = _entity_with_api(home_status, homes_data, api=api)
    # Fixture target temperature is 20.0; matching it verifies on the first attempt.
    await entity.async_set_temperature(temperature=20.0)
    kwargs = api.async_set_room_thermpoint.await_args.kwargs
    assert kwargs["mode"] == "manual"
    assert kwargs["temp"] == 20.0
    assert kwargs["endtime"] > time.time()


async def test_set_temperature_refreshes_when_unverified(home_status, homes_data, zero_delays):
    """A set_temperature that never verifies still forces one final refresh."""
    api = MagicMock()
    api.async_set_room_thermpoint = AsyncMock(return_value=None)
    entity = _entity_with_api(home_status, homes_data, api=api)
    # 99.0 can never match the fixture's 20.0, so every verification attempt fails.
    await entity.async_set_temperature(temperature=99.0)
    assert entity.coordinator.async_request_refresh.await_count >= 1


async def test_set_hvac_mode_verifies_applied_mode(home_status, homes_data, zero_delays):
    """set_hvac_mode succeeds via the full verification cycle when the mode matches."""
    _set_room_mode(home_status, "off")
    api = MagicMock()
    api.async_set_room_thermpoint = AsyncMock(return_value=None)
    entity = _entity_with_api(home_status, homes_data, api=api)
    await entity.async_set_hvac_mode(HVACMode.OFF)
    api.async_set_room_thermpoint.assert_awaited_once_with("home-1", "room-1", mode="off")


@pytest.mark.parametrize(
    ("preset", "room_mode"),
    [
        (PRESET_AWAY, "away"),
        (PRESET_FROST_GUARD, "hg"),
        (PRESET_HOME, "schedule"),
        (PRESET_NONE, "schedule"),
    ],
)
async def test_set_preset_mode_full_verification(
    home_status, homes_data, zero_delays, preset, room_mode
):
    """Preset changes verify against the applied Netatmo mode."""
    _set_room_mode(home_status, room_mode)
    api = MagicMock()
    api.async_set_therm_mode = AsyncMock(return_value=None)
    entity = _entity_with_api(home_status, homes_data, api=api)
    entity.async_write_ha_state = MagicMock()
    await entity.async_set_preset_mode(preset)
    api.async_set_therm_mode.assert_awaited_once_with(
        "home-1",
        mode={
            PRESET_AWAY: "away",
            PRESET_FROST_GUARD: "hg",
            PRESET_HOME: "schedule",
            PRESET_NONE: "schedule",
        }[preset],
    )
    assert entity._optimistic_preset is None


# --- Manual setpoint duration (Netatmo "cooldown") ---


def _homes_with_schedule(homes_data, *, duration=None, offsets=None, room_temp=20.0):
    """Attach schedules (and optionally the default duration) to the fixture home."""
    home = homes_data["body"]["homes"][0]
    home["timezone"] = "Europe/Bucharest"
    if duration is not None:
        home["therm_setpoint_default_duration"] = duration
    if offsets is not None:
        home["schedules"] = [
            {
                "id": "sched-1",
                "name": "Test schedule",
                "default": False,
                "zones": [
                    {
                        "id": 0,
                        "name": "Comfort",
                        "rooms_temp": [{"room_id": "room-1", "temp": room_temp}],
                    }
                ],
                "timetable": [{"zone_id": 0, "m_offset": offset} for offset in offsets],
            }
        ]
    return homes_data


def test_manual_setpoint_minutes_uses_home_setting(home_status, homes_data):
    """The app's therm_setpoint_default_duration drives the override window."""
    _homes_with_schedule(homes_data, duration=120)
    assert _make_entity(home_status, homes_data)._manual_setpoint_minutes() == 120


def test_manual_setpoint_minutes_falls_back(home_status, homes_data):
    """Without the home setting the documented 90-minute fallback applies."""
    assert _make_entity(home_status, homes_data)._manual_setpoint_minutes() == 90


def test_manual_setpoint_minutes_clamped(home_status, homes_data):
    """An absurd API value is clamped instead of producing a year-long override."""
    _homes_with_schedule(homes_data, duration=10**6)
    assert _make_entity(home_status, homes_data)._manual_setpoint_minutes() == 24 * 60


def test_next_schedule_boundary_from_timetable(home_status, homes_data):
    """Timetable offsets (minutes since local Monday 00:00) resolve to the next edge."""
    _homes_with_schedule(homes_data, offsets=[0, 660, 1440])
    entity = _make_entity(home_status, homes_data)
    monday_10 = datetime(2026, 10, 19, 10, 0, tzinfo=ZoneInfo("Europe/Bucharest"))
    now_ts = int(monday_10.timestamp())
    # Next offset is 660 (Monday 11:00 local), one hour after "now".
    assert entity._next_schedule_boundary(now_ts) == now_ts + 3600


def test_manual_setpoint_endtime_uses_duration(home_status, homes_data):
    """No boundary inside the window: the full configured duration is used."""
    _homes_with_schedule(homes_data, duration=90, offsets=[0])
    entity = _make_entity(home_status, homes_data)
    start = int(time.time())
    endtime = entity._manual_setpoint_endtime()
    assert start + 90 * 60 <= endtime <= int(time.time()) + 90 * 60


def test_manual_setpoint_endtime_shortened_by_boundary(home_status, homes_data):
    """A schedule change inside the window always wins over the duration."""
    _homes_with_schedule(homes_data, duration=90, offsets=[0, 660])
    entity = _make_entity(home_status, homes_data)
    monday_10 = datetime(2026, 10, 19, 10, 0, tzinfo=ZoneInfo("Europe/Bucharest"))
    now_ts = int(monday_10.timestamp())
    with patch("custom_components.netatmo_custom.climate.time.time", return_value=now_ts):
        assert entity._manual_setpoint_endtime() == now_ts + 3600


def test_manual_setpoint_endtime_ignores_imminent_boundary(home_status, homes_data):
    """A boundary a few minutes away is ignored so the override is usable."""
    _homes_with_schedule(homes_data, duration=90, offsets=[0, 604])
    entity = _make_entity(home_status, homes_data)
    monday_10 = datetime(2026, 10, 19, 10, 0, tzinfo=ZoneInfo("Europe/Bucharest"))
    now_ts = int(monday_10.timestamp())
    with patch("custom_components.netatmo_custom.climate.time.time", return_value=now_ts):
        assert entity._manual_setpoint_endtime() == now_ts + 90 * 60


async def test_set_preset_mode_failed_verification_logs_error(
    home_status, homes_data, zero_delays, caplog
):
    """An unverifiable preset change logs an error and clears optimistic state."""
    home_status["body"]["home"]["rooms"] = []
    api = MagicMock()
    api.async_set_therm_mode = AsyncMock(return_value=None)
    entity = _entity_with_api(home_status, homes_data, api=api)
    entity.async_write_ha_state = MagicMock()
    with caplog.at_level("ERROR", logger="custom_components.netatmo_custom.climate"):
        await entity.async_set_preset_mode(PRESET_AWAY)
    assert "Failed to verify preset change to away" in caplog.text
    assert entity._optimistic_preset is None


# --- Post-write setpoint guard (cloud cancels a manual setpoint seconds later) ---


@pytest.fixture
def fast_guard():
    """Make the post-write guard poll immediately."""
    with (
        patch("custom_components.netatmo_custom.climate.SETPOINT_GUARD_POLL_SECONDS", 0),
        patch("custom_components.netatmo_custom.climate.SETPOINT_GUARD_WINDOW_SECONDS", 5),
    ):
        yield


def test_optimistic_temperature_takes_priority(entity):
    """A just-written setpoint overrides the cloud value while its window lasts."""
    entity._optimistic_temperature = 24.0
    entity._optimistic_temperature_until = time.time() + 30
    assert entity.target_temperature == 24.0


def test_optimistic_temperature_expires(entity):
    """Once the window lapses the cloud value is authoritative again."""
    entity._optimistic_temperature = 24.0
    entity._optimistic_temperature_until = time.time() - 1
    assert entity.target_temperature == 20.0


def test_coordinator_update_clears_optimistic_when_cloud_agrees(home_status, homes_data):
    """The optimistic value is dropped as soon as the cloud reports it."""
    entity = _make_entity(home_status, homes_data)
    entity.async_write_ha_state = MagicMock()
    entity._optimistic_temperature = 24.0
    entity._optimistic_temperature_until = time.time() + 30
    _set_room_mode(home_status, "manual")
    home_status["body"]["home"]["rooms"][0]["therm_setpoint_temperature"] = 24.0

    entity._handle_coordinator_update()

    assert entity._optimistic_temperature is None


def test_coordinator_update_keeps_optimistic_while_cloud_lags(home_status, homes_data):
    """A stale schedule report inside the window must not clear the optimistic value."""
    entity = _make_entity(home_status, homes_data)
    entity.async_write_ha_state = MagicMock()
    entity._optimistic_temperature = 24.0
    entity._optimistic_temperature_until = time.time() + 30

    entity._handle_coordinator_update()

    assert entity.target_temperature == 24.0


async def test_set_temperature_sets_optimistic_value(home_status, homes_data):
    """set_temperature shows the requested value immediately."""
    api = MagicMock()
    api.async_set_room_thermpoint = AsyncMock(return_value=None)
    entity = _entity_with_api(home_status, homes_data, api=api)
    _run_api_call_verification(entity)

    await entity.async_set_temperature(temperature=24.0)

    assert entity.target_temperature == 24.0


async def test_set_temperature_verification_uses_raw_cloud_value(
    home_status, homes_data, zero_delays
):
    """The optimistic value must never make an unapplied write look verified."""
    api = MagicMock()
    api.async_set_room_thermpoint = AsyncMock(return_value=None)
    entity = _entity_with_api(home_status, homes_data, api=api)
    entity.async_write_ha_state = MagicMock()

    # Cloud stays at 20.0 while 99.0 is requested: every attempt must fail.
    await entity.async_set_temperature(temperature=99.0)

    assert api.async_set_room_thermpoint.await_count == 5  # 1 + VERIFY_MAX_RETRIES


async def test_guard_reasserts_once_when_cloud_cancels(home_status, homes_data, fast_guard, caplog):
    """A room back on its schedule inside the window gets one re-assert."""
    api = MagicMock()
    api.async_set_room_thermpoint = AsyncMock(return_value=None)
    entity = _entity_with_api(home_status, homes_data, api=api)
    entity.async_write_ha_state = MagicMock()
    _set_room_mode(home_status, "schedule")
    entity._setpoint_generation = 3

    with caplog.at_level("WARNING", logger="custom_components.netatmo_custom.climate"):
        await entity._async_guard_setpoint(24.0, 1893456000, 3)

    api.async_set_room_thermpoint.assert_awaited_once_with(
        "home-1", "room-1", mode="manual", temp=24.0, endtime=1893456000
    )
    assert entity.coordinator.async_request_refresh.await_count == 1
    assert "re-asserting once" in caplog.text


async def test_guard_leaves_a_held_setpoint_alone(home_status, homes_data, fast_guard):
    """A manual setpoint that survived the window is not touched."""
    api = MagicMock()
    api.async_set_room_thermpoint = AsyncMock(return_value=None)
    entity = _entity_with_api(home_status, homes_data, api=api)
    _set_room_mode(home_status, "manual")
    entity._setpoint_generation = 1

    await entity._async_guard_setpoint(24.0, 1893456000, 1)

    api.async_set_room_thermpoint.assert_not_awaited()


async def test_guard_exits_when_a_newer_write_supersedes_it(home_status, homes_data, fast_guard):
    """A guard from an older write must not fight a newer one."""
    api = MagicMock()
    api.async_set_room_thermpoint = AsyncMock(return_value=None)
    entity = _entity_with_api(home_status, homes_data, api=api)
    _set_room_mode(home_status, "schedule")
    entity._setpoint_generation = 2

    await entity._async_guard_setpoint(24.0, 1893456000, 1)

    api.async_set_room_thermpoint.assert_not_awaited()


# --- #16: the active schedule must be visible on the entity -------------------


def _with_schedules(homes_data, schedules, program_id=None):
    home = homes_data["body"]["homes"][0]
    home["schedules"] = schedules
    if program_id is not None:
        home["therm_program"] = program_id
    return homes_data


SCHEDULES = [
    {
        "id": "sched-home",
        "name": "Home",
        "zones": [{"id": "zone-0", "rooms_temp": [{"room_id": "room-1", "temp": 20.0}]}],
    },
    {
        "id": "sched-away",
        "name": "Away",
        "zones": [{"id": "zone-0", "rooms_temp": [{"room_id": "room-1", "temp": 17.0}]}],
    },
]


def test_selected_schedule_is_exposed_from_therm_program(home_status, homes_data):
    """The active program id and its name land on the entity (#16).

    The room setpoint is deliberately left out of every schedule here, so the
    home-level program is the best signal available and must be used.
    """
    _set_room_mode(home_status, "schedule")
    home_status["body"]["home"]["rooms"][0]["therm_setpoint_temperature"] = 25.0
    entity = _make_entity(home_status, _with_schedules(homes_data, SCHEDULES, "sched-away"))
    attrs = entity.extra_state_attributes
    assert attrs["selected_schedule_id"] == "sched-away"
    assert attrs["selected_schedule"] == "Away"


def test_selected_schedule_prefers_the_rooms_own_module_program(home_status, homes_data):
    """A per-module program beats the home-level one (#22)."""
    data = _with_schedules(homes_data, SCHEDULES, "sched-away")
    for module in data["body"]["homes"][0]["modules"]:
        if module["id"] == "therm-1":
            module["therm_program"] = "sched-home"
    entity = _make_entity(home_status, data)
    attrs = entity.extra_state_attributes
    assert attrs["selected_schedule_id"] == "sched-home"
    assert attrs["selected_schedule"] == "Home"


def test_selected_schedule_uses_the_room_setpoint_over_the_home_program(home_status, homes_data):
    """#22: with two thermostats the home program labels the wrong room.

    The room is being held at 20 °C, which only 'Home' carries for this room, so
    the room's own schedule must win over the home-level 'Away' program.
    """
    _set_room_mode(home_status, "schedule")
    entity = _make_entity(home_status, _with_schedules(homes_data, SCHEDULES, "sched-away"))
    attrs = entity.extra_state_attributes
    assert attrs["selected_schedule_id"] == "sched-home"
    assert attrs["selected_schedule"] == "Home"


def test_selected_schedule_ignores_non_dict_schedule_entries(home_status, homes_data):
    """Bare schedule ids in the payload must not raise (AttributeError regression)."""
    data = _with_schedules(homes_data, ["sched-home", "sched-away"], "sched-away")
    entity = _make_entity(home_status, data)
    attrs = entity.extra_state_attributes
    assert "selected_schedule" not in attrs or isinstance(attrs["selected_schedule"], str)


def test_selected_schedule_falls_back_to_inference(home_status, homes_data):
    """With no therm_program in the payload the entity still names a schedule."""
    data = _with_schedules(homes_data, SCHEDULES)
    data["body"]["homes"][0].pop("therm_program", None)
    _set_room_mode(home_status, "schedule")
    entity = _make_entity(home_status, data)
    attrs = entity.extra_state_attributes
    assert attrs.get("selected_schedule_id") in {"sched-home", "sched-away"}
    assert attrs.get("selected_schedule") in {"Home", "Away"}


def test_no_schedules_means_no_schedule_attributes(home_status, homes_data):
    """A home without schedules must not grow empty attributes."""
    entity = _make_entity(home_status, homes_data)
    attrs = entity.extra_state_attributes
    assert "selected_schedule_id" not in attrs
    assert "selected_schedule" not in attrs

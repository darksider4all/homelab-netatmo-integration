# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

_Nothing yet._

## [1.4.3] - 2026-12-26

### Changed
- The climate entity icon is now fixed at `mdi:home-thermometer` regardless of the
  `preset_mode` / Netatmo setpoint mode (#26). The icon previously changed with the preset
  (`home` / `away` / `frost guard` / `none`), which made the same room thermostat look like a
  different device when it switched between scheduled and manual operation. `preset_mode`
  and `hvac_action` remain separate state attributes, so the operating mode and the actual
  heating activity stay independently available.

## [1.4.2] - 2026-12-25

### Fixed
- `hvac_action` now reflects each room's own `heating_power_request` instead of also
  consulting the home-wide `boiler_status` (#24). When one thermostat fired the boiler,
  every climate entity in the home reported `heating` even though only one room had asked
  for heat. Thermostats whose room has `heating_power_request: 0` now report `idle` while
  another room heats.

## [1.4.1] - 2026-11-21

### Fixed
- The `selected_schedule` / `selected_schedule_id` attributes now describe the schedule the
  **room** is following rather than the home-level program (#22). A home with several
  thermostats follows a different schedule per room, so every room except the thermostat that
  owned `therm_program` was labelled with the wrong schedule. Resolution is now most-specific
  first: the room's own module program, then the single schedule whose zone carries the
  setpoint applied right now, then the home-level program, then the setpoint inference.
- `_selected_schedule` no longer raises `AttributeError: 'str' object has no attribute 'get'`
  on payloads that carry bare schedule ids instead of dicts. The exception escaped from
  `extra_state_attributes` and aborted the entire state write for the affected entity.

## [1.4.0] - 2026-11-08

### Added
- The integration registers its webhook with Netatmo itself (`api/addwebhook`) instead of
  printing a URL to paste into dev.netatmo.com, and drops it (`api/dropwebhook`) on unload.
  One retry on failure, and a failure is never fatal: the entry keeps polling as before, so a
  rejected registration degrades the integration rather than breaking it.

### Changed
- Once the registration succeeds the poller becomes a reconciler: 300 s instead of 60 s, with
  the existing immediate refresh on every incoming event. Netatmo reduces polling rate limits
  for polling-based integrations from 1 March 2027, and the 60 s poll plus the 5 s setpoint
  guard are exactly what those limits target.

## [1.3.5] - 2026-11-08

### Added
- `climate` entities expose the schedule the home is following, as the attributes
  `selected_schedule` (its name) and `selected_schedule_id`. Previously the schedule could be
  changed from Home Assistant but never read back, so a switch made in the Netatmo app was
  invisible to automations and to a dashboard selector. The active programme comes from the
  home payload, with the same inference the setpoint logic already uses when the payload does
  not name it. A home without schedules gets neither attribute.

### Removed
- A stray editor backup (`climate.py.bak-i16`) that was committed by mistake and shipped in
  1.3.4. It was never imported; it is gone so the tree matches what runs.

## [1.3.4] - 2026-11-07

### Added
- `sensor.netatmo_fault_class` reports why the integration failed, so a caller can tell a
  local fault from Netatmo's own outage: `cloud_ok`, `cloud_error` (5xx), `network_error`,
  `rate_limited`, `auth_error`, `unknown`. Written straight to the state machine rather than
  as an entity, so it is readable while the config entry is failing setup — exactly when the
  entities do not exist. Without it, every failure looked identical from outside and an
  automation could not choose between repairing and waiting.

## [1.3.3] - 2026-11-07

### Fixed
- Devices are linked to the relay by `via_device_id` instead of the deprecated `via_device`
  identifier tuple, which Home Assistant removes in 2027.8. It logged three frame warnings on
  every setup (climate, sensor, binary_sensor). The relay device id is captured when the relay is
  pre-registered, so nothing else in the device tree changes.
- A manual setpoint cancelled by Netatmo seconds after it was accepted no longer leaves the entity
  (and Google's state report) showing the schedule value. The requested temperature is held for a
  60-second window, and if the room falls back to `schedule` inside it the setpoint is re-asserted
  once, with a warning logged. Bounded and superseded by any newer write — never a retry loop.

## [1.3.2] - 2026-10-20

### Fixed
- Temperature changes no longer appear to "bounce back": `setroomthermpoint` previously omitted
  `endtime`, so Netatmo applied its own room default and dropped the override back to the schedule
  at a time Home Assistant could not predict. A schedule change inside the window still ends the
  override, but it can never extend it.

### Added
- Manual setpoints sent from Home Assistant (including Google Assistant) now carry an explicit
  `endtime` taken from the home's `therm_setpoint_default_duration` — the same "cooldown" the
  Netatmo app uses — so an override lasts as long as it does in the app.
- Climate entities expose `netatmo_setpoint_end_time` so the end of a manual override is visible.

## [1.2.0] - Unreleased

Production-hardening release. No breaking changes — the `netatmo_custom` domain and the
`netatmo_{home_id}_{room_id}` entity unique-id scheme are unchanged, so existing entities and
automations are preserved.

### Added
- Reauthentication flow: token-refresh failures now trigger a Home Assistant reauth prompt
  (`ConfigEntryAuthFailed`) instead of failing silently.
- `system_health.py` reporting Netatmo API reachability.
- `async_remove_entry` (clean webhook teardown on removal) and an `async_migrate_entry` scaffold.
- Diagnostics now include redacted coordinator health (last update, consecutive failures, update
  interval, webhook status, staleness).
- Full test suite (`pytest-homeassistant-custom-component`) covering API retry/rate-limit/error
  paths, coordinator behaviour, config + reauth flow, webhook handling, and entity logic.
- Tooling: `ruff`, `mypy`, `pre-commit`, `py.typed`, and a CI workflow running lint + types + tests.
- `manifest.json` now declares `integration_type: "hub"`.

### Changed
- Setup failures now raise `ConfigEntryNotReady` so Home Assistant retries automatically (previously
  swallowed by a broad `except` that returned `False`).
- `hvac_action` reports `HEATING` when the boiler is firing, not only on heating-power requests.
- Climate state-change verification delays moved to named constants in `const.py`.
- The `set_schedule` service now raises clear `ServiceValidationError`/`HomeAssistantError` messages.

### Security / Privacy
- Webhook handler no longer logs request bodies, enforces a payload size cap (413 on oversized),
  and decodes safely. Signatures are verified and rejected when both header and secret are present.
- Config flow no longer logs OAuth token structure or full `homesdata` responses.
- API client no longer includes raw response bodies in raised error messages.

### Fixed
- Removed dead code and an unnecessary `deepcopy` in the webhook coordinator path.
- Hardened against partial coordinator payloads in climate setup (no more `KeyError`).

### Known gaps (Gold tier, planned)
- Entity-name translations (`translation_key`) for sensors/binary sensors.
- `repairs.py` issues (e.g. missing external URL for webhooks).

## [1.1.1] - 2025
### Fixed
- Pre-register relay devices in the device registry to resolve `via_device` warnings.

## [1.1.0] - 2025
### Added
- HMAC-SHA256 signature verification for Netatmo webhooks.

## [1.0.2] - 2024
### Changed
- Enhanced API resilience; added retry for transient Netatmo error code 13.

## [1.0.1] - 2024
### Fixed
- Correct AUTO HVAC mode transition from OFF.

## [1.0.0] - 2024
### Added
- Initial release: OAuth2 config flow, climate/sensor/binary_sensor platforms, webhook support, and
  the `set_schedule` service.

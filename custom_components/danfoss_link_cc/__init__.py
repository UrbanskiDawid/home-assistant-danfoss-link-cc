"""Danfoss Link CC: rooms, alarms and system state of the touch panel via the Danfoss cloud relay."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import link
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.BINARY_SENSOR, Platform.CLIMATE, Platform.SENSOR]


REQUIRED = ("allRooms", "systemStatus", "allUnresolvedAlarms")


class Coordinator(DataUpdateCoordinator[dict]):
    """Polls GET /api/world (rooms, system state and alarms in one call)."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=timedelta(minutes=1))
        self.device = DeviceInfo(identifiers={(DOMAIN, entry.unique_id)}, name="Danfoss Link CC", manufacturer="Danfoss")
        self.last_success: datetime | None = None
        self.consecutive_failures = 0
        self._down_since: datetime | None = None
        self._room_ids: set[int] | None = None

    async def _call(self, method: str, uri: str, body: dict | None = None):
        return await self.hass.async_add_executor_job(link.request, self.config_entry.data, method, uri, body)

    async def async_write(self, method: str, uri: str, body: dict | None = None):
        """A change requested by the user; failures are reported to them, not as a failed poll."""
        _LOGGER.info("%s %s", method, uri)
        try:
            result = await self._call(method, uri, body)
        except link.LinkError as err:
            _LOGGER.error("%s %s failed: %s", method, uri, err)
            raise HomeAssistantError(f"Danfoss Link CC: {method} {uri} failed: {err}") from err
        _LOGGER.info("%s %s done", method, uri)
        return result

    def _fail(self, reason: str) -> UpdateFailed:
        self.consecutive_failures += 1
        now = dt_util.utcnow()
        if self._down_since is None:
            self._down_since = now
            _LOGGER.warning("Panel data unavailable, entities marked unavailable: %s", reason)
        else:
            _LOGGER.debug("Panel still unavailable (%d failed polls): %s", self.consecutive_failures, reason)
        return UpdateFailed(reason)

    async def _async_update_data(self) -> dict:
        _LOGGER.debug("Poll start")
        try:
            data = await self._call("GET", "/api/world")
        except link.LinkError as err:
            raise self._fail(str(err)) from err
        if not isinstance(data, dict):
            raise self._fail("panel returned no data")
        missing = [k for k in REQUIRED if not isinstance(data.get(k), (dict, list))]
        if missing:
            raise self._fail(f"panel response lacks {', '.join(missing)}")

        now = dt_util.utcnow()
        if self._down_since is not None:
            _LOGGER.info(
                "Panel connection restored after %s (%d failed polls)",
                now - self._down_since, self.consecutive_failures,
            )
        self._down_since, self.consecutive_failures, self.last_success = None, 0, now

        ids = {r["id"] for r in data["allRooms"]}
        if self._room_ids is not None and ids != self._room_ids:
            _LOGGER.warning("Room set changed: missing %s, new %s", sorted(self._room_ids - ids), sorted(ids - self._room_ids))
        self._room_ids = ids
        _LOGGER.debug("Poll ok: %d rooms, %d unresolved alarms", len(ids), len(data["allUnresolvedAlarms"]))
        return data


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    _LOGGER.info("Setup started")
    coordinator = Coordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _LOGGER.info("Setup finished: %d rooms", len(coordinator.data["allRooms"]))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    _LOGGER.info("Unloaded" if ok else "Unload failed")
    return ok

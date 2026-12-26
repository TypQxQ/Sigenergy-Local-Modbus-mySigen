"""The mySigen sign-in, kept across restarts.

mySigen can ask for an emailed code at every sign-in with the password. The
refresh token it gives afterwards needs no code, so it is kept in Home
Assistant's storage. It opens the account like the password does: it must
never reach logs, the diagnostics download or an entity.
"""
from __future__ import annotations

from typing import Any

from .const import DOMAIN

STORE_VERSION = 1


class SavedSignIn:
    """The refresh token of one connection, one per Modbus plant."""

    def __init__(self, hass: Any, plant_entry_id: str) -> None:
        from homeassistant.helpers.storage import Store

        self._store = Store(
            hass, STORE_VERSION, f"{DOMAIN}.sign_in.{plant_entry_id}", private=True
        )

    async def async_load(self, region: str, username: str) -> str | None:
        """The saved token, unless it belongs to another account."""
        data = await self._store.async_load()
        if not isinstance(data, dict) or (
            data.get("region"), data.get("username")
        ) != (region, username):
            return None
        token = data.get("refresh_token")
        return token if isinstance(token, str) and token else None

    async def async_save(self, region: str, username: str, refresh_token: str) -> None:
        """Save at once: mySigen may have ended the previous token already."""
        await self._store.async_save(
            {"region": region, "username": username, "refresh_token": refresh_token}
        )

    async def async_remove(self) -> None:
        await self._store.async_remove()

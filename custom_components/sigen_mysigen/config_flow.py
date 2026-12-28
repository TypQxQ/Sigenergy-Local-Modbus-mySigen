"""Config flow for the Sigenergy ESS mySigen cloud add-on."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from functools import partial
import logging
from typing import Any

from awesomeversion import AwesomeVersion
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_NAME, CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.loader import IntegrationNotFound, async_get_integration

from .api import (
    REGIONS,
    MySigenAuthError,
    MySigenCodeError,
    MySigenCodeRequired,
    MySigenConnectionError,
    MySigenPermissionError,
    MySigenRateLimitError,
    MySigenSession,
    SignInGuard,
)
from .const import (
    CONF_ALLOW_CONTROL,
    CONF_ALLOW_GRID_DISCONNECT,
    CONF_ENTITY_NAME_LANGUAGE,
    CONF_PLANT_ENTRY_ID,
    CONF_REGION,
    CONF_SCAN_INTERVAL,
    DEFAULT_REGION,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    ENTITY_NAME_LANGUAGE_OPTIONS,
    ENTITY_NAME_LANGUAGE_PLANT,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    MIN_MODBUS_VERSION,
    MODBUS_CONF_DEVICE_TYPE,
    MODBUS_DEVICE_TYPE_PLANT,
    MODBUS_DOMAIN,
)

from .link import async_link_problem
from .sign_in import SavedSignIn

_LOGGER = logging.getLogger(__name__)

CONF_CODE = "code"
# Not an error to show: the code step comes next.
_CODE_REQUIRED = "code_required"
# Errors about the code itself, or the way there; the same code step stays.
_STAY_ON_CODE = ("invalid_code", "cannot_connect", "login_rejected", "rate_limited")

_PASSWORD_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
)

_CODE_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="one-time-code")
)

# Asked after sign-in and again under Reconfigure.
_SETTINGS_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_SCAN_INTERVAL): NumberSelector(
            NumberSelectorConfig(
                min=MIN_SCAN_INTERVAL,
                max=MAX_SCAN_INTERVAL,
                step=1,
                unit_of_measurement="s",
                mode=NumberSelectorMode.BOX,
            )
        ),
        probatio.Required(CONF_ALLOW_CONTROL): BooleanSelector(),
        probatio.Required(CONF_ALLOW_GRID_DISCONNECT): BooleanSelector(),
    }
)


def _options(user_input: Mapping[str, Any]) -> dict[str, Any]:
    """Return the stored options for the settings in a submitted form."""
    return {
        CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
        CONF_ALLOW_CONTROL: bool(user_input.get(CONF_ALLOW_CONTROL)),
        CONF_ALLOW_GRID_DISCONNECT: bool(user_input.get(CONF_ALLOW_GRID_DISCONNECT)),
    }


class MySigenConfigFlow(ConfigFlow, domain=DOMAIN):
    """Link a mySigen account to one existing Modbus plant."""

    VERSION = 1
    _data: dict[str, Any]
    _title: str
    # The sign-in in progress, and the account it is for.
    _session: MySigenSession | None = None
    _account: tuple[str, str, str] | None = None
    # What the code step checks, continues with and goes back to.
    _plant_to_check: str | None = None
    _signed_in: Callable[[], Awaitable[ConfigFlowResult]]
    _show_form_again: Callable[[dict[str, str]], ConfigFlowResult]

    async def _async_modbus_problem(self) -> str | None:
        """Return an abort reason when the Modbus integration is unusable."""
        try:
            integration = await async_get_integration(self.hass, MODBUS_DOMAIN)
        except IntegrationNotFound:
            return "modbus_missing"
        version = integration.version
        if version is None or version < AwesomeVersion(MIN_MODBUS_VERSION):
            return "modbus_too_old"
        return None

    def _plants(self) -> dict[str, str]:
        """Return {entry_id: name} for the configured Modbus plants."""
        return {
            entry.entry_id: entry.data.get(CONF_NAME) or entry.title
            for entry in self.hass.config_entries.async_entries(MODBUS_DOMAIN)
            if entry.data.get(MODBUS_CONF_DEVICE_TYPE) == MODBUS_DEVICE_TYPE_PLANT
        }

    async def _async_login_error(
        self,
        region: str,
        username: str,
        password: str,
        plant_entry_id: str | None = None,
        guard: SignInGuard | None = None,
    ) -> str | None:
        """Try one login and return a form error key, or None on success.

        With a plant, also require that the account's station contains one
        of that plant's inverters. `guard` continues the connection's own
        sign-in, for which mySigen has just emailed a code.
        """
        account = (region, username, password)
        if self._session is None or self._account != account or not self._session.usable:
            if self._session is not None:
                # Tried here before: that code was refused, so get a new one.
                guard = None
            self._session = MySigenSession(
                async_get_clientsession(self.hass), *account, guard=guard
            )
            self._account = account
        self._plant_to_check = plant_entry_id
        return await self._async_check_account(self._session)

    async def _async_check_account(
        self, session: MySigenSession, code: str | None = None
    ) -> str | None:
        """Sign in, with the emailed code if given, and check the plant."""
        plant_entry_id = self._plant_to_check
        try:
            if code is not None:
                await session.async_submit_code(code)
            await session.async_sign_in()
            if plant_entry_id is not None:
                problem = await async_link_problem(self.hass, session, plant_entry_id)
                if problem is None:
                    # Make the read the add-on depends on, so an account
                    # without access is refused here and not after setup.
                    await session.async_override_status()
                return problem
        except MySigenCodeRequired:
            return _CODE_REQUIRED
        except MySigenCodeError as err:
            _LOGGER.warning("mySigen refused the emailed code: %s", err)
            return "code_expired" if err.expired else "invalid_code"
        except MySigenAuthError as err:
            _LOGGER.warning("mySigen refused the account: %s", err)
            return "invalid_auth"
        except MySigenRateLimitError:
            return "rate_limited"
        except MySigenPermissionError as err:
            _LOGGER.warning("mySigen did not allow a read: %s", err)
            return "no_permission"
        except MySigenConnectionError as err:
            _LOGGER.warning("mySigen login check failed: %s", err)
            # A server error with a correct request is how the service
            # answers a login method it no longer accepts.
            if err.status is not None and err.status >= 500:
                return "login_rejected"
            return "cannot_connect"
        return None

    async def async_step_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the code mySigen emailed, then continue where it was asked."""
        errors: dict[str, str] = {}
        if user_input is not None:
            # Accept a code copied with spaces.
            code = "".join(user_input[CONF_CODE].split())
            session = self._session
            if not session.waiting_for_code:
                # The code was accepted before; only the check failed.
                code = None
            error = await self._async_check_account(session, code)
            if error is None:
                return await self._signed_in()
            if error == _CODE_REQUIRED:
                error = "invalid_code"
            if error not in _STAY_ON_CODE:
                # A new code, or another account, is needed.
                return self._show_form_again({"base": error})
            errors["base"] = error
        return self.async_show_form(
            step_id="code",
            data_schema=probatio.Schema({probatio.Required(CONF_CODE): _CODE_SELECTOR}),
            description_placeholders={"username": self._account[1]},
            errors=errors,
        )

    async def _async_save_sign_in(self, plant_entry_id: str) -> None:
        """Keep the sign-in for the connection, which then needs no new code."""
        if self._session is not None and self._session.refresh_token:
            region, username, _password = self._account
            await SavedSignIn(self.hass, plant_entry_id).async_save(
                region, username, self._session.refresh_token
            )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the plant and enter the mySigen account."""
        if reason := await self._async_modbus_problem():
            return self.async_abort(reason=reason)
        plants = self._plants()
        if not plants:
            return self.async_abort(reason="no_plant")

        if user_input is None:
            return self._show_user_form(None, {})
        plant_entry_id = user_input[CONF_PLANT_ENTRY_ID]
        if plant_entry_id not in plants:
            return self.async_abort(reason="no_plant")
        # One mySigen connection per Modbus plant.
        await self.async_set_unique_id(plant_entry_id)
        self._abort_if_unique_id_configured()
        error = await self._async_login_error(
            user_input[CONF_REGION],
            user_input[CONF_USERNAME],
            user_input[CONF_PASSWORD],
            plant_entry_id,
        )
        self._data = user_input
        self._title = f"{plants[plant_entry_id]} mySigen"
        if error is None:
            return await self.async_step_settings()
        if error == _CODE_REQUIRED:
            self._signed_in = self.async_step_settings
            self._show_form_again = partial(self._show_user_form, user_input)
            return await self.async_step_code()
        return self._show_user_form(user_input, {"base": error})

    def _show_user_form(
        self, user_input: dict[str, Any] | None, errors: dict[str, str]
    ) -> ConfigFlowResult:
        plants = self._plants()
        schema = probatio.Schema(
            {
                probatio.Required(CONF_PLANT_ENTRY_ID): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            SelectOptionDict(value=entry_id, label=name)
                            for entry_id, name in plants.items()
                        ],
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                probatio.Required(CONF_REGION, default=DEFAULT_REGION): SelectSelector(
                    SelectSelectorConfig(
                        options=list(REGIONS),
                        mode=SelectSelectorMode.DROPDOWN,
                        translation_key="region",
                    )
                ),
                probatio.Required(CONF_USERNAME): TextSelector(
                    TextSelectorConfig(
                        type=TextSelectorType.EMAIL, autocomplete="username"
                    )
                ),
                probatio.Required(CONF_PASSWORD): _PASSWORD_SELECTOR,
            }
        )
        suggested = {
            key: value
            for key, value in (user_input or {}).items()
            if key != CONF_PASSWORD
        }
        if not suggested and len(plants) == 1:
            suggested = {CONF_PLANT_ENTRY_ID: next(iter(plants))}
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the polling interval and what Home Assistant may control.

        Shown once the account has been checked against the plant. The same
        choices stay under Reconfigure.
        """
        if user_input is not None:
            # Another flow may have linked this plant meanwhile.
            self._abort_if_unique_id_configured()
            await self._async_save_sign_in(self._data[CONF_PLANT_ENTRY_ID])
            return self.async_create_entry(
                title=self._title, data=self._data, options=_options(user_input)
            )
        return self.async_show_form(
            step_id="settings",
            data_schema=self.add_suggested_values_to_schema(
                _SETTINGS_SCHEMA,
                {
                    CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL,
                    CONF_ALLOW_CONTROL: False,
                    CONF_ALLOW_GRID_DISCONNECT: False,
                },
            ),
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start again when the stored credentials stop working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the current password of the stored account."""
        if user_input is None:
            return self._show_reauth_form({})
        entry = self._get_reauth_entry()
        password = user_input[CONF_PASSWORD]
        guard = self.hass.data.get(DOMAIN, {}).get(f"{entry.entry_id}_sign_in")
        error = await self._async_login_error(
            entry.data[CONF_REGION], entry.data[CONF_USERNAME], password,
            guard=guard.with_valid_code() if guard else None,
        )
        if error is None:
            return await self._async_finish_reauth(password)
        if error == _CODE_REQUIRED:
            self._signed_in = partial(self._async_finish_reauth, password)
            self._show_form_again = self._show_reauth_form
            return await self.async_step_code()
        return self._show_reauth_form({"base": error})

    async def _async_finish_reauth(self, password: str) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        await self._async_save_sign_in(entry.data[CONF_PLANT_ENTRY_ID])
        return self.async_update_reload_and_abort(
            entry, data_updates={CONF_PASSWORD: password}
        )

    def _show_reauth_form(self, errors: dict[str, str]) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema({probatio.Required(CONF_PASSWORD): _PASSWORD_SELECTOR}),
            description_placeholders={"username": entry.data[CONF_USERNAME]},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the account or the polling interval of an existing link."""
        if user_input is None:
            return self._show_reconfigure_form(None, {})
        entry = self._get_reconfigure_entry()
        username = user_input[CONF_USERNAME]
        # A blank password keeps the stored one.
        password = user_input.get(CONF_PASSWORD) or entry.data[CONF_PASSWORD]
        finish = partial(self._async_finish_reconfigure, user_input, username, password)
        if (username, password) == (
            entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD]
        ):
            # Not signed in again, also after a try with another account.
            self._session = None
            return await finish()
        error = await self._async_login_error(
            entry.data[CONF_REGION],
            username,
            password,
            entry.data[CONF_PLANT_ENTRY_ID],
        )
        if error is None:
            return await finish()
        if error == _CODE_REQUIRED:
            self._signed_in = finish
            self._show_form_again = partial(self._show_reconfigure_form, user_input)
            return await self.async_step_code()
        return self._show_reconfigure_form(user_input, {"base": error})

    async def _async_finish_reconfigure(
        self, user_input: dict[str, Any], username: str, password: str
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        await self._async_save_sign_in(entry.data[CONF_PLANT_ENTRY_ID])
        language = user_input.get(CONF_ENTITY_NAME_LANGUAGE)
        if language not in ENTITY_NAME_LANGUAGE_OPTIONS:
            language = ENTITY_NAME_LANGUAGE_PLANT
        return self.async_update_reload_and_abort(
            entry,
            data_updates={CONF_USERNAME: username, CONF_PASSWORD: password},
            options={
                **entry.options,
                **_options(user_input),
                CONF_ENTITY_NAME_LANGUAGE: language,
            },
        )

    def _show_reconfigure_form(
        self, user_input: dict[str, Any] | None, errors: dict[str, str]
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        schema = probatio.Schema(
            {
                probatio.Required(CONF_USERNAME): TextSelector(
                    TextSelectorConfig(
                        type=TextSelectorType.EMAIL, autocomplete="username"
                    )
                ),
                probatio.Optional(CONF_PASSWORD): _PASSWORD_SELECTOR,
            }
        ).extend(_SETTINGS_SCHEMA.schema).extend(
            {
                probatio.Required(CONF_ENTITY_NAME_LANGUAGE): SelectSelector(
                    SelectSelectorConfig(
                        options=list(ENTITY_NAME_LANGUAGE_OPTIONS),
                        mode=SelectSelectorMode.DROPDOWN,
                        translation_key="entity_name_language",
                    )
                ),
            }
        )
        suggested = {
            CONF_USERNAME: (user_input or entry.data)[CONF_USERNAME],
            CONF_SCAN_INTERVAL: (user_input or {}).get(
                CONF_SCAN_INTERVAL,
                entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            ),
            CONF_ALLOW_CONTROL: (user_input or {}).get(
                CONF_ALLOW_CONTROL, entry.options.get(CONF_ALLOW_CONTROL) is True
            ),
            CONF_ALLOW_GRID_DISCONNECT: (user_input or {}).get(
                CONF_ALLOW_GRID_DISCONNECT,
                entry.options.get(CONF_ALLOW_GRID_DISCONNECT) is True,
            ),
            CONF_ENTITY_NAME_LANGUAGE: (user_input or {}).get(
                CONF_ENTITY_NAME_LANGUAGE,
                entry.options.get(CONF_ENTITY_NAME_LANGUAGE, ENTITY_NAME_LANGUAGE_PLANT),
            ),
        }
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )

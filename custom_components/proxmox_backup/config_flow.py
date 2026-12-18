"""Config flow for Proxmox Backup Server: the server and token, its certificate, then the datastore."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import probatio
from aiopbs import (
    PBSAuthenticationError,
    PBSCertificateError,
    PBSConnectionError,
    PBSError,
    fetch_fingerprint,
)
from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import create_client
from .const import (
    CONF_BACKUP_GROUP,
    CONF_DATASTORE,
    CONF_FINGERPRINT,
    CONF_NAMESPACE,
    CONF_TOKEN_ID,
    CONF_TOKEN_SECRET,
    DEFAULT_BACKUP_GROUP,
    DEFAULT_PORT,
    DOMAIN,
    LOGGER,
    REQUIRED_PRIVILEGES,
)

# PBS's rules for a token id (user@realm!name) and a backup id
TOKEN_ID_RE = re.compile(r"^[^\s:/@!]+@[A-Za-z0-9][A-Za-z0-9._-]*![A-Za-z0-9][A-Za-z0-9._-]*$")
BACKUP_GROUP_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")


def _normalize_fingerprint(value: str) -> str | None:
    """'AB:CD..', 'abcd..' or with spaces → 'ab:cd:..'; None when it isn't a SHA-256 fingerprint."""
    digits = re.sub(r"[\s:]", "", value).lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digits):
        return None
    return ":".join(digits[i : i + 2] for i in range(0, 64, 2))


def _title(data: Mapping[str, Any]) -> str:
    where = data[CONF_DATASTORE]
    if data.get(CONF_NAMESPACE):
        where += f"/{data[CONF_NAMESPACE]}"
    return f"{where} on {data[CONF_HOST]}"


class ProxmoxBackupConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a Proxmox Backup Server datastore as a backup location."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._datastores: list[str] = []
        self._server_fingerprint = ""
        self._server_step_id = "user"

    async def _connect(self) -> str | None:
        """Log in and read the datastores; None when that worked, else the error to show."""
        client = create_client(self.hass, self._data)
        try:
            datastores = await client.datastores()
        except PBSCertificateError:
            # Self-signed (as PBS's own certificate is), or not the one accepted before
            try:
                self._server_fingerprint = await fetch_fingerprint(self._data[CONF_HOST], self._data[CONF_PORT])
            except PBSConnectionError:
                return "cannot_connect"
            return "untrusted_certificate"
        except PBSAuthenticationError:
            return "invalid_auth"
        except PBSConnectionError:
            return "cannot_connect"
        except PBSError:
            LOGGER.exception("Unexpected error from the Proxmox Backup Server")
            return "unknown"
        self._datastores = sorted(d["store"] for d in datastores if d.get("store"))
        if not self._datastores:
            return "no_datastores"
        return None

    def _server_schema(self) -> probatio.Schema:
        # On reconfigure the stored secret is kept when the field is left empty
        secret_key = probatio.Optional if self._server_step_id == "reconfigure" else probatio.Required
        return self.add_suggested_values_to_schema(
            probatio.Schema(
                {
                    probatio.Required(CONF_HOST): str,
                    probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.All(
                        probatio.Coerce(int), probatio.Range(min=1, max=65535)
                    ),
                    probatio.Required(CONF_TOKEN_ID): str,
                    secret_key(probatio.Secret(CONF_TOKEN_SECRET)): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                }
            ),
            {k: v for k, v in self._data.items() if k != CONF_TOKEN_SECRET},
        )

    async def _server_step(self, step_id: str, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        self._server_step_id = step_id
        errors: dict[str, str] = {}
        if user_input is not None:
            # Copied from PBS's dialogs, these easily come with a space or line break
            user_input[CONF_HOST] = user_input[CONF_HOST].strip()
            user_input[CONF_TOKEN_ID] = user_input[CONF_TOKEN_ID].strip()
            user_input[CONF_TOKEN_SECRET] = user_input.get(CONF_TOKEN_SECRET, "").strip()
            if not user_input[CONF_TOKEN_SECRET] and step_id == "reconfigure":
                # Left empty: keep the secret already stored
                user_input[CONF_TOKEN_SECRET] = self._data[CONF_TOKEN_SECRET]
            if not TOKEN_ID_RE.match(user_input[CONF_TOKEN_ID]):
                errors[CONF_TOKEN_ID] = "invalid_token_id"
            else:
                server_changed = (user_input[CONF_HOST], user_input[CONF_PORT]) != (
                    self._data.get(CONF_HOST),
                    self._data.get(CONF_PORT),
                )
                self._data.update(user_input)
                if server_changed:
                    self._data[CONF_FINGERPRINT] = None
                error = await self._connect()
                if error == "untrusted_certificate":
                    return await self.async_step_certificate()
                if error is None:
                    return await self.async_step_datastore()
                errors["base"] = error
        return self.async_show_form(step_id=step_id, data_schema=self._server_schema(), errors=errors)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The server's address and an API token."""
        return await self._server_step("user", user_input)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Another server, token, datastore or backup group."""
        if not self._data:
            self._data = dict(self._get_reconfigure_entry().data)
        return await self._server_step("reconfigure", user_input)

    async def async_step_certificate(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The certificate isn't trusted: compare its fingerprint with PBS's dashboard and accept it."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if not (fingerprint := _normalize_fingerprint(user_input[CONF_FINGERPRINT])):
                errors[CONF_FINGERPRINT] = "invalid_fingerprint"
            else:
                self._data[CONF_FINGERPRINT] = fingerprint
                error = await self._connect()
                if error is None:
                    return await self.async_step_datastore()
                if error == "untrusted_certificate":
                    errors["base"] = "certificate_mismatch"
                else:
                    # The certificate is fine now; what failed (the token, say) is set on the first form
                    return self.async_show_form(
                        step_id=self._server_step_id, data_schema=self._server_schema(), errors={"base": error}
                    )
        schema = self.add_suggested_values_to_schema(
            probatio.Schema({probatio.Required(CONF_FINGERPRINT): str}),
            {CONF_FINGERPRINT: self._server_fingerprint},
        )
        return self.async_show_form(
            step_id="certificate",
            data_schema=schema,
            errors=errors,
            description_placeholders={"fingerprint": self._server_fingerprint, "host": self._data[CONF_HOST]},
        )

    async def async_step_datastore(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Which datastore (and namespace) the backups go to, and the name of their backup group."""
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            datastore = user_input[CONF_DATASTORE]
            namespace = user_input.get(CONF_NAMESPACE, "").strip().strip("/")
            group = user_input[CONF_BACKUP_GROUP].strip()
            if not BACKUP_GROUP_RE.match(group):
                errors[CONF_BACKUP_GROUP] = "invalid_backup_group"
            else:
                client = create_client(self.hass, self._data)
                path = f"/datastore/{datastore}" + (f"/{namespace}" if namespace else "")
                try:
                    namespaces = await client.namespaces(datastore)
                    privileges = await client.privileges(path)
                except PBSAuthenticationError:
                    errors["base"] = "invalid_auth"
                except PBSConnectionError:
                    errors["base"] = "cannot_connect"
                except PBSError:
                    LOGGER.exception("Unexpected error from the Proxmox Backup Server")
                    errors["base"] = "unknown"
                else:
                    missing = [p for p in REQUIRED_PRIVILEGES if p not in privileges]
                    if namespace not in namespaces:
                        errors[CONF_NAMESPACE] = "namespace_not_found"
                    elif missing:
                        errors["base"] = "missing_privileges"
                        placeholders["missing"] = ", ".join(missing)
                        placeholders["path"] = path
            if not errors:
                data = {**self._data, CONF_DATASTORE: datastore, CONF_NAMESPACE: namespace, CONF_BACKUP_GROUP: group}
                match = {
                    CONF_HOST: data[CONF_HOST],
                    CONF_PORT: data[CONF_PORT],
                    CONF_DATASTORE: datastore,
                    CONF_NAMESPACE: namespace,
                    CONF_BACKUP_GROUP: group,
                }
                if self.source == SOURCE_RECONFIGURE:
                    entry = self._get_reconfigure_entry()
                    for other in self._async_current_entries(include_ignore=False):
                        if other.entry_id != entry.entry_id and all(other.data.get(k) == v for k, v in match.items()):
                            return self.async_abort(reason="already_configured")
                    return self.async_update_reload_and_abort(entry, data=data, title=_title(data))
                self._async_abort_entries_match(match)
                return self.async_create_entry(title=_title(data), data=data)

        schema = self.add_suggested_values_to_schema(
            probatio.Schema(
                {
                    probatio.Required(CONF_DATASTORE): SelectSelector(
                        SelectSelectorConfig(options=self._datastores, mode=SelectSelectorMode.DROPDOWN)
                    ),
                    probatio.Optional(CONF_NAMESPACE, default=""): str,
                    probatio.Required(CONF_BACKUP_GROUP, default=DEFAULT_BACKUP_GROUP): str,
                }
            ),
            {
                CONF_DATASTORE: self._data.get(CONF_DATASTORE) or self._datastores[0],
                CONF_NAMESPACE: self._data.get(CONF_NAMESPACE, ""),
                CONF_BACKUP_GROUP: self._data.get(CONF_BACKUP_GROUP, DEFAULT_BACKUP_GROUP),
                **(user_input or {}),
            },
        )
        return self.async_show_form(
            step_id="datastore", data_schema=schema, errors=errors, description_placeholders=placeholders
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The server refuses the token: ask for a token again."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            token_id = user_input[CONF_TOKEN_ID].strip()
            user_input[CONF_TOKEN_SECRET] = user_input[CONF_TOKEN_SECRET].strip()
            if not TOKEN_ID_RE.match(token_id):
                errors[CONF_TOKEN_ID] = "invalid_token_id"
            else:
                self._data = {**entry.data, CONF_TOKEN_ID: token_id, CONF_TOKEN_SECRET: user_input[CONF_TOKEN_SECRET]}
                if (error := await self._connect()) is None:
                    return self.async_update_reload_and_abort(
                        entry,
                        data_updates={CONF_TOKEN_ID: token_id, CONF_TOKEN_SECRET: user_input[CONF_TOKEN_SECRET]},
                    )
                errors["base"] = "certificate_mismatch" if error == "untrusted_certificate" else error
        schema = self.add_suggested_values_to_schema(
            probatio.Schema(
                {
                    probatio.Required(CONF_TOKEN_ID): str,
                    probatio.Required(probatio.Secret(CONF_TOKEN_SECRET)): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                }
            ),
            {CONF_TOKEN_ID: entry.data[CONF_TOKEN_ID]},
        )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            errors=errors,
            description_placeholders={"host": entry.data[CONF_HOST]},
        )

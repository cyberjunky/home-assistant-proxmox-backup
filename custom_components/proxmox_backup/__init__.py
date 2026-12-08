"""The Proxmox Backup Server integration: a backup location for Home Assistant on a Proxmox Backup Server."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from aiopbs import (
    PBSAuthenticationError,
    PBSCertificateError,
    PBSClient,
    PBSConnectionError,
    PBSError,
    PBSNotFoundError,
    PBSPermissionError,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util.ssl import get_default_context

from .const import (
    CONF_BACKUP_GROUP,
    CONF_DATASTORE,
    CONF_FINGERPRINT,
    CONF_NAMESPACE,
    CONF_TOKEN_ID,
    CONF_TOKEN_SECRET,
    DATA_BACKUP_AGENT_LISTENERS,
    DOMAIN,
)


@dataclass
class ProxmoxBackupData:
    """Where the backups go: the client, and the datastore, namespace and backup group on it."""

    client: PBSClient
    datastore: str
    namespace: str
    backup_group: str


type ProxmoxBackupConfigEntry = ConfigEntry[ProxmoxBackupData]


def create_client(hass: HomeAssistant, data: Mapping[str, Any]) -> PBSClient:
    """A client for the server, on Home Assistant's shared HTTP session.

    With a fingerprint, the server's certificate is trusted when it matches (PBS's own certificate
    is self-signed); without one it must be valid.
    """
    return PBSClient(
        async_get_clientsession(hass),
        data[CONF_HOST],
        port=data[CONF_PORT],
        token_id=data[CONF_TOKEN_ID],
        secret=data[CONF_TOKEN_SECRET],
        fingerprint=data.get(CONF_FINGERPRINT) or None,
        ssl_context=get_default_context(),
    )


async def async_setup_entry(hass: HomeAssistant, entry: ProxmoxBackupConfigEntry) -> bool:
    """Set up a backup location on a Proxmox Backup Server."""
    client = create_client(hass, entry.data)
    datastore = entry.data[CONF_DATASTORE]
    try:
        await client.datastore_status(datastore)
    except PBSAuthenticationError as err:
        raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="invalid_auth") from err
    except PBSCertificateError as err:
        # A new certificate doesn't go away by waiting: the user has to check and accept it
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="certificate_changed") from err
    except PBSConnectionError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"host": entry.data[CONF_HOST]},
        ) from err
    except PBSNotFoundError as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="datastore_not_found",
            translation_placeholders={"datastore": datastore},
        ) from err
    except PBSPermissionError as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="no_permission",
            translation_placeholders={"datastore": datastore},
        ) from err
    except PBSError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="api_error", translation_placeholders={"error": str(err)}
        ) from err

    entry.runtime_data = ProxmoxBackupData(
        client=client,
        datastore=datastore,
        namespace=entry.data.get(CONF_NAMESPACE, ""),
        backup_group=entry.data[CONF_BACKUP_GROUP],
    )

    @callback
    def notify_backup_listeners() -> None:
        # The backup integration asks for the agents again when a location comes or goes
        for listener in hass.data.get(DATA_BACKUP_AGENT_LISTENERS, []):
            listener()

    entry.async_on_unload(entry.async_on_state_change(notify_backup_listeners))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ProxmoxBackupConfigEntry) -> bool:
    """Unload a backup location."""
    return True

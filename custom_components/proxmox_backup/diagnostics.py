"""Diagnostics for Proxmox Backup Server: the settings, the server and the snapshots; never the token secret."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from aiopbs import PBSError
from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import BACKUP_TYPE, CONF_TOKEN_SECRET

if TYPE_CHECKING:
    from . import ProxmoxBackupConfigEntry


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ProxmoxBackupConfigEntry) -> dict[str, Any]:
    data = entry.runtime_data
    client = data.client
    result: dict[str, Any] = {"entry": async_redact_data(dict(entry.data), {CONF_TOKEN_SECRET})}
    try:
        result["server"] = await client.version()
        result["datastore"] = await client.datastore_status(data.datastore)
        path = f"/datastore/{data.datastore}" + (f"/{data.namespace}" if data.namespace else "")
        result["privileges"] = sorted(await client.privileges(path))
        result["snapshots"] = [
            {"time": s.backup_time, "files": s.files, "size": s.size, "comment": s.comment, "protected": s.protected}
            for s in await client.snapshots(
                data.datastore, ns=data.namespace, backup_type=BACKUP_TYPE, backup_id=data.backup_group
            )
        ]
    except PBSError as err:
        result["error"] = str(err)
    return result

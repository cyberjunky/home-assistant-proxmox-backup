"""Proxmox Backup Server as a backup location: each Home Assistant backup is one PBS snapshot."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable, Coroutine
from functools import wraps
from typing import Any, Concatenate

from aiopbs import PBSAuthenticationError, PBSError, Snapshot, SnapshotRef
from homeassistant.components.backup import (
    AgentBackup,
    BackupAgent,
    BackupAgentError,
    BackupNotFound,
    OnProgressCallback,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.json import json_dumps
from homeassistant.util.async_ import gather_with_limited_concurrency
from homeassistant.util.json import JSON_DECODE_EXCEPTIONS, json_loads_object

from . import ProxmoxBackupConfigEntry
from .const import ARCHIVE_NAME, BACKUP_TYPE, DATA_BACKUP_AGENT_LISTENERS, DOMAIN, LOGGER, METADATA_NAME

CACHE_TTL = 300
METADATA_CONCURRENCY = 4


async def async_get_backup_agents(hass: HomeAssistant, **kwargs: Any) -> list[BackupAgent]:
    """A backup location for every Proxmox Backup Server entry that is set up."""
    entries: list[ProxmoxBackupConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    return [ProxmoxBackupAgent(hass, entry) for entry in entries]


@callback
def async_register_backup_agents_listener(
    hass: HomeAssistant, *, listener: Callable[[], None], **kwargs: Any
) -> Callable[[], None]:
    """Call the listener when a location is added or removed."""
    hass.data.setdefault(DATA_BACKUP_AGENT_LISTENERS, []).append(listener)

    @callback
    def remove_listener() -> None:
        hass.data[DATA_BACKUP_AGENT_LISTENERS].remove(listener)
        if not hass.data[DATA_BACKUP_AGENT_LISTENERS]:
            del hass.data[DATA_BACKUP_AGENT_LISTENERS]

    return remove_listener


def handle_backup_errors[R, **P](
    func: Callable[Concatenate[ProxmoxBackupAgent, P], Coroutine[Any, Any, R]],
) -> Callable[Concatenate[ProxmoxBackupAgent, P], Coroutine[Any, Any, R]]:
    """Turn the server's errors into the backup integration's, and ask for a new token when it is refused."""

    @wraps(func)
    async def wrapper(self: ProxmoxBackupAgent, *args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await func(self, *args, **kwargs)
        except PBSAuthenticationError as err:
            self._entry.async_start_reauth(self._hass)
            raise BackupAgentError("The Proxmox Backup Server doesn't accept the API token") from err
        except PBSError as err:
            LOGGER.debug("%s failed", func.__name__, exc_info=True)
            raise BackupAgentError(f"Proxmox Backup Server: {err}") from err

    return wrapper


class ProxmoxBackupAgent(BackupAgent):
    """Backups in one backup group of a datastore (and namespace) on a Proxmox Backup Server."""

    domain = DOMAIN

    def __init__(self, hass: HomeAssistant, entry: ProxmoxBackupConfigEntry) -> None:
        super().__init__()
        self._hass = hass
        self._entry = entry
        data = entry.runtime_data
        self._client = data.client
        self._datastore = data.datastore
        self._namespace = data.namespace
        self._group = data.backup_group
        self.name = entry.title
        self.unique_id = entry.entry_id
        # Snapshots never change, so what is read from one is kept; the list is read again after a while
        self._metadata: dict[int, AgentBackup | None] = {}
        self._backups: dict[str, tuple[AgentBackup, SnapshotRef]] = {}
        self._refs: dict[int, SnapshotRef] = {}
        self._backups_expire = 0.0

    @handle_backup_errors
    async def async_upload_backup(
        self,
        *,
        open_stream: Callable[[], Coroutine[Any, Any, AsyncIterator[bytes]]],
        backup: AgentBackup,
        on_progress: OnProgressCallback,
        **kwargs: Any,
    ) -> None:
        """Store the backup as a new snapshot, reusing what the last one already holds."""
        snapshots = await self._snapshots()
        # A snapshot must be newer than the last one in its group, also when an older backup is uploaded
        last = max((s.backup_time for s in snapshots), default=0)
        snapshot = SnapshotRef(BACKUP_TYPE, self._group, max(int(time.time()), last + 1), self._namespace)
        async with await self._client.start_backup(self._datastore, snapshot) as session:
            await session.upload_blob(METADATA_NAME, json_dumps(backup.as_dict()).encode())
            stats = await session.upload_stream(
                ARCHIVE_NAME,
                await open_stream(),
                on_progress=lambda done: on_progress(bytes_uploaded=done),
            )
            await session.finish(notes=f"{backup.name}\n\nHome Assistant backup {backup.backup_id} of {backup.date}")
        LOGGER.debug(
            "Backup %s stored as %s/%s/%s: %s chunks, %s already on the server, %s bytes sent",
            backup.backup_id,
            BACKUP_TYPE,
            self._group,
            snapshot.backup_time,
            stats.chunk_count,
            stats.reused_chunks,
            stats.uploaded_bytes,
        )
        self._metadata[snapshot.backup_time] = backup
        self._backups_expire = 0.0

    @handle_backup_errors
    async def async_download_backup(self, backup_id: str, **kwargs: Any) -> AsyncIterator[bytes]:
        """The backup file, read back from its snapshot with every chunk checked."""
        _, snapshot = await self._find(backup_id)
        reader = await self._client.start_reader(self._datastore, snapshot)
        try:
            await reader.index(ARCHIVE_NAME)  # fails here, before the download starts, when it is missing
        except BaseException:
            await reader.close()
            raise

        async def stream() -> AsyncIterator[bytes]:
            try:
                async for data in reader.iter_archive(ARCHIVE_NAME):
                    yield data
            except PBSError as err:
                raise BackupAgentError(f"Proxmox Backup Server: {err}") from err
            finally:
                await reader.close()

        return stream()

    @handle_backup_errors
    async def async_delete_backup(self, backup_id: str, **kwargs: Any) -> None:
        """Forget the snapshot. PBS frees its chunks at the datastore's next garbage collection."""
        await self._find(backup_id)
        # Every snapshot that holds it, should it have been stored twice
        for backup_time, ref in list(self._refs.items()):
            if (backup := self._metadata.get(backup_time)) and backup.backup_id == backup_id:
                await self._client.forget_snapshot(self._datastore, ref)
                self._metadata.pop(backup_time, None)
        self._backups_expire = 0.0

    @handle_backup_errors
    async def async_list_backups(self, **kwargs: Any) -> list[AgentBackup]:
        return [backup for backup, _ in (await self._list()).values()]

    @handle_backup_errors
    async def async_get_backup(self, backup_id: str, **kwargs: Any) -> AgentBackup:
        backup, _ = await self._find(backup_id)
        return backup

    async def _snapshots(self) -> list[Snapshot]:
        return await self._client.snapshots(
            self._datastore, ns=self._namespace, backup_type=BACKUP_TYPE, backup_id=self._group
        )

    async def _read_metadata(self, snapshot: Snapshot) -> AgentBackup | None:
        try:
            return AgentBackup.from_dict(
                json_loads_object(await self._client.read_blob(self._datastore, snapshot.ref, METADATA_NAME))
            )
        except (*JSON_DECODE_EXCEPTIONS, KeyError, TypeError, ValueError) as err:
            LOGGER.warning("Skipping snapshot %s: its backup description can't be read: %s", snapshot.backup_time, err)
            return None

    async def _list(self) -> dict[str, tuple[AgentBackup, SnapshotRef]]:
        if time.monotonic() < self._backups_expire:
            return self._backups
        # Snapshots without the description are not Home Assistant's (or were not finished): left alone
        snapshots = [s for s in await self._snapshots() if METADATA_NAME in s.files and ARCHIVE_NAME in s.files]
        unread = [s for s in snapshots if s.backup_time not in self._metadata]
        for snapshot, backup in zip(
            unread,
            await gather_with_limited_concurrency(METADATA_CONCURRENCY, *(self._read_metadata(s) for s in unread)),
            strict=True,
        ):
            self._metadata[snapshot.backup_time] = backup
        backups: dict[str, tuple[AgentBackup, SnapshotRef]] = {}
        for snapshot in snapshots:  # oldest first: a backup stored twice is found in its newest snapshot
            if backup := self._metadata.get(snapshot.backup_time):
                backups[backup.backup_id] = (backup, snapshot.ref)
        self._backups = backups
        self._refs = {s.backup_time: s.ref for s in snapshots}
        self._backups_expire = time.monotonic() + CACHE_TTL
        return backups

    async def _find(self, backup_id: str) -> tuple[AgentBackup, SnapshotRef]:
        if found := (await self._list()).get(backup_id):
            return found
        raise BackupNotFound(f"Backup {backup_id} not found")

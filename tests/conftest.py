"""A fake Proxmox Backup Server: the aiopbs client the integration makes, keeping snapshots in memory."""

from __future__ import annotations

from collections.abc import AsyncIterable, AsyncIterator, Callable, Generator
from types import TracebackType
from typing import Any
from unittest.mock import patch

import pytest
from aiopbs import PBSError, PBSNotFoundError, Snapshot, SnapshotRef, UploadStats
from homeassistant.components.backup import AddonInfo, AgentBackup, Folder
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.proxmox_backup.const import DOMAIN

FINGERPRINT = ":".join(["ab"] * 32)
ENTRY_DATA = {
    "host": "pbs.local",
    "port": 8007,
    "token_id": "ha@pbs!backup",
    "token_secret": "secret-uuid",
    "fingerprint": FINGERPRINT,
    "datastore": "backups",
    "namespace": "",
    "backup_group": "homeassistant",
}


def make_backup(backup_id: str = "abc123", size: int = 5000, name: str = "Automatic backup") -> AgentBackup:
    return AgentBackup(
        addons=[AddonInfo(name="Mosquitto", slug="core_mosquitto", version="6.5")],
        backup_id=backup_id,
        date="2026-12-08T03:00:00.000Z",
        database_included=True,
        extra_metadata={"instance_id": "x", "with_automatic_settings": True},
        folders=[Folder.SHARE],
        homeassistant_included=True,
        homeassistant_version="2026.10.4",
        name=name,
        protected=False,
        size=size,
    )


@pytest.fixture(autouse=True)
async def auto_enable_custom_integrations(hass: HomeAssistant, enable_custom_integrations: None) -> None:
    """Load the integration from custom_components."""


class FakeBackupSession:
    def __init__(self, server: FakePBS, snapshot: SnapshotRef) -> None:
        self.server = server
        self.snapshot = snapshot
        self.files: dict[str, bytes] = {}

    async def __aenter__(self) -> FakeBackupSession:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        pass

    async def upload_blob(self, name: str, data: bytes) -> None:
        self.files[name] = data

    async def upload_stream(
        self,
        name: str,
        stream: AsyncIterable[bytes],
        *,
        on_progress: Callable[[int], None] | None = None,
        **kwargs: Any,
    ) -> UploadStats:
        if self.server.upload_error:
            raise self.server.upload_error
        data = b""
        async for piece in stream:
            data += piece
            if on_progress:
                on_progress(len(data))
        self.files[name] = data
        return UploadStats(size=len(data), chunk_count=1, uploaded_chunks=1, uploaded_bytes=len(data))

    async def finish(self, notes: str | None = None) -> None:
        self.server.store(self.snapshot, self.files, notes)


class FakeReader:
    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.closed = False

    async def __aenter__(self) -> FakeReader:
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.close()

    async def close(self) -> None:
        self.closed = True

    async def index(self, name: str) -> Any:
        if name not in self.files:
            raise PBSError(f"the snapshot has no file {name}")
        return None

    async def iter_archive(self, name: str, **kwargs: Any) -> AsyncIterator[bytes]:
        data = self.files[name]
        for pos in range(0, len(data), 1000):
            yield data[pos : pos + 1000]


class FakePBS:
    """Stands in for aiopbs.PBSClient."""

    def __init__(self) -> None:
        self.snapshots_by_time: dict[int, tuple[SnapshotRef, dict[str, bytes], str | None]] = {}
        self.datastore_list = [{"store": "backups"}, {"store": "other"}]
        self.namespace_list = ["", "homes"]
        self.privilege_set = {"Datastore.Backup", "Datastore.Prune"}
        self.error: Exception | None = None  # raised by every REST call
        self.upload_error: Exception | None = None
        self.forgotten: list[SnapshotRef] = []
        self.readers: list[FakeReader] = []
        self.init_kwargs: dict[str, Any] = {}

    def __call__(self, session: Any, host: str, **kwargs: Any) -> FakePBS:
        # Used as the PBSClient class: remember how it was made
        self.init_kwargs = {"host": host, **kwargs}
        return self

    def _check(self) -> None:
        if self.error:
            raise self.error

    def store(self, snapshot: SnapshotRef, files: dict[str, bytes], notes: str | None) -> None:
        self.snapshots_by_time[snapshot.backup_time] = (snapshot, dict(files), notes)

    async def version(self) -> dict[str, Any]:
        self._check()
        return {"version": "4.2", "release": "9"}

    async def datastores(self) -> list[dict[str, Any]]:
        self._check()
        return self.datastore_list

    async def datastore_status(self, store: str) -> dict[str, Any]:
        self._check()
        if store not in {d["store"] for d in self.datastore_list}:
            raise PBSNotFoundError("no such datastore")
        return {"total": 1000, "used": 400, "avail": 600}

    async def namespaces(self, store: str) -> list[str]:
        self._check()
        return self.namespace_list

    async def privileges(self, path: str) -> set[str]:
        self._check()
        return self.privilege_set

    async def snapshots(
        self, store: str, *, ns: str = "", backup_type: str | None = None, backup_id: str | None = None
    ) -> list[Snapshot]:
        self._check()
        return [
            Snapshot(
                ref.backup_type,
                ref.backup_id,
                ref.backup_time,
                ref.ns,
                files={name: len(data) for name, data in files.items()},
                comment=(notes or "").split("\n")[0] or None,
            )
            for ref, files, notes in sorted(self.snapshots_by_time.values(), key=lambda s: s[0].backup_time)
            if ref.backup_type == backup_type and ref.backup_id == backup_id and ref.ns == ns
        ]

    async def read_blob(self, store: str, snapshot: SnapshotRef, file_name: str) -> bytes:
        self._check()
        return self.snapshots_by_time[snapshot.backup_time][1][file_name]

    async def forget_snapshot(self, store: str, snapshot: SnapshotRef) -> None:
        self._check()
        self.forgotten.append(snapshot)
        del self.snapshots_by_time[snapshot.backup_time]

    async def start_backup(self, store: str, snapshot: SnapshotRef) -> FakeBackupSession:
        self._check()
        return FakeBackupSession(self, snapshot)

    async def start_reader(self, store: str, snapshot: SnapshotRef) -> FakeReader:
        self._check()
        reader = FakeReader(self.snapshots_by_time[snapshot.backup_time][1])
        self.readers.append(reader)
        return reader


@pytest.fixture
def pbs() -> Generator[FakePBS]:
    fake = FakePBS()
    with (
        patch("custom_components.proxmox_backup.PBSClient", new=fake),
        patch("custom_components.proxmox_backup.config_flow.fetch_fingerprint", return_value=FINGERPRINT),
    ):
        yield fake


@pytest.fixture
def config_entry() -> MockConfigEntry:
    return MockConfigEntry(domain=DOMAIN, title="backups on pbs.local", data=dict(ENTRY_DATA))

"""The backup location: upload, list, download and delete, as Home Assistant's backup integration uses them."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from unittest.mock import patch

import pytest
from aiopbs import PBSAuthenticationError, PBSCertificateError, PBSConnectionError, PBSError, SnapshotRef
from homeassistant.components.backup import DOMAIN as BACKUP_DOMAIN
from homeassistant.components.backup import BackupAgentError, BackupNotFound
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator, WebSocketGenerator

from custom_components.proxmox_backup.backup import ProxmoxBackupAgent, async_get_backup_agents
from custom_components.proxmox_backup.const import ARCHIVE_NAME, DOMAIN, METADATA_NAME

from .conftest import FakePBS, make_backup

DATA = bytes(range(256)) * 20  # 5120 bytes


async def _stream() -> AsyncIterator[bytes]:
    for pos in range(0, len(DATA), 1500):
        yield DATA[pos : pos + 1500]


async def _open_stream() -> AsyncIterator[bytes]:
    return _stream()


@pytest.fixture
async def agent(hass: HomeAssistant, pbs: FakePBS, config_entry: MockConfigEntry) -> ProxmoxBackupAgent:
    with patch("homeassistant.components.backup.is_hassio", return_value=False):
        assert await async_setup_component(hass, BACKUP_DOMAIN, {})
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    agents = await async_get_backup_agents(hass)
    assert len(agents) == 1
    assert isinstance(agents[0], ProxmoxBackupAgent)
    return agents[0]


async def _upload(agent: ProxmoxBackupAgent, backup_id: str = "abc123", name: str = "Automatic backup") -> list[int]:
    progress: list[int] = []
    await agent.async_upload_backup(
        open_stream=_open_stream,
        backup=make_backup(backup_id, size=len(DATA), name=name),
        on_progress=lambda *, bytes_uploaded, **kw: progress.append(bytes_uploaded),
    )
    return progress


async def test_agents_info(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, agent: ProxmoxBackupAgent, config_entry: MockConfigEntry
) -> None:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "backup/agents/info"})
    response = await client.receive_json()
    assert {"agent_id": f"{DOMAIN}.{config_entry.entry_id}", "name": "backups on pbs.local"} in response["result"][
        "agents"
    ]

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    await client.send_json_auto_id({"type": "backup/agents/info"})
    response = await client.receive_json()
    assert all(a["agent_id"].split(".")[0] != DOMAIN for a in response["result"]["agents"])


async def test_upload_becomes_a_snapshot(agent: ProxmoxBackupAgent, pbs: FakePBS) -> None:
    progress = await _upload(agent)
    assert progress[-1] == len(DATA)
    [(snapshot, files, notes)] = pbs.snapshots_by_time.values()
    assert (snapshot.backup_type, snapshot.backup_id, snapshot.ns) == ("host", "homeassistant", "")
    assert files[ARCHIVE_NAME] == DATA
    assert json.loads(files[METADATA_NAME])["backup_id"] == "abc123"
    assert notes.startswith("Automatic backup\n")


async def test_snapshot_time_is_after_the_last(agent: ProxmoxBackupAgent, pbs: FakePBS) -> None:
    """A snapshot must be newer than the group's last, also when one is from the future."""
    future = 4_000_000_000
    pbs.store(SnapshotRef("host", "homeassistant", future), {"x.blob": b""}, None)
    await _upload(agent)
    assert max(pbs.snapshots_by_time) == future + 1


async def test_list_get_download_delete(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, agent: ProxmoxBackupAgent, pbs: FakePBS
) -> None:
    await _upload(agent, "first")
    await _upload(agent, "second", name="Before the update")
    # Other snapshots in the group without Home Assistant's description are left out
    pbs.store(SnapshotRef("host", "homeassistant", 5_000_000_000), {"other.didx": b"x"}, None)

    backups = await agent.async_list_backups()
    assert {b.backup_id: b.name for b in backups} == {"first": "Automatic backup", "second": "Before the update"}
    assert (await agent.async_get_backup("second")).size == len(DATA)
    with pytest.raises(BackupNotFound):
        await agent.async_get_backup("missing")

    client = await hass_client()
    response = await client.get(f"/api/backup/download/second?agent_id={agent.agent_id}")
    assert response.status == 200
    assert await response.read() == DATA
    assert pbs.readers[-1].closed

    response = await client.get(f"/api/backup/download/missing?agent_id={agent.agent_id}")
    assert response.status == 404

    await agent.async_delete_backup("first")
    assert [s.backup_time for s in pbs.forgotten] and len(pbs.forgotten) == 1
    assert [b.backup_id for b in await agent.async_list_backups()] == ["second"]
    with pytest.raises(BackupNotFound):
        await agent.async_delete_backup("first")


async def test_list_via_websocket(
    hass: HomeAssistant, hass_ws_client: WebSocketGenerator, agent: ProxmoxBackupAgent
) -> None:
    await _upload(agent)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "backup/info"})
    response = await client.receive_json()
    assert response["success"]
    [backup] = response["result"]["backups"]
    assert backup["backup_id"] == "abc123"
    assert agent.agent_id in backup["agents"]


async def test_unreadable_description_is_skipped(agent: ProxmoxBackupAgent, pbs: FakePBS) -> None:
    await _upload(agent)
    pbs.store(
        SnapshotRef("host", "homeassistant", 5_000_000_000), {METADATA_NAME: b"{broken", ARCHIVE_NAME: b"x"}, None
    )
    assert [b.backup_id for b in await agent.async_list_backups()] == ["abc123"]


async def test_errors(
    hass: HomeAssistant, agent: ProxmoxBackupAgent, pbs: FakePBS, config_entry: MockConfigEntry
) -> None:
    pbs.error = PBSConnectionError("down")
    with pytest.raises(BackupAgentError, match="down"):
        await agent.async_list_backups()
    pbs.error = None
    pbs.upload_error = PBSError("disk full")
    with pytest.raises(BackupAgentError, match="disk full"):
        await _upload(agent)
    assert not pbs.snapshots_by_time  # not finished: the server drops it

    pbs.upload_error = None
    pbs.error = PBSAuthenticationError("401")
    with pytest.raises(BackupAgentError):
        await _upload(agent)
    await hass.async_block_till_done()
    assert any(flow["context"]["source"] == "reauth" for flow in config_entry.async_get_active_flows(hass, {"reauth"}))


@pytest.mark.parametrize(
    ("error", "state"),
    [
        (PBSConnectionError("down"), ConfigEntryState.SETUP_RETRY),
        (PBSAuthenticationError("401"), ConfigEntryState.SETUP_ERROR),
        (PBSCertificateError("changed"), ConfigEntryState.SETUP_ERROR),
        (PBSError("odd"), ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_setup_errors(
    hass: HomeAssistant, pbs: FakePBS, config_entry: MockConfigEntry, error: Exception, state: ConfigEntryState
) -> None:
    pbs.error = error
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is state


async def test_missing_datastore(hass: HomeAssistant, pbs: FakePBS, config_entry: MockConfigEntry) -> None:
    pbs.datastore_list = [{"store": "other"}]
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_diagnostics(
    hass: HomeAssistant, agent: ProxmoxBackupAgent, pbs: FakePBS, config_entry: MockConfigEntry
) -> None:
    from custom_components.proxmox_backup.diagnostics import async_get_config_entry_diagnostics

    await _upload(agent)
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    for key in ("host", "token_id", "token_secret"):
        assert diagnostics["entry"][key] == "**REDACTED**"
    assert diagnostics["privileges"] == ["Datastore.Backup", "Datastore.Prune"]
    assert len(diagnostics["snapshots"]) == 1

    # Nor do they come along in the text of an error
    pbs.error = PBSError("pbs.local:8007 refused ha@pbs!backup of ha@pbs")
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["error"] == "**REDACTED**:8007 refused **REDACTED** of **REDACTED**"

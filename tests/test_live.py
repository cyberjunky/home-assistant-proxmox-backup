"""End to end against a real Proxmox Backup Server, when one is given in the environment; skipped otherwise.

    PBS_HOST=... PBS_PORT=8007 PBS_TOKEN_ID='user@pbs!token' PBS_SECRET=... PBS_STORE=... \
    PBS_FINGERPRINT=ab:cd:... pytest tests/test_live.py

Home Assistant's own backup manager makes a backup to this location and to the local one; the copy
read back from PBS must be the same, byte for byte. The snapshots go to the group host/ha-live-test.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from unittest.mock import patch

import pytest
from homeassistant.components.backup import DOMAIN as BACKUP_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator, WebSocketGenerator

from custom_components.proxmox_backup.const import DOMAIN

pytestmark = pytest.mark.skipif(not os.environ.get("PBS_HOST"), reason="no test server (PBS_HOST)")


async def _call(ws, message: dict) -> dict:
    """Send a command and return its result, skipping the events in between."""
    await ws.send_json_auto_id(message)
    while (reply := await ws.receive_json()).get("type") != "result":
        pass
    assert reply["success"], reply
    return reply["result"]


@pytest.fixture
def socket_enabled_for_pbs(socket_enabled: None) -> None:
    """The test talks to a real server."""


async def test_backup_to_pbs_and_back(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_client: ClientSessionGenerator,
    socket_enabled_for_pbs: None,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="live",
        data={
            "host": os.environ["PBS_HOST"],
            "port": int(os.environ.get("PBS_PORT", "8007")),
            "token_id": os.environ["PBS_TOKEN_ID"],
            "token_secret": os.environ["PBS_SECRET"],
            "fingerprint": os.environ.get("PBS_FINGERPRINT"),
            "datastore": os.environ["PBS_STORE"],
            "namespace": "",
            "backup_group": "ha-live-test",
        },
    )

    # Something to back up besides the config
    def write_file() -> None:
        with open(hass.config.path("big.bin"), "wb") as file:
            file.write(os.urandom(9_000_000))

    await hass.async_add_executor_job(write_file)
    with patch("homeassistant.components.backup.is_hassio", return_value=False):
        assert await async_setup_component(hass, BACKUP_DOMAIN, {})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    agent_id = f"{DOMAIN}.{entry.entry_id}"

    ws = await hass_ws_client(hass)
    # Earlier runs may have left backups here and in the (shared) test config's local folder
    for old in (await _call(ws, {"type": "backup/info"}))["backups"]:
        if old["name"] == "Live test":
            await _call(ws, {"type": "backup/delete", "backup_id": old["backup_id"]})

    await ws.send_json_auto_id({"type": "backup/subscribe_events"})
    await ws.send_json_auto_id(
        {
            "type": "backup/generate",
            "agent_ids": ["backup.local", agent_id],
            "name": "Live test",
            "include_database": True,
        }
    )
    # Replies and events come mixed: read until the backup is done
    events = []
    async with asyncio.timeout(240):
        while True:
            message = await ws.receive_json()
            if message.get("type") == "result":
                assert message["success"], message
            elif message.get("type") == "event" and message["event"].get("manager_state") == "create_backup":
                events.append(message["event"])
                if message["event"].get("state") in ("completed", "failed"):
                    break
    assert events[-1]["state"] == "completed", events

    info = await _call(ws, {"type": "backup/info"})
    assert not info["agent_errors"], info["agent_errors"]
    [backup] = [b for b in info["backups"] if b["name"] == "Live test"]
    assert set(backup["agents"]) == {"backup.local", agent_id}

    client = await hass_client()
    copies = {}
    for agent in ("backup.local", agent_id):
        response = await client.get(f"/api/backup/download/{backup['backup_id']}?agent_id={agent}")
        assert response.status == 200
        copies[agent] = hashlib.sha256(await response.read()).hexdigest()
    assert copies["backup.local"] == copies[agent_id]

    assert await _call(ws, {"type": "backup/delete", "backup_id": backup["backup_id"]}) == {"agent_errors": {}}
    await hass.async_add_executor_job(os.remove, hass.config.path("big.bin"))

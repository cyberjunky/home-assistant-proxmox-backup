"""Adding a Proxmox Backup Server: the server and token, its certificate, the datastore; a new token; reconfigure."""

from __future__ import annotations

from aiopbs import PBSAuthenticationError, PBSCertificateError, PBSConnectionError, PBSError
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.proxmox_backup.const import DOMAIN

from .conftest import ENTRY_DATA, FINGERPRINT, FakePBS

SERVER = {"host": " pbs.local ", "port": 8007, "token_id": "ha@pbs!backup", "token_secret": "secret-uuid"}
WHERE = {"datastore": "backups", "namespace": "", "backup_group": "homeassistant"}


async def _start(hass: HomeAssistant) -> dict:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result


async def test_trusted_certificate(hass: HomeAssistant, pbs: FakePBS) -> None:
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], SERVER)
    assert result["step_id"] == "datastore"
    assert pbs.init_kwargs["fingerprint"] is None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], WHERE)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "backups on pbs.local"
    assert result["data"] == {**ENTRY_DATA, "fingerprint": None}


async def test_self_signed_certificate(hass: HomeAssistant, pbs: FakePBS) -> None:
    result = await _start(hass)
    pbs.error = PBSCertificateError("self-signed")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], SERVER)
    assert result["step_id"] == "certificate"
    assert result["description_placeholders"]["fingerprint"] == FINGERPRINT

    # A wrong fingerprint is refused by the server's certificate
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"fingerprint": "cd" * 32})
    assert result["errors"] == {"base": "certificate_mismatch"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"fingerprint": "not hex"})
    assert result["errors"] == {"fingerprint": "invalid_fingerprint"}

    pbs.error = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"fingerprint": FINGERPRINT.upper()})
    assert result["step_id"] == "datastore"
    assert pbs.init_kwargs["fingerprint"] == FINGERPRINT
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"datastore": "other", "namespace": "/homes/", "backup_group": "ha-main"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "other/homes on pbs.local"
    assert result["data"]["fingerprint"] == FINGERPRINT
    assert result["data"]["namespace"] == "homes"
    assert result["data"]["backup_group"] == "ha-main"


async def test_server_errors(hass: HomeAssistant, pbs: FakePBS) -> None:
    result = await _start(hass)
    for error, key in (
        (PBSAuthenticationError("401"), "invalid_auth"),
        (PBSConnectionError("down"), "cannot_connect"),
        (PBSError("odd"), "unknown"),
    ):
        pbs.error = error
        result = await hass.config_entries.flow.async_configure(result["flow_id"], SERVER)
        assert result["errors"] == {"base": key}
    pbs.error = None
    pbs.datastore_list = []
    result = await hass.config_entries.flow.async_configure(result["flow_id"], SERVER)
    assert result["errors"] == {"base": "no_datastores"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**SERVER, "token_id": "no-realm"})
    assert result["errors"] == {"token_id": "invalid_token_id"}


async def test_datastore_errors(hass: HomeAssistant, pbs: FakePBS) -> None:
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], SERVER)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**WHERE, "backup_group": "no spaces"})
    assert result["errors"] == {"backup_group": "invalid_backup_group"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**WHERE, "namespace": "missing"})
    assert result["errors"] == {"namespace": "namespace_not_found"}
    pbs.privilege_set = {"Datastore.Backup"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], WHERE)
    assert result["errors"] == {"base": "missing_privileges"}
    assert result["description_placeholders"] == {"missing": "Datastore.Prune", "path": "/datastore/backups"}
    pbs.privilege_set = {"Datastore.Backup", "Datastore.Prune"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], WHERE)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_already_configured(hass: HomeAssistant, pbs: FakePBS, config_entry: MockConfigEntry) -> None:
    config_entry.add_to_hass(hass)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], SERVER)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], WHERE)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth(hass: HomeAssistant, pbs: FakePBS, config_entry: MockConfigEntry) -> None:
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    pbs.error = PBSAuthenticationError("401")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"token_id": "ha@pbs!backup", "token_secret": "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    pbs.error = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"token_id": "ha@pbs!new", "token_secret": "new-secret"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data["token_id"] == "ha@pbs!new"
    assert config_entry.data["token_secret"] == "new-secret"
    assert config_entry.data["fingerprint"] == FINGERPRINT


async def test_reconfigure_new_certificate(hass: HomeAssistant, pbs: FakePBS, config_entry: MockConfigEntry) -> None:
    """PBS got a new certificate: reconfigure shows the new fingerprint to accept."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    new = "cd:" * 31 + "cd"
    pbs.error = PBSCertificateError("mismatch")
    with_new = {**SERVER, "host": "pbs.local"}
    from unittest.mock import patch

    with patch("custom_components.proxmox_backup.config_flow.fetch_fingerprint", return_value=new):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], with_new)
    assert result["step_id"] == "certificate"
    assert result["description_placeholders"]["fingerprint"] == new
    pbs.error = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"fingerprint": new})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**WHERE, "backup_group": "ha2"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data["fingerprint"] == new
    assert config_entry.data["backup_group"] == "ha2"
    assert config_entry.title == "backups on pbs.local"


async def test_reconfigure_only_the_datastore(hass: HomeAssistant, pbs: FakePBS, config_entry: MockConfigEntry) -> None:
    """The token secret can be left empty on reconfigure: the stored one is kept."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "pbs.local", "port": 8007, "token_id": "ha@pbs!backup"}
    )
    assert result["step_id"] == "datastore"
    assert pbs.init_kwargs["fingerprint"] == FINGERPRINT
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**WHERE, "datastore": "other"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {**ENTRY_DATA, "datastore": "other"}
    assert config_entry.title == "other on pbs.local"


async def test_token_refused_after_the_certificate(hass: HomeAssistant, pbs: FakePBS) -> None:
    """The certificate is accepted but the token isn't: back to the token, with the fingerprint kept."""
    result = await _start(hass)
    pbs.error = PBSCertificateError("self-signed")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], SERVER)
    assert result["step_id"] == "certificate"
    pbs.error = PBSAuthenticationError("401")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"fingerprint": FINGERPRINT})
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "invalid_auth"}
    pbs.error = None
    # A secret copied with a line break still works
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**SERVER, "host": "pbs.local", "token_secret": " secret-uuid\n"}
    )
    assert result["step_id"] == "datastore"
    assert pbs.init_kwargs["secret"] == "secret-uuid"
    assert pbs.init_kwargs["fingerprint"] == FINGERPRINT
    result = await hass.config_entries.flow.async_configure(result["flow_id"], WHERE)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["fingerprint"] == FINGERPRINT

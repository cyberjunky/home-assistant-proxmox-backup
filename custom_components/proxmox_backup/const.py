"""Constants for the Proxmox Backup Server integration."""

import logging
from collections.abc import Callable

from homeassistant.util.hass_dict import HassKey

DOMAIN = "proxmox_backup"
LOGGER = logging.getLogger(__package__)

CONF_TOKEN_ID = "token_id"
CONF_TOKEN_SECRET = "token_secret"
CONF_FINGERPRINT = "fingerprint"
CONF_DATASTORE = "datastore"
CONF_NAMESPACE = "namespace"
CONF_BACKUP_GROUP = "backup_group"

DEFAULT_PORT = 8007
DEFAULT_BACKUP_GROUP = "homeassistant"

# Every Home Assistant backup is one snapshot of the group host/<backup group>, holding the backup
# file as a chunked archive and Home Assistant's description of it as a blob. The names never
# change, so each backup can reuse the chunks of the one before; PBS's Download button gives the
# archive as "backup.tar"
BACKUP_TYPE = "host"
ARCHIVE_NAME = "backup.tar.didx"
METADATA_NAME = "ha-backup.json.blob"

# Backup and forget need these on the datastore (or namespace); the DatastorePowerUser role has both
REQUIRED_PRIVILEGES = ("Datastore.Backup", "Datastore.Prune")

DATA_BACKUP_AGENT_LISTENERS: HassKey[list[Callable[[], None]]] = HassKey(f"{DOMAIN}.backup_agent_listeners")

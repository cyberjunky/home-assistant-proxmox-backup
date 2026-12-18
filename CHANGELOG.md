# Changelog

## 0.1.2

- Diagnostics no longer show the host or the token ID, which names the PBS user, also not in an error message. The token secret was already left out. Diagnostics downloaded with an earlier version still have them: check those before sharing.

## 0.1.1

- Reconfigure no longer asks for the token secret again: leave it empty to keep the stored one, so changing only the datastore, namespace or backup group takes no token.

## 0.1.0

**After installing:** make an API token in PBS with the role DatastorePowerUser on a datastore, add the integration, and turn the new location on in **Settings → System → Backups → Backup settings**. Turn its encryption off to store only what changed (see the README).

- First version. A Proxmox Backup Server datastore (and namespace) as a backup location: each backup a PBS snapshot in its own backup group, chunked so that unchanged add-ons and folders are not stored again; download and restore from it with every chunk checked; delete forgets the snapshot. Self-signed certificates accepted by fingerprint, a new token asked for when PBS refuses it, a new certificate or datastore through Reconfigure, and diagnostics without the token secret. The README describes backing up, restoring parts and a full restore on a new machine.

[![GitHub Release][releases-shield]][releases]
[![GitHub Activity][commits-shield]][commits]
[![License][license-shield]](LICENSE)
![Project Maintenance][maintenance-shield]

[![Donate via PayPal](https://img.shields.io/badge/Donate-PayPal-blue.svg?style=for-the-badge&logo=paypal)](https://www.paypal.me/cyberjunkynl/)
[![Sponsor on GitHub](https://img.shields.io/badge/Sponsor-GitHub-red.svg?style=for-the-badge&logo=github)](https://github.com/sponsors/cyberjunky)

# Proxmox Backup Server

<img src="custom_components/proxmox_backup/brand/icon.png" alt="Proxmox Backup Server" width="128" align="right">

Your Home Assistant backups on a [Proxmox Backup Server](https://www.proxmox.com/en/products/proxmox-backup-server/overview)
(PBS). The server becomes one more **backup location** in **Settings → System → Backups**, next to the local
one and Home Assistant Cloud. What gets backed up, when, how many copies to keep, and restoring: all of that
stays in Home Assistant's own backup screens.

Each backup becomes a real PBS snapshot, so PBS treats it like any other backup:

- **Only what changed is stored again.** A backup is cut into chunks, and chunks that the previous backup
  already has are not sent or stored a second time. Add-ons that didn't change since the last backup take no
  new space. Your history database changes every time, so that part is stored anew.
- **Checked, both ways.** PBS can verify every snapshot on a schedule. When Home Assistant reads a backup back,
  every chunk is checked against its checksum.
- **Off-site copies, retention, notifications:** PBS's own sync jobs, prune jobs and mail work on these
  snapshots too.
- **Get a backup without Home Assistant.** PBS's web interface downloads any of them as the original backup
  file, which is what you need on a new machine (see [Full restore](#full-restore-on-a-new-machine)).

It talks to PBS with its own backup protocol, through [aiopbs](https://github.com/cyberjunky/python-aiopbs), so
nothing else needs to be installed.

## Installation

In HACS, search for **Proxmox Backup Server**, download it, and restart Home Assistant.

If the search doesn't find it, add `https://github.com/cyberjunky/home-assistant-proxmox-backup` as a custom
repository of the type *Integration* first.

## Setup

### 1. In Proxmox Backup Server: a token for Home Assistant

Give Home Assistant its own API token, with rights on one datastore only. In PBS:

1. **Configuration → Access Control → User Management → Add**: a user such as `homeassistant`, realm
   *Proxmox Backup authentication server* (`pbs`).
2. **API Token → Add**: user `homeassistant@pbs`, a name such as `backup`. Copy the **secret**: PBS shows it
   only once.
3. **Datastore** → your datastore → **Permissions → Add → API Token Permission**: the token
   `homeassistant@pbs!backup`, path `/datastore/<name>`, role **DatastorePowerUser**. Do the same for the
   user (**User Permission**): a token never gets more rights than its user.

Or in PBS's **Shell**, for a datastore called `backups`:

```bash
proxmox-backup-manager user create homeassistant@pbs
proxmox-backup-manager user generate-token homeassistant@pbs backup
proxmox-backup-manager acl update /datastore/backups DatastorePowerUser --auth-id homeassistant@pbs
proxmox-backup-manager acl update /datastore/backups DatastorePowerUser --auth-id 'homeassistant@pbs!backup'
```

*DatastorePowerUser* lets the token make backups, read them and delete its own; it can't touch other backups
on the datastore.

### 2. In Home Assistant: the backup location

**Settings → Devices & services → Add integration → Proxmox Backup Server**:

| | |
|---|---|
| Host, port | The server's address; the port is `8007` |
| Token ID, secret | `homeassistant@pbs!backup` and the secret from step 1 |
| Certificate | PBS makes its own certificate, which Home Assistant doesn't know. You are shown its **fingerprint**: compare it with PBS's **Dashboard → Show Fingerprint** and accept it only if they are the same. From then on Home Assistant trusts that certificate and no other. A server with a valid certificate skips this step |
| Datastore | The datastores the token may use |
| Namespace | Optional: a namespace in the datastore (made in PBS first). Empty is the datastore's root |
| Backup group | Every backup becomes a snapshot in the group `host/homeassistant`. With more than one Home Assistant on one datastore, give each its own name |

The location is called after the datastore and the server, such as *backups on 192.168.1.20*. You can add more
than one: another datastore, or another server.

## Back up

**Settings → System → Backups → Backup settings**:

1. **Automatic backups:** when they run, and what goes in them: Home Assistant's settings (always), the
   history, media, the share folder, and all add-ons or only the ones you pick.
2. **Locations:** turn the Proxmox Backup Server location on. Open it (click the location) for its own
   settings:
   - **Encryption.** On by default: Home Assistant encrypts the backup before it leaves, so PBS only ever
     stores scrambled data. Encrypted data never looks the same twice, so **every backup is then stored in
     full**. Turn encryption off for this location to get the space savings. The backup then sits readable on
     your PBS, including `secrets.yaml` and the keys of your integrations, so do that only for a server you
     trust as much as Home Assistant itself. Keep your **encryption key** (the *emergency kit*) somewhere
     safe either way: without it an encrypted backup can't be restored.
   - **Retention:** how many backups (or days) this location keeps. Home Assistant deletes older ones;
     PBS frees their space at its next garbage collection.
3. **Back up now** (top right) makes one right away, to the locations you pick.

Leave PBS's own prune jobs off for this group, or set them to keep at least as many: a snapshot that PBS
prunes simply disappears from Home Assistant's list.

PBS itself: plan a **garbage collection** job (it frees deleted backups' space) and a **verify** job on the
datastore, as for any PBS datastore. Keep PBS on another machine than Home Assistant (a NAS, another server),
or sync its datastore off-site: a backup on the same disk doesn't survive that disk.

## Restore some parts

For when Home Assistant still runs: undo an update, get back an add-on, or go back to yesterday's settings.

1. **Settings → System → Backups**, open **Show all backups**, and click the backup. Backups on PBS show the
   PBS location among their locations.
2. Choose **Restore** on the backup's page. If the backup is in more than one location, pick the Proxmox
   Backup Server location as the one to restore from.
3. Choose what to restore. Leave everything else off:
   - **Home Assistant settings**: your configuration, integrations, automations, dashboards;
   - **History**: the database (only with the settings);
   - **Folders**: media, share, SSL, local add-ons;
   - **Add-ons**: each one separately, with its own settings and data.

   Folders and add-ons can be restored on Home Assistant OS and Supervised; Container and Core
   installations restore the settings and history.
4. An encrypted backup asks for the encryption key. Home Assistant downloads the backup from PBS, restores
   the parts you chose, and restarts.

**Only one file?** Download the backup (the backup's page offers a download per location), and open it: it is a tar file holding
`homeassistant.tar.gz` (your config folder) and an archive per add-on and folder. That works only for a backup
that was made without encryption.

## Full restore on a new machine

For when the machine is gone: a dead SD card or SSD, a new box. You need the backup file, and for an encrypted
backup its encryption key.

1. **Get the backup from PBS.** In PBS's web interface: **Datastore** → your datastore → **Content**, open
   `host/homeassistant` (or your backup group) and the snapshot you want. The comment shows the backup's name.
   Click the download icon next to `backup.tar.didx`: you get the original backup file, `backup.tar`. Choose the
   last snapshot that PBS's verify job marked **OK** if you can.
2. **Install Home Assistant** on the new machine as usual (Home Assistant OS for everything, including add-ons).
3. At the start of onboarding choose **Restore from backup → Upload backup**, select `backup.tar`, give the
   encryption key if asked, and choose what to restore: everything, for a full restore.
4. Home Assistant restores and restarts. Your integrations come back with it, this one included: the HACS
   install and its settings are part of the backup, so the PBS location is there again and the next backups
   continue in the same group.

Practise this once on a spare machine or a virtual machine, before the day you need it.

## When something goes wrong

| It says | |
|---|---|
| The server can't be reached | Address or port wrong, or PBS is down. Home Assistant tries again by itself |
| The server doesn't accept this token / Home Assistant asks for the token again | The token was deleted, has expired or its secret is wrong: make a new one (step 1) and enter it |
| The token lacks Datastore.Backup or Datastore.Prune | Give the token **and** its user the role DatastorePowerUser on the datastore |
| The Proxmox Backup Server's certificate changed | PBS got a new certificate. **⋮ → Reconfigure** shows the new fingerprint: compare it with PBS's dashboard and accept it |
| The datastore doesn't exist | It was renamed or removed in PBS: **⋮ → Reconfigure** and choose another |
| A backup shows in PBS but not in Home Assistant | It wasn't finished (PBS removes those), or it isn't one of Home Assistant's: only snapshots with the `ha-backup.json` description from this integration are listed |

**Diagnostics:** the integration's **⋮ → Download diagnostics** gives the settings, the server's version, the
datastore's size, the token's rights and the snapshots in the group. The host, the token ID (it
names the PBS user) and the token secret are left out.

## How it is stored

| | |
|---|---|
| Group | `host/<backup group>` in the datastore (and namespace) you chose |
| Snapshot | One per backup. Its time is when it was stored; its comment is the backup's name |
| `backup.tar.didx` | The backup file, in chunks. A new chunk starts where each archive in the backup starts, so an unchanged add-on gives the same chunks even when something before it grew |
| `ha-backup.json.blob` | Home Assistant's description of the backup: name, date, what is in it, its size |

These are not file archives (pxar), so PBS's file browser can't look inside them and `proxmox-backup-client
restore` can't unpack them; the **Download** button in the web interface gives the backup file back.

## Development

```bash
uv venv --python 3.14
uv pip install -r requirements_test.txt
uv run pytest -q
uvx ruff check custom_components tests
```

The tests use a fake PBS. `tests/test_live.py` runs a real backup through Home Assistant's backup manager to a
real PBS and reads it back, when you give one in the environment (see the file).

## 💖 Support This Project

If you find this integration useful, please consider supporting its continued development:

[![Donate via PayPal](https://img.shields.io/badge/Donate-PayPal-blue.svg?style=for-the-badge&logo=paypal)](https://www.paypal.me/cyberjunkynl/)
[![Sponsor on GitHub](https://img.shields.io/badge/Sponsor-GitHub-red.svg?style=for-the-badge&logo=github)](https://github.com/sponsors/cyberjunky)

## License

MIT, see [LICENSE](LICENSE). Not affiliated with Proxmox Server Solutions GmbH.

---

[releases-shield]: https://img.shields.io/github/release/cyberjunky/home-assistant-proxmox-backup.svg?style=for-the-badge
[releases]: https://github.com/cyberjunky/home-assistant-proxmox-backup/releases
[commits-shield]: https://img.shields.io/github/commit-activity/y/cyberjunky/home-assistant-proxmox-backup.svg?style=for-the-badge
[commits]: https://github.com/cyberjunky/home-assistant-proxmox-backup/commits/main
[license-shield]: https://img.shields.io/github/license/cyberjunky/home-assistant-proxmox-backup.svg?style=for-the-badge
[maintenance-shield]: https://img.shields.io/badge/maintainer-cyberjunky-blue.svg?style=for-the-badge

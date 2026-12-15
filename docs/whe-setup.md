# WHE launcher setup

How this fork of the Esteria launcher is hosted and published. Everything runs over Tailscale, with no port forwarding.

```text
Your PC                          gai1gai1 (100.110.63.66, Tailscale only)        Tester's PC
whe_publish.py  -- rsync/ssh -->  nginx :7384  /srv/wow-cdn   <-- HTTP --  WHE Launcher
                                  auth + world server         <-- game --  WowClient64.exe
```

## 1. Make room on the server

The server's root partition has 17 GB free and the client needs about 25 GB, so the files go on the old Windows partition (`nvme0n1p3`, 232 GB). This avoids moving or resizing the Linux partition.

**This erases Windows on that partition. Copy anything you want to keep first.** Check the device name again with `lsblk` before you run it.

```bash
sudo mkfs.ext4 -L wow-cdn /dev/nvme0n1p3
sudo mkdir -p /srv/wow-cdn
echo 'LABEL=wow-cdn /srv/wow-cdn ext4 defaults,noatime 0 2' | sudo tee -a /etc/fstab
sudo systemctl daemon-reload
sudo mount /srv/wow-cdn
df -h /srv/wow-cdn
```

Leave `nvme0n1p5` (`BIOS_RVY`) and `nvme0n1p4` (`WinRE tools`) alone. Afterwards `sudo update-grub` removes Windows from the boot menu.

## 2. Install the file server

Copy `tools/server/` to the server, then run:

```bash
sudo bash setup-cdn.sh
```

nginx listens only on the Tailscale address. `tailscale status` on the server should still show the testers' machines.

## 3. Publish the client

On your PC (Python, and WSL with `rsync` and your SSH key). If the key has a passphrase, unlock it once in a WSL
window and keep that window open; the script uses this agent without prompting:

```bash
rm -f ~/.ssh/agent.sock; eval "$(ssh-agent -a ~/.ssh/agent.sock -t 8h)"; ssh-add
```

```powershell
python tools/whe_publish.py --dry-run   # what would ship
python tools/whe_publish.py             # build and upload
```

`tools/whe-publish.json` decides what ships. Run it again after every client or DBC change: only changed files and bundles are sent, and running launchers pick up the new version by themselves within 15 minutes, or when Play is pressed.

- `exclude` leaves out `Data/Retail/Cache`, which the client writes to and downloads from Blizzard's CDN when needed.
- `loose` keeps `DBFilesClient` as individual files, so DBC changes stay small downloads.
- `ifMissing` marks the stock MPQs. They are downloaded only when a tester has no file of that name, so a tester's own 3.3.5 client keeps its standard archives instead of getting the squished ones. A half-installed standard client (some stock MPQs missing) is not repaired by this; point the launcher at an empty folder instead.
- `manual` maps big files to a download page, e.g. `{"Data/patch-3.mpq": "https://..."}`. They are not uploaded; the launcher lists them with Download buttons, and players save them into `Data` by hand. The launcher still checks them (size and hash, or only presence when the file is also `ifMissing`). A key that names no published file stops the publish.
- `patches` lists the patches on the launcher's Patches page: `[{"id": "oa-ocean", "title": "Open Azeroth seas", "description": "...", "paths": ["Data/patch-OAOcean.MPQ"], "optional": true}]`. `paths` are published files or folders. Required patches are always on. Optional ones are off on a new install until the player turns them on (or presses *Enable every patch*); launchers set up before the Patches page keep everything they had. `"switchable": true` (the 2010 patch) keeps a patch out of *Enable every patch*, lists it first, and once it is on gives it a *Use* switch on Home that moves its paths between `Data` and `Data/tmpstore` (verify and repair move them back while they run). Its files go inside its `patches` entry instead of the manifest's `files`, so launchers older than the Patches page never download it; such a patch must not be in a bundle root. Turning one off deletes its files, unless it has `"keepFiles": true`: then the launcher only stops updating them and leaves the player's copy alone. A patch whose paths match no published file stops the publish. `"logo"` shows an expansion logo beside it: `bfa`, `cata`, `dragonflight`, `forever` (WoW Forever), `legion`, `maelstrom` (Open Azeroth), `midnight`, `mop`, `shadowlands`, `turtle` (Turtle WoW), `tww` (The War Within), `wod`, `worgoblin` (the WHE head) or `wotlk` (images in `ui/logos`, so a new one needs a launcher release). The page groups patches by logo (from 0.8.18): `worgoblin`, `maelstrom`, the expansions in release order, then `forever` and `turtle`; inside a group they keep the manifest's order, and switchable patches stay first.
- `addons` lists the add-ons on the launcher's Add-ons page: `[{"id": "multibot", "folders": ["MultiBot"], "description": "..."}]`. Each is zipped from the client's `Interface/AddOns/<folder>`s and listed in `addons/catalog.json`, with its name, version and author from the first folder's `.toc` (`name`, `author` override them); its folders leave the client manifest. Players install them from the page; installed ones update when the zip changes, even with the same `.toc` version, unless the player unticks *Update automatically*.
- `prune` lists folders the launcher owns. Files there that leave the manifest are **deleted** from testers' clients, so stale overrides cannot linger. Only folders under `Data/` are accepted.
- `remove` lists old files of ours that repair deletes (or renames to their new name when identical). `prune` and `remove` name only WHE's own patches (`patch-WHE*`, `patch-OA*`, `patch-MoP`, `patch-ER`): generic names such as `patch-A.MPQ`, `patch-4.MPQ` or `Data/DBFilesClient` may be a tester's own patches and are left alone.
- Old loose files stay on the server until you delete them. They do nothing, because only the manifest counts.

News and patch notes are edited directly on the server, and publishing never overwrites them: `/srv/wow-cdn/news.json` and `patchnotes.md`. Publishing replaces `addons/` with the `addons` list. See the README for their formats.

## 4. Build and publish the launcher

```powershell
$env:CARGO_TARGET_DIR = 'D:\wow-scratch\launcher-target'
$env:TAURI_SIGNING_PRIVATE_KEY = "$env:USERPROFILE\.tauri\whe.key"
$env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD = ''
npx tauri build
```

The signing key is `%USERPROFILE%\.tauri\whe.key`. **Back it up.** Without it, installed launchers can never update themselves again and must be reinstalled by hand.

The installer is `D:\wow-scratch\launcher-target\release\bundle\nsis\WHE Launcher_<version>_x64-setup.exe`. To release an update, bump the version in `package.json`, `src-tauri/tauri.conf.json` and `src-tauri/Cargo.toml`, build, then:

```powershell
powershell -File tools/Publish-EsteriaLauncher.ps1 -BundleRoot 'D:\wow-scratch\launcher-target\release\bundle\nsis' -UpdatesRoot 'D:\wow-scratch\whe-cdn\launcher-updates' -Notes 'What changed'
wsl rsync -rt --chmod=D755,F644 /mnt/d/wow-scratch/whe-cdn/launcher-updates/ medviten@100.110.63.66:/srv/wow-cdn/launcher-updates/
```

### Linux build (Steam Deck and desktop Linux)

The Linux launcher is an AppImage and must be built on Linux, here in WSL (Ubuntu). Once:

```sh
sudo apt install build-essential curl wget file rsync nodejs npm libwebkit2gtk-4.1-dev libxdo-dev libssl-dev libayatana-appindicator3-dev librsvg2-dev
curl --proto '=https' -sSf https://sh.rustup.rs | sh
```

Each release, from the same commit as the Windows build:

```sh
rsync -a --delete --exclude node_modules --exclude src-tauri/target /mnt/d/GitHub/WoWLauncher/ ~/whe-launcher/
cd ~/whe-launcher && npm ci
export TAURI_SIGNING_PRIVATE_KEY="$(cat /mnt/c/Users/Medviten/.tauri/whe.key)" TAURI_SIGNING_PRIVATE_KEY_PASSWORD=''
APPIMAGE_EXTRACT_AND_RUN=1 NO_STRIP=1 npx tauri build
mkdir -p /mnt/d/wow-scratch/launcher-linux && cp src-tauri/target/release/bundle/appimage/*.AppImage* /mnt/d/wow-scratch/launcher-linux/
```

The build happens in the WSL home folder because `node_modules` on D: holds the Windows build tools. `APPIMAGE_EXTRACT_AND_RUN` stands in for FUSE, which WSL lacks; `NO_STRIP` works around linuxdeploy's `strip` failing on newer libraries. Then publish both platforms together by adding `-LinuxBundleRoot 'D:\wow-scratch\launcher-linux'` to the publish command above. Publishing without it leaves Linux launchers on their current version.

On Linux, Play runs the client through Wine or Proton: the **Wine or Proton** setting, or else `wine` from PATH, or else the newest Proton in the Steam library. Proton gets its own prefix in `~/.config/WHELauncher/proton-prefix`. The saved login is a plain file there, readable only by the user (SteamOS's game mode has no keyring).

## 5. Add a tester

1. Share `gai1gai1` with them in Tailscale, and have them install and sign in to Tailscale.
2. Create their game account on the server.
3. Send them `http://100.110.63.66:7384/launcher-updates/WHE%20Launcher_<version>_x64-setup.exe`. Windows SmartScreen warns about it because it is unsigned: **More info**, then **Run anyway**.
4. They open the launcher, choose a folder, enter their account, and wait for the download. After that it is just Play.

On a **Steam Deck**, in desktop mode:

1. Install Tailscale (SteamOS has no package for it; the usual route is the community `deck-tailscale` script) and sign in.
2. Make sure Steam has a Proton installed: any Windows game played before will have done it; otherwise install **Proton Experimental** from the Steam library.
3. Download `WHE Launcher_<version>_amd64.AppImage` from the same folder, then in Dolphin: right click, **Properties**, **Permissions**, tick **Is executable**. Open it and continue as above; `~/Games/WHE` is the suggested folder.
4. For game mode: Steam, **Add a Non-Steam Game**, pick the AppImage. Do not set a compatibility tool for it: the launcher is a Linux program and starts Proton by itself. The 3.3.5 client has no controller support, so pick a keyboard and mouse controller layout.

The first game launch shows the EULA and Terms of Service once. After they accept, auto-login continues.

If the download is very slow, have them run `tailscale ping gai1gai1`. "via DERP" means a relayed connection, which is much slower than a direct one. Downloads resume after interruptions.

## What differs from upstream

- `WowClient64.exe` replaces `Wow.exe`.
- A first-run screen (`ui/whe.js`) replaces the sign-in wall, and installing and updating start without being asked.
- Saved logins are encrypted with Windows DPAPI (`src-tauri/src/login.rs`) and passed to the client as `-login`/`-password`. Several accounts can be saved (Settings adds one when you type a new name and password); the Account picker on Home chooses which one Play uses. Other programs running on that PC can read a process's command line, so don't reuse an important password.
- Community, friends, armory, database, stats and the account page are hidden by `ui/whe.css`, because they need Esteria's closed-source social service or `mod-launcher-api`. Their code is still there, which keeps upstream merges simple.
- Manifests gain a `prune` list (`stale_files` in `main.rs`).
- Manifest files can carry `ifMissing`: present files are kept without a hash check (`file_matches` in `main.rs`).
- Manifest files can carry `manualUrl`: repair never downloads them, verify reports them as `manual` without marking the client out of date, and Play opens the download list (`showManualDownloads` in `ui/whe.js`) until they are there.
- Manifest `patches` with `optional: true` can be turned off in Settings (`skippedPatches` in the settings). Their files are then left out of verify and repair; a copy still on disk is reported as `opted-out` and repair deletes it.

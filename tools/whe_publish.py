#!/usr/bin/env python3
"""Publishes a WHE client to the launcher's file server.

Hashes the files selected in whe-publish.json, packs the "packed" folder patches into MPQ archives (rebuilt
only when a file in them changed), zips stable folders into bundles, writes the manifest, and uploads through
WSL rsync. Only changed files are sent, and the manifest goes last, so testers never see a
manifest whose files are not on the server yet.

    python tools/whe_publish.py --dry-run     show what would ship
    python tools/whe_publish.py --no-upload   build the manifest and bundles only
    python tools/whe_publish.py               build and upload
"""

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
CHUNK = 4 * 1024 * 1024


def load_json(path, fallback):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return fallback


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=1), encoding="utf-8", newline="\n")
    os.replace(temporary, path)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while chunk := stream.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def matches(relative, patterns):
    lowered = relative.lower()
    name = lowered.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(lowered, p.lower()) or fnmatch.fnmatch(name, p.lower()) for p in patterns)


def select_files(client, config):
    """Returns {relative path: source path}, using the casing found on disk."""
    selected = {}
    # Catalog add-ons ship from the Add-ons page, not with the client.
    exclude = config.get("exclude", []) + [
        f"Interface/AddOns/{folder}/*" for addon in config.get("addons", []) for folder in addon["folders"]]

    def add(path):
        relative = path.relative_to(client).as_posix()
        if not matches(relative, exclude):
            selected[relative] = path

    for pattern in config.get("files", []):
        found = sorted(client.glob(pattern))
        if not found:
            raise SystemExit(f"Nothing matches {pattern!r} in {client}")
        for path in found:
            if path.is_file():
                add(path)
    for folder in config.get("folders", []) + config.get("packed", []):
        root = client / folder
        if not root.is_dir():
            raise SystemExit(f"Missing folder: {root}")
        for current, _, names in os.walk(root):
            for name in names:
                add(Path(current) / name)
    for relative, source in config.get("extras", {}).items():
        source = Path(source)
        if not source.is_file():
            raise SystemExit(f"Missing extra file: {source}")
        selected[relative] = source
    return selected


def hash_files(selected, cache_path):
    cache = load_json(cache_path, {})
    fresh = {}
    entries = {}
    done = 0
    for relative, source in sorted(selected.items()):
        stat = source.stat()
        key = str(source)
        known = cache.get(key)
        if known and known["size"] == stat.st_size and known["mtime"] == stat.st_mtime_ns:
            digest = known["sha256"]
        else:
            digest = sha256_file(source)
        fresh[key] = {"size": stat.st_size, "mtime": stat.st_mtime_ns, "sha256": digest}
        entries[relative] = {"path": relative, "sha256": digest, "size": stat.st_size}
        done += 1
        if done % 5000 == 0:
            print(f"  hashed {done}/{len(selected)}")
            write_json(cache_path, fresh)
    write_json(cache_path, fresh)
    return entries


def pack_folders(client, config, entries, selected, stage, dry_run):
    """Builds each "packed" folder patch (Data/patch-X.MPQ/) into one MPQ archive with mpq_build.py, so the
    manifest lists one file instead of tens of thousands. The archive is named after the hash of the folder's
    files, so an unchanged folder reuses its archive. Replaces the folder's entries with the archive's in entries
    and selected (in place); returns {archive path: url}."""
    out_dir = stage / ".packed"
    index_path = stage / "pack-index.json"
    known = load_json(index_path, {})
    keep = {}
    urls = {}
    # Junk the manifest leaves out (*.bk, Thumbs.db, ...) stays out of the archive: name patterns only.
    skip = [p for p in config.get("exclude", []) if "/" not in p]
    for folder in config.get("packed", []):
        prefix = folder.lower() + "/"
        members = sorted((e for e in entries.values() if e["path"].lower().startswith(prefix)), key=lambda e: e["path"])
        if not members:
            sys.exit(f"packed folder {folder} has no files")
        description = "\n".join(f"{m['path'][len(prefix):]}\0{m['sha256']}" for m in members)
        digest = hashlib.sha256(description.encode("utf-8")).hexdigest()
        name = f"{PurePosixPath(folder).stem}-{digest[:16]}.MPQ"
        target = out_dir / name
        record = known.get(name)
        fresh = record and target.is_file() and target.stat().st_size == record["size"]
        print(f"  {folder}: {len(members)} files, {'unchanged' if fresh else 'to pack'}")
        if dry_run:
            continue
        if not fresh:
            out_dir.mkdir(exist_ok=True)
            temporary = out_dir / (name + ".tmp")
            tool = config["mpqBuild"]
            source = str(client / folder)
            started = time.time()
            subprocess.run([sys.executable, "-I", tool, source, str(temporary), "--skip", *skip], check=True)
            subprocess.run([sys.executable, "-I", tool, "--verify", source, str(temporary), "--skip", *skip], check=True)
            record = {"sha256": sha256_file(temporary), "size": temporary.stat().st_size}
            os.replace(temporary, target)
            print(f"    packed in {time.time() - started:.0f} s: {record['size'] / 2**30:.2f} GiB")
        keep[name] = record
        for member in members:
            del entries[member["path"]]
            del selected[member["path"]]
        entries[folder] = {"path": folder, "sha256": record["sha256"], "size": record["size"]}
        selected[folder] = target
        urls[folder] = f".packed/{name}"
    if not dry_run:
        for path in out_dir.glob("*") if out_dir.is_dir() else []:
            if path.name not in keep:
                path.unlink()
        write_json(index_path, keep)
    return urls


def chunk_files(files, limit):
    """Groups one folder's own files, sorted by name, into runs no larger than limit."""
    # shortcut: a file added mid-run shifts every later chunk; fine while new files mostly sort last (retail FDIDs).
    chunks, current, size = [], [], 0
    for entry in sorted(files, key=lambda e: e["path"].lower()):
        if current and size + entry["size"] > limit:
            chunks.append(current)
            current, size = [], 0
        current.append(entry)
        size += entry["size"]
    return chunks + [current] if current else chunks


def plan_bundles(entries, config):
    """Splits bundle roots into folders no larger than bundleMaxMB, so one changed file stays a small download.
    Returns (folder, members) pairs; members is None for a whole-folder bundle and a file list for a file bundle,
    which holds part of the files directly in a folder too big for one bundle."""
    limit = config.get("bundleMaxMB", 150) * 1024 * 1024
    minimum = config.get("bundleMinFiles", 16)
    loose = [PurePosixPath(p.lower()) for p in config.get("loose", [])]
    keep_loose = config.get("ifMissing", [])
    manual = config.get("manual", {})

    def is_under(path, folder):
        return folder == path or folder in PurePosixPath(path).parents

    def plan(folder, members):
        lowered = PurePosixPath(folder.lower())
        if any(is_under(lowered, skip) for skip in loose):
            return []
        contains_loose = any(lowered in skip.parents for skip in loose)
        total = sum(entry["size"] for entry in members)
        if not contains_loose and len(members) >= minimum and total <= limit:
            return [(folder, None)]
        if len(members) < minimum and not contains_loose:
            return []
        children = {}
        own = []
        prefix_length = len(folder) + 1
        for entry in members:
            rest = entry["path"][prefix_length:]
            if "/" in rest:
                children.setdefault(rest.split("/", 1)[0], []).append(entry)
            elif not matches(entry["path"], keep_loose) and entry["path"] not in manual:
                # ifMissing and manual files must stay single: a bundle would overwrite or carry them
                own.append(entry)
        result = []
        if len(own) >= minimum:
            result.extend((folder, chunk) for chunk in chunk_files(own, limit) if len(chunk) > 1)
        for name, child_members in sorted(children.items()):
            result.extend(plan(f"{folder}/{name}", child_members))
        return result

    bundles = []
    for root in config.get("bundleRoots", []):
        prefix = root.lower() + "/"
        members = [entry for entry in entries.values() if entry["path"].lower().startswith(prefix)]
        if members:
            actual = members[0]["path"][: len(root)]
            bundles.extend(plan(actual, members))
    return bundles


def build_bundle(folder, members, selected, bundle_dir, known):
    """Rebuilds only when a member changed. Entry paths start at the folder's own name, as the launcher expects."""
    description = "\n".join(f"{m['path']}\0{m['sha256']}" for m in sorted(members, key=lambda m: m["path"]))
    name = hashlib.sha256(description.encode("utf-8")).hexdigest()[:40] + ".zip"
    target = bundle_dir / name
    record = known.get(name)
    if record and target.is_file() and target.stat().st_size == record["size"]:
        return folder, name, record
    parent_length = folder.rfind("/") + 1
    temporary = target.with_suffix(".tmp")
    with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED, compresslevel=3, strict_timestamps=False) as archive:
        for member in sorted(members, key=lambda m: m["path"]):
            archive.write(selected[member["path"]], member["path"][parent_length:])
    record = {"sha256": sha256_file(temporary), "size": temporary.stat().st_size}
    os.replace(temporary, target)
    return folder, name, record


def read_toc(folder):
    """Returns the ## fields of an add-on's .toc, keys lowercased, colour codes stripped."""
    fields = {}
    toc = folder / f"{folder.name}.toc"
    if toc.is_file():
        for line in toc.read_text(encoding="utf-8", errors="replace").splitlines():
            key, colon, value = line[2:].partition(":") if line.startswith("##") else ("", "", "")
            if colon:
                fields.setdefault(key.strip().lower(), re.sub(r"\|c[0-9a-fA-F]{8}|\|r", "", value).strip())
    return fields


def build_addons(client, config, out):
    """Zips each catalog add-on (its folders at the zip root) and writes catalog.json for the Add-ons page.
    Zip names carry the content hash, so a changed add-on is a new file and the launcher sees the new sha256."""
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    addons = []
    for addon in config.get("addons", []):
        roots = [client / "Interface" / "AddOns" / folder for folder in addon["folders"]]
        missing = [str(root) for root in roots if not root.is_dir()]
        if missing:
            sys.exit(f"add-on {addon['id']} is missing {', '.join(missing)}")
        temporary = out / f"{addon['id']}.tmp"
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for root in roots:
                for path in sorted(p for p in root.rglob("*") if p.is_file() and not matches(p.name, config.get("exclude", []))):
                    archive.write(path, path.relative_to(root.parent).as_posix())
        digest = sha256_file(temporary)
        name = f"{addon['id']}-{digest[:12]}.zip"
        os.replace(temporary, out / name)
        toc = read_toc(roots[0])
        addons.append({
            "id": addon["id"],
            "name": addon.get("name") or toc.get("title") or addon["folders"][0],
            "version": toc.get("version") or "1.0",
            "description": addon.get("description") or toc.get("notes", ""),
            "author": addon.get("author") or toc.get("author", ""),
            "category": addon.get("category", ""),
            "homepage": addon.get("homepage", ""),
            "changelog": addon.get("changelog", ""),
            "packageUrl": name,
            "sha256": digest,
            "size": (out / name).stat().st_size,
            "folders": addon["folders"],
            "required": addon.get("required", False),
        })
        print(f"  add-on {addon['id']} {addons[-1]['version']} {addons[-1]['size'] / 2**20:.1f} MiB")
    write_json(out / "catalog.json", {"schemaVersion": 1, "addons": addons})


def wsl_path(path):
    drive, rest = os.path.splitdrive(str(Path(path).resolve()))
    return f"/mnt/{drive[0].lower()}{rest.replace(chr(92), '/')}"


# Runs a command in WSL. Uses the ssh-agent at ~/.ssh/agent.sock when the caller has none, so a key with a
# passphrase works without prompts (start it with: eval "$(ssh-agent -a ~/.ssh/agent.sock -t 8h)"; ssh-add).
WSL_PREFIX = [
    "wsl", "-e", "sh", "-c",
    'S=$HOME/.ssh/agent.sock; [ -z "$SSH_AUTH_SOCK" ] && [ -S "$S" ] && export SSH_AUTH_SOCK=$S; exec "$@"',
    "sh",
]


def run(command):
    print("  $ " + " ".join(command))
    subprocess.run(WSL_PREFIX + command, check=True)


def rsync(*arguments):
    run(["rsync", "-rt", "--chmod=D755,F644", "--info=stats1", *arguments])


def upload(config, client, stage, loose_files, extras_dir, packed):
    remote_host = config["sshHost"]
    root = config["remoteRoot"].rstrip("/")
    live = f"{root}/client/{config.get('channel', 'live')}"
    remote_live = f"{remote_host}:{live}/"

    run(["ssh", remote_host, "mkdir", "-p", f"{live}/.bundles", f"{root}/addons", f"{root}/launcher-updates"])
    # Add-on zips first, then their catalog, then old zips go.
    addons = wsl_path(stage / "addons")
    rsync("--exclude=catalog.json", f"{addons}/", f"{remote_host}:{root}/addons/")
    rsync(f"{addons}/catalog.json", f"{remote_host}:{root}/addons/catalog.json")
    rsync("--delete", f"{addons}/", f"{remote_host}:{root}/addons/")
    # Placeholders for files that are edited by hand on the server, so they are never overwritten.
    rsync("--ignore-existing", f"{wsl_path(stage / 'site')}/", f"{remote_host}:{root}/")

    list_file = stage / "loose-files.txt"
    list_file.write_text("\n".join(loose_files) + "\n", encoding="utf-8", newline="\n")
    rsync(f"--files-from={wsl_path(list_file)}", f"{wsl_path(client)}/", remote_live)
    if any(extras_dir.iterdir()):
        rsync(f"{wsl_path(extras_dir)}/", remote_live)
    rsync(f"{wsl_path(stage / '.bundles')}/", f"{remote_live}.bundles/")
    if packed:
        rsync(f"{wsl_path(stage / '.packed')}/", f"{remote_live}.packed/")
    # rsync renames into place, so this switch is atomic. Old bundles and archives go only after it.
    rsync(wsl_path(stage / "manifest.json"), f"{remote_live}manifest.json")
    rsync("--delete", f"{wsl_path(stage / '.bundles')}/", f"{remote_live}.bundles/")
    if packed:
        rsync("--delete", f"{wsl_path(stage / '.packed')}/", f"{remote_live}.packed/")
        # Loose copies of folders that now ship packed (uploaded before they were); nothing points at them now.
        folders = " ".join(f"'{live}/{folder}'" for folder in packed)
        run(["ssh", remote_host, f"for d in {folders}; do if [ -d \"$d\" ]; then rm -rf -- \"$d\"; fi; done"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=str(HERE / "whe-publish.json"))
    parser.add_argument("--dry-run", action="store_true", help="print the plan; write nothing")
    parser.add_argument("--no-upload", action="store_true", help="build the manifest and bundles only")
    parser.add_argument("--version", default=time.strftime("%Y.%m.%d.%H%M"))
    args = parser.parse_args()

    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    client = Path(config["client"])
    stage = Path(config["stage"])
    stage.mkdir(parents=True, exist_ok=True)

    selected = select_files(client, config)
    print(f"Selected {len(selected)} files. Hashing...")
    entries = hash_files(selected, stage / "hash-cache.json")
    if config.get("packed"):
        print("Packing folder patches...")
    packed = pack_folders(client, config, entries, selected, stage, args.dry_run)
    plans = [
        (folder, members or [e for e in entries.values() if e["path"].lower().startswith(folder.lower() + "/")],
         members is not None)
        for folder, members in plan_bundles(entries, config)
    ]
    in_bundles = {e["path"] for _, members, _ in plans for e in members}
    loose = sorted(set(entries) - in_bundles)
    total = sum(e["size"] for e in entries.values())
    bundled = sum(entries[p]["size"] for p in in_bundles)
    largest = max((sum(e["size"] for e in m) for _, m, _ in plans), default=0)
    print(f"Total {total / 2**30:.1f} GiB in {len(entries)} files.")
    print(f"{len(plans)} bundles hold {len(in_bundles)} files ({bundled / 2**30:.1f} GiB, largest {largest / 2**20:.0f} MiB).")
    print(f"{len(loose)} loose files ({(total - bundled) / 2**30:.1f} GiB).")
    if args.dry_run:
        return

    bundle_dir = stage / ".bundles"
    bundle_dir.mkdir(exist_ok=True)
    index_path = stage / "bundle-index.json"
    known = load_json(index_path, {})
    print("Building bundles...")
    with ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
        built = list(pool.map(
            lambda plan: build_bundle(plan[0], plan[1], selected, bundle_dir, known), plans))
    bundles = []
    file_bundles = []
    keep = {}
    for (folder, name, record), (_, members, by_file) in zip(built, plans):
        keep[name] = record
        bundle = {
            "path": folder, "archive": f".bundles/{name}", "sha256": record["sha256"],
            "size": record["size"], "url": f".bundles/{name}",
        }
        if by_file:
            bundle["files"] = sorted(m["path"] for m in members)
            file_bundles.append(bundle)
        else:
            bundles.append(bundle)
    for path in bundle_dir.iterdir():
        if path.name not in keep:
            path.unlink()
    write_json(index_path, keep)

    extras_dir = stage / "extras"
    shutil.rmtree(extras_dir, ignore_errors=True)
    extras_dir.mkdir()
    for relative, source in config.get("extras", {}).items():
        destination = extras_dir / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)

    files = []
    if_missing = config.get("ifMissing", [])
    # Files too big for the launcher: players download them from these pages by hand. Not uploaded.
    manual = config.get("manual", {})
    unknown = [path for path in manual if path not in entries]
    if unknown:
        sys.exit(f"manual names files that aren't published: {', '.join(unknown)}")
    for relative in sorted(entries):
        entry = dict(entries[relative])
        entry["url"] = packed.get(relative) or urllib.parse.quote(relative)
        if matches(relative, if_missing):
            entry["ifMissing"] = True
        if relative in manual:
            entry["manualUrl"] = manual[relative]
        files.append(entry)
    patches = [dict(patch) for patch in config.get("patches", [])]
    for patch in patches:
        if not any(p == path or p.startswith(path.rstrip("/") + "/") for path in patch["paths"] for p in entries):
            sys.exit(f"patch {patch['id']} names no published file")
        if patch.get("switchable"):
            # Its files ride in the patch entry: launchers older than the Patches page never see them.
            mine = [f for f in files if any(f["path"] == path or f["path"].startswith(path.rstrip("/") + "/") for path in patch["paths"])]
            if any(f["path"] in in_bundles for f in mine):
                sys.exit(f"switchable patch {patch['id']} must not be bundled")
            patch["files"] = mine
            files = [f for f in files if f not in mine]
    write_json(stage / "manifest.json", {
        "schemaVersion": 2,
        "channel": config.get("channel", "live"),
        "version": args.version,
        "files": files,
        "bundles": bundles,
        "fileBundles": file_bundles,
        "prune": config.get("prune", []),
        # Files earlier releases installed under Data that this one replaces; the launcher deletes them.
        "remove": config.get("remove", []),
        # Realms for the launcher's realm dropdown: [{"name": "War", "description": "..."}].
        "realms": config.get("realms", []),
        # Patches listed in Settings: [{"id", "title", "description", "paths": [...], "optional": bool, "keepFiles": bool}].
        "patches": patches,
    })

    print("Building add-ons...")
    build_addons(client, config, stage / "addons")

    site = stage / "site"
    shutil.rmtree(site / "addons", ignore_errors=True)
    site.mkdir(parents=True, exist_ok=True)
    (site / "news.json").write_text('{ "schemaVersion": 1, "items": [] }\n', encoding="utf-8", newline="\n")
    (site / "patchnotes.md").write_text("<!-- Newest first. ## Title | YYYY-MM-DD | Tag -->\n", encoding="utf-8", newline="\n")

    print(f"Manifest {args.version} written to {stage / 'manifest.json'}")
    if args.no_upload:
        return

    extra_names = set(config.get("extras", {}))
    upload(config, client, stage, [p for p in loose if p not in extra_names and p not in manual and p not in packed],
           extras_dir, packed)
    print(f"Published {args.version}.")


if __name__ == "__main__":
    sys.exit(main())

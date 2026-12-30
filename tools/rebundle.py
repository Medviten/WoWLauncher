"""Rebuild folder bundles whose zip lacks files the manifest lists under the bundle's path (same naming and layout as
whe_publish.py's build_bundle). Members come from the old zip plus loose live files; every member is hash-checked."""
import hashlib, json, os, shutil, sys, time, zipfile

LIVE = '/srv/wow-cdn/client/live'
os.chdir(LIVE)
m = json.load(open('manifest.json'))
files = {f['path']: f for f in m['files']}
dry = '--dry' in sys.argv

changed = False
for b in m['bundles']:
    folder = b['path']
    members = sorted(p for p in files if p.startswith(folder + '/'))
    parent = folder.rfind('/') + 1
    z = zipfile.ZipFile(b['archive'])
    inzip = set(z.namelist())
    missing = [p for p in members if p[parent:] not in inzip]
    if not missing:
        continue
    print(folder, b['archive'], len(members), 'members,', len(missing), 'missing from zip:', missing[:3])
    if dry:
        continue
    description = '\n'.join(f"{p}\0{files[p]['sha256']}" for p in members)
    name = hashlib.sha256(description.encode('utf-8')).hexdigest()[:40] + '.zip'
    tmp = '.bundles/' + name + '.tmp'
    with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED, compresslevel=3, strict_timestamps=False) as out:
        for p in members:
            data = z.read(p[parent:]) if p[parent:] in inzip else open(p, 'rb').read()
            assert hashlib.sha256(data).hexdigest() == files[p]['sha256'], p
            out.writestr(zipfile.ZipInfo(p[parent:], time.localtime()[:6]), data, zipfile.ZIP_DEFLATED)
    os.replace(tmp, '.bundles/' + name)
    data = open('.bundles/' + name, 'rb').read()
    b.update(archive='.bundles/' + name, url='.bundles/' + name, sha256=hashlib.sha256(data).hexdigest(), size=len(data))
    print('  ->', name, len(data))
    changed = True

if changed:
    shutil.copyfile('manifest.json', 'manifest.json.live%s-pre-rebundle' % m['version'][-4:])
    m['version'] = time.strftime('%Y.%m.%d.%H%M')
    json.dump(m, open('manifest.json.tmp', 'w'), indent=1)
    os.replace('manifest.json.tmp', 'manifest.json')
    print('published', m['version'])

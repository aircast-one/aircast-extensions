import gzip
import hashlib
import html
import json
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ENTRIES = Path("extensions")
ENTRY = {
    "repository": re.compile(r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9._-]+"),
    "commit": re.compile(r"[0-9a-f]{40}"),
    "version": re.compile(r"[0-9][0-9A-Za-z.+~]*"),
}
ID = re.compile(r"[a-z][a-z0-9-]{2,39}")
ARCHITECTURES = ("all", "arm64")
MANIFEST = {
    "name": str,
    "port": int,
    "summary": str,
    "category": str,
    "does": list,
    "worksWith": list,
    "without": str,
    "install": str,
    "guide": dict,
    "icon": str,
}
MANIFEST_LIMIT = 16384
DEBIAN = "https://deb.debian.org/debian/dists/trixie/main"
PACKAGE_LISTS = (
    f"{DEBIAN}/Contents-arm64.gz",
    f"{DEBIAN}/Contents-all.gz",
    "https://archive.raspberrypi.com/debian/dists/trixie/main/binary-arm64/Packages.gz",
)

POSTINST = """#!/bin/sh
set -e
systemctl daemon-reload
[ -n "$2" ] || systemctl enable {id}
if systemctl is-enabled --quiet {id}; then systemctl restart {id}; fi
"""
PRERM = """#!/bin/sh
set -e
if [ "$1" = remove ]; then systemctl disable --now {id}; fi
"""
POSTRM = """#!/bin/sh
set -e
systemctl daemon-reload
if [ "$1" = purge ]; then rm -rf /var/lib/{id} /var/lib/private/{id}; fi
"""


class Refused(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Refused(message)


def run(*command):
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def parse_entry(id, text):
    require(ID.fullmatch(id), f"{id}: use 3 to 40 lowercase letters, digits and dashes, starting with a letter")
    require(not id.startswith("aircast"), f"{id}: names that start with aircast are for Aircast's own extensions")
    entry = json.loads(text)
    require(isinstance(entry, dict) and set(entry) == set(ENTRY), f"{id}: the entry needs exactly {', '.join(ENTRY)}")
    wrong = [key for key, pattern in ENTRY.items() if not (isinstance(entry[key], str) and pattern.fullmatch(entry[key]))]
    require(not wrong, f"{id}: check {', '.join(wrong)}")
    return entry


def entries():
    files = sorted(ENTRIES.iterdir())
    require(all(f.suffix == ".json" for f in files), "extensions/ holds only .json files")
    return {f.stem: parse_entry(f.stem, f.read_text()) for f in files}


def newer(version, than):
    return subprocess.run(["dpkg", "--compare-versions", version, "gt", than]).returncode == 0


def entry_at(ref, id):
    shown = subprocess.run(["git", "show", f"{ref}:{ENTRIES}/{id}.json"], capture_output=True, text=True)
    return json.loads(shown.stdout) if shown.returncode == 0 else None


def changed(base):
    run("git", "rev-parse", "--verify", f"{base}^{{commit}}")
    before = {id: (entry, entry_at(base, id)) for id, entry in entries().items()}
    different = {id: pair for id, pair in before.items() if pair[0] != pair[1]}
    stale = [id for id, (now, old) in different.items() if old and not newer(now["version"], old["version"])]
    require(not stale, f"raise the version of {', '.join(stale)}")
    return different


def taken_in(id, lines):
    name = id.encode()
    folders = (b"usr/lib/" + name + b"/", b"var/lib/" + name + b"/")

    def owned(line):
        owners = line.split()[-1].split(b",")
        return line.startswith(folders) or line == b"Package: " + name or name in [owner.rsplit(b"/", 1)[-1] for owner in owners]

    return any(owned(line.strip()) for line in lines if name in line)


def taken(id):
    def listed(url):
        with urllib.request.urlopen(url, timeout=60) as response, gzip.open(response) as lines:
            return taken_in(id, lines)

    return any(map(listed, PACKAGE_LISTS))


def stanzas(packages):
    return [
        dict(line.split(": ", 1) for line in block.splitlines() if not line.startswith(" ") and ": " in line)
        for block in packages.split("\n\n")
        if block.strip()
    ]


def fetch(url):
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read()


def published(url):
    try:
        return {p["Package"]: p for p in stanzas(fetch(f"{url}/Packages").decode())}
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return {}
        raise


def keep(url, site):
    wanted = entries()
    current = {id: p for id, p in published(url).items() if id in wanted and p["Version"] == wanted[id]["version"]}
    (site / "pool").mkdir(parents=True, exist_ok=True)

    def save(package):
        data = fetch(f"{url}/{package['Filename'].removeprefix('./')}")
        require(hashlib.sha256(data).hexdigest() == package["SHA256"], f"{package['Package']}: the published package is damaged")
        (site / "pool" / Path(package["Filename"]).name).write_bytes(data)

    list(map(save, current.values()))
    return [id for id in wanted if id not in current]


def check_files(id, members):
    paths = {m.name.removeprefix("./").rstrip("/"): m for m in members}
    program = f"usr/lib/{id}"
    unit = f"usr/lib/systemd/system/{id}.service"
    manifest = f"etc/aircast/extensions/{id}.json"
    files = {path: m for path, m in paths.items() if not m.isdir()}
    require(all(".." not in path.split("/") for path in paths), "a path leaves the package")
    outside = [path for path in files if path not in (unit, manifest) and not path.startswith(f"{program}/")]
    require(not outside, f"only {program}/, {unit} and {manifest} are allowed, not {', '.join(outside[:5])}")
    require(all(m.isdir() or m.isreg() or m.issym() for m in members), "only files, folders and symbolic links are allowed")
    require(not any(m.mode & 0o6000 for m in members), "files that run as another user (setuid) are not allowed")
    links = [path for path, m in files.items() if m.issym()]
    require(not any(path.startswith(f"{link}/") for link in links for path in paths), "a file is placed through a symbolic link")
    missing = [path for path in (unit, manifest) if path not in files or not files[path].isreg()]
    require(not missing, f"missing {', '.join(missing)}")
    return sorted(files)


def check_manifest(manifest, entry):
    require(isinstance(manifest, dict), "the manifest must be a JSON object")
    unknown = [key for key in manifest if key not in MANIFEST]
    require(not unknown, f"the manifest has unknown lines: {', '.join(unknown)}")
    wrong = [key for key, value in manifest.items() if type(value) is not MANIFEST[key]]
    require(not wrong, f"the manifest has the wrong kind of value in {', '.join(wrong)}")
    require(all(manifest.get(key, "").strip() for key in ("name", "summary")), "the manifest needs a name and a summary")
    require(1024 <= manifest.get("port", 1024) <= 65535, "use a port from 1024 to 65535")
    require(all(isinstance(item, str) for key in ("does", "worksWith") for item in manifest.get(key, [])), "does and worksWith are lists of text")
    guide = manifest.get("guide", {"title": "", "url": "https://"})
    require(set(guide) == {"title", "url"} and all(isinstance(v, str) for v in guide.values()), "the guide needs a title and a url")
    require(guide["url"].startswith("https://"), "the guide's url must start with https://")
    return {**manifest, "author": entry["repository"].split("/")[3], "source": f"{entry['repository']}/tree/{entry['commit']}"}


def unit_lines(text):
    return [line.strip() for line in text.replace("\\\n", " ").splitlines() if line.strip() and line.strip()[0] not in "#;"]


def check_unit(text):
    lines = unit_lines(text)
    install = lines[lines.index("[Install]") + 1:] if "[Install]" in lines else []
    settings = [re.sub(r"\s*=\s*", "=", line, count=1) for line in install]
    require(settings == ["WantedBy=multi-user.target"], "end the service with an [Install] part that has only WantedBy=multi-user.target")


def runs_as_root(text):
    settings = [tuple(part.strip() for part in line.split("=", 1)) for line in unit_lines(text) if "=" in line]
    values = dict(settings)
    own_user = values.get("DynamicUser", "").lower() in ("yes", "true", "on", "1") or values.get("User", "root") not in ("", "root", "0")
    raised = any(key.startswith("Exec") and re.match(r"[-@:|]*[+!]", value) for key, value in settings)
    return raised or not own_user


def one_line(text):
    return " ".join(text.split())


def control(id, entry, fields, manifest):
    needs = [part.strip() for part in one_line(fields.get("Depends", "")).split(",") if part.strip()]
    depends = needs if any(re.match(r"aircastd\b", part) for part in needs) else ["aircastd", *needs]
    line = json.dumps(manifest, ensure_ascii=False)
    require(len(line.encode()) <= MANIFEST_LIMIT, "the manifest is too big: use a simpler icon")
    return "".join(
        f"{key}: {value}\n"
        for key, value in {
            "Package": id,
            "Version": entry["version"],
            "Architecture": fields["Architecture"],
            "Maintainer": f"{manifest['author']} <{manifest['author']}@users.noreply.github.com>",
            "Homepage": entry["repository"],
            "Depends": ", ".join(depends),
            "Description": one_line(manifest["summary"]),
            "Aircast-Manifest": line,
        }.items()
    )


def report(id, entry, manifest, fields, unit, files):
    root = "Yes. It can change anything on the drone" if runs_as_root(unit) else "No"
    text = html.escape
    return "\n".join([
        f"## {text(id)} {entry['version']}",
        "",
        "| | |",
        "|---|---|",
        f"| Author | {text(manifest['author'])} |",
        f"| Code | {manifest['source']} |",
        f"| Runs as root | {root} |",
        f"| Needs | <code>{text(one_line(fields.get('Depends', 'nothing'))).replace('|', '&#124;')}</code> |",
        "",
        f"<details open><summary>Service</summary><pre>{text(unit)}</pre></details>",
        f"<details><summary>Manifest</summary><pre>{text(json.dumps(manifest, indent=2, ensure_ascii=False))}</pre></details>",
        f"<details><summary>{len(files)} files</summary><pre>{text(chr(10).join(files))}</pre></details>",
        "",
    ])


def pack(id, source, target):
    entry = entries()[id]
    debs = sorted(source.glob("*.deb"))
    require(len(debs) == 1, f"build.sh must leave one package in dist/, not {len(debs)}")
    fields = stanzas(run("dpkg-deb", "--field", str(debs[0])))[0]
    require(fields.get("Package") == id, f"the package is called {fields.get('Package')}, not {id}")
    require(fields.get("Version") == entry["version"], f"the package is version {fields.get('Version')}, not {entry['version']}")
    require(fields.get("Architecture") in ARCHITECTURES, f"the architecture must be one of {', '.join(ARCHITECTURES)}")
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        contents = Path(folder) / "contents.tar"
        root = Path(folder) / "root"
        with contents.open("wb") as out:
            subprocess.run(["dpkg-deb", "--fsys-tarfile", str(debs[0])], check=True, stdout=out)
        with tarfile.open(contents) as archive:
            files = check_files(id, archive.getmembers())
            archive.extractall(root, filter="tar")
        described = root / f"etc/aircast/extensions/{id}.json"
        manifest = check_manifest(json.loads(described.read_text()), entry)
        unit = (root / f"usr/lib/systemd/system/{id}.service").read_text()
        check_unit(unit)
        described.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
        (root / "DEBIAN").mkdir()
        (root / "DEBIAN/control").write_text(control(id, entry, fields, manifest))

        def script(name, text):
            path = root / "DEBIAN" / name
            path.write_text(text.replace("{id}", id))
            path.chmod(0o755)

        script("postinst", POSTINST)
        script("prerm", PRERM)
        script("postrm", POSTRM)
        root.chmod(0o755)
        package = target / f"{id}_{entry['version']}_{fields['Architecture']}.deb"
        run("dpkg-deb", "--build", "--root-owner-group", str(root), str(package))
    return report(id, entry, manifest, fields, unit, files)


def index(site):
    def apt(*command):
        return subprocess.run(["apt-ftparchive", *command], cwd=site, check=True, capture_output=True).stdout

    packages = apt("packages", "pool")
    listed = {p["Package"] for p in stanzas(packages.decode())}
    missing = set(entries()) - listed
    require(not missing, f"no package for {', '.join(sorted(missing))}")
    (site / "Packages").write_bytes(packages)
    (site / "Packages.gz").write_bytes(gzip.compress(packages, mtime=0))
    release = apt("-o", "APT::FTPArchive::Release::Origin=Aircast community", "-o", "APT::FTPArchive::Release::Label=Aircast community", "release", ".")
    (site / "Release").write_bytes(release)
    run("gpg", "--batch", "--yes", "--clearsign", "--digest-algo", "SHA256", "--output", str(site / "InRelease"), str(site / "Release"))
    (site / "key.asc").write_text(run("gpg", "--batch", "--armor", "--export"))


def check(base):
    different = changed(base)
    unavailable = [id for id, (_, old) in different.items() if old is None and taken(id)]
    require(not unavailable, f"already the name of a Debian package or folder: {', '.join(unavailable)}")
    return list(different)


def main(command, *arguments):
    actions = {
        "check": lambda base: print(json.dumps(check(base))),
        "keep": lambda url, site: print(json.dumps(keep(url, Path(site)))),
        "pack": lambda id, source, target: print(pack(id, Path(source), Path(target))),
        "index": lambda site: index(Path(site)),
    }
    actions[command](*arguments)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (Refused, json.JSONDecodeError) as problem:
        sys.exit(f"Refused: {problem}")
    except subprocess.CalledProcessError as problem:
        sys.exit(f"{problem}\n{problem.stderr or ''}")

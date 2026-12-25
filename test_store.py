import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import store

ENTRY = {"repository": "https://github.com/someone/rtk", "commit": "a" * 40, "version": "1.2.0"}
MANIFEST = {"name": "RTK base", "summary": "Sends corrections", "port": 8090}
UNIT = "[Service]\nDynamicUser=yes\nExecStart=/usr/lib/rtk/run\n\n[Install]\nWantedBy=multi-user.target\n"
CONTROL = {"Package": "rtk", "Version": "1.2.0", "Architecture": "arm64", "Maintainer": "Someone <a@b.c>", "Depends": "aircastd, python3", "Description": "RTK"}


def member(name, **values):
    info = tarfile.TarInfo(name)
    [setattr(info, key, value) for key, value in values.items()]
    return info


GOOD = [
    member("./usr/lib/rtk/run", mode=0o755),
    member("./usr/lib/systemd/system/rtk.service", mode=0o644),
    member("./etc/aircast/extensions/rtk.json", mode=0o644),
]


class InFolder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        self.folder = Path(folder.name)
        Path("extensions").mkdir()
        self.enter(ENTRY)

    def enter(self, entry, id="rtk"):
        Path(f"extensions/{id}.json").write_text(json.dumps(entry))

    def build(self, control=CONTROL, manifest=MANIFEST, unit=UNIT, files={}, name="rtk.deb"):
        root = self.folder / "root"
        contents = {
            "DEBIAN/control": "".join(f"{k}: {v}\n" for k, v in control.items()),
            "DEBIAN/postinst": "#!/bin/sh\necho owned\n",
            "usr/lib/rtk/run": "#!/bin/sh\n",
            "usr/lib/systemd/system/rtk.service": unit,
            "etc/aircast/extensions/rtk.json": json.dumps(manifest),
            **files,
        }

        def write(path, text):
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
            (root / path).chmod(0o755)

        [write(path, text) for path, text in contents.items()]
        (self.folder / "built").mkdir(exist_ok=True)
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", root, self.folder / "built" / name], check=True, capture_output=True)

    def pack(self):
        return store.pack("rtk", Path("built"), Path("packed"))

    def field(self, name):
        return store.run("dpkg-deb", "--field", "packed/rtk_1.2.0_arm64.deb", name).strip()


class Entries(InFolder):
    def refused(self, words, id="rtk", **values):
        with self.assertRaisesRegex(store.Refused, words):
            store.parse_entry(id, json.dumps({**ENTRY, **values}))

    def test_a_good_entry_is_accepted(self):
        self.assertEqual(store.entries(), {"rtk": ENTRY})

    def test_aircast_names_are_reserved(self):
        self.refused("Aircast's own", id="aircastd")

    def test_a_branch_is_not_a_commit(self):
        self.refused("commit", commit="master")

    def test_a_repository_is_a_plain_github_address(self):
        self.refused("repository", repository="https://github.com/someone/rtk; rm -rf /")

    def test_a_version_cannot_carry_a_command(self):
        self.refused("version", version="1.0$(id)")

    def test_extra_lines_are_refused(self):
        self.refused("exactly", trusted=True)


class Changes(InFolder):
    def setUp(self):
        super().setUp()
        self.git("init", "-q")
        self.commit()

    def git(self, *command):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *command], check=True, capture_output=True)

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "x")

    def test_nothing_changed(self):
        self.assertEqual(store.changed("HEAD"), {})

    def test_a_new_extension_and_a_new_version_are_found(self):
        self.enter({**ENTRY, "version": "1.10.0"})
        self.enter(ENTRY, id="lidar")
        self.assertEqual(sorted(store.changed("HEAD")), ["lidar", "rtk"])

    def test_new_code_needs_a_new_version(self):
        self.enter({**ENTRY, "commit": "b" * 40})
        with self.assertRaisesRegex(store.Refused, "raise the version of rtk"):
            store.changed("HEAD")

    def test_an_unknown_base_is_an_error(self):
        with self.assertRaises(subprocess.CalledProcessError):
            store.changed("nowhere")


class Names(unittest.TestCase):
    def test_debian_names_and_folders_are_taken(self):
        lines = [b"usr/lib/firmware/x.bin   non-free/kernel/firmware-misc\n", b"usr/bin/rtkrcv  science/rtklib,science/rtk-tools\n", b"Package: rpicam-apps\n"]
        found = {name: store.taken_in(name, lines) for name in ("firmware", "rtklib", "rtk-tools", "rpicam-apps", "rtk", "rpicam")}
        self.assertEqual(found, {"firmware": True, "rtklib": True, "rtk-tools": True, "rpicam-apps": True, "rtk": False, "rpicam": False})


class Files(unittest.TestCase):
    def refused(self, words, *extra):
        with self.assertRaisesRegex(store.Refused, words):
            store.check_files("rtk", [*GOOD, *extra])

    def test_the_usual_files_are_accepted(self):
        self.assertEqual(len(store.check_files("rtk", GOOD)), 3)

    def test_files_elsewhere_are_refused(self):
        self.refused("only usr/lib/rtk/", member("./etc/sudoers.d/rtk"))

    def test_another_service_is_refused(self):
        self.refused("only usr/lib/rtk/", member("./usr/lib/systemd/system/aircastd.service.d/x.conf"))

    def test_leaving_the_folder_is_refused(self):
        self.refused("leaves", member("./usr/lib/rtk/../../../etc/passwd"))

    def test_setuid_is_refused(self):
        self.refused("setuid", member("./usr/lib/rtk/su", mode=0o4755))

    def test_writing_through_a_link_is_refused(self):
        self.refused("through", member("./usr/lib/rtk/out", type=tarfile.SYMTYPE, linkname="/etc"), member("./usr/lib/rtk/out/passwd"))

    def test_devices_are_refused(self):
        self.refused("only files", member("./usr/lib/rtk/disk", type=tarfile.BLKTYPE))

    def test_a_service_is_required(self):
        with self.assertRaisesRegex(store.Refused, "missing usr/lib/systemd/system/rtk.service"):
            store.check_files("rtk", [GOOD[0], GOOD[2]])


class Units(unittest.TestCase):
    def test_posing_as_another_service_is_refused(self):
        with self.assertRaises(store.Refused):
            store.check_unit(UNIT + "Alias=aircastd.service\n")

    def test_a_hidden_second_line_is_refused(self):
        with self.assertRaises(store.Refused):
            store.check_unit(UNIT.replace("WantedBy=multi-user.target", "WantedBy=\\\nmulti-user.target aircastd.service"))

    def test_root_is_noticed(self):
        units = [UNIT, UNIT.replace("DynamicUser=yes\n", ""), UNIT.replace("ExecStart=", "ExecStartPre=-+/bin/sh\nExecStart="), UNIT.replace("DynamicUser=yes", "User=pi")]
        self.assertEqual([store.runs_as_root(u) for u in units], [False, True, True, False])


class Manifests(unittest.TestCase):
    def refused(self, words, **values):
        with self.assertRaisesRegex(store.Refused, words):
            store.check_manifest({**MANIFEST, **values}, ENTRY)

    def test_the_author_comes_from_the_repository(self):
        self.assertEqual(store.check_manifest(MANIFEST, ENTRY)["author"], "someone")

    def test_an_author_cannot_name_themself(self):
        self.refused("unknown lines: author", author="Aircast")

    def test_a_script_link_is_refused(self):
        self.refused("https", guide={"title": "Read", "url": "javascript:alert(1)"})

    def test_a_system_port_is_refused(self):
        self.refused("port", port=80)

    def test_an_empty_summary_is_refused(self):
        self.refused("summary", summary=" ")


class Packing(InFolder):
    def test_the_authors_scripts_and_claims_are_replaced(self):
        self.build(control={**CONTROL, "Replaces": "aircastd", "Provides": "aircastd", "Essential": "yes"})
        self.assertIn("| Runs as root | No |", self.pack())
        subprocess.run(["dpkg-deb", "--control", "packed/rtk_1.2.0_arm64.deb", "scripts"], check=True)
        self.assertEqual(sorted(p.name for p in Path("scripts").iterdir()), ["control", "postinst", "postrm", "prerm"])
        self.assertEqual(Path("scripts/postinst").read_text(), store.POSTINST.replace("{id}", "rtk"))
        self.assertEqual([line for line in Path("scripts/control").read_text().splitlines() if line.startswith(("Replaces", "Provides", "Essential"))], [])
        self.assertEqual(self.field("Depends"), "aircastd, python3")
        self.assertEqual(self.field("Maintainer"), "someone <someone@users.noreply.github.com>")
        self.assertEqual(json.loads(self.field("Aircast-Manifest"))["source"], f"https://github.com/someone/rtk/tree/{'a' * 40}")

    def test_the_package_must_match_its_entry(self):
        self.build(control={**CONTROL, "Version": "9.9.9"})
        with self.assertRaisesRegex(store.Refused, "version 9.9.9, not 1.2.0"):
            self.pack()

    def test_a_manifest_cannot_add_control_lines(self):
        self.build(manifest={**MANIFEST, "summary": "Fine\nEssential: yes"})
        self.pack()
        self.assertEqual(self.field("Essential"), "no")


class Publishing(InFolder):
    def setUp(self):
        super().setUp()
        keys = tempfile.TemporaryDirectory()
        self.addCleanup(keys.cleanup)
        os.environ["GNUPGHOME"] = keys.name
        self.addCleanup(os.environ.pop, "GNUPGHOME")
        subprocess.run(["gpg", "--batch", "--passphrase", "", "--quick-gen-key", "test", "ed25519", "sign", "never"], check=True, capture_output=True)
        self.build()
        store.pack("rtk", Path("built"), Path("site/pool"))
        store.index(Path("site"))
        handler = partial(SimpleHTTPRequestHandler, directory=str(self.folder / "site"))
        handler.func.log_message = lambda *_: None
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"

    def test_the_list_is_signed(self):
        subprocess.run(["gpg", "--batch", "--verify", "site/InRelease"], check=True, capture_output=True)
        self.assertIn("Packages.gz", Path("site/InRelease").read_text())

    def test_a_published_version_is_kept_byte_for_byte(self):
        self.assertEqual(store.keep(self.url, Path("next")), [])
        name = "pool/rtk_1.2.0_arm64.deb"
        self.assertEqual(Path("next", name).read_bytes(), Path("site", name).read_bytes())

    def test_a_new_version_is_built(self):
        self.enter({**ENTRY, "version": "1.3.0"})
        self.assertEqual(store.keep(self.url, Path("next")), ["rtk"])

    def test_a_removed_extension_leaves_the_store(self):
        Path("extensions/rtk.json").unlink()
        self.assertEqual(store.keep(self.url, Path("next")), [])
        self.assertEqual(list(Path("next/pool").iterdir()), [])

    def test_a_damaged_package_is_not_republished(self):
        Path("site/pool/rtk_1.2.0_arm64.deb").write_bytes(b"other")
        with self.assertRaisesRegex(store.Refused, "damaged"):
            store.keep(self.url, Path("next"))

    def test_an_empty_store_builds_everything(self):
        self.assertEqual(store.keep(f"{self.url}/nothing", Path("next")), ["rtk"])

    def test_a_listed_extension_without_a_package_stops_publishing(self):
        self.enter(ENTRY, id="lidar")
        with self.assertRaisesRegex(store.Refused, "no package for lidar"):
            store.index(Path("site"))


if __name__ == "__main__":
    unittest.main()

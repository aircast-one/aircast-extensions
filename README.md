# Aircast extensions

The community store for [Aircast](https://aircast.one) drones. Anyone can publish an extension here. Aircast reviews every version before drones can install it.

> The store is not open yet. It needs drone software newer than v1.0.0, which is not released.

## Publish an extension

1. Make an extension. Start from the [example](https://github.com/aircast-one/aircast-extension-example), and keep its code in a public GitHub repository.
2. Fork this repository and add `extensions/<your-extension>.json`:

   ```json
   {
     "repository": "https://github.com/you/your-extension",
     "commit": "the full 40-character commit",
     "version": "0.1.0"
   }
   ```

3. Open a pull request. The checks build your extension, install it on a clean machine, and uninstall it again.
4. Aircast reads the code at that commit. Once the pull request is merged, the extension is in the store.

For a new version, change `commit` and raise `version` in another pull request. To take an extension out of the store, delete its file. Drones that have it keep it.

## What your extension needs

| Part | Rule |
| --- | --- |
| Name | 3 to 40 lowercase letters, digits and dashes. Not `aircast…`, and not the name of a Debian package |
| `build.sh` | Takes the version, and leaves one package in `dist/`. It runs on 64-bit ARM Ubuntu |
| Package | For `all` or `arm64` |
| Program | Everything in `/usr/lib/<name>/` |
| Service | `/usr/lib/systemd/system/<name>.service`, with only `WantedBy=multi-user.target` under `[Install]` |
| Manifest | `/etc/aircast/extensions/<name>.json`, with at least a `name` and a `summary` |
| Port | 1024 or higher, if it has a page |
| Without its hardware | Keeps running. The checks refuse a service that crashes in its first 15 seconds |

The store writes the install and uninstall scripts itself, so the ones in your package are not used. Uninstalling also deletes `/var/lib/<name>`. The author shown is the owner of the GitHub repository.

## What a review looks at

The checks add a report to the pull request's run: the service, the manifest, the list of files, and if it runs as root. The reviewer reads the code, and asks:

- Does it do what its summary says, and nothing else?
- Does it need root? `DynamicUser=yes` is the usual answer.
- Does `build.sh` download anything that is not pinned?
- Does it send data anywhere, and does the summary say so?

A review is not a guarantee. An extension runs on the drone, so install only the ones you trust.

## How it is published

A merge builds only the new versions. Versions already in the store are kept byte for byte. The list is signed with the store's own key, which is not the key that signs Aircast's drone software.

| File | What it does |
| --- | --- |
| `store.py` | Checks entries, repacks extensions, and makes the signed list |
| `try.sh` | Installs, runs and uninstalls an extension |
| `test_store.py` | Tests for `store.py` |

Run the tests on Debian or Ubuntu with `apt-utils` installed: `python3 -m unittest`.

# Release procedure

The first private deployment is verified: version 0.1.0, application revision `fbc9db8d7e13eadc23b68769365e82c8429f5ec7`, service `crew-ai.service`, endpoint `127.0.0.1:8091`. See [deployment evidence](evidence/v0.1.0-fbc9db8.json). CI verifies and packages source; it does not connect to the VPS or start a release.

1. Merge a verified foundation PR, then package that clean Git commit using `make package`.
2. Verify the package `.sha256` and its `release.json` manifest after transfer. Package extraction must reject absolute paths, traversal, and symlinks.
3. On the intended VPS, check the existing service, port, Ollama connection, idle inference state, disk space, and current backup. Review the exact bridge command before running it.
4. For first install, use dedicated `/opt/crew-ai` paths, a `crew-ai` service account, root-readable credentials, loopback port 8091, and one worker. Keep its SQLite data writable only by that account.
5. For updates, install into a new revision directory with its own virtual environment, preserve a consistent SQLite backup with Python's SQLite backup API, and preserve the previous revision. Activate the reviewed revision during an idle window.
6. Verify authenticated `/api/status` matches the expected commit, `/api/models` discovers real models, a streamed chat completes, history reloads, and the browser shows that build.
7. If verification fails, restore the previous service target and its compatible database backup; verify the previous build and history before reporting recovery.

Do not paste credentials into PRs, logs, Git, or build artifacts. Keep app and Ollama ports on loopback. Initial private access can use an SSH local port forward; public HTTPS routing is a separate reviewed release step.

## First installation

`deploy/first_install.py` installs a CI-built source package on a new service. It does not update existing installations. Review the exact bridge command separately before execution. The application revision and both archive hashes must come from the successful main-branch GitHub Actions run.

```sh
python3 deploy/first_install.py --artifact ARTIFACT.zip --outer-sha OUTER_SHA256 --package-sha RELEASE_SHA256 --revision FULL_COMMIT_SHA --validate-only
```

Without `--validate-only`, the script requires root, verifies that the application paths and systemd service do not already exist, checks port 8091 and Ollama, and installs into `/opt/crew-ai/releases/FULL_COMMIT_SHA`. The `current` symlink points at that immutable source directory; SQLite data is separate under `/opt/crew-ai/data`. The script creates a dedicated service user, a virtual environment, root-readable credentials, and `crew-ai.service` bound to loopback. It performs no DNS, proxy, firewall, Open WebUI, or other application changes.

Verification checks the running revision, installed models, a real streamed answer from the smallest model with known size, and the persisted two-message conversation. One connection-test conversation remains in history. Credentials are generated on the VPS and are not printed. The account username is `crew`; the password is stored in `/etc/crew-ai.env`.

If activation or live verification fails, the script attempts to disable and stop only the newly created CREW AI service, preserves its source/data/credentials, records the failure in `/opt/crew-ai/install-report.json`, and returns an error. It never removes user data or overwrites an existing deployment. A failed installation must be inspected before retrying; this first-install script deliberately refuses existing paths. Updates and rollback to an older running release remain future operational work.

The tests cover both archive digests, manifest/file integrity, revision identity, archive path safety, symlinks, duplicates, existing-path protection, and deactivation after failed verification. They do not establish that a real VPS installation has completed.

The older ZIP recovery installer targets the unversioned MVP and must not be used for this Git-backed release.

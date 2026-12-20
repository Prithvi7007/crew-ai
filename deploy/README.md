# Release procedure

Deployment is pending. CI verifies and packages source; it does not connect to the VPS or start a release.

For the v0.18 fresh two-account configuration, follow [Two private CREW AI profiles](private-profiles.md) in addition to this release procedure. The existing single-user installation steps below remain relevant to rollback and legacy deployments; they are not the two-profile installation instructions.

1. Merge a verified foundation PR, then package that clean Git commit using `make package`.
2. Verify the package `.sha256` and its `release.json` manifest after transfer. Package extraction must reject absolute paths, traversal, and symlinks.
3. On the intended VPS, check the existing service, port, Ollama connection, idle inference state, disk space, and current backup. Review the exact bridge command before running it.
4. For first install, use dedicated `/opt/crew-ai` paths, a `crew-ai` service account, root-readable credentials, loopback port 8091, and one worker. Keep its SQLite data writable only by that account.
5. For updates, install into a new revision directory with its own virtual environment, preserve a consistent SQLite backup with Python's SQLite backup API, and preserve the previous revision. Activate the reviewed revision during an idle window.
6. Verify authenticated `/api/status` matches the expected commit, `/api/models` discovers real models, a streamed chat completes, history reloads, and the browser shows that build.
7. If verification fails, restore the previous service target and its compatible database backup; verify the previous build and history before reporting recovery.

Do not paste credentials into PRs, logs, Git, or build artifacts. Keep app and Ollama ports on loopback. Initial private access can use an SSH local port forward; public HTTPS routing is a separate reviewed release step.

The prior ZIP recovery installer belongs to the recovered unversioned MVP. Do not use it to deploy this Git foundation: its checksum and archive layout differ. A reusable installer/update command will be implemented against the actual repository and verified VPS layout after repository access is established.

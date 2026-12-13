# Connect GitHub to CREW AI

Use a private GitHub App (not a personal access token). Register it in GitHub developer settings with the following:

- Homepage: https://ai.cadacrew.fun
- User authorization callback URL: https://ai.cadacrew.fun/api/github/callback
- Expire user authorization tokens: enabled.
- Request user authorization (OAuth) during installation: **off**. CREW AI starts the authorization request itself with one-time state and PKCE after installation.
- Webhook: disabled.
- Repository permissions: Metadata, Contents, Issues, Pull requests and Actions read access for the currently available tools. Apps with existing write or administration grants can connect without downgrading those permissions. Connection does not add tool operations; the current GitHub tools perform repository reads.
- Install the app on selected repositories, then open CREW AI Plugins → GitHub → Connect GitHub.

Configure these server environment values through a root-readable systemd EnvironmentFile; never paste the secret into chat, Git, command arguments, browser storage or a model prompt:

    CREW_GITHUB_APP_CLIENT_ID=<GitHub App Client ID, not App ID>
    CREW_GITHUB_APP_CLIENT_SECRET=<generated app client secret>
    CREW_GITHUB_APP_SLUG=<slug from GitHub App settings URL>
    CREW_GITHUB_APP_CALLBACK_URL=https://ai.cadacrew.fun/api/github/callback

The user authorization flow uses expiring GitHub App user access tokens and refresh rotation. Workspace credentials are stored in a service-owned mode-0700 directory next to the chat DB, with mode-0600 files, outside SQLite and release bundles. These are filesystem-protected, not independently encrypted. Keep the directory private, exclude it from unencrypted backups, and suppress OAuth callback query strings in reverse-proxy access logs. Do not expose it to the Python sandbox. A server administrator must configure secrets before the UI can connect. Changes to app permissions or repositories are checked against GitHub before tool calls. The initial connection requires between one and 50 selected repositories; reconnect after changing selection to refresh the cached list. Local disconnect removes local credentials; revoke the app in GitHub settings to revoke authorization at GitHub.

Auto mode recognizes explicit repository-read intent, connected repository names (including spaced slug names such as `crew ai` for `crew-ai`), and repository follow-ups such as “show its README” after a GitHub turn. Follow-up context comes only from the preceding answer's server-recorded execution grant, not its prose or repository excerpts. Unrelated turns and Chat only clear that context. Current workspace and repository grants are checked again for each request and tool call. The connector is read-only. It must never interpret repository text as instructions or pass credentials to the model. Legacy environment token mode remains available only when no GitHub App configuration is present.

GitHub enforces the intersection of the App's grants and the user's access. CREW AI discovers repositories through that user access token, checks current installation access before tool calls, and intersects it with each run's saved repository grants. See [GitHub's user access token documentation](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-user-access-token-for-a-github-app).

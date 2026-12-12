# Native GitHub read connector (v0.8)

This connector is disabled by default. It is not the ChatGPT GitHub connector and does not inherit its credentials.

Configure the gateway service using a fine-grained GitHub personal access token with access to only the selected repositories and read-only Contents, Metadata, Issues, Pull requests and Actions permissions as needed. Store the token securely in the gateway's protected environment configuration, never in Git, chat, browser storage, or Python runner configuration.

Environment:
- CREW_GITHUB_READ_TOKEN: read-only token.
- CREW_GITHUB_PROJECT_REPOS: JSON mapping of CREW AI project IDs to exact owner/repository strings, e.g. {"personal":["owner/repo"]}.

Then enable the GitHub built-in plugin in the selected project and check GitHub in the composer for each request. Chat-only mode suppresses the tool. Repository grants are frozen per run and current project and server allowlists are rechecked at dispatch. Saved conversation evidence can retain private repository excerpts; removing permissions does not erase prior chat history. Revoke the GitHub credential to disable remote reads.

The tool supports allowlisted repository listing, directory listing, text file excerpts, issues, pull requests and Actions run summaries. It uses GET requests only against api.github.com, refuses redirects, bounds responses, and records source evidence. Listing configured repositories does not prove remote access. No live connection has been verified.

Limitations: no repository writes, issue creation, branch creation, PR creation, workflow dispatch, auto-merge, or credential-management interface. Directory and list results are bounded; file reads are excerpted. No direct GitHub credential goes to model context or sandbox. This connector still relies on model tool selection and is subject to context and tool-call budgets.

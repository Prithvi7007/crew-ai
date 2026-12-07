# Domain and architecture

| Term | Meaning |
| --- | --- |
| Browser client | Same-origin interface served by FastAPI; owns draft and in-progress display state. |
| Conversation | SQLite record with ordered, completed user/assistant turns. |
| Model gateway | Server-side adapter to the existing Ollama HTTP endpoint. |
| Inference | One generation request; the current worker permits one at a time. |
| Build identity | App version plus immutable source revision; development runs say development. |
| Release | Source package plus manifest, digest, verification evidence, and a separately approved deployment. |
| Simulated verification | Real application/browser behavior with fixture model responses; proves no real model quality or hardware performance. |
| Live verification | A request completed through the deployed application and actual desktop Ollama model. |

Keep SQLite, Ollama access, and UI in this small application until concrete complexity warrants a new boundary. Future search and Python workers need explicit interfaces; their existence must not be implied by the current chat MVP.

# WhatsApp MCP v0.3.0 — 24 reviewed tool names

Discover live reviewed schemas and permissions before use. Names here are guidance, not grants or argument contracts.

## Read (17)

| Tool | Intended use |
| --- | --- |
| wa_status | Connection/synchronization limits and authorized scope |
| wa_list_chats | Resolve an authorized chat |
| wa_list_messages | Page recent messages in one chat |
| wa_get_message | Retrieve an exact message |
| wa_search_messages | Search a bounded chat window |
| wa_message_context | Inspect neighboring messages |
| wa_search_across_chats | Search selected authorized chats |
| wa_list_group_members | Current authorized group roster and roles; paginate |
| wa_search_contacts | Scoped contact search; paginate; distinguish duplicates |
| wa_resolve_contact | Resolve observed/listed ID and provider-verified aliases |
| wa_participant_messages | Actually attributed messages by participant; bounded window |
| wa_group_activity | Observed sender counts and roles; not complete history |
| wa_find_mentions | Verified mention metadata, not plain-text guesses |
| wa_conversation_evidence | Chronological attributed evidence with citations and coverage |
| wa_list_assets | List operator-staged attachments |
| wa_list_scheduled | Inspect schedule state |
| wa_operation_status | Inspect exact write receipt; acknowledgment is not delivery |

## Approval required (7)

- wa_send_text — exact approved text and recipient
- wa_reply — exact approved reply to message ID
- wa_send_document — staged document ID
- wa_send_image — staged image ID
- wa_mark_seen — exact incoming message IDs; may notify sender
- wa_schedule_message — approved text and timezone-aware scheduled time
- wa_cancel_scheduled — pending operation ID; cannot unsend

Use next_offset, coverage, and verified identity fields; never equate a bounded scan with all history. No group operation can widen the configured chat allowlist.

# Qwen4 conversation management development

The plugin/gateway bootstrap is maintained separately in PR #4. This branch is reserved for Qwen-authored implementation of conversation search, rename and delete. The exact prepared request is conversation-management-task.json; its four source files are the unchanged bootstrap revision. Context requested: 65,536, maximum supported by the new gateway:125,000. Output budget:8,192, think:false. No input padding.

Independent API checks were written before model generation. On the original application, all13 checks fail for the expected absent search/mutation behavior. This is a pre-implementation baseline, not a model quality result. Browser acceptance will independently cover desktop/mobile behavior and dialog cancellation.

Status: exact host rollout approval pending. No Qwen generation, verified allocation, proposed edits or quality conclusion yet. Do not present this branch as an implemented feature.

After the gateway is approved: retrieve declared model metadata; enqueue the prepared task through Local LLM Lab; save the untouched original output, task ID, prompt hash, requested and allocated context, timing and truncation metrics; apply only unique exact replacements; record each repair separately; run independent checks and review; create a feature PR.

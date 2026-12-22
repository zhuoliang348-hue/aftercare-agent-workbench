# Public retail evaluation assets

Source: [Sierra Research τ²-bench](https://github.com/sierra-research/tau2-bench), commit `4f1d4e1b18d8eb3a66bb02ec5e6a465319300549`.

The 114 original retail tasks, synthetic store database and original English policy are redistributed under the included MIT license. `manifest.json` records the original paths and SHA-256 hashes. The source data has not been translated or rewritten.

This project's public split reserves source IDs 0–5 for adapter development and IDs 6–113 for held-out use. The selected runnable **plan-extraction subtask** uses source IDs 48, 51 and 53. It provides the annotated target order as known customer-selected context, normalizes delivery time and item quantity, and judges return intent, order and item selection. It does not evaluate source identity verification, the full conversation, payment routing, original policy compliance or final source database state. It is not an official τ²-bench score.

The rest of the tasks are retained as a source corpus, not counted as executed or passed. Frozen source answers are only read by the evaluator and never sent to the model. The supplied order context is explicitly part of the adaptation, so these results cannot be described as full end-to-end independent retail benchmark performance.

The upstream English store policy is independent of mainland-China law and is never enabled as a Chinese shop's execution policy.

Run the paid, bounded adapter:

```powershell
python -X utf8 -m app.public_evaluation --max-calls 16
```

The report distinguishes provider failure from a semantic judgment. Requests rejected for account or network reasons have no semantic accuracy score. Mock-transport tests verify adapter protocol only and are never reported as measured model capability.

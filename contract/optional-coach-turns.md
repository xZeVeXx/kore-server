# Optional coach turns

All extensions are disabled by default. Keep the existing required capabilities.
Send extensions only after capability discovery and only in a detached POST
`/coach` with a canonical lowercase RFC 4122 UUID for each of
`client_message_id` and `conversation_id`. Keep the existing consent contract.
Do not enable health web search for these turns. Limit the compact UTF-8 JSON
context, including any injected detail or swap, to 65536 bytes. A repeated
isolated request with different content under the same buffered ID fails.

## Isolation

Enable `KORE_COACH_ISOLATED_V1=1` on the bridge only after verifying an isolated
profile without external memory, automatic preloads or extra extensions. The
flag is an operator assertion. The bridge cannot verify the agent's external
configuration. On `coach_isolated_v1: true`, start a fresh turn with only the
skills toolset, no ticket, no session continuation and no returned session
reference. Ordinary legacy requests retain their original toolsets.

## Targeted details

Additionally enable `KORE_COACH_DETAILS_V1=1` for `coach_details_v1`.
Send a top-level object with exactly `version: 1`, `topic` and `data` alongside
`coach_isolated_v1: true` and health consent. The compact object may use at
most 8192 UTF-8 bytes. Omit absent fields. Do not mix with plan operations.
The exact field, source and unit allowlists live in `coach-bridge/coach_details.py`.
Examples for all four topics (goals, week, vital, performance) are exercised
in `coach-bridge/test_coach_details.py`. Use UTC timestamps with whole seconds,
civil dates in YYYY-MM-DD and intervals as start plus duration in seconds.
The phone must check per-source consent, visibility and freshness before sending.

## Inline replacement

Enable `KORE_PLAN_SWAP_V1=1` alongside isolation. Send a top-level
`plan_swap_v1` object containing exactly `version: 1`,
`operation: "replace_exercise"`, `plan_id`, `session_id`, `exercise_id` and
`base_plan_fingerprint`. Require a complete health-context plan library with
counts and at most eight plans. Use an isolated turn without a ticket. The
single fenced `kore-plan-swap` answer copies those six fields and adds
`client_message_id` and `exercise_key`. The app checks the selected target,
catalog, current state, permitted changes and user confirmation locally.

## Remote full proposal

Only enable `KORE_PLAN_ORIGIN_V2=1` after provisioning a proposal-only MCP
process and checking its actual tool list. Set it on MCP, ingest and the
isolated bridge. The MCP process registers only `propose_training_plan` for
all callers. Use a separate deployment if legacy readers need the full tool
list. Never connect the v2 bridge to a full-tool endpoint. The static bearer
cannot express per-request read permissions.

Check `plan_origin_v2` in both bridge capabilities and ingest
`snapshot_capabilities`. Send `plan_origin_v2: true` alone in a health turn.
The bridge starts a fresh session with the kore toolset and signs the app
message ID. Tickets remain single use. A second ticket for the same principal,
conversation and message cannot create another proposal, even after ack.

The authenticated GET `/plan/pending/v2` returns only v2 plans with all
supported exercise fields and an origin object containing `version: 2`,
`conversation_id` and `client_message_id`. Fetch v1 separately. Acknowledge
through the existing path. Disable issuance first, drain existing v2 proposals
through the v2 endpoint, then roll back. An old binary cannot filter v2 rows.

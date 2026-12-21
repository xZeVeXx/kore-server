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

### Mixed operation on one bridge

A dedicated isolated test installation can continue using its existing single
profile. For mixed operation set `KORE_HERMES_ISOLATED_PROFILE` to a second
named profile before enabling the isolated flags. Use 1–63 ASCII letters,
digits, underscores or hyphens, beginning with a letter or digit. The name
must differ from `default` and `KORE_HERMES_PROFILE`, ignoring case.
Provision distinct profile directories, regular config.yaml files with
`skills.inline_shell: false`, separate session storage and independent MCP
credentials. Confirm the effective tools, memory and preload settings using
synthetic requests. These operator checks remain mandatory.

Ordinary chat, its v1 tickets, title lookup, daily adjustment and explicitly
personalized plan edits keep the original profile. Its MCP retains the usual read tools. Isolated turns,
including swap corrections, use the second profile and a separate working
directory. The optional v2 route requires a separate proposal-only MCP
process in that profile. A failed isolated attempt never retries on the
ordinary profile. The bridge checks both profiles at startup and checks
the isolated route again before launching it.

The original ledger stays with the original profile, including earlier
isolated turns. Keep the whole state directory when upgrading. The bridge
persists the profile names in `isolated/profiles.json` and a separate ledger
in `isolated/bridge-sessions.json`. Treat this pair as fixed. Changing a
profile requires a controlled state migration. Rotation of the bridge token
invalidates targeted proofs but preserves profile routing for scope cleanup.
Deletion and expiry visit both profiles under one lock and time budget.
A profile with missing bindings or configuration cannot confirm deletion.

To disable isolated traffic, turn off the isolated and v2 flags first.
Retain both profiles and their files for cleanup. The bridge can then omit
the secondary environment setting and still route maintenance using the
saved binding. Re-enabling isolated traffic requires the original binding.

## Personalized plan edits

Enable `KORE_PLAN_MEMORY_V1=1` for `plan_memory_v1`. Enabling
`KORE_PLAN_ORIGIN_V2=1` at the same time blocks startup. If isolated
requests are also enabled, a distinct isolated profile is mandatory.
The primary profile must have its own readable configuration with inline
shell disabled. Verify the effective memory provider and tool list separately.

Send top-level `plan_memory_v1: true` only with personalized health consent.
Choose exactly one target from the complete current library.

- For an existing template send `context.coach_template_target_v1`, including
  an optional restricted scope as described below.
- For an exercise swap also require `plan_swap_v1` in capabilities and send
  the top-level swap object described below. Keep `KORE_PLAN_SWAP_V1=1`.
  With isolation disabled, a swap without explicit plan memory is rejected.

Omit session references, isolated flags, details and origin flags. Do not
request web access. Each request starts fresh on the primary profile with
only `skills,memory`. It returns an inline fenced answer without a ticket
or resumable session. A format correction stays on the same profile.
Remembered preferences never replace the phone's current plan, local
comparison or user confirmation. A request without the explicit flag never
acquires plan memory through this extension. Data questions retain their
separate isolated route.

Include these request UUIDs in `isolated_requests` for targeted deletion,
including after a restart. This covers the primary Hermes sessions and
their correction attempts. It does not erase provider memory or prove
that a third-party provider stored nothing. The prompt asks for read-only
use. The toolset allowlist alone cannot enforce read-only provider behavior.

## Targeted deletion

With `isolated_forget_v1`, the authenticated single-chat `POST /coach/forget`
accepts an optional `isolated_requests` array alongside `conversation_id` and
`sessions`. Supply 1–512 distinct lowercase client message UUIDs for that chat.
Only this extended response includes `isolated_confirmed`. Require both true
and zero failures. A historical, missing, expired, in-flight, incomplete or
unverifiable mapping cannot confirm deletion. Neither can a missing chain.
The ledger seals the mapping to the chat, request, scope and Hermes IDs using
the bridge token. It stores neither raw phone UUIDs nor content. A token
rotation invalidates targeted proofs. Scope cleanup remains available.
A correction is tracked as a second session. Request IDs must be unique,
including after a bridge restart. Do not retry a completed turn as a new one
under the same ID. No isolated ID is a continuation token.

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
counts and at most eight plans. Use an isolated turn without a ticket unless
the explicit personalized mode above is selected. The
single fenced `kore-plan-swap` answer copies those six fields and adds
`client_message_id` and `exercise_key`. The app checks the selected target,
catalog, current state, permitted changes and user confirmation locally.

## Selected template

For a health turn with exactly one of `coach_isolated_v1: true`, `plan_memory_v1: true`
or `plan_origin_v2: true`,
send `context.coach_template_target_v1` with `plan_id` (canonical lowercase
UUID) and `base_plan_fingerprint` (lowercase sha256). Both must match the same
entry in a complete library. Never mix with details, swaps or web search.
The v2 ticket binds this pair. Without a target a v2 ticket permits only a new
plan. The app must still validate the local basis, returned plan and user consent.

The only optional target field is `scope`. Omit it for a whole-template edit.
An explicit null or unknown field is invalid. All IDs are canonical lowercase UUIDs.

- `{"kind":"order","session_id":"<uuid>"}` permits reordering existing rows in one
  strength session containing at least two exercises.
- `{"kind":"set","session_id":"<uuid>","exercise_id":"<uuid>","set_index":0,"field":"weight"}`
  permits changing only `weight_kg` in that set. Use `"field":"reps"` for
  `reps` and the optional upper bound `reps_max`. The index is a zero-based integer.
- `{"kind":"rest","session_id":"<uuid>","exercise_id":"<uuid>"}` changes only
  that strength exercise's rest_seconds.
- `{"kind":"cardio","session_id":"<uuid>","field":"duration"}` changes only
  cardio_target.duration_min of a cardio session. Use "distance" for distance_km.
- `{"kind":"superset","session_id":"<uuid>","exercise_id":"<uuid>","second_exercise_id":"<uuid>"}`
  selects two immediate neighbors in that order in one strength session.
  Neither may already have a superset_group. Assign a single unused group
  to just this pair. The app verifies the actual change against the selection.

The bridge verifies the exact session, row and index against the selected
template before starting Hermes. Both routes require a full proposal with
empty removal lists. The ticket continues to carry only the target ID and
fingerprint for template binding. The app must compare the effective result
against its locally retained scope before accepting it.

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

Both remote proposals and swaps require a complete local library. Explicitly
send an empty list with both counts zero for a new plan in an empty library.
Truncated projections cannot issue v2 tickets. Each version has four pending
slots per principal. A conflict with an isolated request or a different
scope never returns the running turn ID. For an otherwise exact swap returned
as bare JSON, the bridge may ask once for the missing fence within the
original timeout. It discards a changed candidate and never retries MCP.

The authenticated GET `/plan/pending/v2` returns only v2 plans with all
supported exercise fields and an origin object containing `version: 2`,
`conversation_id` and `client_message_id`. Fetch v1 separately. Acknowledge
through the existing path. Disable issuance first, drain existing v2 proposals
through the v2 endpoint, then roll back. An old binary cannot filter v2 rows.

## Set targets

Every set requires explicit numeric `weight_kg` and integral `reps`. If present,
`reps_max` must exceed `reps` and satisfy the same upper bound. V2 accepts
1–100 repetitions and 5–600 seconds for the time keys listed in
`server/plan_contract.py`. Check this list against the app catalogue on updates.
Without a recognized time key, including for custom exercises, the server
cannot verify the time unit and limits the target to 100. V2 validates again
on read and skips invalid proposals individually. This does not acknowledge
or delete them.

## Recovering an occupied v2 slot

In the enabled v2 MCP process only, when all four v2 slots are full, a new
proposal can displace the oldest pending v2 proposal after seven days from
creation. The server cannot tell whether a phone lost its local binding.
Reading the inbox does not change this period or release slots. With no
pressure, the original proposal stays pending. Under pressure exactly one
eligible proposal becomes `expired` in the same transaction as the new insert.
This status only removes the proposal from the pending list. No content is
deleted, no decision is inferred and no acknowledgement is recorded.
The original request remains protected against replay. A late explicit
acknowledgement can still complete, including after issuance is disabled.
V1 proposals never expire under this rule.

## Staged activation

1. Keep all opt-ins off. Test the matching bridge, repository profile template,
   MCP and ingest release on a separate synthetic instance. Confirm the
   deployed profile has no memory preloads or external integrations.
2. With the bridge still disabled for v2, set `KORE_PLAN_ORIGIN_V2=1` in the
   Compose environment and recreate both services on that release. Compose
   forwards this flag to ingest and MCP only. Verify authenticated capabilities
   and check that MCP lists exactly one tool, `propose_training_plan`. If
   either check fails, keep issuance disabled. Never mix a new bridge with
   an old, full-tool MCP process.
3. Configure either the dedicated isolated bridge or the second profile
   on a mixed bridge. Keep ordinary readers on a separate full-tool MCP
   process. Verify both negotiated paths, both pending queues and ordinary
   read access before enabling any client.
4. For rollback, disable bridge issuance first, end active turns and allow
   outstanding tickets to expire. Reconcile all pending v2 proposals before
   replacing any service or restoring legacy read access.

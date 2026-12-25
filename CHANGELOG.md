# Changelog

All notable changes to `kore-server`. Versions follow the Kore app's release it is tested with.

## Unreleased

### Fixed

- A plan written late in a long coach turn was rejected with `origin ticket has expired`. The
  ticket now lasts as long as the turn may run (`KORE_BRIDGE_TIMEOUT`, at least 180 seconds, at
  most 600). It stays single-use and bound to its chat and instance.

### Upgrading from 0.18.0

1. Rebuild ingest and MCP with `docker compose up -d --build` first, then restart the bridge. An
   older MCP server rejects tickets that last longer than 300 seconds.
2. If you set `KORE_PLAN_ORIGIN_TTL_SECONDS` or `KORE_PLAN_ORIGIN_MAX_TTL_SECONDS` yourself,
   remove them or raise them to match `KORE_BRIDGE_TIMEOUT`.

## 0.18.0

### Fixed

- When a chat or a daily adjustment is still running, the bridge withholds confirmation if
  that request could leave a session behind after deletion. Retry once the request finishes.

### Security

- Targeted deletion checks the chat and request identifiers against the session ledger.
  Missing or incomplete evidence cannot confirm deletion. Deleting a bridge session does
  not guarantee removal of memories held by an external provider.

### Added

- The bridge can accept selected measurements, exercise swaps and targeted edits to a
  training template. Direct plan requests can optionally use the regular coach's memory.
- A separate v2 inbox binds each proposal to its originating request. When all four v2
  slots are full, a successful new proposal can displace the oldest pending v2 proposal
  once it is at least seven days old. This leaves v1 proposals untouched.

### Changed

- Every proposed set needs explicit numeric `weight_kg` and integer `reps`. Include the
  catalogue key for timed exercises. The v2 inbox checks each proposal again on read.

### Upgrading from 0.17.1

1. Finish active requests. Back up the database consistently, the entire bridge state,
   pairing files, configuration and profile files. Check out `v0.18.0` and verify the
   release commit as described in the [upgrade guide](README.md#upgrading).
2. In each relevant profile's `SOUL.md`, replace only the Kore app chat section with
   [the current template](hermes/kore-app-chat-soul.md). Preserve all other instructions.
3. Leave the new switches off for the first start. Rebuild ingest and MCP with
   `docker compose up -d --build`. The store adds a nullable request ID and a unique
   index automatically. Restart the bridge, run `python3 scripts/kore-doctor` and check
   `hermes -p <profile> mcp test kore`. The ordinary profile should still see ten tools.
4. For mixed operation, keep `KORE_HERMES_PROFILE` unchanged. Provision a separate
   profile for the same user without memory, automatic preloads or extra extensions.
   Use separate session storage and disable `skills.inline_shell` on both profiles.
   In `coach-bridge/bridge.env`, set `KORE_HERMES_ISOLATED_PROFILE` to that second name
   before enabling `KORE_COACH_ISOLATED_V1=1`. Preserve the profile binding and both
   ledgers for cleanup even when disabling the feature.
5. On that bridge, optionally set `KORE_COACH_DETAILS_V1=1` for selected data and
   `KORE_PLAN_SWAP_V1=1` for swaps. Enable `KORE_PLAN_MEMORY_V1=1` only with consent to use
   the ordinary profile's memory for direct plan edits and swaps. Memory can also
   run without isolated questions. Disable `KORE_PLAN_ORIGIN_V2` on this bridge. These requests require `plan_memory_v1: true`, start
   a fresh session and exclude web search and MCP access. Detail questions stay isolated.
   Restart the bridge and verify the advertised capabilities, access and deletion with
   synthetic requests before using personal data.
6. Keep `KORE_PLAN_ORIGIN_V2` off on the regular MCP service. For optional v2 proposals,
   follow the [staged activation guide](contract/optional-coach-turns.md#staged-activation).
   Set `KORE_PLAN_ORIGIN_V2=1` for the separate proposal-only MCP process and its matching
   ingest service, recreate the services and verify that this MCP lists only
   `propose_training_plan`. Only then enable that flag on a bridge without plan memory and restart it.
   Verify both queues and regular reads. Before a downgrade, stop v2 issuance, let
   outstanding tickets expire and reconcile pending v2 proposals on the current release.

## 0.17.1

### Fixed

- **Coach answers keep their line breaks.** Hermes leaves whitespace-only text deltas out of its
  stream, so headings, list items and paragraphs could arrive glued together in the app. The bridge now
  holds the stream back and delivers the complete answer from Hermes' final result as one piece. The
  app shows its "writing" state until the answer is there; the total time is unchanged. If a turn is
  stopped, times out or fails, the text streamed so far is still delivered.

### Upgrading from 0.17.0

Check out the tag and restart the bridge (`sudo systemctl restart kore-coach-bridge`), then run
`kore-doctor`. Only the bridge changed: no container rebuild, no new variable, no change to the soul
file; paired devices stay paired. No app update is needed.

## 0.17.0

### Changed

- **Time exercises: targets up to 600 seconds.** For a time exercise of the app (plank, side plank,
  mountain climbers, farmer's walk …) the set target in `reps` counts seconds, 5 to 600. Coach plan
  proposals (`propose_training_plan`, pending plans) and `POST /coach/adjust-today` now accept `reps` and
  `reps_max` up to 600 (before: 100 in proposals, 50 in the adjustment). The server and the bridge do not
  know an exercise's measure, so 600 is only the outer bound; the app checks each measure itself
  (repetitions up to 50, seconds up to 600). In the adjustment every value may still only sink, so a
  strength exercise never gets more repetitions than the app sent. No new field and no new capability: the
  app marks time exercises in the coach context with `reps_unit: "seconds"`, and the adjustment
  instruction, the tool schema and the soul file (new bullet on time exercises; copy it into your Hermes
  profile when you upgrade) tell the coach that `reps` means seconds there. An app without time exercises
  works unchanged.

### Upgrading from 0.16.0

Check out the tag, verify its commit, rebuild the containers and restart the bridge
(`docker compose up -d --build`, `sudo systemctl restart kore-coach-bridge`), then run `kore-doctor`. Replace
the `## Kore-App-Chat` section in the profile's `SOUL.md` with the current
[`hermes/kore-app-chat-soul.md`](hermes/kore-app-chat-soul.md) (the README command does it with a backup;
`kore-doctor` flags an outdated section): it has a new bullet on time exercises. No new variable, no `.env`
or `bridge.env` changes; paired devices stay paired.

A v0.16.0 server keeps working with the newer app, with one limit: it rejects plan proposals and
adjustments whose time targets exceed the old bounds (100 seconds in proposals, 50 in the adjustment).
An older app against this server sends no time targets above the old bounds and keeps working as before.

## 0.16.0

### Added

- **Exercise catalogue keys (`exercise_key`).** Plan exercises take the optional field `exercise_key` in
  snapshots and coach plan proposals. It names the exercise in the app's catalogue (lower-case snake case) or
  a user-defined exercise (`custom:` followed by a UUID); the server checks the form only. The ingest names
  the new capability `exercise_catalog_v1` in `GET /capabilities`. `GET /plan/pending` leaves `exercise_key`
  out unless the app asks with `?exercise_key=1`, so an older app keeps accepting every proposal.
  `exercise_id` keeps its meaning (the plan row). The coach instructions explain the field.
- **Supersets and circuits (`superset_group`).** Plan exercises take the optional field `superset_group` (an
  integer from 1 to 64) in snapshots and coach plan proposals. Adjacent exercises of one session with the same
  number form a superset (two) or a circuit (three or more); a number on a single exercise or on exercises
  that are not adjacent is rejected. The ingest names the new capability `exercise_superset_v1` in
  `GET /capabilities`. `GET /plan/pending` leaves `superset_group` out unless the app asks with
  `?supersets=1`, so an older app keeps accepting every proposal. The coach instructions explain the field.
- **Patterns, journal and runs in the coach context (optional).** New optional capability
  `patterns_context_v1`. With it, an app whose owner switched the sharing on sends three more context keys in
  the health chat: `patterns`, `journal_14d` and `runs_6w` (contract:
  [`contract/patterns-context-v1.md`](contract/patterns-context-v1.md)). The bridge checks their shape, never
  stores them, and adds one fixed sentence telling the coach that patterns are associations, not causes.
  Without the keys the prompt is unchanged. `POST /coach/adjust-today` rejects the keys. The soul file has a
  new section „Muster, Journal und Läufe“; copy it into your Hermes profile when you upgrade.
- **Kore's own evaluations in the coach context (optional).** New optional capability
  `health_insights_context_v1`. With it, an app whose owner shares health context with the coach sends up to
  eight more context keys in the health chat: `feeling_drivers`, `zone_weeks`, `body_trend`,
  `illness_reentry`, `daylight`, `mobility`, `nutrition` and `cycle_outlook` (contract:
  [`contract/health-insights-context-v1.md`](contract/health-insights-context-v1.md)). Each carries what the
  app itself shows the person, and only for areas that are switched on in the app. The bridge checks their
  shape, never stores them, and adds one fixed sentence: observations, no diagnosis, no statement on
  fertility, ovulation or contraception. Without the keys the prompt is unchanged.
  `POST /coach/adjust-today` rejects the keys. The soul file has a new section „Kores Auswertungen“.

### Upgrading from 0.15.0

Check out the tag, verify its commit, rebuild the containers and restart the bridge
(`docker compose up -d --build`, `sudo systemctl restart kore-coach-bridge`), then run `kore-doctor`. Replace
the `## Kore-App-Chat` section in the profile's `SOUL.md` with the current
[`hermes/kore-app-chat-soul.md`](hermes/kore-app-chat-soul.md) (the README command does it with a backup;
`kore-doctor` flags an outdated section): it explains `exercise_key` and `superset_group` and has the new
sections „Muster, Journal und Läufe“ and „Kores Auswertungen“. No new variable, no `.env` or `bridge.env` changes; paired devices stay
paired.

A v0.15.0 server keeps working with the newer app: it does not find `exercise_catalog_v1` and
`exercise_superset_v1` in the ingest's `GET /capabilities` and leaves `exercise_key` and `superset_group`
out; it does not find `patterns_context_v1` in the bridge's `/health` and keeps the sharing of patterns,
journal and runs switched off; it does not find `health_insights_context_v1` and sends none of the eight
evaluation keys. An older app against this server sends none of the new fields and keeps
working as before.

## 0.15.0

### Added

- **One-sided exercises (`laterality`).** Plan exercises take the optional field `laterality` (`both`,
  `two_dumbbells`, `single`) in snapshots and coach plan proposals; `bilateral` is derived from it, and a
  contradicting pair is rejected. The ingest names the new capability `exercise_laterality_v1` in
  `GET /capabilities`. `GET /plan/pending` leaves `laterality` out unless the app asks with
  `?laterality=1`, so an older app keeps accepting every proposal. The coach instructions explain the field.

### Changed

- **Dependencies.** fastmcp 4.1.4, fastapi 0.162.0, pydantic 2.14.2, starlette 1.10.0, pytest 9.2.0, a newer
  `python:3.14-slim` base image and updated GitHub Actions; lock files regenerated.

### Upgrading from 0.14.2

Check out the tag, verify its commit, rebuild the containers and restart the bridge
(`docker compose up -d --build`, `sudo systemctl restart kore-coach-bridge`), then run `kore-doctor`. Replace
the `## Kore-App-Chat` section in the profile's `SOUL.md` with the current
[`hermes/kore-app-chat-soul.md`](hermes/kore-app-chat-soul.md) (the README command does it with a backup;
`kore-doctor` flags an outdated section). No `.env` or `bridge.env` changes; paired devices stay paired.

A v0.14.2 server keeps working with Kore 0.21: the app does not find `exercise_laterality_v1` in
`GET /capabilities`, leaves `laterality` out and shows the update hint. Kore 0.20 against this server sends
no `laterality` and keeps working as before.

### Downgrading

- An older server cannot read stored plan proposals that contain `laterality` and silently hides them from
  `GET /plan/pending`. Those hidden rows still count towards the limit of 4 open proposals (the limit counts
  every pending row), so after a downgrade they can block new proposals. Before a downgrade, accept or
  reject all open proposals in the app.

## 0.14.2

### Fixed

- **Coach chat with Hermes v0.22.5 (gateway).** The gateway accepts only its own session sources (`cli`,
  `tui`, `gui`, `acp`, `tool`, `oneshot`) and rejects `--source kore-<scope>`; the bridge now drops that option
  like the other comfort options, also when Hermes names the rejections one after the other. Gateway session
  ids (`local-<hex>`) are accepted, and forgetting one chat relies on the bridge's signed reference instead of
  the Hermes source. Hermes runs work in one fixed folder that the gateway can see,
  `<Hermes data>/kore-bridge-work/chat` (`KORE_HERMES_WORK_DIR` overrides the base), emptied before and after
  every run, so a chat can be continued.
- **"Forget all health chats" and the session retention found nothing after the Hermes update.** Both looked up
  Kore sessions by their Hermes source, which the gateway no longer sets. The bridge now keeps a session ledger,
  `bridge-sessions.json` in the state directory (`KORE_STATE_DIR`, the same folder as the pairing state; mode
  0600, written atomically): for each Hermes session a successful turn reported, its scope and the time it was
  last used. No content and no chat ids. Forgetting a scope deletes the ledger's sessions of that scope with
  their compression predecessors, plus older sessions that still carry the source `kore-<scope>`; sessions of
  other sources (Telegram, your own CLI runs) stay. The retention deletes ledger sessions unused for
  `KORE_BRIDGE_SESSION_RETENTION_DAYS` days the same way. A deleted session leaves the ledger; above 5,000
  entries the longest unused fall out (`kore-session-ledger-full`). A missing, unreadable or broken ledger
  starts empty and says so in the journal (`kore-session-ledger-reset`); it never stops the bridge or a turn.

### Changed

- **Learned Hermes options survive a restart.** The options the installed Hermes rejected are stored with the
  first line of `hermes --version` in `bridge-hermes-options.json` (state directory, 0600). On start the bridge
  uses them again only if Hermes reports the same version (`kore-hermes-option-restored`); after a Hermes update
  it learns anew (`kore-hermes-options-reset reason=hermes_version_changed`). The first turn after a restart then
  needs no retries.

### Upgrading from 0.14.1

- Restart the bridge after checking out the new tag. The state directory must be writable for the bridge, as it
  already is for pairing (`ReadWritePaths` of the unit).
- New optional `KORE_HERMES_WORK_DIR` in `bridge.env`: only if the Hermes gateway cannot see
  `<Hermes data>/kore-bridge-work`. The folder must not be inside a Git checkout; with the systemd unit, add it
  to `ReadWritePaths`.

## 0.14.1

### Fixed

- **Coach chat failed after a Hermes update (`hermes_failed`, exit 2).** Hermes v0.22.5 rejects `--run-budget`
  in gateway mode ("Unsupported gateway CLI options: --run-budget"), and the bridge passed it on every turn.
  The bridge now adapts to the installed Hermes instead of forcing options on it: when Hermes rejects an
  option that is only a comfort (`--run-budget`, `--max-turns`, `--source`), the bridge drops it from then on
  and repeats the run once in the same turn. The journal says so once per option
  (`kore-hermes-option-dropped option=…`). Options that carry safety (the toolset list `-t`, the prompt via
  `--query-file -`, the output format, the profile, `--resume`) are never dropped; a turn whose Hermes rejects
  one fails with `class=hermes_option_unsupported`. The wall-clock limit stays with the bridge
  (`KORE_BRIDGE_TIMEOUT`, the whole Hermes process group is ended), so dropping `--run-budget` does not lift it.

### Upgrading from 0.14.0

- Restart the bridge after checking out the new tag. No new variables.

## 0.14.0

### Fixed

- **Ingest image from a checkout made under `umask 077`.** `COPY` kept the owner-only file modes, so the
  ingest (user `kore`) failed on import with `PermissionError` and restarted in a loop. The image now makes
  the copied code readable (`chmod -R a+rX /app`) before switching to the service user.

- **Snapshots with Apple's recovery HRV were rejected (422).** Since app 0.10, Kore can carry the day
  on Apple's own recovery HRV (iOS 27). The app then sends `hrv_kind`/`hrv_method_effective`
  `appleRMSSD` and `hrv_source` `appleRecoveryRMSSD` with the neutral `hrv_ms` value. The ingest did
  not know these values and rejected the whole snapshot, so the coach saw no data at all. They are
  now accepted, never mixed with `hrv_rmssd_ms`/`hrv_sdnn_ms` or the rMSSD/SDNN sources, and the
  `get_recovery_today` tool tells the coach that this is a scale of its own.
- **Bridge start with Telegram topics in the profile.** Hermes writes Telegram topic prompts with
  single-quoted numeric keys (`'1': ...`). The strict `skills.inline_shell` check rejected every
  quoted key, so the bridge refused to start for such profiles. Single-quoted keys made only of
  `A-Z a-z 0-9 . _ ~ + -` are now accepted when they are indented under a block other than `skills:`.
  Quoted keys at the top level, inside `skills:`, with double quotes, in list items or naming
  `inline_shell` stay rejected. `kore-doctor` judges the same way.

### Security

- **Two ways past the `skills.inline_shell` lock closed.** Hermes enables inline shell for any
  non-empty value, and two texts that read as `false` were not: a deeper continuation line right
  after `inline_shell: false` (YAML folds it into `"false yes"`) and Unicode whitespace such as
  NBSP after `false`. Only someone who can already write the Hermes profile's `config.yaml` could
  use them. The bridge and `kore-doctor` now treat only space and tab as YAML whitespace and reject
  a deeper line directly after the `inline_shell` line.

### Added

- **Ports for a second stack.** `KORE_INGEST_PORT` (default 8081) and `KORE_MCP_PORT` (default 8000)
  in `.env` move the host ports Docker Compose publishes; inside the containers nothing changes, and
  the MCP stays on `127.0.0.1`. `kore-doctor` and `kore-doctor pair` read both values from the
  server `.env`, so checks and pairing links follow the moved ports.
- **`KORE_HERMES_DATA_DIR`** in `bridge.env` for Hermes installations whose data directory is not
  `<HOME>/.hermes`, such as the Hermes Docker image (`/opt/data`). The bridge passes it to Hermes as
  `HERMES_HOME` and looks for the profile in `<dir>/profiles/<name>` (`<dir>/config.yaml` for
  `default`); `kore-doctor` looks in the same place. The value must be an absolute path without `..`,
  otherwise the bridge does not start. The Hermes environment stays an allowlist: `HERMES_HOME` is the
  only addition and never comes from the service's own environment.
- **`kore-doctor`: `KORE_MCP_URL`** (optional, server `.env`, ignored by Compose). If set, for an MCP
  that only lives in the Compose network (e.g. `http://mcp:8000/mcp/`), the doctor skips its check on
  `127.0.0.1` with a `[HINWEIS]` line instead of failing. `hermes mcp test kore` still checks the connection.
- **`kore-doctor`: Hermes without the `mcp` extra.** If `hermes mcp test kore` fails with
  `No module named 'mcp'` (or an equivalent message), the doctor names the remedy,
  `hermes pm install --extra mcp`. The cause is on the Hermes side. The test now has a 30 second
  limit and only the first 64 KiB of its output are examined.
- **Steps, weight and nutrition for the coach (snapshot v2).** The snapshot takes three optional
  daily lists of up to 31 days: `steps` (daily total), `body` (weight in kg, body fat in percent, the
  day's last value) and `nutrition` (kcal, protein, carbohydrates, fat; daily totals). Each list is
  strictly bounded, one entry per day. A list in the snapshot replaces the stored one, an empty list
  clears it, a missing list keeps it, so the 0.13 app never wipes them. New read-only MCP tools
  `get_activity_body_trend(days)` and `get_nutrition_trend(days)` (1 to 30 days, newest last);
  `get_coach_briefing` adds the last 7 days as `activity_body_7d` and `nutrition_7d`. Contract:
  `contract/snapshot-v2.md`.
- **`GET /capabilities` on the ingest.** With the ingest or a device token it answers
  `{"snapshot_capabilities": ["activity_body_nutrition_v1", "apple_hrv_v1"]}`. The app 0.14 reads it
  before each sync and sends the new lists and Apple's HRV labels only to an ingest that names them,
  so it keeps syncing with a v0.13.0 ingest (which answers 404 there). `/health` stays `{"ok": true}`.
- **Docker/Unraid guide.** New README section "Hermes in a Docker container (e.g. Unraid)" (German:
  "Hermes im Docker-Container (z. B. Unraid)") for a Hermes installation in the Hermes Docker image:
  ingest and MCP by Compose, the MCP reached inside the Compose network at `http://mcp:8000/mcp/` (with
  `KORE_MCP_URL` in the server `.env`), `KORE_HERMES_DATA_DIR=/opt/data`, moved ports, and the coach
  bridge as a process in the Hermes container on a fixed container address, restarted without systemd.
- **Coach profile: consequences spelled out.** The README's profile step now names what an existing
  profile means: every way that profile is used (Telegram, groups, desktop, scheduled tasks) can read
  your health data through the read tools, while the bridge's limits apply only in the app chat. A new
  coach profile stays the recommendation. Optional extra step, never the default: a main assistant
  that gets only the read tools of the `kore` MCP server (`tools.include`).

### Changed

- **`kore-doctor` options before and after the subcommand.** `--bridge-env`, `--server-env` and
  `--state-dir` work in both positions (`kore-doctor --state-dir X devices` as well as
  `kore-doctor devices --state-dir X`) and without a subcommand; `--ingest-url` too.
- **`kore-doctor devices` only reads.** It no longer needs write access to the pairing state
  directory and creates no lock file (new `PairingStore.list_devices(lock=False)`; devices.json is
  replaced atomically, so a lock-free read is safe).
- **README "Updating" is now "Upgrading"** (anchor `#upgrading`; German "Aktualisieren",
  `#aktualisieren`), so the app can link to it. Steps: check out the tag, verify the commit hash,
  `docker compose up -d --build`, restart the bridge (systemd or container process), `kore-doctor`,
  `hermes -p <profile> mcp test kore`; paired devices stay paired and new variables are optional.
- **Docs follow 0.14.** The tool list is 9 read tools plus `propose_training_plan` (`mcp test` shows
  10 tools, was 8), with `get_activity_body_trend`, `get_nutrition_trend` and the new
  `get_coach_briefing` keys; the ingest's `GET /capabilities`, the new data categories (steps,
  weight and body fat, and nutrition only for your own coach after you share it in Kore), the moved
  ports, `KORE_HERMES_DATA_DIR` and the doctor's new behaviour are described where they belong.
- **Dependencies updated** (lockfiles regenerated with hashes): FastMCP 4.0.11 (on the MCP Python SDK 2.3.0;
  the HTTP client library `httpx` is replaced by `httpx2`), FastAPI 0.143.0, Starlette 1.7.0,
  Pydantic 2.14.0 (pydantic-core 2.50.0), Uvicorn 0.54.0. The MCP server behaves as before for
  Hermes (older MCP protocol versions are still served, same `/mcp` route, same bearer token check).
  CI actions: `actions/checkout` v7.0.1 and `actions/setup-python` v7.0.0, still pinned by commit SHA.

### Upgrading from 0.13.0

Pull the release, rebuild the containers and restart the bridge (`docker compose up -d --build`,
`sudo systemctl restart kore-coach-bridge`), then run `kore-doctor`. No `.env` or `bridge.env`
changes are needed; paired devices stay paired. The README's "Upgrading" section has the steps,
including how to verify the tag's commit hash and how to restart a bridge that runs in the Hermes
Docker container.

`hermes -p <profile> mcp test kore` now lists 10 tools (before: 8). All new variables are optional:
`KORE_INGEST_PORT` and `KORE_MCP_PORT` in `.env` only if you want to move a host port,
`KORE_MCP_URL` in `.env` only for an MCP that lives in the Compose network, and
`KORE_HERMES_DATA_DIR` in `bridge.env` only for Hermes data outside `<HOME>/.hermes` (such as the
Docker image's `/opt/data`; with the hardened unit also add that folder to `ReadWritePaths`). The bridge
unit itself is unchanged.

A v0.13.0 server keeps working with app 0.14: the app reads `GET /capabilities`, gets a 404 there
and leaves out steps, weight, nutrition and Apple's HRV labels until you upgrade. The other way
round, app 0.13 against this server leaves the stored lists as they are.

## 0.13.0

First public release.

### Added

- **Pairing.** `kore-doctor pair` creates a one-time code (20 characters, valid 10 minutes, used up by
  the first successful pairing and dead after 1000 failed attempts with a well-formed code; at most 5
  failed attempts per minute per address) and prints a `kore://pair` link and,
  with `qrencode` installed, a QR code. The app exchanges it at the new bridge route `POST /pair` for
  a per-device token that works for the bridge and the ingest API; the server stores only its SHA-256.
  `POST /unpair` removes a device from the app side. `kore-doctor devices` lists paired devices,
  `kore-doctor revoke <id>` cuts one off at once. The static tokens remain as the expert path.
  New capability `device_pairing_v1`; protocol in `contract/pairing-v1.md`.
- **`kore-doctor init-state`** creates the pairing state directory (`KORE_STATE_DIR`, default
  `./state`, mode 0750) and prints `KORE_STATE_GID`. The ingest container reads the device list
  read-only through that group (`group_add`); Compose refuses to start without `KORE_STATE_GID`.
  `kore-doctor` checks the directory, its permissions and the group.
- **VPN support.** The bridge accepts a bind address in `100.64.0.0/10` besides loopback and RFC 1918
  addresses. The README describes WireGuard on a router (the phone gets a home-network address, plain
  `http` works as at home) and Tailscale via `tailscale serve` with HTTPS (iOS blocks plain `http` to
  Tailscale addresses), including the note about certificate transparency logs.
- **Coach name.** Optional `KORE_COACH_NAME` in `bridge.env` (1 to 24 characters: letters, digits,
  space, hyphen, apostrophe, period). A valid name appears as `"coach_name"` in `/health` and
  `/capabilities`; an invalid one is ignored with one startup warning, the bridge still starts. The
  capability list is unchanged: the field's presence is the signal.
- **Web search in the health chat, on explicit request.** Optional JSON boolean `health_web_allowed`
  on `POST /coach` (synchronous and with `client_message_id`). `true` in the health scope
  (`health_context_allowed: true`, consent scope 2) gives that turn `web,skills,memory,kore`
  (`web,skills,memory` without an origin ticket); absent or `false` keeps `skills,memory,kore`. Any
  other type is `400`; in the general scope the field is ignored; `POST /coach/adjust-today` answers
  `400` to it and never gets `web`. Switching it between the turns of one chat keeps the session. New
  optional capability `health_web_opt_in_v1` (not part of `contract/app-required-capabilities.json`),
  and `/health` reports the list as `app_chat_toolsets.health_with_web`; `kore-doctor` checks that it
  adds nothing but `web` to the health list. A turn with web search carries one fixed sentence at
  the end of its prompt (`[KORE-WEBSUCHE — BRIDGE-AUTORITATIV]`: no health values, names, notes or
  plan contents in search queries or URLs); a soft mitigation, not a barrier. Without the field the
  prompt is byte for byte unchanged. The person's own choice, at their own risk, off by default; see
  Residual risks in the README and `contract/health-web-opt-in-v1.md`.
- README: choosing a new or an existing Hermes profile, including the consequences of an existing one
  (health data in its general memory, Kore section in its `SOUL.md`, the `kore` MCP server in it, an
  external memory provider receives Kore chats, deleting in Kore does not reach them); model providers
  that are Hermes plugins are enabled per profile without copying credentials; `KORE_HERMES_CHILD_PATH`
  documented precisely (it replaces the default `PATH`); install `qrencode` for the QR code in
  `kore-doctor pair`.
- English `README.md` as the main document, German `README.de.md`; `CONTRIBUTING.md`, this changelog,
  issue and pull-request templates, `CODEOWNERS`.
- Supply chain: hash-locked dependencies (`--require-hashes`), base image pinned by digest, GitHub
  Actions pinned to commit SHAs, a gitleaks job over the full history and a pre-commit hook.

### Changed

- **Tailscale target made consistent.** The recommended setup keeps the services on the LAN address
  and `tailscale serve` forwards to `http://<LAN address>:8081` / `:8090`; loopback plus `serve` to
  `127.0.0.1` is described as the Tailscale-only variant. One rule: `serve` forwards to the address the
  service listens on.
- **MCP is loopback only.** `docker-compose.yml` publishes port 8000 on `127.0.0.1` and nowhere else;
  the Hermes agent runs on the same host. Profile example and docs use `http://127.0.0.1:8000/mcp/`.
- The bridge and docs speak neutrally ("your coach"); no internal references, no default paths
  that belong to one setup. `KORE_HERMES_HOME` (or `HOME`) must be known; the bridge names the missing
  key.
- Bridge and ingest API accept the static token **or** a device token.
- `hermes/kore-app-chat-soul.md` is neutral and adds a note that pairing is the bridge's business.
  `kore-doctor` reports an outdated Kore section in a profile's `SOUL.md`: replace it as the README
  describes.
- `coach-bridge/kore-coach-bridge.service` is now the hardened unit from the README (runs `bridge.py`
  from the repository checkout, `ProtectSystem=strict`, state directory in `ReadWritePaths`).
- `kore-doctor pair` also accepts `https://<name>.ts.net[:port]` (Tailscale serve). Plain `http` is only
  for private IPv4 addresses; to 100.64/10 (Tailscale) it is refused with a hint to use
  `tailscale serve` and `https://<name>.ts.net`, because iOS App Transport Security blocks it. Other
  host names, public addresses and loopback are still refused.
- **Health chats have no web search.** The tool list of a health chat is now `skills,memory,kore`
  (before: `web,skills,memory,kore`); health context without an origin ticket, as when adjusting
  today's workout, gets `skills,memory` instead of the general list. The general chat keeps
  `web,skills,memory`. `/health` reports it under `app_chat_toolsets`. Only the explicit request
  `health_web_allowed: true` adds `web` to a health chat (see Added).
- **Hermes runs share one quota.** At most 2 run at once whichever route they come by; the
  synchronous `POST /coach` and `POST /coach/adjust-today` now answer `429` with `code: "busy"` when
  both places are taken, as the background turns did before. A turn keeps its place until Hermes has
  really ended.
- `coach-bridge/fixtures/` and the fixture notes no longer carry the model name or the memory
  provider of the machine they were recorded on (placeholders `<modell>` and `<provider>`).
- `kore-doctor` no longer has a built-in table of one provider and its program. It names the
  profile's model provider and the plugins under `plugins.enabled`; a program a provider plugin misses
  on the bridge's `PATH` is reported from Hermes' own start warning. Its tests use neutral fixtures.

### Security

Hardening from a security review of bridge, server and deployment before the release.

Coach bridge:

- **Fixed first line in every prompt.** Hermes reads a file path at the very start of a message
  (`/…`, `~/…`, `file://…`, `C:/…`) as an attachment, and an image file would reach the vision model
  past the tool list. Every prompt now begins with `[KORE-APP-NACHRICHT]`.
- **No `web` in the health scope.** Health context can no longer be sent out by a web tool; the
  adjustment of today's workout, which carries health context, lost it as well. `kore-doctor` fails
  when the bridge reports `web` for the health scope. Only the person's explicit request
  (`health_web_allowed`, see Added) lifts this for a health chat, never for the adjustment.
- **`skills.inline_shell` must be off.** With it on, Hermes runs shell commands from a skill's
  `SKILL.md`. The bridge does not start unless the profile's `config.yaml` has it missing or exactly
  `false`; `kore-doctor` checks it; the example profile sets it to `false`. Only plain YAML keys count
  as clear: a quoted key, a key with a backslash escape (`"inline\x5fshell"` spells the name without
  showing it) or a key in flow style anywhere in the file counts as on. The bridge checks the file
  again before every Hermes run; if it became unsafe after the start, every coach call gets
  `503 {"code": "profile_unsafe"}` (a background turn already accepted ends with `hermes_failed`) and
  the journal names the setting and the file.
- **"Only reduce" is enforced.** The adjusted workout of the day is compared with the one the app sent;
  more sets, weight, repetitions or duration, new or renamed exercises or another session id make the
  bridge answer `502` with a fixed sentence and return nothing of the reply. It used to be only an
  instruction in the prompt. The body carries `"code": "escalation"` next to the sentence, so the app
  can tell this rejection from other 502s without matching text. The returned session carries only
  `session_id`, `name` and `exercises` at its top level; whatever else the coach writes there is
  dropped.
- **One quota for every Hermes run** (see Changed) instead of a limit that covered only background
  turns.
- **Exactly one `Authorization` header** counts on the bridge, as on the ingest API: a request with two
  gets `401` (also on `POST /unpair`) before any of the body is read.
- **Connection cap and read deadline.** At most 64 connections at once, 20 s from the start of a
  connection for headers and body; a slow sender can no longer hold a thread open. The unit gets
  `TasksMax=512`, `MemoryMax=2G` and `LimitNOFILE=4096`.
- **Pairing codes.** A request without a well-formed code no longer uses up the open code; the code is
  used up by the first success and dead after 1000 failed attempts with it. (A limit of 5 added nothing
  against guessing 100 bits and let anyone in the network kill the open code.) The per-address limit
  checks and counts in one step, so parallel requests cannot exceed it.
- **Bridge token of at least 32 characters** (the token also keys the session references).
- **Forget and expiry check the source** of every listed session (`kore-<scope>`) before deleting it.
- **Forget and expiry reach pinned and archived sessions.** Hermes' `sessions prune` skips them unless
  asked; the bridge now selects with `--include-archived --include-pinned`. An open session that Hermes
  hides from `sessions list` (archived or hidden) cannot be found by its id: forgetting a scope counts
  it as `failed` instead of reporting success.
- **Hermes output is split only at line feeds.** Hermes writes JSON with `ensure_ascii=False`, so
  U+2028, U+2029 and U+0085 appear unescaped; `str.splitlines()` split records there. A reply
  containing one failed with `502 hermes_failed`, and a session whose title or history contained one
  could never be forgotten or expire. `kore-doctor` reads the `hermes --version` line the same way.
- **Each Hermes run gets a fresh, empty working directory** instead of the home directory, so
  `AGENTS.md`, `CLAUDE.md` and similar context files there are not loaded into the prompt.

Server:

- **Authentication before the body (ingest).** The bearer token is checked in front of the web
  framework, before any of the body is read. A request without a valid token used to make the server
  read and parse up to 16 MiB first; it now gets `401` with `Connection: close` at once. Default deny:
  only the exact path `/health` is open (at most 4 KiB); every other path, unknown ones and variants
  such as `/ingest%0A` included (Starlette's routing still matched those), needs the token first.
  Exactly one `Authorization` header counts.
- **The MCP server refuses two `Authorization` headers** with `401` before reading the body, like the
  ingest API and the bridge (FastMCP's own check would take the first).
- **Connection limits for ingest and MCP.** uvicorn gets `limit_concurrency=1024` (every further request
  is answered `503`; high enough that a handful of stalled connections cannot lock it) and `timeout_keep_alive=5`. uvicorn 0.48 has no deadline for headers or body; the
  README lists this under Residual risks.
- **No outbound call from the MCP server.** FastMCP asked PyPI for a newer release when it printed its
  start banner; `FASTMCP_CHECK_FOR_UPDATES=off` is now forced in `mcp_server.py` and set in
  `docker-compose.yml` and `deploy/kore-mcp.service`.
- **No `/docs`, `/redoc` or `/openapi.json`** on the ingest API.
- **MCP token compared in constant time** (SHA-256 digests of equal length, no dictionary lookup of the
  token).
- **Ingest and MCP tokens of at least 32 characters.**
- **Listen addresses are checked.** Ingest and MCP apply the bridge's rule (concrete loopback, RFC 1918
  or `100.64.0.0/10`; no wildcard, no host name) before opening a socket. In Docker the check applies to
  the address Compose publishes the port on (`KORE_PUBLISHED_BIND`).
- **Separate container environments.** No `env_file`: ingest holds neither the MCP token nor the
  origin secret, the MCP server holds no ingest token.
- **Container and unit limits.** Read-only root file system, `noexec` tmpfs for `/tmp`, process and
  memory limits and a health check for the ingest container; ingest and MCP units run sandboxed
  (`ProtectSystem=strict`, `PrivateTmp`, restricted address families and namespaces, empty capability
  set) with `MemoryMax`, `TasksMax` and `LimitNOFILE`.
- Starlette 1.3.1 (security update for the limits of form parsing), pydantic 2.13.5; lockfiles
  regenerated.

Documented residual risks, now in the README: the profile's memory as a two-step path from health
chats to web search, the Linux user as the trust boundary, plain HTTP also for pairing, Docker before
28 and loopback ports, the global (not per-address) connection limit, no deadline for headers or
body in ingest and MCP, no brake on guessing bearer tokens, the limits of the `skills.inline_shell`
check (Hermes' configuration overlay and backup), and that switching web search on in the middle of a
health chat exposes the earlier turns of that chat to the web-enabled run, not only the current
message (also in `contract/health-web-opt-in-v1.md`).

### Breaking for self-hosters

- **Tokens under 32 characters stop the services.** `KORE_BRIDGE_TOKEN`, `KORE_INGEST_TOKEN` and
  `KORE_MCP_TOKEN` need at least 32 characters (`openssl rand -hex 24` gives 48). Replace a short one,
  restart, and update the other side (Kore on the expert path, the profile's `.env` for the MCP token).
- **`skills.inline_shell` on stops the bridge.** Set it to `false` or remove it. A quoted, escaped or
  flow-style key anywhere in the profile's `config.yaml` stops it too; use plain keys.
- **Unknown paths on the ingest API answer `401` without a token** (before: `404`). Only `/health`
  is open.
- **Extra `.env` keys must be mapped in `docker-compose.yml`.** Compose reads `.env` only to fill in
  values; each service gets exactly the keys listed under its `environment:`. A key you added yourself
  reaches a container only when you add it there.
- **Custom units must start `python ingest_api.py`** (and `python mcp_server.py`), not `uvicorn`
  directly; the scripts check the listen address. The ingest unit and the Dockerfile do so already.
  `KORE_INGEST_HOST`, `KORE_MCP_HOST` and, in Compose only, `KORE_PUBLISHED_BIND` are new; do not put
  `KORE_PUBLISHED_BIND` into `.env`.
- **A listen address outside loopback, RFC 1918 and `100.64.0.0/10` stops the services**, `0.0.0.0`
  included: with `KORE_BIND_ADDRESS=0.0.0.0` the ingest container now restarts in a loop with a message
  in `docker compose logs ingest`.
- **Two `Authorization` headers are rejected** by the ingest API and the MCP server (before, the first
  one counted).
- **The health chat has no web search** any more; asking the coach in a health chat to search the web
  no longer works. Use the general chat for that, or switch web search on for the health chat in the
  app (`health_web_allowed`, at your own risk).
- **The bridge unit changed** (`TasksMax`, `MemoryMax`, `LimitNOFILE`); copy the unit from the README
  again.

### Upgrading from 0.10

See "Coming from 0.10 or earlier" in the [README](README.md#upgrading): run `kore-doctor init-state`,
add `KORE_STATE_GID` to `.env`, update the `## Kore-App-Chat` section of the profile's `SOUL.md`, and
check "Breaking for self-hosters" above.

## 0.10.0

Coach bridge as a bounded `hermes` child process with `stream-json` and a fixed tool list per chat
(`web,skills,memory`, plus `kore` in a health chat with an origin ticket); the prompt goes over
stdin; detached turns with server-sent events, idempotent replays and cancel; signed session
references, `/coach/forget` and 30-day session expiry; a capability contract and `kore-doctor`;
placeholder tokens refused at start; hardening of token comparison, size and socket limits,
container and CI.

## 0.9.0

Ingest API and MCP server (7 read tools, `propose_training_plan` with confirmation in the app and a
one-time origin ticket), origin check against DNS rebinding, Docker Compose, systemd units, example
Hermes profile.

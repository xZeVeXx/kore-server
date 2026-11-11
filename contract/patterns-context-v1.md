# Patterns, journal and runs in the coach context (v1)

Capability: `patterns_context_v1` (bridge `/capabilities` and `/health`). A bridge of this version
always reports it. It is **optional** for the app: it is not in
[`app-required-capabilities.json`](app-required-capabilities.json); an app that does not see it keeps
the sharing switched off and never sends the keys.

With the person's own, separate consent in the app (off by default), the health chat can carry three
more keys next to the daily picture. The bridge checks their shape and passes them on inside the
`[KORE-KONTEXT]` block of that one prompt. It does not store them, log them or interpret them.

## Where the keys stand

Three optional siblings on the top level of `context` in `POST /coach`, for the synchronous request
and for the turn start (`client_message_id`) alike. Each one may be missing on its own.

| Request | Result |
| --- | --- |
| health scope (`health_context_allowed: true`, `consent_scope_version: 2`), keys absent | prompt byte for byte what it was before this capability |
| health scope, one or more keys present and well-formed | the keys are part of the context JSON in the prompt; with `patterns` the bridge adds one fixed sentence (see *Prompt*) |
| health scope, a key present but malformed (see *What the bridge checks*) | `400 {"error": "patterns, journal_14d oder runs_6w entspricht nicht dem unterstützten Vertrag"}`, nothing runs |
| general scope (`health_context_allowed: false`) with a `context` | `400`, as for every context without consent |
| `POST /coach/adjust-today` with one of the keys in `context` | `400`, nothing runs: the adjustment of today's workout never gets them |

The app does not retry a `400` without the keys; the turn fails as usual.

## Shape

All values in the examples are made up.

### `patterns`

```json
{
  "note": "associations_not_causes",
  "items": [
    {"id": "alcohol-hrv-1", "kind": "tagNextDay", "driver": "tag.alcohol", "outcome": "hrv",
     "text": "An Tagen nach Alkohol lag deine HRV im Median bei 48 ms statt 57 ms.",
     "lag_days": 1, "median_a": 48, "median_b": 57.5, "n_a": 9, "n_b": 31, "unit": "ms",
     "tier": "solid"}
  ],
  "predictions": [
    {"kind": "recoveryTomorrow", "state": "active", "hits": 11, "total": 14, "basis": "live"}
  ]
}
```

- `items[]` (the app sends at most 8, only stable findings): `id`, `driver`, `outcome`, `unit`
  (strings), `kind` (`tagNextDay`, `valueValue`, `lag`, `trend`, `withinRun`), `text` (a finished
  sentence in German or English, at most 400 characters), `lag_days`, `n_a`, `n_b` (integers: the
  number of days on each side), `median_a`, `median_b` (numbers), `tier` (`solid` or `rough`).
- `predictions[]`: `kind` (`recoveryTomorrow`, `sleepTonight`, `energyDay`, `weeklyGoal`,
  `strengthDayForm`, `runTime`, `prOutlook`), `state` (`learning`, `active`, `paused`), `hits`,
  `total` (how often the app's prediction was right lately), `basis` (`backtest` or `live`).
- Findings that involve the menstrual cycle are only sent when the person also shares the cycle with
  the coach.

### `journal_14d`

```json
[
  {"date": "2026-11-01", "tags": ["alcohol", "late_meal"], "feeling": "tired", "soreness": "some",
   "midday_feeling": 2},
  {"date": "2026-10-31", "tags": []}
]
```

An array of at most 14 days, newest first: `date` (`YYYY-MM-DD`), `tags` (strings), optional `feeling`
(`bad`, `tired`, `medium`, `good`, `great`), optional `soreness` (`none`, `some`, `strong`), optional
`midday_feeling` (1 to 5). **Never a key `note`:** the person's free-text notes do not leave the phone.

### `runs_6w`

```json
{
  "count": 2, "total_km": 13.4, "total_min": 81, "longest_km": 8.2,
  "median_pace_s_per_km": 362, "median_avg_hr": 148,
  "weekly_load": [0, 120, 0, 95, 0, 0],
  "recent": [
    {"date": "2026-10-30", "km": 8.2, "min": 50, "pace_s_per_km": 366, "avg_hr": 150, "load": 120},
    {"date": "2026-10-21", "km": 5.2, "min": 31, "load": 95}
  ]
}
```

`count`, `total_min`, `total_km`, `longest_km`, optional `median_pace_s_per_km` and `median_avg_hr`,
`weekly_load` (6 integers, oldest week first), `recent[]` (at most 12) with `date`, `km`, `min`,
`load` and optional `pace_s_per_km`, `avg_hr`.

## What the bridge checks

Only when a key is present, and only its form; a violation is a `400` before anything runs. The error
names no value.

| Key | Check |
| --- | --- |
| `patterns` | a JSON object; `items`, when present, an array of at most **12** objects; `predictions`, when present, an array of objects |
| `journal_14d` | an array of at most **14** objects; `tags`, when present, an array of strings; no key `note` anywhere inside |
| `runs_6w` | a JSON object; `recent`, when present, an array of at most **12** objects; `weekly_load`, when present, an array |
| all three | every string (values and keys, at any depth) at most **400** characters |

Unknown keys inside the objects are allowed, so a newer app can add fields. The bridge does not check
the listed values of `kind`, `tier`, `state` and the like, and it does not check numbers. The prompt
size limit applies as before (`413`).

## Prompt

Without the keys the prompt is byte for byte what it was before this capability. The keys themselves
appear only inside the context JSON. When the context has `patterns`, the bridge appends one fixed
sentence after the context (and after the momentum sentence, if there is one), before the plan origin
instruction, separated by blank lines:

```
[KORE-MUSTER — BRIDGE-AUTORITATIV] Muster sind Zusammenhänge aus den eigenen Tagen der Person, keine Ursachen und keine Diagnose. Nenne sie als Beobachtung mit der Zahl der Tage. Leite daraus keine Krankheit ab und versprich keine Wirkung. Prognosen der App sind Erwartungen, keine Zusagen.
```

`journal_14d` or `runs_6w` alone add no sentence. The size limit counts the sentence. Like the
bridge's other directives it is a request to the coach, not an enforcement. The section
„Muster, Journal und Läufe“ in [`hermes/kore-app-chat-soul.md`](../hermes/kore-app-chat-soul.md) says
the same in more detail: patterns are associations, not causes; no diagnosis from patterns, journal
or runs; predictions are expectations.

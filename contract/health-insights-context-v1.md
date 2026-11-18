# Kore's own evaluations in the coach context (v1)

Capability: `health_insights_context_v1` (bridge `/capabilities` and `/health`). A bridge of this version
always reports it. It is **optional** for the app: it is not in
[`app-required-capabilities.json`](app-required-capabilities.json); an app that does not see it never
sends the keys, and the chat runs as before.

With the person's existing consent to share health context with the coach, the health chat can carry
up to eight more keys next to the daily picture. Each one is a compact summary of what the app itself
shows the person: results, never the way they are calculated. The app sends a key only while that area
is switched on in the app and has something to show. The bridge checks the shape and passes the keys
on inside the `[KORE-KONTEXT]` block of that one prompt. It does not store them, log them or
interpret them.

## Where the keys stand

Eight optional siblings on the top level of `context` in `POST /coach`, for the synchronous request
and for the turn start (`client_message_id`) alike. Each one may be missing on its own.

| Request | Result |
| --- | --- |
| health scope (`health_context_allowed: true`, `consent_scope_version: 2`), keys absent | prompt byte for byte what it was before this capability |
| health scope, one or more keys present and well-formed | the keys are part of the context JSON in the prompt; the bridge adds one fixed sentence (see *Prompt*) |
| health scope, a key present but malformed (see *What the bridge checks*) | `400 {"error": "Kores Auswertungen im Kontext entsprechen nicht dem unterstützten Vertrag"}`, nothing runs |
| general scope (`health_context_allowed: false`) with a `context` | `400`, as for every context without consent |
| `POST /coach/adjust-today` with one of the keys in `context` | `400`, nothing runs: the adjustment of today's workout never gets them |

The app does not retry a `400` without the keys; the turn fails as usual.

## Keys

All values in the examples are made up. Every `text` is a finished sentence in German or English, the
one the person reads in the app, at most 400 characters. Dates are `YYYY-MM-DD`.

| Key | Content | Sent while |
| --- | --- | --- |
| `feeling_drivers` | what good mornings go along with: `state` (`learning` with `have`/`need`, `nothing_stands_out`, `findings`), `mornings`, up to 3 `items[]` (`driver`, `better`: `high` or `low`, `text`, `good_with`, `total_with`, `good_without`, `total_without`), `note: associations_not_causes` | the card exists in the app |
| `zone_weeks` | eight weeks by heart-rate zone: `weeks[]` oldest first (`start`, `easy_min`, `moderate_min`, `hard_min`), `current_share_pct` (`easy`, `moderate`, `hard`), `text`, optional `pace_shift_s_per_km` and `pace_text` (pace at the same heart rate against a month ago; negative is faster) | at least one week has minutes with heart rate |
| `body_trend` | `unit: kg`, `measurements`, `latest_kg`, `latest_date`, `trend_kg`, optional `slope_kg_per_week`, `fat_mass_kg`, `lean_mass_kg`, `fat_change_kg_28d`, `lean_change_kg_28d`, optional `goal_kg` with `goal_state` (`reached`, `no_date`, `date`) and `goal_date` | at least three weight measurements |
| `illness_reentry` | the state the app shows: `state: reentry` with `day`, `of` and `text`, or `state: body_busy` with `text`. No diagnosis, no name of an illness, no measured values | the person is coming back after days marked as ill, or the app shows its hint |
| `daylight` | `yesterday_min`, `average_min`, `average_days` (14) | the person switched „Tageslicht und Mobilität“ on |
| `mobility` | `metrics[]` (at most 6): `metric` (`asymmetry`, `stepLength`, `stairUp`, `stairDown`, `steadiness`, `walkSpeed`), `unit`, `latest`, `latest_date`, optional `normal` (the person's own), optional `deviating_days` with `text` | the person switched „Tageslicht und Mobilität“ on |
| `nutrition` | `window_days` (14), `logged_days`, optional `protein_g_per_kg`, `protein_g_per_kg_training_days`, `protein_g_per_kg_other_days`, `kcal_vs_need` (intake against estimated expenditure in steps of 50, negative is below) with `energy_text` | „Ernährung anzeigen“ and „Ernährung mit dem Coach teilen“ are both on |
| `cycle_outlook` | `period_state` (`window`, `too_few_cycles`, `irregular`, `stale`); for `window`: `earliest`, `latest`, `due_now`, `cycles_used`, `basis` (`calendar` or `temperature`); otherwise `completed_cycles` or `shortest_days`/`longest_days`; optional `track_record` (`hits`, `total`); optional `symptom_patterns[]` (at most 5: `symptom`, `first_day_from_start`, `last_day_from_start`, `cycles_with`, `cycles_considered`, `text`) | cycle sharing with the coach is set to „Vollständig“ |

Example:

```json
{
  "feeling_drivers": {"state": "findings", "mornings": 22, "note": "associations_not_causes",
    "items": [{"driver": "sleepMinutes", "better": "high", "good_with": 9, "total_with": 12,
               "good_without": 3, "total_without": 10,
               "text": "Nach Nächten über 7:00 Stunden fühlst du dich öfter gut (9 von 12 Morgen gegen 3 von 10)."}]},
  "body_trend": {"unit": "kg", "measurements": 40, "latest_kg": 81.0, "latest_date": "2026-11-18",
    "trend_kg": 81.4, "slope_kg_per_week": -0.3, "goal_kg": 78.0, "goal_state": "date",
    "goal_date": "2027-02-05"},
  "illness_reentry": {"state": "reentry", "day": 1, "of": 2,
    "text": "Du warst krank. Tag 1 von 2 beim Wiedereinstieg."},
  "cycle_outlook": {"period_state": "window", "earliest": "2026-11-28", "latest": "2026-11-30",
    "due_now": false, "cycles_used": 5, "basis": "calendar", "track_record": {"hits": 4, "total": 5}}
}
```

`cycle_outlook` never carries a single predicted day, the date of a temperature rise, or anything
about fertility, ovulation or contraception. The cycle entries themselves (bleeding, symptoms) stay in
the existing key `cycle`.

## What the bridge checks

Only when a key is present, and only its form; a violation is a `400` before anything runs. The error
names no value.

| Check | Limit |
| --- | --- |
| each of the eight keys | a JSON object |
| every string inside (values and keys, at any depth) | at most **400** characters |
| every array inside (at any depth) | at most **16** entries |
| each key, serialised as compact JSON | at most **8 KB** |

Unknown fields inside the objects are allowed, so a newer app can add fields. The bridge does not
check the listed values of `state` and the like, and it does not check numbers. The app itself keeps
all eight keys together within 8 KB. The prompt size limit applies as before (`413`).

## Prompt

Without the keys the prompt is byte for byte what it was before this capability. The keys themselves
appear only inside the context JSON. When the context has at least one of them, the bridge appends one
fixed sentence after the context (after the momentum sentence and the patterns sentence, if there are
any), before the plan origin instruction, separated by blank lines:

```
[KORE-AUSWERTUNGEN — BRIDGE-AUTORITATIV] feeling_drivers, zone_weeks, body_trend, illness_reentry, daylight, mobility, nutrition und cycle_outlook sind Kores eigene Auswertungen, so wie die Person sie in der App sieht. Nenne sie als Beobachtung und frag nach, wenn dir etwas fehlt. Leite daraus keine Krankheit und keine Diagnose ab und nenne keinen Krankheitsnamen. Triff keine Aussage zu Fruchtbarkeit, Eisprung oder Verhütung. Der Ausblick auf die Periode ist ein Fenster, keine Zusage.
```

The size limit counts the sentence. Like the bridge's other directives it is a request to the coach,
not an enforcement. The section „Kores Auswertungen“ in
[`hermes/kore-app-chat-soul.md`](../hermes/kore-app-chat-soul.md) says the same in more detail.

# Fixtures patterns_context_v1 (11.11.2026)

**Synthetisch, von Hand gebaut.** Keine echten Health-Daten, keine Geheimnisse.

- `synthetic-context-0.22.json`: ein Gesundheitskontext in der Form, die eine App 0.22 sendet, also ohne
  `patterns`, `journal_14d` und `runs_6w`.
- `synthetic-prompt-0.22.txt`: der Prompt, den die Bridge **vor** `patterns_context_v1` (Stand 0.15.0 plus
  `exercise_catalog_v1`/`exercise_superset_v1`) daraus gebaut hat: Nachricht „Wie war meine Woche?“, Health-Scope,
  Herkunftsticket `tkt.sig`. `test_patterns_context.py` vergleicht Byte für Byte dagegen. Ändert sich der Prompt
  ohne die drei Schlüssel absichtlich, wird diese Datei mit neu aufgezeichnet.

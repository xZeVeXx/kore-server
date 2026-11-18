"""Kores Auswertungen im Coach-Kontext (`health_insights_context_v1`, Kore 0.30).

Vertrag: acht optionale Geschwister auf oberster Ebene des `context` von `POST /coach`, nur im
Health-Scope. Die Bridge prueft die Form, speichert nichts und haengt einen festen Satz an. Ohne die
Schluessel bleibt der Prompt wie er war. Alle Werte hier sind erfunden.
"""
import copy
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge

REPO = Path(__file__).resolve().parent.parent
CONTRACT = REPO / "contract"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "patterns-context-v1"
CONVERSATION = "0b0b6f6e-8d0c-4c58-9a57-0f2f4d5f7a10"
HEALTH = {"health_context_allowed": True, "consent_scope_version": bridge.CONSENT_SCOPE_VERSION}
SESSION = {"name": "Push", "exercises": [{"name": "Bank", "sets": [{"reps": 8, "weight_kg": 80}]}]}
KEYS = ("feeling_drivers", "zone_weeks", "body_trend", "illness_reentry", "daylight", "mobility",
        "nutrition", "cycle_outlook")
ERROR = {"error": "Kores Auswertungen im Kontext entsprechen nicht dem unterstützten Vertrag"}

INSIGHTS = {
    "feeling_drivers": {
        "state": "findings", "mornings": 22, "note": "associations_not_causes",
        "items": [{"driver": "sleepMinutes", "better": "high", "good_with": 9, "total_with": 12,
                   "good_without": 3, "total_without": 10,
                   "text": "Nach Nächten über 7:00 Stunden fühlst du dich öfter gut (9 von 12 Morgen gegen 3 von 10)."}],
    },
    "zone_weeks": {
        "weeks": [{"start": f"2026-{month:02d}-{day:02d}", "easy_min": 35, "moderate_min": 10, "hard_min": 5}
                  for month, day in ((9, 28), (10, 5), (10, 12), (10, 19), (10, 26), (11, 2), (11, 9), (11, 16))],
        "current_share_pct": {"easy": 70, "moderate": 20, "hard": 10},
        "text": "Diese Woche 70 % locker, 20 % mittel, 10 % hart.", "pace_shift_s_per_km": -6,
        "pace_text": "Bei gleichem Puls läufst du 6 Sekunden pro Kilometer schneller als vor einem Monat.",
    },
    "body_trend": {"unit": "kg", "measurements": 40, "latest_kg": 81.0, "latest_date": "2026-11-18",
                   "trend_kg": 81.4, "slope_kg_per_week": -0.3, "fat_mass_kg": 14.6, "lean_mass_kg": 66.4,
                   "goal_kg": 78.0, "goal_state": "date", "goal_date": "2027-02-05"},
    "illness_reentry": {"state": "reentry", "day": 1, "of": 2,
                        "text": "Du warst krank. Tag 1 von 2 beim Wiedereinstieg."},
    "daylight": {"yesterday_min": 31, "average_min": 34, "average_days": 14},
    "mobility": {"metrics": [
        {"metric": "asymmetry", "unit": "%", "latest": 4.5, "latest_date": "2026-11-18", "normal": 1.2,
         "deviating_days": 7, "text": "Deine Gang-Asymmetrie liegt seit 7 Tagen über deinem Normal."},
        {"metric": "stepLength", "unit": "cm", "latest": 71, "latest_date": "2026-11-16"},
    ]},
    "nutrition": {"window_days": 14, "logged_days": 9, "protein_g_per_kg": 1.4, "kcal_vs_need": -300,
                  "energy_text": "Im Schnitt 300 kcal unter deinem Verbrauch."},
    "cycle_outlook": {"period_state": "window", "earliest": "2026-11-28", "latest": "2026-11-30",
                      "due_now": False, "cycles_used": 5, "basis": "calendar",
                      "track_record": {"hits": 4, "total": 5},
                      "symptom_patterns": [{"symptom": "abdominal_cramps", "first_day_from_start": -2,
                                            "last_day_from_start": -1, "cycles_with": 4, "cycles_considered": 5,
                                            "text": "Unterleibskrämpfe meist 1 bis 2 Tage vor Beginn (in 4 von 5 Zyklen)."}]},
}


def full_context() -> dict:
    return copy.deepcopy({"readiness": 70, **INSIGHTS})


def chat_request(context) -> dict:
    return {"message": "Hallo", "conversation_id": CONVERSATION, **HEALTH, "context": context}


class CapabilityTests(unittest.TestCase):
    def test_capabilities_list_health_insights_context(self):
        self.assertEqual(bridge.INSIGHTS_CONTEXT_KEYS, KEYS)
        self.assertEqual(set(INSIGHTS), set(KEYS))
        self.assertIn("health_insights_context_v1", bridge.BRIDGE_CAPABILITIES)
        self.assertIn("health_insights_context_v1", bridge.capabilities_payload()["capabilities"])
        self.assertIn("health_insights_context_v1", bridge.health_payload()["capabilities"])

    def test_the_capability_is_not_required(self):
        required = json.loads((CONTRACT / "app-required-capabilities.json").read_text(encoding="utf-8"))
        self.assertNotIn("health_insights_context_v1", required)
        self.assertEqual(len(required), 12)


class PromptTests(unittest.TestCase):
    def test_prompt_without_the_keys_is_byte_identical(self):
        context = json.loads((FIXTURES / "synthetic-context-0.22.json").read_text(encoding="utf-8"))
        recorded = (FIXTURES / "synthetic-prompt-0.22.txt").read_bytes()
        prompt = bridge.build_prompt("Wie war meine Woche?", context, True, origin_ticket="tkt.sig")
        self.assertEqual(prompt.encode("utf-8"), recorded)
        self.assertNotIn("KORE-AUSWERTUNGEN", prompt)

    @staticmethod
    def prompt_without_directive(context) -> str:
        with patch.object(bridge, "insights_directive", lambda context: ""):
            return bridge.build_prompt("Hallo", context, True)

    def test_each_key_alone_adds_the_fixed_directive_once(self):
        directive = bridge.INSIGHTS_DIRECTIVE
        cases = [("alle", full_context())] + [(key, {key: copy.deepcopy(INSIGHTS[key])}) for key in KEYS]
        for label, context in cases:
            with self.subTest(label):
                prompt = bridge.build_prompt("Hallo", context, True)
                self.assertEqual(prompt.count(directive), 1)
                self.assertEqual(prompt.count("[KORE-AUSWERTUNGEN"), 1)
                self.assertLess(prompt.index("```json"), prompt.index(directive))
                self.assertLess(prompt.index(directive), prompt.index("[KORE-PLAN-HERKUNFT"))
                self.assertEqual(prompt.replace(f"\n\n{directive}", ""), self.prompt_without_directive(context))

    def test_the_directive_stands_after_the_patterns_directive(self):
        context = full_context()
        context["patterns"] = {"note": "associations_not_causes", "items": []}
        prompt = bridge.build_prompt("Hallo", context, True)
        self.assertLess(prompt.index(bridge.PATTERNS_DIRECTIVE), prompt.index(bridge.INSIGHTS_DIRECTIVE))

    def test_the_directive_rules_out_diagnosis_and_fertility(self):
        for phrase in ("keine Diagnose", "keinen Krankheitsnamen", "Fruchtbarkeit, Eisprung oder Verhütung",
                       "ein Fenster, keine Zusage"):
            self.assertIn(phrase, bridge.INSIGHTS_DIRECTIVE)
        for key in KEYS:
            self.assertIn(key, bridge.INSIGHTS_DIRECTIVE)

    def test_the_context_reaches_the_prompt_unchanged(self):
        prompt = bridge.build_prompt("Hallo", full_context(), True)
        sent = json.loads(prompt.split("```json\n", 1)[1].split("\n```", 1)[0])
        self.assertEqual(sent, full_context())

    def test_the_keys_need_the_health_scope(self):
        general = bridge.build_prompt("Hallo", full_context(), False)
        self.assertEqual(general, bridge.build_prompt("Hallo", None, False))
        self.assertNotIn("KORE-AUSWERTUNGEN", general)
        self.assertNotIn("feeling_drivers", general)
        status, _ = bridge.chat_contract_error({
            "message": "Hallo", "conversation_id": CONVERSATION, "health_context_allowed": False,
            "context": full_context(),
        })
        self.assertEqual(status, 400)

    def test_size_limit_still_counts_the_directive(self):
        context = {"daylight": copy.deepcopy(INSIGHTS["daylight"])}
        base = len(self.prompt_without_directive(context).encode("utf-8"))
        with patch.object(bridge, "PROMPT_TRANSPORT", "stdin"), \
                patch.object(bridge, "require_safe_profile", lambda: None), \
                patch.object(bridge, "MAX_PROMPT_BYTES", base):
            with self.assertRaises(bridge.HermesPromptTooLarge):
                bridge.validate_turn_prompt("Hallo", "health", context, None)
            with patch.object(bridge, "MAX_PROMPT_BYTES", base + len(
                    f"\n\n{bridge.INSIGHTS_DIRECTIVE}".encode("utf-8"))):
                bridge.validate_turn_prompt("Hallo", "health", context, None)

    def test_the_contract_document_quotes_the_directive_and_names_every_key(self):
        doc = (CONTRACT / "health-insights-context-v1.md").read_text(encoding="utf-8")
        self.assertIn(bridge.INSIGHTS_DIRECTIVE, doc)
        self.assertIn("health_insights_context_v1", doc)
        for key in KEYS:
            self.assertIn(f"`{key}`", doc)


class ShapeTests(unittest.TestCase):
    def assert_rejected(self, context):
        self.assertIsNotNone(bridge.insights_context_error(context))
        status, payload = bridge.chat_contract_error(chat_request(context))
        self.assertEqual(status, 400)
        self.assertEqual(payload, ERROR)
        with self.assertRaises(ValueError):
            bridge.build_prompt("Hallo", context, True)

    def test_the_app_shape_is_accepted_and_each_key_may_be_missing(self):
        self.assertIsNone(bridge.insights_context_error(full_context()))
        self.assertIsNone(bridge.chat_contract_error(chat_request(full_context())))
        self.assertIsNone(bridge.insights_context_error({"readiness": 70}))
        self.assertIsNone(bridge.insights_context_error(None))
        for key in KEYS:
            with self.subTest(key=key):
                context = full_context()
                del context[key]
                self.assertIsNone(bridge.insights_context_error(context))
                self.assertIsNone(bridge.insights_context_error({key: {}}))

    def test_unknown_fields_are_tolerated(self):
        context = full_context()
        for key in KEYS:
            context[key]["future"] = {"a": [1, 2], "b": None}
        self.assertIsNone(bridge.insights_context_error(context))

    def test_wrong_types_are_rejected(self):
        for key in KEYS:
            for value in ([], "x", 1, None, True):
                with self.subTest(key=key, value=value):
                    self.assert_rejected({key: value})

    def test_the_limits(self):
        at_the_limits = full_context()
        at_the_limits["mobility"]["metrics"] = [dict(INSIGHTS["mobility"]["metrics"][0])] * 16
        at_the_limits["daylight"]["future"] = "x" * 400
        self.assertIsNone(bridge.insights_context_error(at_the_limits))
        for key in KEYS:
            with self.subTest(key=key):
                long_string = full_context()
                long_string[key]["future"] = {"deep": ["x" * 401]}
                self.assert_rejected(long_string)
                long_key = full_context()
                long_key[key]["x" * 401] = 1
                self.assert_rejected(long_key)
                long_list = full_context()
                long_list[key]["future"] = {"deep": [0] * 17}
                self.assert_rejected(long_list)
                too_big = full_context()
                too_big[key]["future"] = {str(index): "x" * 400 for index in range(21)}
                self.assertEqual(bridge.insights_context_error(too_big), f"{key}.size")
                self.assert_rejected(too_big)

    def test_the_error_names_no_values(self):
        context = full_context()
        context["body_trend"]["future"] = ["privat"] * 17
        _, payload = bridge.chat_contract_error(chat_request(context))
        self.assertNotIn("privat", json.dumps(payload, ensure_ascii=False))


class AdjustTodayTests(unittest.TestCase):
    def test_adjust_today_never_takes_the_keys(self):
        for key in KEYS:
            with self.subTest(key=key), patch("bridge.run_turn") as run_turn:
                status, payload = bridge.adjust_today({
                    **HEALTH, "session": copy.deepcopy(SESSION),
                    "context": {"readiness": 70, key: copy.deepcopy(INSIGHTS[key])},
                })
                self.assertEqual(status, 400)
                self.assertIn("Tages-Anpassung", payload["error"])
                run_turn.assert_not_called()


class SoulTests(unittest.TestCase):
    def test_soul_has_the_insights_section(self):
        soul = (REPO / "hermes" / "kore-app-chat-soul.md").read_text(encoding="utf-8")
        self.assertIn("### Kores Auswertungen\n", soul)
        self.assertLess(soul.index("### Muster, Journal und Läufe"), soul.index("### Kores Auswertungen"))
        self.assertLess(soul.index("### Kores Auswertungen"), soul.index("### Trainingspläne"))
        section = soul.split("### Kores Auswertungen\n", 1)[1].split("\n### ", 1)[0]
        for key in KEYS:
            self.assertIn(f"`{key}`", section)
        for rule in (
            "2. Leite daraus nie eine Krankheit oder Diagnose ab und nenne keinen Krankheitsnamen",
            "4. `cycle_outlook` ist ein Fenster, keine Zusage. Triff keine Aussage zu Fruchtbarkeit, Eisprung",
            "6. Fehlt ein Schlüssel, zeigt Kore dazu gerade nichts oder die Person hat den Bereich aus.",
        ):
            self.assertIn(rule, section)


if __name__ == "__main__":
    unittest.main()

"""Muster, Journal und Laeufe im Coach-Kontext (`patterns_context_v1`, Kore 0.30).

Vertrag: drei optionale Geschwister `patterns`, `journal_14d`, `runs_6w` auf oberster Ebene des
`context` von `POST /coach`, nur im Health-Scope. Die Bridge prueft die Form, speichert nichts und
haengt bei `patterns` einen festen Satz an. Ohne die Schluessel bleibt der Prompt wie er war.
Alle Werte hier sind erfunden.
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

PATTERNS = {
    "note": "associations_not_causes",
    "items": [{
        "id": "alcohol-hrv-1", "kind": "tagNextDay", "driver": "tag.alcohol", "outcome": "hrv",
        "text": "An Tagen nach Alkohol lag deine HRV im Median bei 48 ms statt 57 ms.",
        "lag_days": 1, "median_a": 48, "median_b": 57.5, "n_a": 9, "n_b": 31, "unit": "ms",
        "tier": "solid",
    }],
    "predictions": [
        {"kind": "recoveryTomorrow", "state": "active", "hits": 11, "total": 14, "basis": "live"},
    ],
}
JOURNAL = [
    {"date": "2026-11-01", "tags": ["alcohol", "late_meal"], "feeling": "tired", "soreness": "some",
     "midday_feeling": 2},
    {"date": "2026-10-31", "tags": []},
]
RUNS = {
    "count": 2, "total_km": 13.4, "total_min": 81, "longest_km": 8.2, "median_pace_s_per_km": 362,
    "median_avg_hr": 148, "weekly_load": [0, 120, 0, 95, 0, 0],
    "recent": [
        {"date": "2026-10-30", "km": 8.2, "min": 50, "pace_s_per_km": 366, "avg_hr": 150, "load": 120},
        {"date": "2026-10-21", "km": 5.2, "min": 31, "load": 95},
    ],
}


def full_context() -> dict:
    return copy.deepcopy({"readiness": 70, "patterns": PATTERNS, "journal_14d": JOURNAL, "runs_6w": RUNS})


def chat_request(context) -> dict:
    return {"message": "Hallo", "conversation_id": CONVERSATION, **HEALTH, "context": context}


class CapabilityTests(unittest.TestCase):
    def test_capabilities_list_patterns_context(self):
        self.assertIn("patterns_context_v1", bridge.BRIDGE_CAPABILITIES)
        self.assertIn("patterns_context_v1", bridge.capabilities_payload()["capabilities"])
        self.assertIn("patterns_context_v1", bridge.health_payload()["capabilities"])

    def test_required_capabilities_file_is_unchanged(self):
        required = json.loads((CONTRACT / "app-required-capabilities.json").read_text(encoding="utf-8"))
        self.assertNotIn("patterns_context_v1", required)
        self.assertEqual(required, [
            "adjust_today_requires_health_v1", "app_chat_toolsets_v1", "bounded_subprocess_v1",
            "child_env_allowlist_v1", "consent_scope_v2", "conversation_sessions_v2",
            "detached_turns_v1", "momentum_safety_v2", "plan_origin_v1", "scoped_sessions_v1",
            "session_forget_v1", "stdin_prompt_transport_v1",
        ])


class PromptTests(unittest.TestCase):
    def test_prompt_without_the_keys_is_byte_identical(self):
        context = json.loads((FIXTURES / "synthetic-context-0.22.json").read_text(encoding="utf-8"))
        recorded = (FIXTURES / "synthetic-prompt-0.22.txt").read_bytes()
        prompt = bridge.build_prompt("Wie war meine Woche?", context, True, origin_ticket="tkt.sig")
        self.assertEqual(prompt.encode("utf-8"), recorded)
        self.assertNotIn("KORE-MUSTER", prompt)

    def test_patterns_add_the_fixed_directive_once(self):
        directive = bridge.PATTERNS_DIRECTIVE
        self.assertEqual(
            directive,
            "[KORE-MUSTER — BRIDGE-AUTORITATIV] Muster sind Zusammenhänge aus den eigenen Tagen der "
            "Person, keine Ursachen und keine Diagnose. Nenne sie als Beobachtung mit der Zahl der "
            "Tage. Leite daraus keine Krankheit ab und versprich keine Wirkung. Prognosen der App "
            "sind Erwartungen, keine Zusagen.",
        )
        for label, context in (("alle drei", full_context()),
                               ("nur patterns", {"patterns": copy.deepcopy(PATTERNS)})):
            with self.subTest(label):
                prompt = bridge.build_prompt("Hallo", context, True)
                self.assertEqual(prompt.count(directive), 1)
                self.assertEqual(prompt.count("[KORE-MUSTER"), 1)
                # Hinter dem Kontextblock, vor der Herkunfts-Anweisung.
                self.assertLess(prompt.index("```json"), prompt.index(directive))
                self.assertLess(prompt.index(directive), prompt.index("[KORE-PLAN-HERKUNFT"))
                self.assertEqual(prompt.split("\n", 1)[0], bridge.PROMPT_HEADER)
                # Bis auf den Satz ist der Prompt derselbe.
                self.assertEqual(prompt.replace(f"\n\n{directive}", ""),
                                 self.prompt_without_directive(context))

    @staticmethod
    def prompt_without_directive(context) -> str:
        with patch.object(bridge, "patterns_directive", lambda context: ""):
            return bridge.build_prompt("Hallo", context, True)

    def test_the_context_reaches_the_prompt_unchanged(self):
        prompt = bridge.build_prompt("Hallo", full_context(), True)
        sent = json.loads(prompt.split("```json\n", 1)[1].split("\n```", 1)[0])
        self.assertEqual(sent, full_context())

    def test_journal_or_runs_alone_add_no_directive(self):
        for label, context in (
            ("journal", {"journal_14d": copy.deepcopy(JOURNAL)}),
            ("runs", {"runs_6w": copy.deepcopy(RUNS)}),
            ("beide", {"journal_14d": copy.deepcopy(JOURNAL), "runs_6w": copy.deepcopy(RUNS)}),
        ):
            with self.subTest(label):
                self.assertIsNone(bridge.patterns_context_error(context))
                self.assertNotIn("KORE-MUSTER", bridge.build_prompt("Hallo", context, True))

    def test_directive_needs_the_health_scope(self):
        # Allgemeiner Chat: der Kontext wird nicht benutzt, also auch kein Satz und keine Muster.
        general = bridge.build_prompt("Hallo", full_context(), False)
        self.assertEqual(general, bridge.build_prompt("Hallo", None, False))
        self.assertNotIn("KORE-MUSTER", general)
        self.assertNotIn("associations_not_causes", general)
        # Und die Anfrage selbst wird wie jeder Kontext ohne Freigabe abgelehnt.
        status, _ = bridge.chat_contract_error({
            "message": "Hallo", "conversation_id": CONVERSATION, "health_context_allowed": False,
            "context": full_context(),
        })
        self.assertEqual(status, 400)

    def test_size_limit_still_counts_the_directive(self):
        context = {"patterns": copy.deepcopy(PATTERNS)}
        base = len(self.prompt_without_directive(context).encode("utf-8"))
        with patch.object(bridge, "PROMPT_TRANSPORT", "stdin"), \
                patch.object(bridge, "require_safe_profile", lambda: None), \
                patch.object(bridge, "MAX_PROMPT_BYTES", base):
            with self.assertRaises(bridge.HermesPromptTooLarge):
                bridge.validate_turn_prompt("Hallo", "health", context, None)
            with patch.object(bridge, "MAX_PROMPT_BYTES", base + len(
                    f"\n\n{bridge.PATTERNS_DIRECTIVE}".encode("utf-8"))):
                bridge.validate_turn_prompt("Hallo", "health", context, None)

    def test_the_contract_document_quotes_the_directive_verbatim(self):
        doc = (CONTRACT / "patterns-context-v1.md").read_text(encoding="utf-8")
        self.assertIn(bridge.PATTERNS_DIRECTIVE, doc)
        self.assertIn("patterns_context_v1", doc)


class ShapeTests(unittest.TestCase):
    def assert_rejected(self, context):
        self.assertIsNotNone(bridge.patterns_context_error(context))
        status, payload = bridge.chat_contract_error(chat_request(context))
        self.assertEqual(status, 400)
        self.assertEqual(payload, {"error": "patterns, journal_14d oder runs_6w entspricht nicht "
                                            "dem unterstützten Vertrag"})
        with self.assertRaises(ValueError):
            bridge.build_prompt("Hallo", context, True)

    def test_the_app_shape_is_accepted_and_each_key_may_be_missing(self):
        self.assertIsNone(bridge.patterns_context_error(full_context()))
        self.assertIsNone(bridge.chat_contract_error(chat_request(full_context())))
        self.assertIsNone(bridge.patterns_context_error({"readiness": 70}))
        self.assertIsNone(bridge.patterns_context_error(None))
        for missing in ("patterns", "journal_14d", "runs_6w"):
            with self.subTest(missing=missing):
                context = full_context()
                del context[missing]
                self.assertIsNone(bridge.patterns_context_error(context))
        # Leere Formen und die Grenzen selbst.
        self.assertIsNone(bridge.patterns_context_error(
            {"patterns": {}, "journal_14d": [], "runs_6w": {}}))
        at_the_limits = full_context()
        at_the_limits["patterns"]["items"] = [dict(PATTERNS["items"][0], text="x" * 400)] * 12
        at_the_limits["journal_14d"] = [dict(JOURNAL[0])] * 14
        at_the_limits["runs_6w"]["recent"] = [dict(RUNS["recent"][0])] * 12
        self.assertIsNone(bridge.patterns_context_error(at_the_limits))

    def test_unknown_keys_inside_the_objects_are_tolerated(self):
        context = full_context()
        context["patterns"]["future"] = {"a": [1, 2]}
        context["patterns"]["items"][0]["future"] = True
        context["patterns"]["predictions"][0]["future"] = None
        context["journal_14d"][0]["future"] = "x"
        context["runs_6w"]["future"] = 1.5
        context["runs_6w"]["recent"][0]["future"] = []
        self.assertIsNone(bridge.patterns_context_error(context))

    def test_too_many_items_are_rejected_with_400(self):
        too_many_items = full_context()
        too_many_items["patterns"]["items"] = [dict(PATTERNS["items"][0])] * 13
        too_many_days = full_context()
        too_many_days["journal_14d"] = [dict(JOURNAL[0])] * 15
        too_many_runs = full_context()
        too_many_runs["runs_6w"]["recent"] = [dict(RUNS["recent"][0])] * 13
        for label, context in (("items", too_many_items), ("journal_14d", too_many_days),
                               ("recent", too_many_runs)):
            with self.subTest(label):
                self.assert_rejected(context)

    def test_journal_note_key_is_rejected(self):
        context = full_context()
        context["journal_14d"][1]["note"] = "x"
        self.assert_rejected(context)
        nested = full_context()
        nested["journal_14d"][0]["future"] = {"note": "x"}
        self.assert_rejected(nested)
        # `patterns.note` ist der feste Hinweis der App und bleibt erlaubt.
        self.assertEqual(full_context()["patterns"]["note"], "associations_not_causes")
        self.assertIsNone(bridge.patterns_context_error(full_context()))

    def test_wrong_types_are_rejected(self):
        cases = []
        for value in ([], "x", 1, None, True):
            cases.append(("patterns", {"patterns": value}))
            cases.append(("runs_6w", {"runs_6w": value}))
        for value in ({}, "x", 1, None, True):
            cases.append(("journal_14d", {"journal_14d": value}))
            cases.append(("items", {"patterns": {"items": value}}))
            cases.append(("predictions", {"patterns": {"predictions": value}}))
            cases.append(("recent", {"runs_6w": {"recent": value}}))
            cases.append(("weekly_load", {"runs_6w": {"weekly_load": value}}))
            cases.append(("tags", {"journal_14d": [{"date": "2026-11-01", "tags": value}]}))
        for value in ([], "x", 1, None):
            cases.append(("item", {"patterns": {"items": [value]}}))
            cases.append(("prediction", {"patterns": {"predictions": [value]}}))
            cases.append(("journal entry", {"journal_14d": [value]}))
            cases.append(("run", {"runs_6w": {"recent": [value]}}))
        cases.append(("tag", {"journal_14d": [{"date": "2026-11-01", "tags": ["a", 1]}]}))
        for label, context in cases:
            with self.subTest(label, context=context):
                self.assert_rejected(context)

    def test_long_strings_are_rejected(self):
        long = "x" * 401
        in_text = full_context()
        in_text["patterns"]["items"][0]["text"] = long
        in_tag = full_context()
        in_tag["journal_14d"][0]["tags"] = [long]
        in_run = full_context()
        in_run["runs_6w"]["recent"][0]["date"] = long
        in_unknown = full_context()
        in_unknown["runs_6w"]["future"] = {"deep": [long]}
        in_key = full_context()
        in_key["patterns"][long] = 1
        for label, context in (("text", in_text), ("tag", in_tag), ("run", in_run),
                               ("unknown", in_unknown), ("key", in_key)):
            with self.subTest(label):
                self.assert_rejected(context)

    def test_the_error_names_no_values(self):
        context = full_context()
        context["journal_14d"][0]["note"] = "privat"
        _, payload = bridge.chat_contract_error(chat_request(context))
        self.assertNotIn("privat", json.dumps(payload, ensure_ascii=False))


class AdjustTodayTests(unittest.TestCase):
    def test_adjust_today_never_takes_the_keys(self):
        for key, value in (("patterns", PATTERNS), ("journal_14d", JOURNAL), ("runs_6w", RUNS)):
            with self.subTest(key=key), patch("bridge.run_turn") as run_turn:
                status, payload = bridge.adjust_today({
                    **HEALTH, "session": copy.deepcopy(SESSION),
                    "context": {"readiness": 70, key: copy.deepcopy(value)},
                })
                self.assertEqual(status, 400)
                self.assertIn("Tages-Anpassung", payload["error"])
                run_turn.assert_not_called()


class SoulTests(unittest.TestCase):
    def test_soul_has_the_patterns_section(self):
        soul = (REPO / "hermes" / "kore-app-chat-soul.md").read_text(encoding="utf-8")
        self.assertIn("### Muster, Journal und Läufe\n", soul)
        self.assertLess(soul.index("### Daten: Context first"), soul.index("### Muster, Journal und Läufe"))
        self.assertLess(soul.index("### Muster, Journal und Läufe"), soul.index("### Trainingspläne"))
        section = soul.split("### Muster, Journal und Läufe\n", 1)[1].split("\n### ", 1)[0]
        for key in ("`patterns`", "`journal_14d`", "`runs_6w`"):
            self.assertIn(key, section)
        for rule in (
            "1. Ein Muster ist ein Zusammenhang, keine Ursache.",
            "2. Leite aus Mustern, Journal oder Läufen nie eine Krankheit, Diagnose oder Verletzung ab.",
            "3. Prognosen der App sind Erwartungen.",
            "4. Fehlen die Schlüssel, hat die Person sie nicht freigegeben.",
            "5. Erfinde keine Muster.",
        ):
            self.assertIn(rule, section)


if __name__ == "__main__":
    unittest.main()

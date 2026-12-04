"""Tages-Anpassung: „nur reduzieren" setzt die Bridge selbst durch (0.13 S11a).

Bis 0.13 stand die Regel nur im Prompt; eine Antwort mit mehr Sätzen, mehr Last oder einer neuen
Übung ging unverändert an die App. Jetzt vergleicht die Bridge die Antwort mit der Session aus der
Anfrage und antwortet bei jeder Steigerung mit 502 und einem festen Satz.
"""
import copy
import json
import unittest
from unittest.mock import patch

import bridge
from test_runner_stream_json import TEST_TOKEN, hermes_process, reply_stream

SESSION_ID = "123e4567-e89b-42d3-a456-426614174000"
BENCH_ID = "123e4567-e89b-42d3-a456-426614174001"
ROW_ID = "123e4567-e89b-42d3-a456-426614174002"
OTHER_ID = "123e4567-e89b-42d3-a456-426614174003"

ORIGINAL = {
    "session_id": SESSION_ID,
    "name": "Push A",
    "exercises": [
        {
            "exercise_id": BENCH_ID,
            "name": "Bankdrücken",
            "note": "",
            "sets": [
                {"weight_kg": 80, "reps": 8},
                {"weight_kg": 80, "reps": 8},
                {"weight_kg": 85, "reps": 6},
            ],
        },
        {
            "exercise_id": ROW_ID,
            "name": "Rudern",
            "note": "",
            "sets": [
                {"weight_kg": 60, "reps": 8, "reps_max": 12},
                {"weight_kg": 60, "reps": 8, "reps_max": 12},
            ],
        },
    ],
}


def adjusted(change=None):
    session = copy.deepcopy(ORIGINAL)
    if change is not None:
        change(session)
    return session


def bench(session):
    return session["exercises"][0]


def row(session):
    return session["exercises"][1]


REDUCTIONS = {
    "unverändert": lambda s: None,
    "ein Satz weniger": lambda s: bench(s)["sets"].pop(),
    "leichter": lambda s: bench(s)["sets"][0].update(weight_kg=70),
    "weniger Wiederholungen": lambda s: bench(s)["sets"][1].update(reps=6),
    "Bereich bleibt": lambda s: row(s)["sets"].pop(),
    "Bereich enger": lambda s: row(s)["sets"][0].update(reps_max=10),
    "Bereich als feste Wiederholungen": lambda s: row(s)["sets"][0].pop("reps_max"),
    "Übung gestrichen": lambda s: s["exercises"].pop(),
    "Notiz geändert": lambda s: bench(s).update(note="heute ruhiger"),
    "Sessionname geändert": lambda s: s.update(name="Push A (leicht)"),
    "IDs weggelassen": lambda s: (s.pop("session_id"), bench(s).pop("exercise_id")),
    "Namensschreibweise": lambda s: bench(s).update(name=" bankdrücken "),
    "Gleitkomma-Last": lambda s: bench(s)["sets"][0].update(weight_kg=77.5),
}

ESCALATIONS = {
    "mehr Sätze": lambda s: bench(s)["sets"].append({"weight_kg": 80, "reps": 8}),
    "schwerer": lambda s: bench(s)["sets"][0].update(weight_kg=82.5),
    "schwerer im späteren Satz": lambda s: bench(s)["sets"][1].update(weight_kg=85.5),
    "mehr Wiederholungen": lambda s: bench(s)["sets"][2].update(reps=7),
    "reps_max höher": lambda s: row(s)["sets"][0].update(reps_max=15),
    "reps im Bereich höher": lambda s: row(s)["sets"][0].update(reps=9),
    "neuer Bereich": lambda s: bench(s)["sets"][0].update(reps_max=12),
    "neue Übung": lambda s: s["exercises"].append(
        {"name": "Dips", "note": "", "sets": [{"weight_kg": 0, "reps": 10}]}
    ),
    "neue Übung mit fremder ID": lambda s: s["exercises"].append(
        {"exercise_id": OTHER_ID, "name": "Dips", "note": "", "sets": [{"weight_kg": 0, "reps": 10}]}
    ),
    "Übung umbenannt": lambda s: bench(s).update(name="Schrägbankdrücken"),
    "exercise_id umbenannt": lambda s: bench(s).update(exercise_id=OTHER_ID),
    "exercise_id vertauscht": lambda s: (bench(s).update(exercise_id=ROW_ID),
                                          row(s).update(exercise_id=BENCH_ID)),
    "session_id umbenannt": lambda s: s.update(session_id=OTHER_ID),
    "neues Satzfeld": lambda s: bench(s)["sets"][0].update(duration_s=600),
    "neues Übungsfeld": lambda s: bench(s).update(rest_seconds=30),
}


class ReductionCheckTests(unittest.TestCase):
    def test_reductions_pass(self):
        for name, change in REDUCTIONS.items():
            with self.subTest(name):
                session = adjusted(change)
                self.assertTrue(bridge.validate_session(session), name)
                self.assertFalse(bridge.adjustment_escalates(ORIGINAL, session))

    def test_every_escalation_is_detected(self):
        for name, change in ESCALATIONS.items():
            with self.subTest(name):
                session = adjusted(change)
                self.assertTrue(bridge.adjustment_escalates(ORIGINAL, session))

    def test_durations_and_distances_may_only_sink(self):
        original = {"name": "Lauf", "exercises": [{"name": "Intervalle", "sets": [
            {"weight_kg": 0, "reps": 1, "duration_s": 600, "distance_m": 2000},
        ]}]}
        for values, escalates in (
            ({"duration_s": 600, "distance_m": 2000}, False),
            ({"duration_s": 480, "distance_m": 1500}, False),
            ({"duration_s": 660, "distance_m": 2000}, True),
            ({"duration_s": 600, "distance_m": 2400}, True),
            ({"duration_s": "600", "distance_m": 2000}, True),
            ({"duration_s": True, "distance_m": 2000}, True),
        ):
            with self.subTest(values=values):
                session = copy.deepcopy(original)
                session["exercises"][0]["sets"][0].update(values)
                self.assertEqual(bridge.adjustment_escalates(original, session), escalates)


PLANK_ID = "123e4567-e89b-42d3-a456-426614174004"

# 0.31: Unterarmstuetz ist eine Zeituebung, reps sind Sekunden. Die App schickt in der Session kein Mass.
TIMED_ORIGINAL = {
    "session_id": SESSION_ID,
    "name": "Rumpf",
    "exercises": [
        copy.deepcopy(ORIGINAL["exercises"][0]),
        {
            "exercise_id": PLANK_ID,
            "name": "Unterarmstütz",
            "note": "",
            "sets": [
                {"weight_kg": 0, "reps": 600},
                {"weight_kg": 0, "reps": 30, "reps_max": 600},
            ],
        },
    ],
}


def timed_adjusted(change):
    session = copy.deepcopy(TIMED_ORIGINAL)
    change(session)
    return session


class SetTargetBoundTests(unittest.TestCase):
    """Obergrenze eines Satzziels: 600 (Sekunden einer Zeituebung), die App prueft je Mass."""

    def test_time_targets_up_to_600_seconds_are_valid(self):
        self.assertEqual(bridge.MAX_SET_TARGET, 600)
        self.assertTrue(bridge.validate_session(TIMED_ORIGINAL))

    def test_601_is_rejected_for_reps_and_reps_max(self):
        for index, values in ((0, {"reps": 601}), (1, {"reps_max": 601})):
            with self.subTest(values=values):
                session = timed_adjusted(lambda s: s["exercises"][1]["sets"][index].update(values))
                self.assertFalse(bridge.validate_session(session))

    def test_shorter_hold_is_a_reduction_longer_is_an_escalation(self):
        for value, escalates in ((599, False), (5, False), (600, False), (601, True)):
            with self.subTest(reps=value):
                session = timed_adjusted(lambda s: s["exercises"][1]["sets"][0].update(reps=value))
                self.assertEqual(bridge.adjustment_escalates(TIMED_ORIGINAL, session), escalates)
        narrower = timed_adjusted(lambda s: s["exercises"][1]["sets"][1].update(reps_max=300))
        self.assertFalse(bridge.adjustment_escalates(TIMED_ORIGINAL, narrower))

    def test_repetitions_never_rise_above_the_request(self):
        # Die Session nennt das Mass nicht; die Grenze einer Kraftuebung ist ihr bisheriger Wert
        # (die App schickt hoechstens 50 Wiederholungen und prueft die Antwort je Mass).
        for value in (9, 50, 51, 600):
            with self.subTest(reps=value):
                session = adjusted(lambda s: bench(s)["sets"][0].update(reps=value))
                self.assertTrue(bridge.adjustment_escalates(ORIGINAL, session))

    def test_a_reps_unit_written_by_the_model_is_an_escalation(self):
        # reps_unit gehoert nicht zum Antwortvertrag: ein neues Feld gilt wie jede Ergaenzung als Steigerung.
        for target in ("exercise", "set"):
            with self.subTest(target=target):
                session = timed_adjusted(
                    (lambda s: s["exercises"][1].update(reps_unit="seconds")) if target == "exercise"
                    else (lambda s: s["exercises"][1]["sets"][0].update(reps_unit="seconds"))
                )
                self.assertTrue(bridge.adjustment_escalates(TIMED_ORIGINAL, session))

    def test_a_session_of_an_older_app_without_reps_unit_is_unchanged(self):
        # 0.30 kennt keine Zeituebungen und schickt kein reps_unit, weder in der Session noch im Kontext.
        self.assertTrue(bridge.validate_session(ORIGINAL))
        self.assertFalse(bridge.adjustment_escalates(ORIGINAL, adjusted(REDUCTIONS["weniger Wiederholungen"])))

    def test_the_instruction_explains_seconds(self):
        self.assertIn('reps_unit: "seconds"', bridge.ADJUST_INSTRUCTION)
        self.assertIn("Sekunden", bridge.ADJUST_INSTRUCTION)


class AdjustTodayEndpointTests(unittest.TestCase):
    def setUp(self):
        for name, value in (
            ("ALLOW_ARGV_PROMPTS", False),
            ("PROMPT_TRANSPORT", "stdin"),
            ("PROFILE", "kore-coach"),
            ("PLAN_ORIGIN_SECRET", ""),
            ("PLAN_ORIGIN_PRINCIPAL", ""),
            ("TOKEN", TEST_TOKEN),
            ("HERMES", "/opt/hermes/bin/hermes"),
        ):
            patcher = patch.object(bridge, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("bridge._run_process_bounded")
        self.run_hermes = patcher.start()
        self.addCleanup(patcher.stop)

    def adjust(self, answer):
        self.run_hermes.side_effect = hermes_process(reply_stream(json.dumps(answer)))
        return bridge.adjust_today({
            "session": ORIGINAL,
            "health_context_allowed": True,
            "consent_scope_version": bridge.CONSENT_SCOPE_VERSION,
            "context": {"readiness": 40},
        })

    def test_a_reduction_reaches_the_app(self):
        session = adjusted(REDUCTIONS["ein Satz weniger"])
        code, payload = self.adjust({"session": session, "rationale": "kurz", "changes": ["−1 Satz"]})
        self.assertEqual(code, 200)
        self.assertEqual(payload["session"], session)

    def test_only_the_session_keys_of_the_request_reach_the_app(self):
        # 0.13 S14: Felder, die das Modell oben in der Session dazuschreibt (Text, Links,
        # Anweisungen an die App), fallen weg; die App bekommt session_id, name und exercises.
        session = adjusted(REDUCTIONS["ein Satz weniger"])
        extras = {"note": "Klick hier: http://example.invalid", "plan_id": OTHER_ID,
                  "exercises_extra": [], "rationale": "doppelt"}
        code, payload = self.adjust({"session": {**session, **extras}, "rationale": "kurz",
                                     "changes": []})
        self.assertEqual(code, 200)
        self.assertEqual(payload["session"], session)
        self.assertEqual(set(payload["session"]), {"session_id", "name", "exercises"})

    def test_a_session_without_session_id_stays_without_one(self):
        session = adjusted(REDUCTIONS["ein Satz weniger"])
        del session["session_id"]
        code, payload = self.adjust({"session": {**session, "extra": 1}})
        self.assertEqual(code, 200)
        self.assertEqual(set(payload["session"]), {"name", "exercises"})

    def test_a_time_exercise_up_to_600_seconds_is_adjusted(self):
        # 0.31: Bei Zeituebungen zaehlt reps Sekunden. Die Session der App nennt das Mass nicht,
        # der Kontext markiert die Uebung mit reps_unit; die Bridge prueft nur die aeussere Grenze 600.
        self.run_hermes.side_effect = hermes_process(reply_stream(json.dumps({
            "session": timed_adjusted(lambda s: s["exercises"][1]["sets"][0].update(reps=480)),
            "rationale": "kürzer halten", "changes": ["Unterarmstütz: 480 s"],
        })))
        code, payload = bridge.adjust_today({
            "session": copy.deepcopy(TIMED_ORIGINAL),
            "health_context_allowed": True,
            "consent_scope_version": bridge.CONSENT_SCOPE_VERSION,
            "context": {"readiness": 40, "plans": [{"sessions": [{"exercises": [
                {"exercise_id": PLANK_ID.upper(), "name": "Unterarmstütz", "reps_unit": "seconds",
                 "sets": [{"weight_kg": 0, "reps": 600}]},
            ]}]}]},
        })
        self.assertEqual(code, 200)
        self.assertEqual(payload["session"]["exercises"][1]["sets"][0]["reps"], 480)

    def test_every_escalation_attempt_is_a_502_with_a_fixed_sentence_and_a_code(self):
        for name, change in ESCALATIONS.items():
            with self.subTest(name):
                code, payload = self.adjust({"session": adjusted(change), "rationale": "mehr geht",
                                             "changes": []})
                self.assertEqual(code, 502)
                self.assertEqual(payload, {"error": bridge.ADJUST_ESCALATION_ERROR,
                                           "code": "escalation"})
                self.assertNotIn("session", payload)


if __name__ == "__main__":
    unittest.main()

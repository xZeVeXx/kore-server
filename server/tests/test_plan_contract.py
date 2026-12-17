from __future__ import annotations

import copy
import json
import math
import secrets
import sqlite3
import sys
import tempfile
import unittest
import uuid
from pathlib import Path


SERVER_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_ROOT))

from origin_ticket import VerifiedOrigin  # noqa: E402
from plan_contract import (  # noqa: E402
    InvalidPlanProposal,
    MAXIMUM_PENDING_RESPONSE_BYTES,
    MAXIMUM_SET_TARGET,
    MAXIMUM_REST_SECONDS,
    MAXIMUM_WARMUP_SETS,
    MAXIMUM_WARMUP_WEIGHT_KG,
    validate_and_normalize_plan,
)
from store import KoreStore  # noqa: E402


SESSION_ID = "3f84835e-35f4-4f99-bfc8-3ee3c7b2f64f"
EXERCISE_ID = "c235e138-4e06-4e50-a654-c48463f1b821"
CONVERSATION_ID = "70f84143-a6b6-49e0-a2c8-08ea57bcf843"
PLAN_FINGERPRINT = "sha256:" + "a" * 64


def strength_plan() -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "name": "Strength A",
        "rationale": "Recovery is stable.",
        "sessions": [
            {
                "session_id": SESSION_ID,
                "name": "Push",
                "kind": "strength",
                "cardio_target": None,
                "exercises": [
                    {
                        "name": "Bench Press",
                        "note": "Barbell",
                        "sets": [{"weight_kg": 60, "reps": 8}],
                    }
                ],
            }
        ],
    }


def declare_update(
    plan: dict[str, object],
    *,
    replacement_id: str | None = None,
    replacement_name: str | None = None,
) -> dict[str, object]:
    if replacement_id is not None:
        plan["replaces_plan_id"] = replacement_id
    if replacement_name is not None:
        plan["replaces_plan"] = replacement_name
    plan["base_plan_fingerprint"] = PLAN_FINGERPRINT
    plan["removed_session_ids"] = []
    plan["removed_exercise_ids"] = []
    return plan


def cardio_plan() -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "name": "Cardio A",
        "sessions": [
            {
                "name": "Run",
                "kind": "cardio",
                "cardio_target": {"duration_min": 30, "distance_km": 5},
                "exercises": [],
            }
        ],
    }


class PlanContractTests(unittest.TestCase):
    def test_structure_does_not_authorize_replacement(self):
        plan = json.loads((SERVER_ROOT.parent / "contract/synthetic-plan.json").read_text())
        baseline = validate_and_normalize_plan(plan)
        row = plan["sessions"][0]["exercises"][0]
        row["name"] = "Press"
        result = validate_and_normalize_plan(plan)
        baseline["sessions"][0]["exercises"][0]["name"] = "Press"
        self.assertEqual(result, baseline)
        # Both proposals are structurally valid. Only the phone has the live
        # template and the approved scope to detect these additional changes.
        plan["sessions"][1]["exercises"][1]["warmup_sets"] = 2
        self.assertNotEqual(validate_and_normalize_plan(plan), result)
        plan["sessions"][1]["exercises"][1]["warmup_sets"] = 1
        plan["removed_exercise_ids"].append(row.pop("exercise_id"))
        self.assertNotEqual(validate_and_normalize_plan(plan), result)
        row["exercise_id"] = plan["sessions"][1]["exercises"][0]["exercise_id"]
        self.assertInvalid(plan)

    def test_unsupported_time_units_fail_closed(self):
        plan = strength_plan()
        plan["sessions"][0]["exercises"][0]["reps_unit"] = "seconds"
        self.assertInvalid(plan)

    def assertInvalid(self, plan: dict[str, object]) -> None:
        with self.assertRaises(InvalidPlanProposal):
            validate_and_normalize_plan(plan)

    def test_strength_output_is_bounded_canonical_and_has_no_nulls(self) -> None:
        plan = strength_plan()
        plan["sessions"][0]["session_id"] = SESSION_ID.upper()

        normalized = validate_and_normalize_plan(plan)

        self.assertEqual(normalized["schema_version"], "1.0")
        self.assertEqual(normalized["sessions"][0]["session_id"], SESSION_ID)
        self.assertEqual(normalized["sessions"][0]["kind"], "strength")
        self.assertNotIn("cardio_target", normalized["sessions"][0])
        self.assertNotIn("replaces_plan", normalized)

    def test_legacy_strength_kind_and_session_id_remain_optional(self) -> None:
        plan = strength_plan()
        del plan["sessions"][0]["kind"]
        del plan["sessions"][0]["session_id"]

        normalized = validate_and_normalize_plan(plan)

        self.assertNotIn("kind", normalized["sessions"][0])
        self.assertNotIn("session_id", normalized["sessions"][0])

    def test_replacement_plan_id_is_canonical_optional_and_non_null(self) -> None:
        replacement_id = "5D2584DC-95DE-4F28-B0D0-755FE76733A9"
        plan = declare_update(strength_plan(), replacement_id=replacement_id)
        normalized = validate_and_normalize_plan(plan)
        self.assertEqual(
            normalized["replaces_plan_id"],
            replacement_id.lower(),
        )

        legacy = validate_and_normalize_plan(strength_plan())
        self.assertNotIn("replaces_plan_id", legacy)

        for value in (None, "not-a-uuid", 123):
            invalid = strength_plan()
            invalid["replaces_plan_id"] = value
            with self.subTest(value=value):
                self.assertInvalid(invalid)

    def test_update_contract_requires_fingerprint_and_explicit_unique_removals(self) -> None:
        replacement_id = str(uuid.uuid4())
        normalized = validate_and_normalize_plan(
            declare_update(
                strength_plan(),
                replacement_id=replacement_id,
                replacement_name="Strength A",
            )
        )
        self.assertEqual(normalized["base_plan_fingerprint"], PLAN_FINGERPRINT)
        self.assertEqual(normalized["removed_session_ids"], [])
        self.assertEqual(normalized["removed_exercise_ids"], [])

        for missing in (
            "base_plan_fingerprint",
            "removed_session_ids",
            "removed_exercise_ids",
        ):
            invalid = declare_update(strength_plan(), replacement_id=replacement_id)
            del invalid[missing]
            with self.subTest(missing=missing):
                self.assertInvalid(invalid)

        duplicate = declare_update(strength_plan(), replacement_id=replacement_id)
        duplicate["removed_session_ids"] = [SESSION_ID, SESSION_ID.upper()]
        self.assertInvalid(duplicate)

        malformed = declare_update(strength_plan(), replacement_id=replacement_id)
        malformed["base_plan_fingerprint"] = "sha256:" + "A" * 64
        self.assertInvalid(malformed)

    def test_new_plans_reject_update_only_fields_and_valid_from(self) -> None:
        for key, value in (
            ("base_plan_fingerprint", PLAN_FINGERPRINT),
            ("removed_session_ids", []),
            ("removed_exercise_ids", []),
            ("valid_from", "2026-07-14"),
        ):
            invalid = strength_plan()
            invalid[key] = value
            with self.subTest(key=key):
                self.assertInvalid(invalid)

    def test_proposal_cannot_overload_server_plan_or_origin_identity(self) -> None:
        for key, value in (
            ("plan_id", str(uuid.uuid4())),
            (
                "origin",
                {"version": 1, "conversation_id": CONVERSATION_ID},
            ),
        ):
            invalid = strength_plan()
            invalid[key] = value
            with self.subTest(key=key):
                self.assertInvalid(invalid)

    def test_advanced_exercise_fields_are_lossless_and_presence_sensitive(self) -> None:
        plan = strength_plan()
        exercise = plan["sessions"][0]["exercises"][0]
        exercise.update(
            {
                "exercise_id": EXERCISE_ID.upper(),
                "rest_seconds": 0,
                "warmup_sets": 0,
                "warmup_weight_kg": 0,
                "bilateral": False,
            }
        )
        exercise["sets"][0]["reps_max"] = 12

        normalized = validate_and_normalize_plan(plan)
        advanced = normalized["sessions"][0]["exercises"][0]

        self.assertEqual(advanced["exercise_id"], EXERCISE_ID)
        self.assertEqual(advanced["sets"][0]["reps_max"], 12)
        self.assertEqual(advanced["rest_seconds"], 0)
        self.assertEqual(advanced["warmup_sets"], 0)
        self.assertEqual(advanced["warmup_weight_kg"], 0.0)
        self.assertIs(advanced["bilateral"], False)

        legacy = validate_and_normalize_plan(strength_plan())
        legacy_exercise = legacy["sessions"][0]["exercises"][0]
        for key in (
            "exercise_id",
            "rest_seconds",
            "warmup_sets",
            "warmup_weight_kg",
            "bilateral",
        ):
            self.assertNotIn(key, legacy_exercise)
        self.assertNotIn("reps_max", legacy_exercise["sets"][0])

    def test_v2_only_known_time_keys_can_exceed_one_hundred(self):
        plan = strength_plan()
        row = plan["sessions"][0]["exercises"][0]
        row.update(name="Plank", sets=[dict(weight_kg=0, reps=101, reps_max=600)])
        for key in (None, "bench_press", "custom:" + str(uuid.uuid4())):
            if key is not None:
                row["exercise_key"] = key
            with self.subTest(key=key), self.assertRaises(InvalidPlanProposal):
                validate_and_normalize_plan(plan, origin_version=2)
        for key in ("banded_lateral_walk", "copenhagen_plank", "dead_hang", "plank",
                    "side_plank", "mountain_climbers", "farmers_walk", "suitcase_carry"):
            row["exercise_key"] = key
            with self.subTest(key=key):
                validate_and_normalize_plan(plan, origin_version=2)

    def test_set_requires_explicit_weight_and_target(self):
        for partial in ({}, {"weight_kg": 0}, {"reps": 1}, {"reps_max": 10}):
            plan = strength_plan()
            plan["sessions"][0]["exercises"][0]["sets"] = [partial]
            with self.subTest(fields=sorted(partial)):
                self.assertInvalid(plan)

    def test_time_exercise_targets_up_to_600_seconds_pass(self) -> None:
        # The server does not know the measure: `reps` of a plank counts seconds, the app
        # checks each measure itself. 600 is the outer bound, 601 is rejected.
        self.assertEqual(MAXIMUM_SET_TARGET, 600)
        plan = strength_plan()
        exercise = plan["sessions"][0]["exercises"][0]
        exercise["name"] = "Plank"
        exercise["sets"] = [
            {"weight_kg": 0, "reps": 600},
            {"weight_kg": 0, "reps": 30, "reps_max": 600},
            {"weight_kg": 0, "reps": 5},
        ]
        normalized = validate_and_normalize_plan(plan)
        sets = normalized["sessions"][0]["exercises"][0]["sets"]
        self.assertEqual(sets[0]["reps"], 600)
        self.assertEqual(sets[1]["reps_max"], 600)
        self.assertNotIn("reps_unit", normalized["sessions"][0]["exercises"][0])

        for key, value in (("reps", 601), ("reps_max", 601)):
            invalid = strength_plan()
            invalid_set = invalid["sessions"][0]["exercises"][0]["sets"][0]
            invalid_set["reps"] = 30
            invalid_set[key] = value
            with self.subTest(key=key, value=value):
                self.assertInvalid(invalid)

    def test_reps_unit_is_not_part_of_a_proposal(self) -> None:
        # The measure belongs to the app's exercise, not to the proposal contract.
        for target in ("exercise", "set"):
            plan = strength_plan()
            exercise = plan["sessions"][0]["exercises"][0]
            (exercise if target == "exercise" else exercise["sets"][0])["reps_unit"] = "seconds"
            with self.subTest(target=target):
                self.assertInvalid(plan)

    def test_laterality_accepted_and_sets_bilateral(self) -> None:
        for laterality, bilateral in (
            ("both", False),
            ("two_dumbbells", True),
            ("single", True),
        ):
            plan = strength_plan()
            plan["sessions"][0]["exercises"][0]["laterality"] = laterality

            exercise = validate_and_normalize_plan(plan)["sessions"][0]["exercises"][0]

            self.assertEqual(exercise["laterality"], laterality)
            self.assertIs(exercise["bilateral"], bilateral)

        # Matching explicit bilateral is fine; without laterality nothing is invented.
        plan = strength_plan()
        plan["sessions"][0]["exercises"][0].update(
            {"laterality": "single", "bilateral": True}
        )
        exercise = validate_and_normalize_plan(plan)["sessions"][0]["exercises"][0]
        self.assertEqual(exercise["laterality"], "single")
        legacy = validate_and_normalize_plan(strength_plan())["sessions"][0]["exercises"][0]
        self.assertNotIn("laterality", legacy)

    def test_laterality_unknown_value_rejected(self) -> None:
        for value in ("left", "", "SINGLE", None, True, 1, ["single"]):
            plan = strength_plan()
            plan["sessions"][0]["exercises"][0]["laterality"] = value
            with self.subTest(value=value):
                self.assertInvalid(plan)

    def test_laterality_contradicting_bilateral_rejected(self) -> None:
        for laterality, bilateral in (
            ("single", False),
            ("two_dumbbells", False),
            ("both", True),
        ):
            plan = strength_plan()
            plan["sessions"][0]["exercises"][0].update(
                {"laterality": laterality, "bilateral": bilateral}
            )
            with self.subTest(laterality=laterality, bilateral=bilateral):
                self.assertInvalid(plan)

    def test_exercise_key_accepted_for_catalog_form(self) -> None:
        for key in ("bench_press", "a", "row_1arm", "a" * 64):
            plan = strength_plan()
            plan["sessions"][0]["exercises"][0]["exercise_key"] = key
            with self.subTest(key=key):
                exercise = validate_and_normalize_plan(plan)["sessions"][0]["exercises"][0]
                self.assertEqual(exercise["exercise_key"], key)
                self.assertEqual(exercise["name"], "Bench Press")

        legacy = validate_and_normalize_plan(strength_plan())["sessions"][0]["exercises"][0]
        self.assertNotIn("exercise_key", legacy)

    def test_exercise_key_accepted_for_custom_form(self) -> None:
        for key in (f"custom:{EXERCISE_ID}", f"custom:{EXERCISE_ID.upper()}"):
            plan = strength_plan()
            plan["sessions"][0]["exercises"][0]["exercise_key"] = key
            with self.subTest(key=key):
                exercise = validate_and_normalize_plan(plan)["sessions"][0]["exercises"][0]
                # Kept as sent: the app owns the identifier, the server checks the form only.
                self.assertEqual(exercise["exercise_key"], key)

    def test_exercise_key_rejected_when_malformed(self) -> None:
        for value in (
            "",
            "Bench Press",
            "a" * 65,
            7,
            True,
            None,
            "custom:xyz",
            "custom:",
            f"custom:{EXERCISE_ID} ",
            f"Custom:{EXERCISE_ID}",
            EXERCISE_ID,
            "1rm_test",
            "_bench",
            "bench-press",
            "bench_press\n",
            "bänkdrücken",
            ["bench_press"],
        ):
            plan = strength_plan()
            plan["sessions"][0]["exercises"][0]["exercise_key"] = value
            with self.subTest(value=value):
                self.assertInvalid(plan)

    def test_exercise_id_keeps_its_meaning(self) -> None:
        # exercise_id is the plan row (a UUID, canonicalised); exercise_key names the exercise.
        plan = strength_plan()
        plan["sessions"][0]["exercises"][0].update(
            {"exercise_id": EXERCISE_ID.upper(), "exercise_key": "bench_press"}
        )
        exercise = validate_and_normalize_plan(plan)["sessions"][0]["exercises"][0]
        self.assertEqual(exercise["exercise_id"], EXERCISE_ID)
        self.assertEqual(exercise["exercise_key"], "bench_press")

        # Two rows may name the same catalogue exercise; row ids stay unique.
        plan = strength_plan()
        first = plan["sessions"][0]["exercises"][0]
        first["exercise_key"] = "bench_press"
        plan["sessions"][0]["exercises"].append(copy.deepcopy(first))
        exercises = validate_and_normalize_plan(plan)["sessions"][0]["exercises"]
        self.assertEqual([e["exercise_key"] for e in exercises], ["bench_press"] * 2)

        # A catalogue key is never accepted in place of the row id.
        plan = strength_plan()
        plan["sessions"][0]["exercises"][0]["exercise_id"] = "bench_press"
        self.assertInvalid(plan)

    def test_exercise_key_in_the_coach_tool_model(self) -> None:
        from models import PlanExercise
        from pydantic import ValidationError

        base = {"name": "Bench Press", "sets": [{"weight_kg": 60, "reps": 8}]}
        for key in ("bench_press", f"custom:{EXERCISE_ID}"):
            dumped = PlanExercise(**base, exercise_key=key).model_dump(exclude_none=True)
            self.assertEqual(dumped["exercise_key"], key)
        self.assertNotIn("exercise_key", PlanExercise(**base).model_dump(exclude_none=True))
        for bad in ("", "Bench Press", "a" * 65, 7, True, "custom:xyz", "bench_press\n"):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                PlanExercise(**base, exercise_key=bad)

    @staticmethod
    def grouped_plan(*groups: object) -> dict[str, object]:
        """One strength session with one exercise per entry; `None` leaves the field out."""
        plan = strength_plan()
        exercises = []
        for index, group in enumerate(groups):
            exercise: dict[str, object] = {
                "name": f"Exercise {index}",
                "rest_seconds": 60 + index,
                "sets": [{"weight_kg": 20, "reps": 10}],
            }
            if group is not None:
                exercise["superset_group"] = group
            exercises.append(exercise)
        plan["sessions"][0]["exercises"] = exercises
        return plan

    def normalized_groups(self, plan: dict[str, object]) -> list[object]:
        exercises = validate_and_normalize_plan(plan)["sessions"][0]["exercises"]
        return [exercise.get("superset_group") for exercise in exercises]

    def test_superset_group_accepted_for_two_adjacent_exercises(self) -> None:
        for groups in ((1, 1), (None, 64, 64), (2, 2, None, 1, 1), (1, 1, 2, 2)):
            with self.subTest(groups=groups):
                plan = self.grouped_plan(*groups)
                self.assertEqual(self.normalized_groups(plan), list(groups))

        # Different rests inside a group are fine; the app takes the first member's.
        exercises = validate_and_normalize_plan(self.grouped_plan(1, 1))["sessions"][0]["exercises"]
        self.assertEqual([e["rest_seconds"] for e in exercises], [60, 61])
        self.assertTrue(all(type(e["superset_group"]) is int for e in exercises))

        # Without the field nothing is invented.
        legacy = validate_and_normalize_plan(strength_plan())["sessions"][0]["exercises"][0]
        self.assertNotIn("superset_group", legacy)

    def test_superset_group_accepted_for_circuit_of_three(self) -> None:
        self.assertEqual(self.normalized_groups(self.grouped_plan(3, 3, 3)), [3, 3, 3])
        self.assertEqual(
            self.normalized_groups(self.grouped_plan(None, 5, 5, 5, 5, None)),
            [None, 5, 5, 5, 5, None],
        )

    def test_superset_group_is_counted_per_session(self) -> None:
        # The same number in two sessions marks two separate supersets.
        plan = self.grouped_plan(1, 1)
        second = copy.deepcopy(plan["sessions"][0])
        second["session_id"] = str(uuid.uuid4())
        second["name"] = "Pull"
        plan["sessions"].append(second)
        normalized = validate_and_normalize_plan(plan)
        for session in normalized["sessions"]:
            self.assertEqual([e["superset_group"] for e in session["exercises"]], [1, 1])

        # One member in each of two sessions is one member twice, not a pair.
        plan = self.grouped_plan(1)
        second = copy.deepcopy(plan["sessions"][0])
        second["session_id"] = str(uuid.uuid4())
        plan["sessions"].append(second)
        self.assertInvalid(plan)

    def test_superset_group_rejected_for_single_member(self) -> None:
        for groups in ((1,), (1, None), (None, 7, None), (1, 1, 2), (1, 2)):
            with self.subTest(groups=groups):
                self.assertInvalid(self.grouped_plan(*groups))
        with self.assertRaisesRegex(
            InvalidPlanProposal,
            "superset_group must mark at least two adjacent exercises",
        ):
            validate_and_normalize_plan(self.grouped_plan(1, None))

    def test_superset_group_rejected_when_members_not_adjacent(self) -> None:
        for groups in ((1, None, 1), (1, 2, 1, 2), (1, 1, None, 1), (1, 1, 2, 2, 1, 1)):
            with self.subTest(groups=groups):
                self.assertInvalid(self.grouped_plan(*groups))
        with self.assertRaisesRegex(
            InvalidPlanProposal,
            "superset_group must mark at least two adjacent exercises",
        ):
            validate_and_normalize_plan(self.grouped_plan(1, None, 1))

    def test_superset_group_rejected_out_of_range(self) -> None:
        for value in (0, 65, -1, True, False, 1.0, 1.5, "1", None, [1], math.nan):
            plan = self.grouped_plan(1, 1)
            for exercise in plan["sessions"][0]["exercises"]:
                exercise["superset_group"] = value
            with self.subTest(value=value):
                self.assertInvalid(plan)
        self.assertEqual(self.normalized_groups(self.grouped_plan(1, 1)), [1, 1])
        self.assertEqual(self.normalized_groups(self.grouped_plan(64, 64)), [64, 64])

    def test_superset_group_in_the_coach_tool_model(self) -> None:
        from models import PlanExercise
        from pydantic import ValidationError

        base = {"name": "Bench Press", "sets": [{"weight_kg": 60, "reps": 8}]}
        for group in (1, 64):
            dumped = PlanExercise(**base, superset_group=group).model_dump(exclude_none=True)
            self.assertEqual(dumped["superset_group"], group)
        self.assertNotIn("superset_group", PlanExercise(**base).model_dump(exclude_none=True))
        for bad in (0, 65, True, 1.0, "1"):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                PlanExercise(**base, superset_group=bad)

    def test_explicit_null_advanced_fields_are_not_treated_as_omission(self) -> None:
        mutations: list[dict[str, object]] = []
        for key in (
            "exercise_id",
            "rest_seconds",
            "warmup_sets",
            "warmup_weight_kg",
            "bilateral",
        ):
            plan = strength_plan()
            plan["sessions"][0]["exercises"][0][key] = None
            mutations.append(plan)
        null_reps_max = strength_plan()
        null_reps_max["sessions"][0]["exercises"][0]["sets"][0][
            "reps_max"
        ] = None
        mutations.append(null_reps_max)

        for plan in mutations:
            with self.subTest(plan=plan):
                self.assertInvalid(plan)

    def test_unknown_advanced_fields_fail_instead_of_being_discarded(self) -> None:
        unknown_exercise = strength_plan()
        unknown_exercise["sessions"][0]["exercises"][0][
            "tempo_seconds"
        ] = 3
        unknown_set = strength_plan()
        unknown_set["sessions"][0]["exercises"][0]["sets"][0]["rir"] = 2
        camel_case_alias = strength_plan()
        camel_case_alias["sessions"][0]["exercises"][0][
            "restSeconds"
        ] = 120

        for plan in (unknown_exercise, unknown_set, camel_case_alias):
            self.assertInvalid(plan)

    def test_advanced_field_bounds_match_the_swift_proposal_contract(self) -> None:
        plan = strength_plan()
        exercise = plan["sessions"][0]["exercises"][0]
        exercise.update(
            {
                "rest_seconds": MAXIMUM_REST_SECONDS,
                "warmup_sets": MAXIMUM_WARMUP_SETS,
                "warmup_weight_kg": MAXIMUM_WARMUP_WEIGHT_KG,
                "bilateral": True,
            }
        )
        exercise["sets"][0]["reps"] = MAXIMUM_SET_TARGET - 1
        exercise["sets"][0]["reps_max"] = MAXIMUM_SET_TARGET
        normalized = validate_and_normalize_plan(plan)
        self.assertEqual(
            normalized["sessions"][0]["exercises"][0]["sets"][0][
                "reps_max"
            ],
            MAXIMUM_SET_TARGET,
        )

        invalid_values = (
            ("rest_seconds", MAXIMUM_REST_SECONDS + 1),
            ("rest_seconds", -1),
            ("warmup_sets", MAXIMUM_WARMUP_SETS + 1),
            ("warmup_sets", 1.5),
            ("warmup_weight_kg", MAXIMUM_WARMUP_WEIGHT_KG + 0.01),
            ("warmup_weight_kg", math.inf),
            ("bilateral", 1),
        )
        for key, value in invalid_values:
            invalid = strength_plan()
            invalid["sessions"][0]["exercises"][0][key] = value
            with self.subTest(key=key, value=value):
                self.assertInvalid(invalid)

        for value in (8, 7, MAXIMUM_SET_TARGET + 1, 8.5, None):
            invalid = strength_plan()
            invalid["sessions"][0]["exercises"][0]["sets"][0][
                "reps_max"
            ] = value
            with self.subTest(reps_max=value):
                self.assertInvalid(invalid)

    def test_cardio_accepts_no_exercises_and_omits_null_target(self) -> None:
        plan = cardio_plan()
        plan["sessions"][0]["cardio_target"] = None

        normalized = validate_and_normalize_plan(plan)

        self.assertEqual(normalized["sessions"][0]["exercises"], [])
        self.assertNotIn("cardio_target", normalized["sessions"][0])

        explicit_free = cardio_plan()
        explicit_free["sessions"][0]["cardio_target"] = {}
        self.assertEqual(
            validate_and_normalize_plan(explicit_free)["sessions"][0][
                "cardio_target"
            ],
            {},
        )

        hidden_strength = cardio_plan()
        hidden_strength["sessions"][0]["exercises"] = [
            {
                "name": "Hidden exercise",
                "sets": [{"weight_kg": 20, "reps": 10}],
            }
        ]
        self.assertInvalid(hidden_strength)

    def test_exercise_note_presence_is_lossless_and_null_is_rejected(self) -> None:
        omitted = strength_plan()
        del omitted["sessions"][0]["exercises"][0]["note"]
        normalized_omitted = validate_and_normalize_plan(omitted)
        self.assertNotIn(
            "note",
            normalized_omitted["sessions"][0]["exercises"][0],
        )

        explicit_empty = strength_plan()
        explicit_empty["sessions"][0]["exercises"][0]["note"] = ""
        normalized_empty = validate_and_normalize_plan(explicit_empty)
        self.assertEqual(
            normalized_empty["sessions"][0]["exercises"][0]["note"],
            "",
        )

        invalid = strength_plan()
        invalid["sessions"][0]["exercises"][0]["note"] = None
        self.assertInvalid(invalid)

    def test_cardio_target_keeps_only_finite_bounded_values(self) -> None:
        normalized = validate_and_normalize_plan(cardio_plan())
        self.assertEqual(
            normalized["sessions"][0]["cardio_target"],
            {"duration_min": 30, "distance_km": 5.0},
        )

    def test_exact_upper_and_numeric_boundaries_are_accepted(self) -> None:
        plan = strength_plan()
        plan["name"] = "n" * 128
        plan["rationale"] = "r" * 2_048
        declare_update(plan, replacement_name="p" * 128)
        session = plan["sessions"][0]
        session["name"] = "s" * 128
        exercise = session["exercises"][0]
        exercise["name"] = "e" * 128
        exercise["note"] = "x" * 512
        exercise["sets"] = [
            {"weight_kg": 0, "reps": 1},
            {"weight_kg": 1_000, "reps": 100},
        ]

        normalized = validate_and_normalize_plan(plan)

        self.assertEqual(len(normalized["name"].encode("utf-8")), 128)
        self.assertEqual(
            normalized["sessions"][0]["exercises"][0]["sets"][-1],
            {"weight_kg": 1_000.0, "reps": 100},
        )

        cardio = cardio_plan()
        cardio["sessions"][0]["cardio_target"] = {
            "duration_min": 1_440,
            "distance_km": 1_000,
        }
        self.assertEqual(
            validate_and_normalize_plan(cardio)["sessions"][0]["cardio_target"],
            {"duration_min": 1_440, "distance_km": 1_000.0},
        )

    def test_utf8_text_bounds_match_swift_byte_limits(self) -> None:
        mutations = []

        blank_plan = strength_plan()
        blank_plan["name"] = " \n\t"
        mutations.append(blank_plan)

        invalid_utf8 = strength_plan()
        invalid_utf8["name"] = "\ud800"
        mutations.append(invalid_utf8)

        plan_name_bytes = strength_plan()
        plan_name_bytes["name"] = "é" * 65
        mutations.append(plan_name_bytes)

        rationale_bytes = strength_plan()
        rationale_bytes["rationale"] = "é" * 1_025
        mutations.append(rationale_bytes)

        blank_replacement = strength_plan()
        blank_replacement["replaces_plan"] = "  "
        mutations.append(blank_replacement)

        replacement_bytes = strength_plan()
        replacement_bytes["replaces_plan"] = "é" * 65
        mutations.append(replacement_bytes)

        session_name_bytes = strength_plan()
        session_name_bytes["sessions"][0]["name"] = "é" * 65
        mutations.append(session_name_bytes)

        exercise_name_bytes = strength_plan()
        exercise_name_bytes["sessions"][0]["exercises"][0]["name"] = "é" * 65
        mutations.append(exercise_name_bytes)

        note_bytes = strength_plan()
        note_bytes["sessions"][0]["exercises"][0]["note"] = "é" * 257
        mutations.append(note_bytes)

        for plan in mutations:
            with self.subTest(name=plan.get("name")):
                self.assertInvalid(plan)

    def test_required_text_uses_foundation_whitespace_scalar_set(self) -> None:
        foundation_whitespace = (
            *range(0x0009, 0x000E),
            0x0020,
            0x0085,
            0x00A0,
            0x1680,
            *range(0x2000, 0x200C),
            0x2028,
            0x2029,
            0x202F,
            0x205F,
            0x3000,
        )
        for code_point in foundation_whitespace:
            plan = strength_plan()
            plan["name"] = chr(code_point)
            with self.subTest(code_point=f"U+{code_point:04X}"):
                self.assertInvalid(plan)

        for field_path in (
            ("name",),
            ("replaces_plan",),
            ("sessions", 0, "name"),
            ("sessions", 0, "exercises", 0, "name"),
        ):
            plan = strength_plan()
            target = plan
            for component in field_path[:-1]:
                target = target[component]
            target[field_path[-1]] = "\u200b"
            with self.subTest(field_path=field_path):
                self.assertInvalid(plan)

        for foundation_nonwhitespace in ("\ufeff", "\u001c"):
            plan = strength_plan()
            plan["name"] = foundation_nonwhitespace
            normalized = validate_and_normalize_plan(plan)
            self.assertEqual(normalized["name"], foundation_nonwhitespace)

    def test_collection_counts_match_swift_limits(self) -> None:
        empty_sessions = strength_plan()
        empty_sessions["sessions"] = []

        too_many_sessions = strength_plan()
        too_many_sessions["sessions"] = [
            copy.deepcopy(strength_plan()["sessions"][0]) for _ in range(15)
        ]
        for index, session in enumerate(too_many_sessions["sessions"]):
            session["session_id"] = str(uuid.uuid4())

        empty_strength = strength_plan()
        empty_strength["sessions"][0]["exercises"] = []

        too_many_exercises = strength_plan()
        exercise = strength_plan()["sessions"][0]["exercises"][0]
        too_many_exercises["sessions"][0]["exercises"] = [
            copy.deepcopy(exercise) for _ in range(33)
        ]

        empty_sets = strength_plan()
        empty_sets["sessions"][0]["exercises"][0]["sets"] = []

        too_many_sets = strength_plan()
        too_many_sets["sessions"][0]["exercises"][0]["sets"] = [
            {"weight_kg": 1, "reps": 1} for _ in range(21)
        ]

        for plan in (
            empty_sessions,
            too_many_sessions,
            empty_strength,
            too_many_exercises,
            empty_sets,
            too_many_sets,
        ):
            with self.subTest(plan=plan):
                self.assertInvalid(plan)

    def test_four_maximum_plans_fit_swift_response_byte_limit(self) -> None:
        plan = {
            "schema_version": "1.0",
            "name": "n" * 128,
            "rationale": "r" * 2_048,
            "replaces_plan": "p" * 128,
            "replaces_plan_id": str(uuid.uuid4()),
            "base_plan_fingerprint": PLAN_FINGERPRINT,
            "removed_session_ids": [],
            "removed_exercise_ids": [],
            "sessions": [],
        }
        for _ in range(14):
            plan["sessions"].append(
                {
                    "session_id": str(uuid.uuid4()),
                    "name": "s" * 128,
                    "kind": "strength",
                    "exercises": [
                        {
                            "exercise_id": str(uuid.uuid4()),
                            "name": "e" * 128,
                            "note": "x" * 512,
                            "rest_seconds": MAXIMUM_REST_SECONDS,
                            "warmup_sets": MAXIMUM_WARMUP_SETS,
                            "warmup_weight_kg": MAXIMUM_WARMUP_WEIGHT_KG,
                            "bilateral": True,
                            "sets": [
                                {
                                    "weight_kg": 1_000,
                                    "reps": MAXIMUM_SET_TARGET - 1,
                                    "reps_max": MAXIMUM_SET_TARGET,
                                }
                                for _ in range(20)
                            ],
                        }
                        for _ in range(32)
                    ],
                }
            )
        normalized = validate_and_normalize_plan(plan)
        plans = []
        for _ in range(4):
            output = copy.deepcopy(normalized)
            output["plan_id"] = str(uuid.uuid4())
            output["origin"] = {
                "version": 1,
                "conversation_id": str(uuid.uuid4()),
            }
            plans.append(output)

        encoded = json.dumps(
            {"plans": plans},
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")

        self.assertLessEqual(len(encoded), MAXIMUM_PENDING_RESPONSE_BYTES)

    def test_set_numbers_must_be_finite_exact_and_in_range(self) -> None:
        invalid_weights = [math.nan, math.inf, -0.01, 1_000.01, True, "60"]
        invalid_repetitions = [False, 0, MAXIMUM_SET_TARGET + 1, 1.5, math.inf, "8"]

        for value in invalid_weights:
            plan = strength_plan()
            plan["sessions"][0]["exercises"][0]["sets"][0]["weight_kg"] = value
            with self.subTest(weight=value):
                self.assertInvalid(plan)
        for value in invalid_repetitions:
            plan = strength_plan()
            plan["sessions"][0]["exercises"][0]["sets"][0]["reps"] = value
            with self.subTest(reps=value):
                self.assertInvalid(plan)

    def test_session_ids_must_be_valid_and_unique_after_normalization(self) -> None:
        invalid = strength_plan()
        invalid["sessions"][0]["session_id"] = "not-a-uuid"
        self.assertInvalid(invalid)

        duplicate = strength_plan()
        second = copy.deepcopy(duplicate["sessions"][0])
        second["name"] = "Pull"
        second["session_id"] = SESSION_ID.upper()
        duplicate["sessions"].append(second)
        self.assertInvalid(duplicate)

    def test_exercise_ids_must_be_valid_and_unique_across_sessions(self) -> None:
        invalid = strength_plan()
        invalid["sessions"][0]["exercises"][0]["exercise_id"] = "not-a-uuid"
        self.assertInvalid(invalid)

        duplicate = strength_plan()
        duplicate["sessions"][0]["exercises"][0]["exercise_id"] = EXERCISE_ID
        second = copy.deepcopy(duplicate["sessions"][0])
        second["session_id"] = str(uuid.uuid4())
        second["name"] = "Pull"
        second["exercises"][0]["exercise_id"] = EXERCISE_ID.upper()
        duplicate["sessions"].append(second)
        self.assertInvalid(duplicate)

    def test_cardio_rules_match_swift_parser(self) -> None:
        invalid_kind = cardio_plan()
        invalid_kind["sessions"][0]["kind"] = "mobility"

        strength_target = strength_plan()
        strength_target["sessions"][0]["cardio_target"] = {"duration_min": 30}

        malformed_target = cardio_plan()
        malformed_target["sessions"][0]["cardio_target"] = []

        for plan in (invalid_kind, strength_target, malformed_target):
            self.assertInvalid(plan)

        for duration in (9, 1_441, 10.5, True, math.inf):
            plan = cardio_plan()
            plan["sessions"][0]["cardio_target"] = {"duration_min": duration}
            with self.subTest(duration=duration):
                self.assertInvalid(plan)

        for distance in (0, -1, 1_000.01, True, math.nan, math.inf):
            plan = cardio_plan()
            plan["sessions"][0]["cardio_target"] = {"distance_km": distance}
            with self.subTest(distance=distance):
                self.assertInvalid(plan)


class StorePlanContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "kore.db"
        self.store = KoreStore(
            self.db_path,
            instance_id="main-test",
            principal="private-main",
        )
        self.store.init()

    @staticmethod
    def origin(nonce: str | None = None) -> VerifiedOrigin:
        return VerifiedOrigin(
            version=1,
            conversation_id=CONVERSATION_ID,
            principal="private-main",
            nonce=nonce or secrets.token_urlsafe(24),
            issued_at=1_800_000_000,
            expires_at=1_800_000_180,
        )

    def test_v2_measure_bounds_and_invalid_stored_row_isolation(self):
        from dataclasses import replace
        def v2():
            return replace(self.origin(), version=2, client_message_id=str(uuid.uuid4()))

        plan = strength_plan()
        row = plan["sessions"][0]["exercises"][0]
        proof = v2()
        for key, low, high in (("bench_press", 101, None), ("bench_press", 10, 101),
                               ("unknown", 101, None), ("plank", 4, None),
                               ("plank", 5, 601), ("plank", 600, 600)):
            row.update(exercise_key=key, sets=[dict(weight_kg=0, reps=low)])
            if high is not None:
                row["sets"][0]["reps_max"] = high
            with self.subTest(key=key, low=low, high=high), self.assertRaises(InvalidPlanProposal):
                self.store.add_plan(plan, proof)
        row.update(exercise_key="bench_press", sets=[dict(weight_kg=0, reps=1, reps_max=100)])
        valid = self.store.add_plan(plan, proof)
        row.update(exercise_key="plank", name="Plank", sets=[dict(weight_kg=0, reps=5, reps_max=600)])
        timed = self.store.add_plan(plan, v2())
        self.assertEqual(len(self.store.pending_plans("private-main", version=2)), 2)
        with sqlite3.connect(self.db_path) as db:
            data = json.loads(db.execute("SELECT data FROM plan WHERE id=?", (timed,)).fetchone()[0])
            invalid = data["sessions"][0]["exercises"][0]
            invalid.update(exercise_key="bench_press", sets=[dict(weight_kg=0, reps=101)])
            db.execute("UPDATE plan SET data=? WHERE id=?", (json.dumps(data), timed))
        self.assertEqual([p["plan_id"] for p in self.store.pending_plans("private-main", version=2)],
                         [valid])

    def test_pending_budget_is_scoped_to_the_origin_version(self):
        from dataclasses import replace
        from store import PendingPlanLimitError
        def origin(version):
            return replace(self.origin(), version=version,
                           client_message_id=str(uuid.uuid4()) if version == 2 else None)
        for version in (2, 1):
            for _ in range(4):
                self.store.add_plan(strength_plan(), origin(version))
            with self.assertRaises(PendingPlanLimitError):
                self.store.add_plan(strength_plan(), origin(version))
            self.assertEqual(len(self.store.pending_plans("private-main", version=version)), 4)

    def test_v2_releases_only_one_old_slot_under_pressure_without_ack_or_content_change(self):
        from dataclasses import replace
        from unittest.mock import patch
        from store import _store_from_environment, PendingPlanLimitError, OriginReplayError

        owner = "private-main"
        enabled = _store_from_environment({
            "KORE_DB_PATH": str(self.db_path), "KORE_INSTANCE_ID": "main-test",
            "KORE_PLAN_ORIGIN_PRINCIPAL": owner, "KORE_PLAN_ORIGIN_V2": "1",
        })
        def v2():
            return replace(self.origin(), version=2, client_message_id=str(uuid.uuid4()))

        def stored(pid):
            with sqlite3.connect(self.db_path) as db:
                return db.execute("SELECT data, status, acked_at FROM plan WHERE id=?", (pid,)).fetchone()

        initial = 1800000000
        first = v2()
        with patch("store.time.time", return_value=initial):
            legacy = [enabled.add_plan(strength_plan(), self.origin()) for _ in range(4)]
            oldest = enabled.add_plan(strength_plan(), first)
        before = stored(oldest)
        with patch("store.time.time", return_value=initial + 1):
            rest = [enabled.add_plan(strength_plan(), v2()) for _ in range(3)]
        expires = initial + 7 * 86400
        with patch("store.time.time", return_value=expires - 1), self.assertRaises(PendingPlanLimitError):
            enabled.add_plan(strength_plan(), v2())
        with patch("store.time.time", return_value=expires):
            with self.assertRaises(PendingPlanLimitError):
                self.store.add_plan(strength_plan(), v2())
            with self.assertRaises(PendingPlanLimitError):
                enabled.add_plan(strength_plan(), self.origin())
            self.assertEqual(len(enabled.pending_plans(owner, version=2)), 4)
            self.assertEqual(stored(oldest), before)
            # A failed insert must not cost an existing proposal its slot.
            with patch("store.uuid.uuid4", return_value=uuid.UUID(oldest)), self.assertRaises(
                    sqlite3.IntegrityError):
                enabled.add_plan(strength_plan(), v2())
            self.assertEqual(stored(oldest), before)
            fresh = enabled.add_plan(strength_plan(), v2())
            self.assertEqual(stored(oldest), (before[0], "expired", None))
            self.assertEqual({row["plan_id"] for row in enabled.pending_plans(owner, version=2)},
                             {*rest, fresh})
            self.assertEqual({row["plan_id"] for row in enabled.pending_plans(owner)}, set(legacy))
            with self.assertRaises(PendingPlanLimitError):
                enabled.add_plan(strength_plan(), v2())
            with self.assertRaises(OriginReplayError):
                enabled.add_plan(strength_plan(), replace(first, nonce=self.origin().nonce))
            self.assertTrue(self.store.ack_plan(oldest, True, owner))
            self.assertTrue(enabled.ack_plan(oldest, True, owner))
            self.assertFalse(enabled.ack_plan(oldest, False, owner))
            self.assertEqual(stored(oldest), (before[0], "accepted", expires))
        with patch("store.time.time", return_value=expires + 1):
            enabled.add_plan(strength_plan(), v2())
            self.assertEqual(sum(stored(pid)[1] == "expired" for pid in rest), 1)

    def test_v2_origin_per_request(self):
        from origin_ticket import issue_origin_ticket, verify_origin_ticket, OriginTicketPolicy
        from store import OriginReplayError
        secret = secrets.token_bytes(48)
        policy = OriginTicketPolicy("private-main")
        def signed(message, update=True):
            ticket = issue_origin_ticket(secret=secret, principal=policy.principal,
                                         conversation_id=CONVERSATION_ID, client_message_id=message,
                                         template_target=dict(plan_id=plan["replaces_plan_id"],
                                                              base_plan_fingerprint=plan["base_plan_fingerprint"])
                                         if update else None,
                                         issued_at=100, expires_at=200, nonce=secrets.token_urlsafe(24))
            return verify_origin_ticket(ticket, policy=policy, secret=secret, now=150)

        plan = json.loads((SERVER_ROOT.parent / "contract/synthetic-plan.json").read_text())
        a, b = str(uuid.uuid4()), str(uuid.uuid4())
        with self.assertRaises(ValueError):
            signed("AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA")
        with self.assertRaises(ValueError):
            self.store.add_plan(dict(plan, client_message_id=a), signed(b))
        with self.assertRaises(ValueError):
            self.store.add_plan(plan, signed(b, update=False))
        proof = signed(b)
        for wrong in (strength_plan(), dict(plan, replaces_plan_id=str(uuid.uuid4())),
                      dict(plan, base_plan_fingerprint="sha256:" + "b"*64)):
            with self.assertRaises(ValueError):
                self.store.add_plan(wrong, proof)
        ids = [self.store.add_plan(plan, proof), self.store.add_plan(plan, signed(a))]
        self.store.add_plan(plan, self.origin())
        store = KoreStore(self.db_path, instance_id="main-test", principal=policy.principal)
        store.init()
        pending = store.pending_plans(policy.principal, version=2)
        self.assertEqual({p["plan_id"]: p["origin"] for p in pending}, {
            pid: {"version": 2, "conversation_id": CONVERSATION_ID, "client_message_id": mid}
            for pid, mid in zip(ids, (b, a))})
        self.assertEqual([p["origin"]["version"] for p in store.pending_plans(policy.principal)], [1])
        self.assertTrue(store.ack_plan(ids[0], True, policy.principal))
        with self.assertRaises(OriginReplayError):
            store.add_plan(plan, signed(b))
        self.assertEqual([p["plan_id"] for p in store.pending_plans(policy.principal, version=2)], ids[1:])

    def test_invalid_plans_never_consume_nonce_or_enter_pending(self) -> None:
        overlimit = strength_plan()
        overlimit["name"] = "é" * 65
        nonfinite = strength_plan()
        nonfinite["sessions"][0]["exercises"][0]["sets"][0][
            "weight_kg"
        ] = math.nan
        blank = strength_plan()
        blank["sessions"][0]["name"] = "  "
        duplicate = strength_plan()
        second = copy.deepcopy(duplicate["sessions"][0])
        second["name"] = "Pull"
        second["session_id"] = SESSION_ID.upper()
        duplicate["sessions"].append(second)
        invalid_cardio = cardio_plan()
        invalid_cardio["sessions"][0]["cardio_target"] = {"duration_min": 9}

        retry_origin = self.origin(nonce="abcdefghijklmnopqrstuvwxyz123456")
        cases = [
            (overlimit, retry_origin),
            (nonfinite, self.origin()),
            (blank, self.origin()),
            (duplicate, self.origin()),
            (invalid_cardio, self.origin()),
        ]
        for invalid, origin in cases:
            with self.subTest(plan=invalid), self.assertRaises(InvalidPlanProposal):
                self.store.add_plan(invalid, origin)

        self.assertEqual(self.store.pending_plans("private-main"), [])
        self.store.add_plan(strength_plan(), retry_origin)
        self.assertEqual(len(self.store.pending_plans("private-main")), 1)

    def test_corrupt_origin_bound_row_is_hidden_instead_of_poisoning_batch(self) -> None:
        invalid = strength_plan()
        invalid["name"] = " "
        invalid["plan_id"] = str(uuid.uuid4())
        invalid["origin"] = {
            "version": 1,
            "conversation_id": CONVERSATION_ID,
        }
        with sqlite3.connect(self.db_path) as db:
            db.execute(
                "INSERT INTO plan("
                "id, data, status, created_at, acked_at, "
                "origin_principal, conversation_id) "
                "VALUES (?, ?, 'pending', ?, NULL, ?, ?)",
                (
                    invalid["plan_id"],
                    json.dumps(invalid),
                    1.0,
                    "private-main",
                    CONVERSATION_ID,
                ),
            )

        self.assertEqual(self.store.pending_plans("private-main"), [])

    def test_pending_read_never_exceeds_swift_reply_limit(self) -> None:
        with sqlite3.connect(self.db_path) as db:
            for index in range(5):
                plan = strength_plan()
                plan_id = str(uuid.uuid4())
                plan["plan_id"] = plan_id
                plan["origin"] = {
                    "version": 1,
                    "conversation_id": CONVERSATION_ID,
                }
                db.execute(
                    "INSERT INTO plan("
                    "id, data, status, created_at, acked_at, "
                    "origin_principal, conversation_id) "
                    "VALUES (?, ?, 'pending', ?, NULL, ?, ?)",
                    (
                        plan_id,
                        json.dumps(plan),
                        float(index),
                        "private-main",
                        CONVERSATION_ID,
                    ),
                )

        self.assertEqual(len(self.store.pending_plans("private-main")), 4)

    def test_stored_cardio_json_never_contains_null_target(self) -> None:
        plan = cardio_plan()
        plan["sessions"][0]["cardio_target"] = None
        plan_id = self.store.add_plan(plan, self.origin())

        with sqlite3.connect(self.db_path) as db:
            raw = db.execute(
                "SELECT data FROM plan WHERE id = ?", (plan_id,)
            ).fetchone()[0]
        stored = json.loads(raw)
        self.assertNotIn("cardio_target", stored["sessions"][0])
        self.assertNotIn(
            "cardio_target", self.store.pending_plans("private-main")[0]["sessions"][0]
        )


if __name__ == "__main__":
    unittest.main()

import copy
import unittest
from unittest.mock import patch

import bridge


class CoachDetailsTests(unittest.TestCase):
    def setUp(self):
        flags = patch.dict("os.environ", KORE_COACH_ISOLATED_V1="1", KORE_COACH_DETAILS_V1="1")
        flags.start()
        self.addCleanup(flags.stop)
        self.samples = {
            "goals": dict(today="2026-01-03", asOf="2026-01-03T02:03:04Z",
                          targetSteps=8000, targetStandHours=10, targetKcal=400,
                          configuredWeeklyMinutes=150, intakeKcal=1220.5),
            "week": dict(today="2026-01-03", minutes=90, goal=120, remainingMinutes=30,
                         weekPaused=False, pauseIsActive=False),
            "vital": dict(key="bloodPressure", source="bloodPressurePair", unit="mmHg",
                          measuredAt="2026-01-02T03:04:05Z", value=101, diastolic=71),
            "performance": dict(exerciseID="row", laterality="both",
                                interval=dict(start="2026-01-02T00:00:00Z", duration=3600),
                                sessions=[dict(date="2026-01-02T00:05:00Z", totalSeconds=400,
                                               warmup=dict(kind="bike", seconds=90),
                                               sets=[dict(weightKg=0, reps=8, rpe=7, rir=3)])]),
        }

    def request(self, topic, **extra):
        return dict(message="test", health_context_allowed=True,
                    consent_scope_version=bridge.CONSENT_SCOPE_VERSION,
                    conversation_id="00000000-0000-4000-8000-000000000002",
                    client_message_id="00000000-0000-4000-8000-000000000001",
                    coach_isolated_v1=True,
                    coach_details_v1=dict(version=1, topic=topic, data=copy.deepcopy(self.samples[topic])),
                    **extra)

    def test_apple_night_hrv_is_distinct_and_key_bound(self):
        request = self.request("vital")
        data = request["coach_details_v1"]["data"]
        del data["diastolic"]
        data.update(key="hrv", unit="ms", source="nightHRV_appleRMSSD")
        self.assertIsNone(bridge.chat_contract_error(request))
        data["source"] = "dayHRV_appleRMSSD"
        self.assertIsNotNone(bridge.chat_contract_error(request))
        data.update(key="rhr", unit="bpm", source="nightHRV_appleRMSSD")
        self.assertIsNotNone(bridge.chat_contract_error(request))

    def test_accepted_data_reaches_only_an_isolated_worker(self):
        handler = object.__new__(bridge.Handler)
        request = self.request("week")
        with patch.object(bridge, "TURNS", bridge.TurnStore()), patch(
                "bridge.start_turn_worker") as worker, patch.object(handler, "_send") as send:
            self.assertIsNone(bridge.chat_contract_error(request))
            handler._start_turn(request)
            self.assertEqual(send.call_args.args[0], 202)
            kwargs = worker.call_args.kwargs
            self.assertTrue(kwargs["isolated"])
            self.assertIsNone(kwargs["origin_ticket"])
            self.assertEqual(kwargs["context"], {"coach_details_v1": request["coach_details_v1"]})

    def test_budget_boundaries(self):
        import coach_details
        details = self.request("goals")["coach_details_v1"]
        context = dict(other="")
        context["other"] = "x" * (65536 - coach_details.size(dict(context, coach_details_v1=details)))
        self.assertTrue(coach_details.valid(details, context))
        context["other"] += "x"
        self.assertFalse(coach_details.valid(details, context))

    def test_all_vitals_require_their_source_and_unit(self):
        import coach_details
        self.assertEqual(len(coach_details.VITAL_UNITS), 24)
        for key, unit in coach_details.VITAL_UNITS.items():
            body = self.request("vital")
            data = body["coach_details_v1"]["data"]
            if key != "bloodPressure":
                del data["diastolic"]
            for source in coach_details.SOURCES.get(key, ("vitalsSeries",)):
                data.update(key=key, unit=unit, source=source)
                self.assertIsNone(bridge.chat_contract_error(body))
            data["source"] = "unknown"
            self.assertIsNotNone(bridge.chat_contract_error(body))

    def test_goals_require_local_day_and_as_of(self):
        for field in ("today", "asOf"):
            body = self.request("goals")
            del body["coach_details_v1"]["data"][field]
            self.assertIsNotNone(bridge.chat_contract_error(body))

    def test_strict_topics(self):
        self.assertIn("coach_details_v1", bridge.capabilities_payload()["capabilities"])
        for topic in self.samples:
            body = self.request(topic)
            self.assertIsNone(bridge.chat_contract_error(body))
            body["coach_details_v1"]["data"]["note"] = "private"
            self.assertIsNotNone(bridge.chat_contract_error(body))
        for topic, changes in (("goals", dict(targetSteps=True)), ("week", dict(today="2026-02-31")),
                               ("vital", dict(source="nightPulse_phases")), ("vital", dict(unit="kg")),
                               ("performance", dict(exerciseID="custom:unknown"))):
            body = self.request(topic)
            body["coach_details_v1"]["data"].update(changes)
            self.assertIsNotNone(bridge.chat_contract_error(body))

    def test_no_downgrade_and_bounded_context(self):
        body = self.request("vital")
        del body["coach_isolated_v1"]
        self.assertIsNotNone(bridge.chat_contract_error(body))
        del body["coach_details_v1"]["data"]["diastolic"]
        body["coach_isolated_v1"] = True
        self.assertIsNotNone(bridge.chat_contract_error(body))
        with patch.dict("os.environ", KORE_COACH_ISOLATED_V1="0"):
            self.assertNotIn("coach_details_v1", bridge.capabilities_payload()["capabilities"])
            self.assertIsNotNone(bridge.chat_contract_error(self.request("week")))
        for extra in (dict(health_web_allowed=True), dict(context={"coach_details_v1": {}}),
                      dict(context={"x": "ü" * 32768}), dict(health_context_allowed=False)):
            self.assertIsNotNone(bridge.chat_contract_error(self.request("goals") | extra))
        body = self.request("performance")
        sets = body["coach_details_v1"]["data"]["sessions"][0]["sets"]
        sets[0]["seconds"] = 20
        self.assertIsNotNone(bridge.chat_contract_error(body))
        del sets[0]["seconds"]
        sets *= 500
        self.assertIsNotNone(bridge.chat_contract_error(body))

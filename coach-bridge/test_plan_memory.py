"""Plan memory is an explicit, fresh, target-bound primary-profile turn."""
import contextlib
import io
import json
import os
import uuid
from unittest.mock import patch

import bridge
import test_runner_stream_json as runner
import test_turns
from test_forget import PROFILE, ROOT, TIP, FakeSessionsCLI, session
from test_hardening import BridgeDefaultsCase


class PlanMemoryTests(BridgeDefaultsCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, KORE_COACH_ISOLATED_V1="1", KORE_PLAN_MEMORY_V1="1",
                         KORE_PLAN_SWAP_V1="1", KORE_PLAN_ORIGIN_V2="0",
                         KORE_HERMES_ISOLATED_PROFILE="test-isolated")
        env.start()
        self.addCleanup(env.stop)
        self.write_profile_config("skills:\n  inline_shell: false\n")
        self.write_profile_config("skills:\n  inline_shell: false\n", "test-isolated")
        turns = patch.object(bridge, "TURNS", bridge.TurnStore())
        self.store = turns.start()
        self.addCleanup(turns.stop)
        self.plan = test_turns.TurnEndpointTests._plan_projection()
        self.context = dict(plans_scope=dict(complete=True, total_plan_count=1, included_plan_count=1),
                            plans=[self.plan])
        target = dict(plan_id=self.plan["plan_id"], base_plan_fingerprint=self.plan["base_plan_fingerprint"])
        unit = self.plan["sessions"][0]
        self.swap = dict(target, version=1, operation="replace_exercise", session_id=unit["session_id"],
                         exercise_id=unit["exercises"][0]["exercise_id"])
        self.req = dict(message="test", conversation_id=runner.CONVERSATION, client_message_id=str(uuid.uuid4()),
                        health_context_allowed=True, consent_scope_version=bridge.CONSENT_SCOPE_VERSION,
                        context=dict(self.context, coach_template_target_v1=target), plan_memory_v1=True)

    def post(self, **overrides):
        return runner.StreamJsonRunnerTests.post(self, "/coach", self.req | overrides)

    def run_request(self, fake, **overrides):
        with patch("bridge.start_turn_worker", side_effect=bridge._turn_worker), patch(
                "bridge._run_process_bounded", side_effect=fake) as run, patch(
                "bridge.create_plan_origin_ticket") as signer:
            code, response = self.post(**overrides)
            self.assertEqual(code, 202, response)
            turn = self.store.get(response["turn_id"])
            self.assertEqual(turn.status, "done")
            self.assertIsNone(turn.session)
            self.assertIsNone(turn.title)
            self.assertTrue(turn.request_digest)
            signer.assert_not_called()
            return run.call_args_list

    def assert_memory(self, calls):
        for call in calls:
            args = call.args[0]
            self.assertEqual(args[2], PROFILE)
            self.assertNotIn("--resume", args)
            self.assertEqual(args[args.index("-t")+1], "skills,memory")
            self.assertIn(b"[KORE-PLAN-MEMORY]", call.kwargs["input_bytes"])
            self.assertNotIn(b"origin_ticket=", call.kwargs["input_bytes"])

    def test_explicit_opt_in_and_mutually_exclusive_v2(self):
        self.assertIsNone(bridge.runtime_configuration_error())
        self.assertIn("plan_memory_v1", bridge.capabilities_payload()["capabilities"])
        with patch.dict(os.environ, KORE_PLAN_MEMORY_V1="0"):
            self.assertNotIn("plan_memory_v1", bridge.capabilities_payload()["capabilities"])
            self.assertEqual(self.post()[0], 400)
        with patch.dict(os.environ, KORE_PLAN_ORIGIN_V2="1"):
            self.assertIn("KORE_PLAN_ORIGIN_V2", bridge.runtime_configuration_error())
            self.assertNotIn("plan_memory_v1", bridge.capabilities_payload()["capabilities"])
            self.assertNotIn("plan_origin_v2", bridge.capabilities_payload()["capabilities"])
            self.assertEqual(self.post()[0], 400)
            del self.req["plan_memory_v1"]
            self.assertEqual(self.post(plan_origin_v2=True)[0], 400)

    def test_memory_only_swap_requires_both_flags_and_explicit_request(self):
        del os.environ["KORE_HERMES_ISOLATED_PROFILE"]
        os.environ["KORE_COACH_ISOLATED_V1"] = "0"
        self.assertIsNone(bridge.runtime_configuration_error())
        caps = bridge.capabilities_payload()["capabilities"]
        self.assertIn("plan_swap_v1", caps)
        self.assertIn("plan_memory_v1", caps)
        self.assertIn("isolated_forget_v1", caps)
        self.assertNotIn("coach_isolated_v1", caps)
        self.assertNotIn("coach_details_v1", caps)
        opts = dict(context=self.context, plan_swap_v1=self.swap)
        self.assert_memory(self.run_request(runner.hermes_process(runner.reply_stream("ok", TIP)), **opts))
        del self.req["plan_memory_v1"]
        self.assertEqual(self.post(**opts)[0], 400)

    def test_detail_mode_remains_separate_when_memory_is_enabled(self):
        del self.req["plan_memory_v1"]
        calls = self.run_request(runner.hermes_process(runner.reply_stream("ok", TIP)),
                                 context={"readiness": 50}, coach_isolated_v1=True)
        args = calls[0].args[0]
        self.assertEqual(args[2], "test-isolated")
        self.assertEqual(args[args.index("-t")+1], "skills")
        self.assertNotIn(b"[KORE-PLAN-MEMORY]", calls[0].kwargs["input_bytes"])

    def test_isolation_requires_secondary_profile(self):
        del os.environ["KORE_HERMES_ISOLATED_PROFILE"]
        self.assertIsNotNone(bridge.runtime_configuration_error())
        with patch("bridge.start_turn_worker") as worker:
            self.assertEqual(self.post()[0], 503)
            worker.assert_not_called()

    def test_rejects_mixed_modes_missing_consent_and_incomplete_targets(self):
        cases = [
            dict(plan_memory_v1=value) for value in (1, False, None, "true", {})
        ] + [
            dict(health_context_allowed=False), dict(consent_scope_version=0),
            dict(health_web_allowed=True), dict(coach_isolated_v1=True), dict(coach_isolated_v1=False),
            dict(plan_origin_v2=True), dict(coach_details_v1={}), dict(origin_ticket="foreign"),
            dict(session=bridge.sign_session("health", runner.CONVERSATION, TIP)),
            dict(client_message_id=None), dict(conversation_id="missing"),
            dict(context=self.context), dict(context=dict(self.req["context"], plans_truncated=True)),
            dict(context=dict(self.req["context"], plan_memory_v1=True)),
            dict(context=dict(self.req["context"], coach_template_target_v1={})),
            dict(context=dict(self.req["context"], extra="x"*65536)),
            dict(plan_swap_v1=self.swap),
            dict(context=self.context, plan_swap_v1=dict(self.swap, exercise_id=str(uuid.uuid4()))),
        ]
        with patch("bridge.start_turn_worker") as worker, patch("bridge.create_plan_origin_ticket") as signer:
            for case in cases:
                self.assertIn(self.post(**case)[0], (400, 403, 413))
            with patch.dict(os.environ, KORE_PLAN_SWAP_V1="0"):
                self.assertEqual(self.post(context=self.context, plan_swap_v1=self.swap)[0], 400)
            self.assertIsNotNone(bridge.consent_contract_error(self.req, require_health=True))
            no_id = dict(self.req)
            del no_id["client_message_id"]
            self.assertEqual(runner.StreamJsonRunnerTests.post(self, "/coach", no_id)[0], 400)
            worker.assert_not_called()
            signer.assert_not_called()

    def test_template_fresh_session_is_digest_bound_and_uses_primary(self):
        secret = "synthetic-private-note"
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()) as out:
            calls = self.run_request(runner.hermes_process(runner.reply_stream(secret, TIP)))
        self.assert_memory(calls)
        self.assertNotIn(secret, err.getvalue() + out.getvalue())
        self.assertIn(TIP, bridge.SESSION_LEDGER.session_ids("health"))
        self.assertFalse(bridge._isolated_route()[1].session_ids("health"))
        with patch("bridge.start_turn_worker") as worker:
            self.assertEqual(self.post()[0], 202)
            self.assertEqual(self.post(message="different")[0], 409)
            del self.req["plan_memory_v1"]
            self.assertEqual(self.post(coach_isolated_v1=True)[0], 409)
            worker.assert_not_called()

    def test_swap_correction_and_targeted_deletion_after_restart(self):
        raw = json.dumps(dict(self.swap, client_message_id=self.req["client_message_id"], exercise_key="row"))
        calls = self.run_request(runner.hermes_sequence(
            runner.hermes_process(runner.reply_stream(raw, TIP)),
            runner.hermes_process(runner.reply_stream("```kore-plan-swap\n" + raw + "\n```", ROOT))),
            context=self.context, plan_swap_v1=self.swap)
        self.assertEqual(len(calls), 2)
        self.assert_memory(calls)
        secondary = bridge._isolated_route()[1]
        secondary.touch(TIP, "health")
        cli = FakeSessionsCLI({TIP: session("oneshot"), ROOT: session("oneshot")})
        with patch.object(bridge, "SESSION_LEDGER", bridge.SessionLedger(bridge.BRIDGE_STATE_DIR)), patch(
                "bridge._run_process_bounded", side_effect=cli):
            result = bridge.forget(conversation_id=runner.CONVERSATION, sessions=[],
                                   isolated_requests=[self.req["client_message_id"]])
            self.assertTrue(result["isolated_confirmed"])
            self.assertEqual(result["deleted"], 2)
            self.assertEqual(bridge._isolated_route()[1].session_ids("health"), [TIP])

    def test_legacy_swap_stays_isolated_without_memory(self):
        del self.req["plan_memory_v1"]
        calls = self.run_request(runner.hermes_process(runner.reply_stream("ok", TIP)),
                                 context=self.context, plan_swap_v1=self.swap)
        args = calls[0].args[0]
        self.assertEqual(args[2], "test-isolated")
        self.assertEqual(args[args.index("-t")+1], "skills")
        self.assertNotIn(b"[KORE-PLAN-MEMORY]", calls[0].kwargs["input_bytes"])

    def test_revocation_counts_active_memory_worker(self):
        answers = []
        def during(*args, **kwargs):
            with patch("bridge.scope_session_ids", return_value=([], 0)):
                answers.append(bridge.forget(scope="health"))
            return runner.hermes_process(runner.reply_stream("ok", TIP))(*args, **kwargs)
        with patch("bridge.start_turn_worker", side_effect=bridge._turn_worker), patch(
                "bridge._run_process_bounded", side_effect=during):
            self.assertEqual(self.post()[0], 202)
        self.assertEqual(answers[0]["failed"], 1)
        self.assertIn(TIP, bridge.SESSION_LEDGER.session_ids("health"))

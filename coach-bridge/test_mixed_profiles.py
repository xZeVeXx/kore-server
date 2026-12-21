"""Two synthetic Hermes profiles, separate CLI state, shared revocation boundary."""
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import bridge
from test_forget import FakeSessionsCLI, TIP, ROOT, PROFILE, session
from test_hardening import BridgeDefaultsCase
from test_runner_stream_json import CONVERSATION, hermes_process, hermes_sequence, reply_stream

SECOND = "test-isolated"
SAFE = "skills:\n  inline_shell: false\n"


class MixedProfileTests(BridgeDefaultsCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, KORE_COACH_ISOLATED_V1="1", KORE_HERMES_ISOLATED_PROFILE=SECOND)
        env.start()
        self.addCleanup(env.stop)
        self.write_profile_config(SAFE)
        self.other = self.write_profile_config(SAFE, SECOND)
        self.mid = str(uuid.uuid4())
        self.tag = bridge._isolated_tag(CONVERSATION, self.mid)
        self.primary = bridge.SESSION_LEDGER
        self.clis = {name: FakeSessionsCLI({TIP: session("oneshot")}) for name in (PROFILE, SECOND)}
        self.commands = []

    def cli(self, args, **kwargs):
        self.commands.append(args)
        self.assertEqual(args[1], "-p")
        fake = self.clis[args[2]]
        return fake([*args[:2], PROFILE, *args[3:]], **kwargs)

    def invoke(self, *, isolated=True, context=None, ticket=None):
        return bridge.run_turn("test", scope="health", conversation_id=CONVERSATION, session_ref=None,
                               origin_ticket=ticket, context=context or {}, isolated=isolated,
                               isolated_tag=self.tag if isolated else None)

    def forget(self):
        return bridge.forget(conversation_id=CONVERSATION, sessions=[], isolated_requests=[self.mid])

    def bind(self):
        self.assertIsNone(bridge.runtime_configuration_error())
        return bridge._isolated_route()[1]

    def test_primary_mcp_and_isolated_v2_use_distinct_profiles_and_working_dirs(self):
        with patch.dict(os.environ, KORE_PLAN_ORIGIN_V2="1"), patch(
                "bridge._run_process_bounded", side_effect=hermes_process(reply_stream(session_id=TIP))) as run:
            ordinary = self.invoke(isolated=False, ticket=bridge.origin_ticket_for("health", CONVERSATION))
            isolated = self.invoke(context={"plan_origin_v2": True}, ticket=bridge.create_plan_origin_ticket(
                CONVERSATION, client_message_id=self.mid))
        self.assertIsNotNone(ordinary.session)
        self.assertIsNone(isolated.session)
        self.assertEqual([call.args[0][2] for call in run.call_args_list], [PROFILE, SECOND])
        tools = [call.args[0][call.args[0].index("-t")+1] for call in run.call_args_list]
        self.assertIn("kore", tools[0].split(","))
        self.assertEqual(tools[1], "kore")
        self.assertNotEqual(run.call_args_list[0].kwargs["cwd"], run.call_args_list[1].kwargs["cwd"])
        self.assertEqual(self.primary.session_ids("health"), [TIP])
        self.assertEqual(self.bind().session_ids("health"), [TIP])

    def test_isolated_without_v2_keeps_only_skills_and_legacy_setup_still_works(self):
        with patch("bridge._run_process_bounded", side_effect=hermes_process(reply_stream(session_id=TIP))) as run:
            del os.environ["KORE_HERMES_ISOLATED_PROFILE"]
            self.invoke()
            self.assertEqual(run.call_args.args[0][2], PROFILE)
            os.environ["KORE_HERMES_ISOLATED_PROFILE"] = SECOND
            self.tag = bridge._isolated_tag(CONVERSATION, str(uuid.uuid4()))
            self.invoke()
            args = run.call_args.args[0]
            self.assertEqual(args[2], SECOND)
            self.assertEqual(args[args.index("-t")+1], "skills")

    def test_invalid_missing_or_alias_profile_cannot_start(self):
        for name in ("", "default", PROFILE, PROFILE.upper(), "../bad", "missing"):
            with patch.dict(os.environ, KORE_HERMES_ISOLATED_PROFILE=name), patch(
                    "bridge._run_process_bounded") as run:
                self.assertIsNotNone(bridge.runtime_configuration_error())
                with self.assertRaises(bridge.HermesProfileUnsafe):
                    self.invoke()
                run.assert_not_called()

    def test_profile_change_unsafe_shell_and_missing_profile_fail_closed(self):
        self.bind()
        self.write_profile_config(SAFE, "new-profile")
        with patch.dict(os.environ, KORE_HERMES_ISOLATED_PROFILE="new-profile"):
            self.assertIsNotNone(bridge.runtime_configuration_error())
            self.assertGreater(self.forget()["failed"], 0)
        self.other.write_text("skills:\n  inline_shell: true\n")
        with patch("bridge._run_process_bounded") as run:
            self.assertIsNotNone(bridge.runtime_configuration_error())
            with self.assertRaises(bridge.HermesProfileUnsafe):
                self.invoke()
            self.other.rename(self.other.with_suffix(".missing"))
            self.assertGreater(bridge.forget(scope="all")["failed"], 0)
            run.assert_not_called()

    def test_both_swap_attempts_use_same_profile(self):
        swap = dict(version=1, operation="replace_exercise", plan_id=str(uuid.uuid4()),
                    exercise_id=str(uuid.uuid4()), session_id=str(uuid.uuid4()),
                    client_message_id=self.mid, base_plan_fingerprint="sha256:" + "a"*64)
        raw = json.dumps(dict(swap, exercise_key="row"))
        with patch("bridge._run_process_bounded", side_effect=hermes_sequence(
                hermes_process(reply_stream(raw, TIP)), hermes_process(reply_stream("answer", ROOT)))) as run:
            self.invoke(context={"plan_swap_v1": swap})
        self.assertEqual([call.args[0][2] for call in run.call_args_list], [SECOND, SECOND])
        self.assertEqual(set(self.bind().session_ids("health")), {TIP, ROOT})
        self.assertEqual(self.primary.session_ids("health"), [])

    def test_restart_shutdown_and_chain_do_not_delete_equal_primary_ids(self):
        self.primary.touch(TIP, "health")
        self.bind().record_isolated(self.tag, "health", [TIP], True)
        self.clis[SECOND].sessions[TIP]["parent"] = ROOT
        self.clis[SECOND].sessions[ROOT] = session("oneshot", end_reason="compression")
        with patch.object(bridge, "SESSION_LEDGER", bridge.SessionLedger(self.primary.state_dir)), patch(
                "bridge._run_process_bounded", side_effect=self.cli):
            del os.environ["KORE_HERMES_ISOLATED_PROFILE"]
            self.assertIsNotNone(bridge.runtime_configuration_error())
            os.environ["KORE_COACH_ISOLATED_V1"] = "0"
            self.assertIsNone(bridge.runtime_configuration_error())
            self.assertTrue(self.forget()["isolated_confirmed"])
            self.assertEqual(self.clis[SECOND].sessions, {})
            self.assertIn(TIP, self.clis[PROFILE].sessions)
            self.assertEqual({args[2] for args in self.commands}, {SECOND})

    def test_historical_and_signed_references_stay_on_primary(self):
        self.primary.record_isolated(self.tag, "health", [TIP], True)
        self.bind().touch(TIP, "health")
        self.clis[PROFILE].sessions[ROOT] = session("oneshot")
        ref = bridge.sign_session("health", CONVERSATION, ROOT)
        with patch("bridge._run_process_bounded", side_effect=self.cli):
            self.assertTrue(bridge.forget(conversation_id=CONVERSATION, sessions=[ref],
                                          isolated_requests=[self.mid])["isolated_confirmed"])
        self.assertEqual(self.clis[PROFILE].sessions, {})
        self.assertIn(TIP, self.clis[SECOND].sessions)
        self.assertEqual({args[2] for args in self.commands}, {PROFILE})

    def test_scope_and_partial_failure_have_separate_outcomes_after_token_change(self):
        self.bind().record_isolated(self.tag, "health", [TIP], True)
        self.primary.touch(TIP, "health")
        self.clis[SECOND].fail_actions.add("delete")
        with patch.object(bridge, "SESSION_LEDGER", bridge.SessionLedger(self.primary.state_dir)), patch(
                "bridge._run_process_bounded", side_effect=self.cli), patch.object(bridge, 'TOKEN', "other"):
            self.assertFalse(self.forget()["isolated_confirmed"])
            result = bridge.forget(scope="health")
            self.assertEqual(result["deleted"], 1)
            self.assertGreater(result["failed"], 0)
            self.assertIn(TIP, self.clis[SECOND].sessions)
            self.clis[SECOND].fail_actions.clear()
            self.assertEqual(bridge.forget(scope="all")["deleted"], 1)
        for action in ("list", "prune", "export", "delete"):
            self.assertEqual({args[2] for args in self.commands if args[4] == action}, {PROFILE, SECOND})

    def test_retention_and_active_workers_apply_across_profiles(self):
        old = datetime.now(timezone.utc) - timedelta(days=100)
        self.primary.touch(TIP, "health", now=old)
        self.bind().touch(TIP, "health", now=old)
        with patch("bridge._run_process_bounded", side_effect=self.cli):
            self.assertEqual(bridge.prune_expired()["deleted"], 2)
            key = self.primary.begin_run("health", CONVERSATION, tag=self.tag)
            try:
                self.assertGreater(bridge.forget(scope="health")["failed"], 0)
            finally:
                self.primary.end_run(key)

    def test_expired_budget_never_restarts_for_second_profile(self):
        self.bind().touch(TIP, "health")
        with patch.object(bridge, "FORGET_BUDGET_S", -1), patch("bridge._run_process_bounded") as run:
            self.assertGreater(bridge.forget(scope="all")["failed"], 0)
            run.assert_not_called()


    def test_mismatched_ledger_never_retargets_maintenance(self):
        ledger = self.bind()
        from pathlib import Path
        path = Path(ledger.path)
        content = json.loads(path.read_text())
        content["profile"] = PROFILE
        path.write_text(json.dumps(content))
        with patch.object(bridge, "SESSION_LEDGER", bridge.SessionLedger(self.primary.state_dir)), patch(
                "bridge._run_process_bounded") as run:
            self.assertIsNotNone(bridge.runtime_configuration_error())
            self.assertGreater(bridge.forget(scope="all")["failed"], 0)
            run.assert_not_called()

    def test_aliased_session_storage_is_rejected(self):
        primary = self.write_profile_config(SAFE).parent / "state.db"
        primary.touch()
        (self.other.parent / "state.db").symlink_to(primary)
        self.assertIsNotNone(bridge.runtime_configuration_error())

    def test_profile_disappearing_before_retry_does_not_fall_back(self):
        swap = dict(version=1, operation="replace_exercise", plan_id=str(uuid.uuid4()),
                    exercise_id=str(uuid.uuid4()), session_id=str(uuid.uuid4()),
                    client_message_id=self.mid, base_plan_fingerprint="sha256:" + "a"*64)
        raw = json.dumps(dict(swap, exercise_key="row"))

        def first(*args, **kwargs):
            self.other.rename(self.other.with_suffix(".missing"))
            return hermes_process(reply_stream(raw, TIP))(*args, **kwargs)

        with patch("bridge._run_process_bounded", side_effect=first) as run:
            with self.assertRaises(bridge.HermesProfileUnsafe):
                self.invoke(context={"plan_swap_v1": swap})
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0][2], SECOND)

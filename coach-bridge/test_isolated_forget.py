"""Isolated turns are deletable by recorded request, never resumable by ID."""
import json
import threading
import uuid
from pathlib import Path
from unittest.mock import patch

import bridge
from test_forget import FakeSessionsCLI, ForgetTestCase, CONVERSATION, OTHER_CONVERSATION, TIP, MIDDLE, ROOT, session
from test_runner_stream_json import hermes_process, hermes_sequence, reply_stream


class IsolatedForgetTests(ForgetTestCase):
    def setUp(self):
        super().setUp()
        self.mid = str(uuid.uuid4())
        self.tag = bridge._isolated_tag(CONVERSATION, self.mid)
        self.ledger = bridge.SESSION_LEDGER

    def forget(self, cid=CONVERSATION, requests=None):
        return bridge.forget(conversation_id=cid, sessions=[], store=self.store,
                             isolated_requests=requests or [self.mid])

    def record(self, *ids):
        self.ledger.record_isolated(self.tag, "health", ids, True)

    def test_contract(self):
        with patch.dict("os.environ", KORE_COACH_ISOLATED_V1="1"):
            self.assertIn("isolated_forget_v1", bridge.health_payload()["capabilities"])
        base = dict(conversation_id=CONVERSATION, sessions=[])
        self.assertIsNone(bridge.forget_request_error(dict(base, isolated_requests=[self.mid])))
        for invalid in [[], [self.mid] * 2, [None], [TIP], [self.mid.upper()], "abc", {}, None,
                        [str(uuid.uuid4()) for _ in range(513)]]:
            self.assertIsNotNone(bridge.forget_request_error(dict(base, isolated_requests=invalid)))

    def test_real_worker_restart_and_compression(self):
        turn, _ = self.store.create(CONVERSATION, self.mid, "health", request_digest=b"test")
        with patch("bridge._run_process_bounded", side_effect=hermes_process(reply_stream(session_id=TIP))):
            bridge._turn_worker(self.store, turn, message="test", context={}, session_ref=None,
                                origin_ticket=None, isolated=True)
        self.assertEqual(turn.status, "done")
        self.assertIsNone(turn.session)
        raw = Path(self.ledger.path).read_text()
        self.assertNotIn(CONVERSATION, raw)
        self.assertNotIn(self.mid, raw)
        cli = self.use_cli({TIP: session("oneshot", parent=MIDDLE),
                            MIDDLE: session("oneshot", end_reason="compression"),
                            ROOT: session("oneshot")})
        with patch.object(bridge, "SESSION_LEDGER", bridge.SessionLedger(self.ledger.state_dir)):
            self.assertFalse(self.forget(OTHER_CONVERSATION)["isolated_confirmed"])
            self.assertFalse(self.forget(requests=[str(uuid.uuid4())])["isolated_confirmed"])
            self.assertEqual(cli.calls, [])
            self.assertEqual(self.forget(), dict(deleted=2, failed=0, not_found=0, isolated_confirmed=True))
            self.assertFalse(self.forget()["isolated_confirmed"])
        self.assertEqual(set(cli.sessions), {ROOT})

    def test_swap_retry_includes_both_sessions(self):
        swap = dict(version=1, operation="replace_exercise", plan_id=str(uuid.uuid4()),
                    exercise_id=str(uuid.uuid4()), session_id=str(uuid.uuid4()),
                    client_message_id=self.mid, base_plan_fingerprint="sha256:" + "a"*64)
        raw = json.dumps(dict(swap, exercise_key="row"))
        fake = hermes_sequence(hermes_process(reply_stream(raw, TIP)),
                               hermes_process(reply_stream("answer", MIDDLE)))
        with patch("bridge._run_process_bounded", side_effect=fake):
            bridge.run_turn("test", scope="health", conversation_id=CONVERSATION, session_ref=None,
                            context={"plan_swap_v1": swap}, origin_ticket=None, isolated_tag=self.tag)
        cli = self.use_cli({TIP: session("oneshot"), MIDDLE: session("oneshot")})
        self.assertTrue(self.forget()["isolated_confirmed"])
        self.assertEqual(cli.sessions, {})

    def test_legacy_or_foreign_session_cannot_be_claimed(self):
        self.ledger.touch(MIDDLE, "health")
        self.record(MIDDLE)
        cli = self.use_cli({MIDDLE: session("oneshot")})
        self.assertFalse(self.forget()["isolated_confirmed"])
        self.assertEqual(cli.calls, [])

    def test_mixed_missing_and_known_requests_are_unconfirmed(self):
        self.record(TIP)
        cli = self.use_cli({TIP: session("oneshot")})
        self.assertFalse(self.forget(requests=[self.mid, str(uuid.uuid4())])["isolated_confirmed"])
        self.assertEqual(cli.sessions, {})

    def test_foreign_chain_member_and_cycles_block_delete(self):
        self.record(TIP)
        self.ledger.touch(ROOT, "general")
        cli = self.use_cli({TIP: session("oneshot", parent=ROOT),
                            ROOT: session("oneshot", end_reason="compression")})
        for parent in (ROOT, TIP, MIDDLE):
            cli.sessions[TIP]["parent"] = parent
            self.assertFalse(self.forget()["isolated_confirmed"])
            self.assertEqual(set(cli.sessions), {TIP, ROOT})

    def _check_scope_during_worker(self, worker_scope, forget_scope, isolated=True):
        ready, resume = threading.Event(), threading.Event()
        turn, _ = self.store.create(CONVERSATION, self.mid, worker_scope, request_digest=b"test" if isolated else b"")
        method = "record_isolated" if isolated else "touch"
        record = getattr(self.ledger, method)

        def delayed_record(*args):
            ready.set()
            if not resume.wait(10):
                raise TimeoutError("test worker timed out")
            record(*args)

        worker = threading.Thread(target=bridge._turn_worker, args=(self.store, turn),
                                  kwargs=dict(message="test", context={}, session_ref=None,
                                              origin_ticket=None, isolated=isolated))
        cli = FakeSessionsCLI({TIP: session("oneshot")})
        with patch.object(self.ledger, method, side_effect=delayed_record), patch(
                "bridge._run_process_bounded", side_effect=hermes_process(reply_stream(session_id=TIP))) as run:
            worker.start()
            try:
                self.assertTrue(ready.wait(5))
                run.side_effect = cli
                # Gateway sessions are not listed by legacy Kore source.
                response = bridge.forget(scope=forget_scope, store=self.store)
                affected = forget_scope == "all" or worker_scope == forget_scope
                self.assertEqual(response["failed"], int(affected))
                self.assertIn(TIP, cli.sessions)
                self.assertEqual(turn.status, "cancelled" if affected else "running")
            finally:
                resume.set()
                worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertIn(TIP, self.ledger.session_ids(worker_scope))
            self.assertEqual(bridge.forget(scope="all", store=self.store),
                             dict(deleted=1, failed=0, not_found=0))
            self.assertNotIn(TIP, cli.sessions)

    def test_health_revoke_during_health_worker_is_unconfirmed(self):
        self._check_scope_during_worker("health", "health")

    def test_all_forget_during_general_worker_is_unconfirmed(self):
        self._check_scope_during_worker("general", "all")

    def test_health_revoke_ignores_general_worker(self):
        self._check_scope_during_worker("general", "health")

    def test_normal_health_worker_blocks_scope_confirmation(self):
        self._check_scope_during_worker("health", "health", isolated=False)

    def test_normal_health_worker_blocks_global_confirmation(self):
        self._check_scope_during_worker("health", "all", isolated=False)

    def test_general_worker_does_not_block_health(self):
        self._check_scope_during_worker("general", "health", isolated=False)

    def test_targeted_deletion_only_counts_matching_workers(self):
        for isolated in (False, True):
            mid = str(uuid.uuid4())
            turn, _ = self.store.create(CONVERSATION, mid, "health",
                                        request_digest=b"test" if isolated else b"")
            with patch("bridge.run_turn") as run:
                def forget_during_turn(*args, **kwargs):
                    responses.append(bridge.forget(conversation_id=OTHER_CONVERSATION,
                                                   sessions=[], store=self.store))
                    responses.append(bridge.forget(conversation_id=CONVERSATION,
                                                   sessions=[], store=self.store))
                    return bridge.TurnOutcome("", False, None, "new", None, None)
                responses = []
                run.side_effect = forget_during_turn
                bridge._turn_worker(self.store, turn, message="test", context={}, session_ref=None,
                                    origin_ticket=None, isolated=isolated)
                self.assertEqual([r["failed"] for r in responses], [0, 1])

    def test_sync_chat_and_day_register_before_hermes(self):
        from test_adjust_today import ORIGINAL
        from test_runner_stream_json import StreamJsonRunnerTests
        chat = dict(message="test", conversation_id=CONVERSATION, health_context_allowed=False)
        day = dict(session=ORIGINAL, health_context_allowed=True,
                   consent_scope_version=bridge.CONSENT_SCOPE_VERSION, context={"readiness": 40})
        self.use_cli({})
        for path, data, expected in (("/coach", chat, [1, 0, 1]), ("/coach/adjust-today", day, [0, 1, 1])):
            def forget_during_turn(*args, **kwargs):
                for params in (dict(conversation_id=CONVERSATION, sessions=[]),
                               dict(scope="health"), dict(scope="all")):
                    failures.append(bridge.forget(store=self.store, **params)["failed"])
                return bridge.TurnOutcome(json.dumps(dict(session=ORIGINAL)), False, None, "new", None, None)
            failures = []
            with patch("bridge.run_turn", side_effect=forget_during_turn):
                StreamJsonRunnerTests.post(self, path, data)
            self.assertEqual(failures, expected)
            self.assertEqual(bridge.forget(scope="all", store=self.store)["failed"], 0)

    def test_start_during_scope_deletion_blocks_only_matching_runs(self):
        from test_adjust_today import ORIGINAL
        from test_runner_stream_json import StreamJsonRunnerTests
        day = dict(session=ORIGINAL, health_context_allowed=True,
                   consent_scope_version=bridge.CONSENT_SCOPE_VERSION, context={"readiness": 40})
        statuses = []
        def start_during_listing(scope):
            statuses.append(bridge.adjust_today(day)[0])
            statuses.append(StreamJsonRunnerTests.post(self, "/coach", dict(
                message="test", conversation_id=OTHER_CONVERSATION, health_context_allowed=False))[0])
            return [], 0
        with patch("bridge.scope_session_ids", side_effect=start_during_listing), patch(
                "bridge.run_turn", return_value=bridge.TurnOutcome("ok", False, None, "new", None, None)) as run:
            bridge.forget(scope="health", store=self.store)
            self.assertEqual(statuses, [bridge.TURN_REQUEST_ERRORS["busy"][0], 200])
            self.assertEqual(run.call_count, 1)

    def test_targeted_deletion_rejects_late_admission_only_for_its_chat(self):
        def start_after_drop(*args, **kwargs):
            with self.assertRaises(bridge.TurnsBusy):
                self.store.create(CONVERSATION, self.mid, "health")
            other, _ = self.store.create(OTHER_CONVERSATION, self.mid, "health")
            self.store.finish(other, bridge.TurnOutcome("", False, None, "new", None, None))
        with patch.object(self.store, "drop", side_effect=start_after_drop) as drop:
            bridge.forget(conversation_id=CONVERSATION, sessions=[], store=self.store)
            drop.assert_called_once()
        turn, _ = self.store.create(CONVERSATION, self.mid, "health")
        self.store.finish(turn, bridge.TurnOutcome("", False, None, "new", None, None))

    def test_dropped_worker_cannot_start_after_deletion(self):
        turn, _ = self.store.create(CONVERSATION, self.mid, "health")
        bridge.forget(conversation_id=CONVERSATION, sessions=[], store=self.store)
        with patch("bridge.run_turn") as run:
            bridge._turn_worker(self.store, turn, message="test", context={}, session_ref=None,
                                origin_ticket=None)
            run.assert_not_called()
        self.assertFalse(turn.holds_slot)

    def test_parallel_incomplete_and_duplicate_workers(self):
        self.ledger.begin_run("health", CONVERSATION, tag=self.tag)
        self.ledger.record_isolated(self.tag, "health", [TIP], False)
        cli = self.use_cli({TIP: session("oneshot")})
        with self.assertRaises(ValueError):
            self.ledger.begin_run("health", CONVERSATION, tag=self.tag)
        self.assertFalse(self.forget()["isolated_confirmed"])
        self.assertEqual(cli.calls, [])
        self.ledger.end_run(self.tag)
        self.assertFalse(self.forget()["isolated_confirmed"])
        self.assertEqual(cli.sessions, {})

    def test_missing_retry_and_failed_write_never_confirm(self):
        with patch("bridge._write_state_json", side_effect=OSError):
            self.record(TIP)
        self.use_cli({TIP: session("oneshot"), MIDDLE: session("oneshot")})
        self.assertFalse(self.forget()["isolated_confirmed"])
        self.record(TIP, MIDDLE)
        self.ledger.remove([TIP])
        self.assertFalse(self.forget()["isolated_confirmed"])

    def test_failure_retains_proof_for_retry(self):
        self.record(TIP)
        cli = self.use_cli({TIP: session("oneshot")})
        cli.fail_actions.add("delete")
        self.assertFalse(self.forget()["isolated_confirmed"])
        cli.fail_actions.clear()
        self.assertTrue(self.forget()["isolated_confirmed"])

    def test_copied_proof_and_token_rotation_invalid(self):
        self.record(TIP)
        path = Path(self.ledger.path)
        data = json.loads(path.read_text())
        data["sessions"][ROOT] = data["sessions"].pop(TIP)
        path.write_text(json.dumps(data))
        cli = self.use_cli({ROOT: session("oneshot")})
        with patch.object(bridge, "SESSION_LEDGER", bridge.SessionLedger(self.ledger.state_dir)):
            self.assertFalse(self.forget()["isolated_confirmed"])
        with patch.object(bridge, "TOKEN", "different"):
            self.assertFalse(self.forget()["isolated_confirmed"])
        self.assertEqual(cli.calls, [])

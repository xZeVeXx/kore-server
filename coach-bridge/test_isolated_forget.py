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

    def _check_scope_during_worker(self, worker_scope, forget_scope):
        ready, resume = threading.Event(), threading.Event()
        turn, _ = self.store.create(CONVERSATION, self.mid, worker_scope, request_digest=b"test")
        record = self.ledger.record_isolated

        def delayed_record(*args):
            ready.set()
            if not resume.wait(10):
                raise TimeoutError("test worker timed out")
            record(*args)

        worker = threading.Thread(target=bridge._turn_worker, args=(self.store, turn),
                                  kwargs=dict(message="test", context={}, session_ref=None,
                                              origin_ticket=None, isolated=True))
        cli = FakeSessionsCLI({TIP: session("oneshot")})
        with patch.object(self.ledger, "record_isolated", side_effect=delayed_record), patch(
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

    def test_parallel_incomplete_and_duplicate_workers(self):
        self.ledger.begin_isolated(self.tag, "health")
        self.ledger.record_isolated(self.tag, "health", [TIP], False)
        cli = self.use_cli({TIP: session("oneshot")})
        with self.assertRaises(ValueError):
            self.ledger.begin_isolated(self.tag, "health")
        self.assertFalse(self.forget()["isolated_confirmed"])
        self.assertEqual(cli.calls, [])
        self.ledger.end_isolated(self.tag)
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

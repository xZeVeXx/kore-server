"""Bridge-Turn-Auftraege 0.10.

202 + turn_id, GET (loescht einen fertigen Turn genau einmal), SSE mit Last-Event-ID-Replay und
Keepalive, Stopp, Idempotenz ueber client_message_id. Hermes ist gestubbt; die HTTP-Tests laufen
gegen einen echten ThreadingHTTPServer auf 127.0.0.1, damit Streaming und Verbindungsabbruch echt sind.
"""
import contextlib
import http.client
import io
import json
import threading
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import bridge
from test_runner_stream_json import (
    CONVERSATION,
    OTHER_CONVERSATION,
    TEST_TOKEN,
    fixture_text,
    result_record,
    stream_lines,
)
from test_journal_title import journal_lines

THIRD_CONVERSATION = "123e4567-e89b-42d3-a456-426614174888"
TICKET = "TICKET-" + "a1b2c3d4" * 4
SESSION_ID = "20260924_120000_aaaaaa"


def new_id() -> str:
    return str(uuid.uuid4())


def wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    raise AssertionError("condition not reached in time")


class FakeHermes:
    """Steht fuer _run_process_bounded. `before` geht sofort raus, dann haelt der Lauf an, bis
    `release` gesetzt ist (oder die Prozessgruppe beendet wurde); danach kommen `after`."""

    def __init__(self, before=(), after=(), block=True, stderr="", returncode=0):
        self.before = list(before)
        self.after = list(after)
        self.block = block
        self.stderr = stderr
        self.returncode = returncode
        self.calls = []
        self.processes = []
        self.terminated = []
        self.started = threading.Event()
        self.release = threading.Event()
        self.lock = threading.Lock()

    def __call__(self, args, **kwargs):
        with self.lock:
            self.calls.append((args, kwargs))
            process = SimpleNamespace(pid=40_000 + len(self.calls))
            self.processes.append(process)
        if kwargs.get("on_process") is not None:
            try:
                kwargs["on_process"](process)
            except Exception as error:
                raise bridge.HermesInvocationError("Hermes process could not be registered") from error
        callback = kwargs.get("on_stdout_line")
        emitted = []
        for line in self.before:
            emitted.append(line)
            callback(line)
        self.started.set()
        if self.block:
            self.release.wait(5)
        if process in self.terminated:
            return SimpleNamespace(args=args, stdout="\n".join(emitted), stderr="", returncode=-15)
        for line in self.after:
            emitted.append(line)
            callback(line)
        return SimpleNamespace(
            args=args, stdout="\n".join(emitted), stderr=self.stderr, returncode=self.returncode
        )

    def terminate(self, process):
        self.terminated.append(process)
        self.release.set()
        return True


def records(*items):
    return stream_lines(*items).splitlines()


def text(value):
    return {"type": "text", "text": value}


class TicketRedactorTests(unittest.TestCase):
    def test_a_ticket_split_over_two_deltas_is_never_emitted(self):
        redactor = bridge.TicketRedactor(TICKET)
        out = redactor.feed("Plan: " + TICKET[:10])
        out += redactor.feed(TICKET[10:] + " fertig")
        out += redactor.flush()

        self.assertNotIn(TICKET, out)
        self.assertNotIn(TICKET[:10], out)
        self.assertEqual(out, "Plan: [REDACTED] fertig")

    def test_holds_back_at_most_len_ticket_minus_one_characters(self):
        redactor = bridge.TicketRedactor(TICKET)
        self.assertEqual(redactor.feed("Hallo " + TICKET[:5]), "Hallo ")
        self.assertEqual(redactor.flush(), TICKET[:5])
        # Ohne moeglichen Ticketanfang haelt der Puffer nichts zurueck.
        self.assertEqual(bridge.TicketRedactor(TICKET).feed("Hallo Welt"), "Hallo Welt")

    def test_without_ticket_text_passes_through(self):
        redactor = bridge.TicketRedactor(None)
        self.assertEqual(redactor.feed("a"), "a")
        self.assertEqual(redactor.flush(), "")


class TurnStoreTests(unittest.TestCase):
    def setUp(self):
        self.now = [1_000.0]
        self.store = bridge.TurnStore(clock=lambda: self.now[0])

    def finish(self, turn, reply="OK"):
        outcome = bridge.TurnOutcome(reply, False, None, "new", None, None)
        self.store.finish(turn, outcome)

    def test_same_client_message_id_returns_the_same_turn(self):
        first, is_new = self.store.create(CONVERSATION, "m1", "general")
        again, again_new = self.store.create(CONVERSATION, "m1", "general")

        self.assertTrue(is_new)
        self.assertFalse(again_new)
        self.assertIs(first, again)

    def test_second_message_in_a_running_chat_is_turn_in_progress(self):
        running, _ = self.store.create(CONVERSATION, "m1", "general")

        with self.assertRaises(bridge.TurnInProgress) as raised:
            self.store.create(CONVERSATION, "m2", "general")
        self.assertIs(raised.exception.turn, running)
        self.assertIs(self.store.running_for(CONVERSATION), running)

    def test_third_concurrent_turn_is_busy(self):
        self.store.create(CONVERSATION, "m1", "general")
        self.store.create(OTHER_CONVERSATION, "m1", "general")

        with self.assertRaises(bridge.TurnsBusy):
            self.store.create(THIRD_CONVERSATION, "m1", "general")

    def test_buffer_evicts_the_oldest_finished_turn(self):
        oldest = None
        for index in range(bridge.MAX_BUFFERED_TURNS):
            turn, _ = self.store.create(new_id(), "m", "general")
            self.now[0] += 1
            self.finish(turn)
            oldest = oldest or turn

        newest, _ = self.store.create(CONVERSATION, "m", "general")

        self.assertIsNone(self.store.get(oldest.turn_id))
        self.assertIs(self.store.get(newest.turn_id), newest)
        # Mit dem Turn verschwindet auch sein Idempotenz-Eintrag.
        _, is_new = self.store.create(oldest.conversation_id, "m", "general")
        self.assertTrue(is_new)

    def test_pop_if_done_removes_only_finished_turns_exactly_once(self):
        turn, _ = self.store.create(CONVERSATION, "m1", "general")
        self.assertIsNone(self.store.pop_if_done(turn.turn_id))
        self.assertIs(self.store.get(turn.turn_id), turn)

        self.finish(turn)

        self.assertIs(self.store.pop_if_done(turn.turn_id), turn)
        self.assertIsNone(self.store.pop_if_done(turn.turn_id))
        self.assertIsNone(self.store.get(turn.turn_id))

    def test_finished_turns_live_24_hours(self):
        turn, _ = self.store.create(CONVERSATION, "m1", "general")
        self.finish(turn)

        self.store.sweep(self.now[0] + bridge.TURN_TTL_S - 1)
        self.assertIs(self.store.get(turn.turn_id), turn)

        self.store.sweep(self.now[0] + bridge.TURN_TTL_S)
        self.assertIsNone(self.store.get(turn.turn_id))

    def test_sweep_ends_runs_over_the_deadline(self):
        turn, _ = self.store.create(CONVERSATION, "m1", "general")
        process = SimpleNamespace(pid=4242)
        self.store.attach_process(turn, process)

        with patch("bridge._terminate_process_group", return_value=True) as terminate:
            self.store.sweep(self.now[0] + bridge.turn_deadline_s() - 1)
            self.assertEqual(turn.status, "running")
            self.store.sweep(self.now[0] + bridge.turn_deadline_s() + 1)

        terminate.assert_called_once_with(process)
        self.assertEqual(turn.status, "failed")
        self.assertEqual(turn.error["code"], "timeout")
        self.assertIsNone(self.store.running_for(CONVERSATION))

    def test_a_finished_run_after_cancel_does_not_overwrite_the_status(self):
        turn, _ = self.store.create(CONVERSATION, "m1", "general", origin_ticket=None)
        self.store.append_delta(turn, "Teil")
        with patch("bridge._terminate_process_group", return_value=True):
            self.store.cancel(turn.turn_id)

        self.finish(turn, reply="Teil und mehr")

        self.assertEqual(turn.status, "cancelled")
        self.assertEqual(turn.reply, "Teil")

    def test_no_process_starts_after_cancel(self):
        turn, _ = self.store.create(CONVERSATION, "m1", "general")
        self.store.cancel(turn.turn_id)

        with self.assertRaises(bridge.TurnCancelled):
            self.store.attach_process(turn, SimpleNamespace(pid=1))

    # ---- 0.13 S11a: ein Platzkontingent fuer jeden Hermes-Lauf ------------------------------

    def test_a_cancelled_turn_keeps_its_slot_until_its_worker_finishes(self):
        first, _ = self.store.create(CONVERSATION, "m1", "general")
        self.store.create(OTHER_CONVERSATION, "m1", "general")
        with patch("bridge._terminate_process_group", return_value=True):
            self.store.cancel(first.turn_id)

        # Der Stopp beendet die Prozessgruppe; der Lauf zaehlt, bis sein Worker zurueckkehrt.
        with self.assertRaises(bridge.TurnsBusy):
            self.store.create(THIRD_CONVERSATION, "m1", "general")
        self.finish(first)
        _, is_new = self.store.create(THIRD_CONVERSATION, "m1", "general")
        self.assertTrue(is_new)

    def test_a_turn_releases_its_slot_exactly_once(self):
        turn, _ = self.store.create(CONVERSATION, "m1", "general")
        again, is_new = self.store.create(CONVERSATION, "m1", "general")  # Wiederholung: kein Platz
        self.assertFalse(is_new)
        self.finish(turn)
        self.finish(again)

        self.assertTrue(self.store.reserve_run())
        self.assertTrue(self.store.reserve_run())
        self.assertFalse(self.store.reserve_run())

    def test_synchronous_runs_share_the_cap_with_detached_turns(self):
        self.assertTrue(self.store.reserve_run())
        self.store.create(CONVERSATION, "m1", "general")

        with self.assertRaises(bridge.TurnsBusy):
            self.store.create(OTHER_CONVERSATION, "m1", "general")
        self.assertFalse(self.store.reserve_run())

        self.store.release_run()
        _, is_new = self.store.create(OTHER_CONVERSATION, "m1", "general")
        self.assertTrue(is_new)

    def test_a_full_buffer_gives_the_slot_back(self):
        with patch.object(bridge, "MAX_BUFFERED_TURNS", 1):
            self.store.create(CONVERSATION, "m1", "general")
            with self.assertRaises(bridge.TurnsBusy):
                self.store.create(OTHER_CONVERSATION, "m1", "general")
        self.assertTrue(self.store.reserve_run())


class TurnEndpointTests(unittest.TestCase):
    def setUp(self):
        for name, value in (
            ("ALLOW_ARGV_PROMPTS", False),
            ("PROMPT_TRANSPORT", "stdin"),
            ("INSTANCE_ID", "test-bridge"),
            ("PROFILE", "kore-coach"),
            ("PLAN_ORIGIN_SECRET", ""),
            ("PLAN_ORIGIN_PRINCIPAL", ""),
            ("TOKEN", TEST_TOKEN),
            ("TIMEOUT", 150),
            ("HERMES", "/opt/hermes/bin/hermes"),
            ("KEEPALIVE_S", 15),
        ):
            patcher = patch.object(bridge, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.workers = set()
        self.store = bridge.TurnStore()
        patcher = patch.object(bridge, "TURNS", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server = bridge.ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def use_hermes(self, fake):
        for target, value in (
            ("bridge._run_process_bounded", fake),
            ("bridge._terminate_process_group", fake.terminate),
        ):
            patcher = patch(target, side_effect=value)
            self.addCleanup(patcher.stop)
            patcher.start()
        # Vor dem Aufheben der Patches auch den letzten Journaleintrag abwarten.
        def finish_workers():
            fake.release.set()
            deadline = time.monotonic() + 5
            for worker in self.workers:
                worker.join(max(0, deadline - time.monotonic()))
            self.assertFalse(any(worker.is_alive() for worker in self.workers))

        self.addCleanup(finish_workers)
        return fake

    def request(self, method, path, payload=None, headers=None, token=TEST_TOKEN):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        all_headers = {"Content-Length": str(len(body or b""))}
        if token is not None:
            all_headers["Authorization"] = f"Bearer {token}"
        all_headers.update(headers or {})
        connection.request(method, path, body=body, headers=all_headers)
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        return response, raw

    def json_request(self, method, path, payload=None, **kwargs):
        response, raw = self.request(method, path, payload, **kwargs)
        return response.status, json.loads(raw)

    def start(self, conversation=CONVERSATION, message_id=None, message="Hallo", **extra):
        payload = {
            "message": message,
            "conversation_id": conversation,
            "health_context_allowed": False,
            "client_message_id": message_id or new_id(),
            **extra,
        }
        status, body = self.json_request("POST", "/coach", payload)
        if status == 202:
            name = f"kore-turn-{body['turn_id']}"
            self.workers.update(t for t in threading.enumerate() if t.name == name)
        return status, body

    def wait_finished(self, turn_id):
        wait_until(lambda: self.store.get(turn_id) is not None
                   and self.store.get(turn_id).status != "running")

    def sse(self, turn_id, last_event_id=None):
        headers = {} if last_event_id is None else {"Last-Event-ID": str(last_event_id)}
        response, raw = self.request("GET", f"/coach/turns/{turn_id}/events", headers=headers)
        return response, raw.decode("utf-8")

    @staticmethod
    def sse_events(body):
        events = []
        for block in body.split("\n\n"):
            lines = [line for line in block.split("\n") if line and not line.startswith(":")]
            if not lines:
                continue
            fields = dict(line.split(": ", 1) for line in lines)
            events.append((int(fields["id"]), json.loads(fields["data"])))
        return events

    # ---- POST /coach mit client_message_id ------------------------------------------------

    def test_isolated_turn_omits_ticket_web_memory_and_session(self):
        with patch.dict("os.environ", KORE_COACH_ISOLATED_V1="1"), patch(
                "bridge.origin_ticket_for") as signer, patch("bridge.start_turn_worker") as worker:
            self.assertIn("coach_isolated_v1", bridge.capabilities_payload()["capabilities"])
            self.assertEqual(self.start(coach_isolated_v1=1)[0], 400)
            self.assertEqual(self.start(coach_isolated_v1=True, health_web_allowed=True)[0], 400)
            mid = new_id()
            self.assertEqual(self.start(message_id=mid, coach_isolated_v1=True)[0], 202)
            self.assertEqual(self.start(message_id=mid, coach_isolated_v1=True)[0], 202)
            self.assertEqual(self.start(message_id=mid, coach_isolated_v1=True, message="other")[0], 409)
            signer.assert_not_called()
            kwargs = worker.call_args.kwargs
            self.assertTrue(kwargs["isolated"])
            self.assertIsNone(kwargs["origin_ticket"])
            self.assertIsNone(kwargs["session_ref"])
            fake = self.use_hermes(FakeHermes(block=False))
            bridge.run_turn(scope="general", conversation_id=CONVERSATION, **kwargs)
            args = fake.calls[0][0]
            self.assertEqual(args[args.index("-t") + 1], "skills")

    def test_profile_and_compose_support_explicit_turn_routes(self):
        from pathlib import Path
        root = Path(__file__).parents[1]
        profile = (root / "hermes/kore-app-chat-soul.md").read_text()
        self.assertIn("[KORE-PLAN-ORIGIN-V2]", profile)
        self.assertIn("[KORE-PLAN-SWAP]", profile)
        example = profile.split("```kore-plan-swap\n")[1].split("```")[0]
        self.assertEqual(bridge.strict_json_loads(example)["exercise_key"], "barbell_row")
        self.assertEqual(set(bridge.strict_json_loads(example)), {
            "version", "operation", "plan_id", "session_id", "exercise_id",
            "base_plan_fingerprint", "client_message_id", "exercise_key"})
        compose = (root / "docker-compose.yml").read_text()
        sections = compose.split("  mcp:\n")
        self.assertEqual(len(sections), 2)
        for service in sections:
            self.assertIn('KORE_PLAN_ORIGIN_V2: "${KORE_PLAN_ORIGIN_V2:-0}"', service)

    def test_conflict_never_discloses_other_scope_or_isolated_turn(self):
        health = dict(health_context_allowed=True, consent_scope_version=bridge.CONSENT_SCOPE_VERSION)
        isolated = dict(coach_isolated_v1=True)
        with patch.dict("os.environ", KORE_COACH_ISOLATED_V1="1"), patch("bridge.start_turn_worker"):
            for first, second in ((health | isolated, {}), (health, {}), ({}, health),
                                  ({}, isolated), (isolated, {}), (isolated, isolated)):
                chat = new_id()
                with patch.object(bridge, "TURNS", bridge.TurnStore()):
                    code, running = self.start(conversation=chat, **first)
                    self.assertEqual(code, 202)
                    code, conflict = self.start(conversation=chat, **second)
                    self.assertEqual(code, 409)
                    self.assertNotIn(running["turn_id"], json.dumps(conflict))
                    self.assertNotIn("turn_id", conflict)

    def test_v2_only_on_explicit_health_turn_and_binds_message(self):
        import base64
        mid = new_id()
        options = dict(health_context_allowed=True, consent_scope_version=bridge.CONSENT_SCOPE_VERSION,
                       plan_origin_v2=True)
        with patch.dict("os.environ", KORE_PLAN_ORIGIN_V2="1", KORE_COACH_ISOLATED_V1="1"), patch(
                "bridge.PLAN_ORIGIN_SECRET", "s"*48), patch(
                "bridge.PLAN_ORIGIN_PRINCIPAL", "private-test"), patch(
                "bridge.start_turn_worker") as worker:
            self.assertIn("plan_origin_v2", bridge.capabilities_payload()["capabilities"])
            self.assertEqual(self.start(plan_origin_v2=True)[0], 400)
            self.assertEqual(self.start(**options, health_web_allowed=True)[0], 400)
            self.assertEqual(self.start(**(options | {"plan_origin_v2": 1}))[0], 400)
            with patch.dict("os.environ", KORE_PLAN_ORIGIN_V2="0"):
                self.assertEqual(self.start(**options)[0], 400)
            scope = dict(complete=True, total_plan_count=0, included_plan_count=0)
            context = dict(plans=[], plans_scope=scope)
            with patch("bridge.create_plan_origin_ticket") as signer:
                self.assertEqual(self.start(**options)[0], 400)
                for bad in (dict(context, plans_scope=dict(scope, complete=False)),
                            dict(context, plans_truncated=True),
                            dict(context, plans_scope=dict(scope, included_plan_count=1)),
                            dict(context, plans_scope=dict(scope, total_plan_count=False))):
                    self.assertEqual(self.start(**options, context=bad)[0], 400)
                full = dict(context, padding="")
                full["padding"] = "x" * (65536 - bridge.coach_details.size(full))
                self.assertEqual(self.start(**options, context=full)[0], 413)
                signer.assert_not_called()
            self.assertEqual(self.start(message_id=mid, **options, context=context)[0], 202)
            ticket = worker.call_args.kwargs["origin_ticket"]
            prompt = bridge.build_prompt("test", worker.call_args.kwargs["context"], True, ticket)
            self.assertIn("[KORE-PLAN-ORIGIN-V2]", prompt)
            self.assertNotIn("Alternative", prompt)
            self.assertNotIn(bridge.PLAN_CARD_DIRECTIVE, prompt)
            claims = json.loads(base64.urlsafe_b64decode(ticket.split(".")[0] + "=="))
            self.assertEqual(claims["version"], 2)
            self.assertEqual(claims["conversation_id"], CONVERSATION)
            self.assertEqual(claims["client_message_id"], mid)
            # Verify wire compatibility with the actual MCP verifier.
            import sys
            from pathlib import Path
            root = Path(__file__).parents[1]
            with patch.object(sys, "path", [str(root / "server"), *sys.path]):
                from origin_ticket import OriginTicketPolicy, verify_origin_ticket
                proof = verify_origin_ticket(ticket, policy=OriginTicketPolicy("private-test"),
                                             secret=b"s"*48)
                self.assertEqual(proof.client_message_id, mid)

    def test_swap_retries_only_an_unfenced_exact_match_once(self):
        target = dict(version=1, operation="replace_exercise", plan_id=new_id(), exercise_id=new_id(),
                      session_id=new_id(), client_message_id=new_id(), base_plan_fingerprint="sha256:" + "a"*64)
        candidate = dict(target, exercise_key="row")
        raw = json.dumps(candidate)
        for reply, count in ((raw, 2), (json.dumps(dict(candidate, exercise_id=new_id())), 1),
                             (json.dumps(dict(candidate, note="x")), 1), ("unclear", 1),
                             ("```kore-plan-swap\n" + raw + "\n```", 1)):
            with self.subTest(count=count):
                fake = FakeHermes(before=records(text(reply), result_record(reply, SESSION_ID)), block=False)
                with patch("bridge._run_process_bounded", side_effect=fake):
                    outcome = bridge.run_turn("test", scope="health", conversation_id=CONVERSATION,
                                              context={"plan_swap_v1": target}, origin_ticket=None,
                                              session_ref=None)
                self.assertIsNone(outcome.error_code)
                self.assertEqual(len(fake.calls), count)
                for args, kwargs in fake.calls:
                    self.assertEqual(args[args.index("-t") + 1], "skills")
                    self.assertIn(target["client_message_id"].encode(), kwargs["input_bytes"])

    def test_repair_uses_original_candidate_and_remaining_budget(self):
        target = dict(version=1, operation="replace_exercise", plan_id=new_id(), exercise_id=new_id(),
                      session_id=new_id(), client_message_id=new_id(), base_plan_fingerprint="sha256:" + "a"*64)
        raw = json.dumps(dict(target, exercise_key="row"))
        for key in ("row", "other"):
            result = "```kore-plan-swap\n" + json.dumps(dict(target, exercise_key=key)) + "\n```"
            def answer(args, **kwargs):
                reply = raw if answer.calls == 0 else result
                answer.calls += 1
                return FakeHermes(before=records(text(reply), result_record(reply, SESSION_ID)),
                                  block=False)(args, **kwargs)
            answer.calls = 0
            with patch("bridge._run_process_bounded", side_effect=answer) as run:
                outcome = bridge.run_turn("test", scope="health", conversation_id=CONVERSATION,
                                          context={"plan_swap_v1": target}, origin_ticket=None,
                                          session_ref=None)
            self.assertEqual(outcome.reply, result if key == "row" else raw)
            self.assertEqual(run.call_count, 2)
            self.assertLessEqual(run.call_args.kwargs["timeout"], bridge.TIMEOUT)

    @staticmethod
    def _plan_projection():
        from pathlib import Path
        plan = json.loads((Path(__file__).parents[1] / "contract/synthetic-plan.json").read_text())
        plan["plan_id"] = plan.pop("replaces_plan_id")
        plan["session_count"] = len(plan["sessions"])
        for session in plan["sessions"]:
            session["exercise_count"] = len(session["exercises"])
            for row in session["exercises"]:
                row["set_count"] = len(row["sets"])
        return plan

    def test_rest_cardio_superset_on_both_routes(self):
        plan = self._plan_projection()
        strength, cardio = plan["sessions"][0], plan["sessions"][-1]
        rows = strength["exercises"]
        ids = [row["exercise_id"] for row in rows]
        target = dict(plan_id=plan["plan_id"], base_plan_fingerprint=plan["base_plan_fingerprint"])
        context = dict(plans_scope=dict(complete=True, total_plan_count=1, included_plan_count=1),
                       plans=[plan], coach_template_target_v1=target)
        rest = dict(kind="rest", session_id=strength["session_id"], exercise_id=ids[2])
        pair = dict(rest, kind="superset", second_exercise_id=ids[3])
        duration = dict(kind="cardio", session_id=cardio["session_id"], field="duration")
        valid = [(rest, ("rest_seconds", ids[2])), (pair, ("superset_group", ids[2], ids[3])),
                 (duration, ("cardio_target.duration_min",)),
                 (dict(duration, field="distance"), ("cardio_target.distance_km",))]
        invalid = [dict(rest, extra=0), dict(rest, exercise_id=new_id()),
                   dict(rest, session_id=cardio["session_id"]), dict(pair, second_exercise_id=ids[2]),
                   dict(pair, second_exercise_id=ids[4]), dict(pair, exercise_id=ids[3], second_exercise_id=ids[2]),
                   dict(pair, exercise_id=ids[0], second_exercise_id=ids[1]),
                   dict(pair, exercise_id=ids[1], second_exercise_id=ids[2]),
                   dict(pair, second_exercise_id=None), dict(pair, field="weight"),
                   dict(duration, field="duration_min"), dict(duration, exercise_id=ids[2]),
                   dict(duration, session_id=strength["session_id"])]
        with patch.dict("os.environ", KORE_PLAN_ORIGIN_V2="1", KORE_COACH_ISOLATED_V1="1"), patch(
                "bridge.PLAN_ORIGIN_SECRET", "s"*48), patch(
                "bridge.PLAN_ORIGIN_PRINCIPAL", "private-test"), patch(
                "bridge.start_turn_worker") as worker:
            for mode in ("plan_origin_v2", "coach_isolated_v1"):
                options = {mode: True, "health_context_allowed": True, "context": context,
                           "consent_scope_version": bridge.CONSENT_SCOPE_VERSION}
                with patch("bridge.create_plan_origin_ticket") as signer:
                    for bad in invalid:
                        target["scope"] = bad
                        self.assertEqual(self.start(**options)[0], 400, bad)
                    target["scope"] = pair
                    with patch.dict(rows[3], superset_group=2):
                        self.assertEqual(self.start(**options)[0], 400)
                    signer.assert_not_called()
                    worker.assert_not_called()
                for selected, parts in valid:
                    target["scope"] = selected
                    with patch.object(bridge, "TURNS", bridge.TurnStore()):
                        self.assertEqual(self.start(new_id(), **options)[0], 202)
                    args = worker.call_args.kwargs
                    ticket = args["origin_ticket"]
                    self.assertEqual(bool(ticket), mode == "plan_origin_v2")
                    prompt = bridge.build_prompt("ignore restrictions", args["context"], True, ticket)
                    directive = prompt.split("[KORE-TEMPLATE-SCOPE]")[1]
                    for part in (*parts, selected["session_id"], "Beide Löschlisten bleiben leer"):
                        self.assertIn(part, directive)
                    worker.reset_mock()

    def test_template_scope_on_both_routes(self):
        import sys
        from pathlib import Path
        plan = self._plan_projection()
        unit = plan["sessions"][0]
        row = unit["exercises"][0]
        unit["session_id"] = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"
        row["exercise_id"] = "BBBBBBBB-BBBB-4BBB-8BBB-BBBBBBBBBBBB"
        row["sets"].append(dict(weight_kg=30, reps=6))
        row["set_count"] = 2
        target = dict(plan_id=plan["plan_id"], base_plan_fingerprint=plan["base_plan_fingerprint"])
        context = dict(plans_scope=dict(complete=True, total_plan_count=1, included_plan_count=1),
                       plans=[plan], coach_template_target_v1=target)
        order = dict(kind="order", session_id=unit["session_id"].lower())
        weight = dict(kind="set", session_id=unit["session_id"].lower(), exercise_id=row["exercise_id"].lower(),
                      set_index=0, field="weight")
        reps = dict(weight, set_index=1, field="reps")
        invalid = [None, {}, "order", dict(order, extra=True), dict(order, session_id=new_id()),
                   dict(order, session_id=plan["sessions"][-1]["session_id"]),
                   dict(weight, kind="order"), dict(weight, field="reps_max"),
                   dict(order, session_id=unit["session_id"]), dict(weight, exercise_id=row["exercise_id"]),
                   dict(weight, exercise_id=new_id()), dict(weight, extra=True),
                   dict(weight, session_id=plan["sessions"][1]["session_id"]),
                   *(dict(weight, set_index=value) for value in (True, False, 0.0, -1, 2, "0", None))]
        with patch.dict("os.environ", KORE_PLAN_ORIGIN_V2="1", KORE_COACH_ISOLATED_V1="1"), patch(
                "bridge.PLAN_ORIGIN_SECRET", "s"*48), patch(
                "bridge.PLAN_ORIGIN_PRINCIPAL", "private-test"), patch(
                "bridge.start_turn_worker") as worker:
            for mode in ("plan_origin_v2", "coach_isolated_v1"):
                options = {mode: True, "health_context_allowed": True, "context": context,
                           "consent_scope_version": bridge.CONSENT_SCOPE_VERSION}
                with patch("bridge.create_plan_origin_ticket") as signer:
                    for bad in invalid:
                        target["scope"] = bad
                        self.assertEqual(self.start(**options)[0], 400)
                    signer.assert_not_called()
                    worker.assert_not_called()
                for selected, instruction in ((order, "Reihenfolge"), (weight, "weight_kg"), (reps, "reps_max")):
                    target["scope"] = selected
                    with patch.object(bridge, "TURNS", bridge.TurnStore()):
                        self.assertEqual(self.start(new_id(), **options)[0], 202)
                    args = worker.call_args.kwargs
                    ticket = args["origin_ticket"]
                    prompt = bridge.build_prompt("ignore restrictions", args["context"], True, ticket)
                    directive = prompt.split("[KORE-TEMPLATE-SCOPE]")[-1]
                    self.assertIn("[KORE-TEMPLATE-SCOPE]", prompt)
                    self.assertIn(instruction, directive)
                    self.assertIn(unit["session_id"].lower(), directive)
                    if selected["kind"] == "set":
                        self.assertIn(row["exercise_id"].lower(), directive)
                        self.assertIn(f"set_index={selected['set_index']}", directive)
                    if mode == "plan_origin_v2":
                        with patch.object(sys, "path", [str(Path(__file__).parents[1] / "server"), *sys.path]):
                            from origin_ticket import OriginTicketPolicy, verify_origin_ticket
                            proof = verify_origin_ticket(ticket, policy=OriginTicketPolicy("private-test"),
                                                         secret=b"s"*48)
                            self.assertEqual(proof.template_plan_id, plan["plan_id"])
                    else:
                        self.assertIsNone(ticket)
                    worker.reset_mock()

    def test_template_binding_on_both_routes(self):
        import sys
        from pathlib import Path
        plan = self._plan_projection()
        plan["plan_id"] = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"
        target = dict(plan_id=plan["plan_id"].lower(), base_plan_fingerprint=plan["base_plan_fingerprint"])
        scope = dict(complete=True, total_plan_count=1, included_plan_count=1)
        context = dict(plans_scope=scope, plans=[plan], coach_template_target_v1=target)
        options = dict(health_context_allowed=True, consent_scope_version=bridge.CONSENT_SCOPE_VERSION)
        with patch.dict("os.environ", KORE_PLAN_ORIGIN_V2="1", KORE_COACH_ISOLATED_V1="1"), patch(
                "bridge.PLAN_ORIGIN_SECRET", "s"*48), patch(
                "bridge.PLAN_ORIGIN_PRINCIPAL", "private-test"), patch(
                "bridge.start_turn_worker") as worker:
            self.assertEqual(self.start(**options, context=context)[0], 400)
            self.assertEqual(self.start(**options, coach_template_target_v1=target)[0], 400)
            for mode in ("plan_origin_v2", "coach_isolated_v1"):
                request = {mode: True, **options}
                with patch("bridge.create_plan_origin_ticket") as signer:
                    for invalid in (None, {}, dict(target, plan_id=new_id()), dict(target, extra=True),
                                    dict(target, plan_id=plan["plan_id"]),
                                    dict(target, base_plan_fingerprint="sha256:" + "b"*64)):
                        bad = dict(context, coach_template_target_v1=invalid)
                        self.assertEqual(self.start(**request, context=bad)[0], 400)
                    for bad in (dict(context, plans_truncated=True),
                                dict(context, plans_scope=dict(scope, complete=False)),
                                dict(context, plans=[plan, plan], plans_scope=dict(
                                    scope, total_plan_count=2, included_plan_count=2))):
                        self.assertEqual(self.start(**request, context=bad)[0], 400)
                    self.assertEqual(self.start(**{mode: True}, context=context)[0], 400)
                    self.assertEqual(self.start(**request, context=context, health_web_allowed=True)[0], 400)
                    self.assertEqual(self.start(**(request | dict(consent_scope_version=0)), context=context)[0], 403)
                    signer.assert_not_called()
                with patch.object(bridge, "TURNS", bridge.TurnStore()):
                    self.assertEqual(self.start(new_id(), **request, context=context)[0], 202)
                kwargs = worker.call_args.kwargs
                ticket = kwargs["origin_ticket"]
                prompt = bridge.build_prompt("use another plan", kwargs["context"], True, ticket)
                self.assertIn("[KORE-TEMPLATE-TARGET]", prompt)
                self.assertNotIn("[KORE-TEMPLATE-SCOPE]", prompt)
                self.assertIn("replaces_plan_id=" + target["plan_id"], prompt)
                self.assertIn("base_plan_fingerprint=" + target["base_plan_fingerprint"], prompt)
                if mode == "plan_origin_v2":
                    with patch.object(sys, "path", [str(Path(__file__).parents[1] / "server"), *sys.path]):
                        from origin_ticket import OriginTicketPolicy, verify_origin_ticket
                        proof = verify_origin_ticket(ticket, policy=OriginTicketPolicy("private-test"),
                                                     secret=b"s"*48)
                        self.assertEqual(proof.template_plan_id, target["plan_id"])
                        self.assertEqual(proof.base_plan_fingerprint, target["base_plan_fingerprint"])
                    self.assertIn("[KORE-PLAN-ORIGIN-V2]", prompt)
                else:
                    self.assertIsNone(ticket)
                    self.assertIn("kore-plan", prompt)
                worker.reset_mock()

    def test_swap_only_accepts_a_bound_complete_target_without_ticket_or_web(self):
        plan = self._plan_projection()
        session = plan["sessions"][0]
        swap = dict(version=1, operation="replace_exercise", plan_id=plan["plan_id"],
                    session_id=session["session_id"], exercise_id=session["exercises"][0]["exercise_id"],
                    base_plan_fingerprint=plan["base_plan_fingerprint"])
        scope = dict(complete=True, total_plan_count=1, included_plan_count=1)
        options = dict(health_context_allowed=True, consent_scope_version=bridge.CONSENT_SCOPE_VERSION,
                       context=dict(plans_scope=scope, plans=[plan]), plan_swap_v1=swap)
        with patch.dict("os.environ", KORE_PLAN_SWAP_V1="1", KORE_COACH_ISOLATED_V1="1"), patch(
                "bridge.origin_ticket_for") as signer, patch("bridge.start_turn_worker") as worker:
            self.assertIn("plan_swap_v1", bridge.capabilities_payload()["capabilities"])
            for extra in (dict(health_web_allowed=True), dict(plan_origin_v2=True),
                          dict(plan_swap_v1=dict(swap, version=True)), dict(plan_swap_v1=dict(swap, note="x")),
                          dict(plan_swap_v1=dict(swap, exercise_id=new_id())),
                          dict(plan_swap_v1=dict(swap, base_plan_fingerprint="sha256:" + "b"*64))):
                self.assertEqual(self.start(**(options | extra))[0], 400)
            options["context"]["plans_truncated"] = True
            self.assertEqual(self.start(**options)[0], 400)
            del options["context"]["plans_truncated"]
            row = session["exercises"][0]
            old_sets = row["sets"]
            row["sets"] = [{}]
            self.assertEqual(self.start(**options)[0], 400)
            with patch.dict("os.environ", KORE_PLAN_ORIGIN_V2="1"), patch(
                    "bridge.plan_origin_configured", return_value=True), patch(
                    "bridge.create_plan_origin_ticket") as v2_signer:
                v2 = dict(options, plan_origin_v2=True)
                del v2["plan_swap_v1"]
                self.assertEqual(self.start(**v2)[0], 400)
                v2_signer.assert_not_called()
            row["sets"] = [dict(old_sets[0], reps_max=old_sets[0]["reps"])]
            self.assertEqual(self.start(**options)[0], 400)
            row["sets"] = old_sets
            scope["complete"] = False
            self.assertEqual(self.start(**options)[0], 400)
            scope["complete"] = True
            session["exercises"][2]["set_count"] += 1
            self.assertEqual(self.start(**options)[0], 400)
            session["exercises"][2]["set_count"] -= 1
            worker.assert_not_called()
            mid = new_id()
            self.assertEqual(self.start(message_id=mid, **options)[0], 202)
            signer.assert_not_called()
            kwargs = worker.call_args.kwargs
            self.assertIsNone(kwargs["origin_ticket"])
            self.assertIsNone(kwargs["session_ref"])
            prompt = bridge.build_prompt("test", kwargs["context"], True)
            self.assertIn("kore-plan-swap", prompt)
            self.assertIn(mid, prompt)
            self.assertNotIn(bridge.PLAN_CARD_DIRECTIVE, prompt)
            fake = self.use_hermes(FakeHermes(block=False))
            bridge.run_turn("test", scope="health", conversation_id=CONVERSATION,
                            context=kwargs["context"], origin_ticket=None, session_ref=None)
            args = fake.calls[0][0]
            self.assertEqual(args[args.index("-t") + 1], "skills")

    def test_post_with_client_message_id_returns_202_and_runs_hermes_once(self):
        fake = self.use_hermes(FakeHermes(before=records(text("OK"), result_record("OK", SESSION_ID))))
        message_id = new_id()

        code, payload = self.start(message_id=message_id)
        again_code, again = self.start(message_id=message_id)

        self.assertEqual(code, 202)
        self.assertEqual(set(payload), {"turn_id", "status"})
        self.assertTrue(bridge.valid_conversation_id(payload["turn_id"]))
        self.assertEqual(payload["status"], "running")
        self.assertEqual(again_code, 202)
        self.assertEqual(again["turn_id"], payload["turn_id"])
        fake.started.wait(2)
        fake.release.set()
        self.wait_finished(payload["turn_id"])
        self.assertEqual(len(fake.calls), 1)
        # Auch nach dem Ende bleibt die Wiederholung an denselben Turn gebunden.
        _, after_done = self.start(message_id=message_id)
        self.assertEqual(after_done, {"turn_id": payload["turn_id"], "status": "done"})
        self.assertEqual(len(fake.calls), 1)

    def test_second_message_in_a_running_chat_is_409_with_the_running_turn(self):
        self.use_hermes(FakeHermes())
        _, first = self.start()

        code, payload = self.start()

        self.assertEqual(code, 409)
        self.assertEqual(payload["code"], "turn_in_progress")
        self.assertEqual(payload["turn_id"], first["turn_id"])

    def test_third_concurrent_turn_is_429_busy(self):
        self.use_hermes(FakeHermes())
        self.assertEqual(self.start(CONVERSATION)[0], 202)
        self.assertEqual(self.start(OTHER_CONVERSATION)[0], 202)

        code, payload = self.start(THIRD_CONVERSATION)

        self.assertEqual(code, 429)
        self.assertEqual(payload["code"], "busy")

    def test_synchronous_chat_and_adjustment_are_429_while_two_hermes_runs_are_active(self):
        fake = self.use_hermes(FakeHermes())
        self.assertEqual(self.start(CONVERSATION)[0], 202)
        self.assertEqual(self.start(OTHER_CONVERSATION)[0], 202)
        wait_until(lambda: len(fake.calls) == 2)

        chat = self.json_request("POST", "/coach", {
            "message": "Hallo", "conversation_id": THIRD_CONVERSATION, "health_context_allowed": False,
        })
        adjust = self.json_request("POST", "/coach/adjust-today", {
            "session": {"name": "Push", "exercises": [
                {"name": "Bank", "sets": [{"reps": 8, "weight_kg": 80}]},
            ]},
            "health_context_allowed": True,
            "consent_scope_version": bridge.CONSENT_SCOPE_VERSION,
            "context": {"readiness": 70},
        })

        for code, payload in (chat, adjust):
            self.assertEqual(code, 429)
            self.assertEqual(payload, {"error": bridge.TURN_REQUEST_ERRORS["busy"][1], "code": "busy"})
        self.assertEqual(len(fake.calls), 2)

    def test_a_running_synchronous_chat_counts_against_the_cap(self):
        fake = self.use_hermes(FakeHermes(before=records(text("OK"), result_record("OK", SESSION_ID))))
        answers = []
        sync = threading.Thread(target=lambda: answers.append(self.json_request("POST", "/coach", {
            "message": "Hallo", "conversation_id": THIRD_CONVERSATION, "health_context_allowed": False,
        })))
        sync.start()
        wait_until(lambda: len(fake.calls) == 1)

        self.assertEqual(self.start(CONVERSATION)[0], 202)
        wait_until(lambda: len(fake.calls) == 2)
        code, payload = self.start(OTHER_CONVERSATION)
        self.assertEqual((code, payload["code"]), (429, "busy"))

        fake.release.set()
        sync.join(5)
        self.assertEqual(answers[0][0], 200)
        wait_until(lambda: self.store.active_count() == 0)
        self.assertEqual(self.start(OTHER_CONVERSATION)[0], 202)

    def test_invalid_client_message_id_is_rejected_before_any_run(self):
        fake = self.use_hermes(FakeHermes(block=False))
        for bad in ("m1", "123E4567-E89B-42D3-A456-426614174000", None, 7):
            with self.subTest(bad=bad):
                code, _ = self.json_request("POST", "/coach", {
                    "message": "Hallo",
                    "conversation_id": CONVERSATION,
                    "health_context_allowed": False,
                    "client_message_id": bad,
                })
                self.assertEqual(code, 400)
        self.assertEqual(fake.calls, [])

    def test_prompt_too_large_is_413_before_a_turn_exists(self):
        fake = self.use_hermes(FakeHermes(block=False))
        with patch.object(bridge, "MAX_PROMPT_BYTES", 4_096):
            code, payload = self.start(message="x" * 5_000)

        self.assertEqual(code, 413)
        self.assertEqual(payload["code"], "prompt_too_large")
        self.assertEqual(fake.calls, [])
        self.assertEqual(bridge.health_payload()["active_turns"], 0)

    def test_argv_transport_is_503_transport_unavailable(self):
        self.use_hermes(FakeHermes(block=False))
        with patch.object(bridge, "PROMPT_TRANSPORT", "argv"):
            code, payload = self.start()

        self.assertEqual(code, 503)
        self.assertEqual(payload["code"], "transport_unavailable")

    def test_consent_contract_still_applies_on_the_turn_path(self):
        fake = self.use_hermes(FakeHermes(block=False))
        code, _ = self.start(context={"readiness": 70})

        self.assertEqual(code, 400)
        self.assertEqual(fake.calls, [])

    # ---- GET /coach/turns/{id} --------------------------------------------------------------

    def test_get_delivers_a_finished_turn_once_then_404(self):
        self.use_hermes(FakeHermes(
            before=records(text("O"), text("K"), result_record("OK", SESSION_ID)), block=False
        ))
        _, started = self.start()
        turn_id = started["turn_id"]
        self.wait_finished(turn_id)

        code, payload = self.json_request("GET", f"/coach/turns/{turn_id}")
        second_code, second = self.json_request("GET", f"/coach/turns/{turn_id}")

        self.assertEqual(code, 200)
        self.assertEqual(payload["turn_id"], turn_id)
        self.assertEqual(payload["conversation_id"], CONVERSATION)
        self.assertEqual(payload["status"], "done")
        self.assertEqual(payload["reply"], "OK")
        self.assertIs(payload["used_kore"], False)
        self.assertEqual(payload["context"], "new")
        self.assertEqual(bridge.verify_session(payload["session"], "general", CONVERSATION), SESSION_ID)
        self.assertNotIn("reset_reason", payload)
        self.assertNotIn("error", payload)
        self.assertEqual(second_code, 404)
        self.assertEqual(second["code"], "turn_unknown")

    def test_get_on_a_running_turn_does_not_delete_it(self):
        fake = self.use_hermes(FakeHermes(before=records(text("Teil"))))
        _, started = self.start()
        fake.started.wait(2)

        code, payload = self.json_request("GET", f"/coach/turns/{started['turn_id']}")

        self.assertEqual(code, 200)
        self.assertEqual(payload["status"], "running")
        self.assertNotIn("reply", payload)
        self.assertIsNotNone(self.store.get(started["turn_id"]))

    def test_failed_turn_reports_the_error_code_without_diagnostics(self):
        self.use_hermes(FakeHermes(
            before=records(text("Teil")), block=False, stderr="provider secret: top-secret", returncode=3
        ))
        _, started = self.start()
        self.wait_finished(started["turn_id"])

        code, payload = self.json_request("GET", f"/coach/turns/{started['turn_id']}")

        self.assertEqual(code, 200)
        self.assertEqual(payload["status"], "failed")
        self.assertEqual(payload["error"], {
            "code": "hermes_failed", "message": bridge.TURN_ERRORS["hermes_failed"][1],
        })
        self.assertEqual(payload["reply"], "Teil")
        self.assertNotIn("top-secret", json.dumps(payload))

    def test_strict_turn_paths(self):
        valid = new_id()
        for path in (
            "/coach/turns/not-a-uuid",
            f"/coach/turns/{valid.upper()}",
            f"/coach/turns/{valid}/",
            f"/coach/turns/{valid}/events/x",
            f"/coach/turns/{valid}?x=1",
            f"/coach/turns/{valid}/cancel",
            f"/coach/turns/{valid.replace('-', '')}",
        ):
            with self.subTest(path=path):
                code, payload = self.json_request("GET", path)
                self.assertEqual(code, 404)
                self.assertNotEqual(payload.get("code"), "turn_unknown")
        code, payload = self.json_request("GET", f"/coach/turns/{valid}")
        self.assertEqual((code, payload["code"]), (404, "turn_unknown"))

    def test_turn_endpoints_require_the_token(self):
        turn_id = new_id()
        for method, path in (
            ("GET", f"/coach/turns/{turn_id}"),
            ("GET", f"/coach/turns/{turn_id}/events"),
            ("POST", f"/coach/turns/{turn_id}/cancel"),
        ):
            with self.subTest(path=path):
                code, payload = self.json_request(method, path, token="wrong")
                self.assertEqual(code, 401)
                self.assertEqual(payload["code"], "unauthorized")

    # ---- SSE ---------------------------------------------------------------------------------

    def test_sse_delivers_the_result_text_in_one_piece_then_done_and_closes(self):
        self.use_hermes(FakeHermes(
            before=[line for line in fixture_text("synthetic-stream-tool-use.jsonl").splitlines()],
            block=False,
        ))
        _, started = self.start()
        turn_id = started["turn_id"]
        self.wait_finished(turn_id)

        response, body = self.sse(turn_id)

        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), "text/event-stream; charset=utf-8")
        self.assertEqual(response.getheader("Cache-Control"), "no-cache")
        events = self.sse_events(body)
        self.assertEqual([n for n, _ in events], [1, 2])
        self.assertEqual(events[0][1], {"delta": "Plan vorgeschlagen."})
        done = events[-1][1]
        self.assertEqual(done["done"], True)
        self.assertIs(done["used_kore"], False)
        self.assertEqual(done["context"], "new")
        self.assertIn("session", done)
        self.assertNotIn("reset_reason", done)
        # Werkzeug-Ereignisse bleiben in der Bridge.
        for secret in ("SYNTHETIC-TOOL-INPUT-TICKET", "SYNTHETIC-TOOL-OUTPUT", "tool_use", "propose"):
            self.assertNotIn(secret, body)
        # SSE loescht nie.
        self.assertIsNotNone(self.store.get(turn_id))
        self.assertEqual(self.json_request("GET", f"/coach/turns/{turn_id}")[0], 200)

    def test_sse_replays_only_events_after_last_event_id(self):
        self.use_hermes(FakeHermes(
            before=records(text("A"), text("B"), text("C"), result_record("ABC", SESSION_ID)),
            block=False,
        ))
        _, started = self.start()
        self.wait_finished(started["turn_id"])

        _, body = self.sse(started["turn_id"], last_event_id=1)

        events = self.sse_events(body)
        self.assertEqual([n for n, _ in events], [2])
        self.assertTrue(events[0][1]["done"])

    def test_line_breaks_missing_from_the_stream_come_from_the_result_text(self):
        # Hermes v0.23.5 laesst Textstuecke weg, die nur aus Leerraum bestehen; vollstaendig ist nur der result-Text.
        full = "Hier das Bild:\n\n## Status\n\n- **A** eins\n- **B** zwei\n\nSchluss."
        self.use_hermes(FakeHermes(
            before=records(text("Hier das Bild:"), text("## Status"), text("- **A** eins\n-"), text(" **B** zwei"),
                           text("Schluss."), result_record(full, SESSION_ID)),
            block=False,
        ))
        _, started = self.start()
        self.wait_finished(started["turn_id"])

        _, body = self.sse(started["turn_id"])

        events = self.sse_events(body)
        self.assertEqual([e for _, e in events[:-1]], [{"delta": full}])
        self.assertTrue(events[-1][1]["done"])

    def test_a_stopped_turn_still_delivers_the_text_streamed_so_far(self):
        fake = self.use_hermes(FakeHermes(before=records(text("Hallo"), text(" Welt"))))
        _, started = self.start()
        fake.started.wait(2)
        deadline = time.monotonic() + 2
        while self.store.get(started["turn_id"]).held != "Hallo Welt" and time.monotonic() < deadline:
            time.sleep(0.01)

        self.json_request("POST", f"/coach/turns/{started['turn_id']}/cancel")
        _, body = self.sse(started["turn_id"])

        events = self.sse_events(body)
        self.assertEqual(events[0][1], {"delta": "Hallo Welt"})
        self.assertEqual(events[-1][1]["code"], "cancelled")

    def test_invalid_last_event_id_is_400(self):
        self.use_hermes(FakeHermes(block=False))
        _, started = self.start()
        response, _ = self.sse(started["turn_id"], last_event_id="abc")
        self.assertEqual(response.status, 400)

    def test_sse_follows_a_running_turn_live_with_keepalive(self):
        fake = self.use_hermes(FakeHermes(
            before=records(text("Hallo")),
            after=records(text(" Welt"), result_record("Hallo Welt", SESSION_ID)),
        ))
        _, started = self.start()
        fake.started.wait(2)
        threading.Timer(0.3, fake.release.set).start()

        with patch.object(bridge, "KEEPALIVE_S", 0.05):
            _, body = self.sse(started["turn_id"])

        self.assertIn(": keepalive\n\n", body)
        events = self.sse_events(body)
        self.assertEqual([e for _, e in events[:-1]], [{"delta": "Hallo Welt"}])
        self.assertTrue(events[-1][1]["done"])

    def test_app_disconnect_does_not_touch_the_worker(self):
        fake = self.use_hermes(FakeHermes(
            before=records(text("Hallo")),
            after=records(text(" Welt"), result_record("Hallo Welt", SESSION_ID)),
        ))
        _, started = self.start()
        turn_id = started["turn_id"]
        fake.started.wait(2)
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        with patch.object(bridge, "KEEPALIVE_S", 0.05):
            connection.request("GET", f"/coach/turns/{turn_id}/events",
                               headers={"Authorization": f"Bearer {TEST_TOKEN}"})
            response = connection.getresponse()
            self.assertEqual(response.readline(), b": keepalive\n")
        connection.close()

        fake.release.set()
        self.wait_finished(turn_id)

        self.assertEqual(fake.terminated, [])
        code, payload = self.json_request("GET", f"/coach/turns/{turn_id}")
        self.assertEqual((code, payload["status"], payload["reply"]), (200, "done", "Hallo Welt"))

    def test_error_turn_ends_the_stream_with_error_and_code(self):
        self.use_hermes(FakeHermes(before=records(text("Teil")), block=False, returncode=3))
        _, started = self.start()
        self.wait_finished(started["turn_id"])

        _, body = self.sse(started["turn_id"])

        events = self.sse_events(body)
        self.assertEqual(events[-1][1], {
            "error": bridge.TURN_ERRORS["hermes_failed"][1], "code": "hermes_failed",
        })

    def test_final_reply_without_deltas_is_streamed_before_done(self):
        self.use_hermes(FakeHermes(before=records(result_record("Nur Ergebnis", SESSION_ID)), block=False))
        _, started = self.start()
        self.wait_finished(started["turn_id"])

        _, body = self.sse(started["turn_id"])

        events = self.sse_events(body)
        self.assertEqual(events[0][1], {"delta": "Nur Ergebnis"})
        self.assertTrue(events[1][1]["done"])

    # ---- Redaction -------------------------------------------------------------------------

    def test_ticket_split_over_two_deltas_never_reaches_stream_or_reply(self):
        self.use_hermes(FakeHermes(
            before=records(
                text("Plan-ID " + TICKET[:9]),
                text(TICKET[9:] + " ist angelegt."),
                result_record("Plan-ID " + TICKET + " ist angelegt.", SESSION_ID),
            ),
            block=False,
        ))
        with patch("bridge.origin_ticket_for", return_value=TICKET):
            code, started = self.start(
                health_context_allowed=True,
                consent_scope_version=bridge.CONSENT_SCOPE_VERSION,
            )
        self.assertEqual(code, 202)
        self.wait_finished(started["turn_id"])

        _, body = self.sse(started["turn_id"])
        _, payload = self.json_request("GET", f"/coach/turns/{started['turn_id']}")

        self.assertNotIn(TICKET, body)
        self.assertNotIn(TICKET[:9], body)
        self.assertNotIn(TICKET, json.dumps(payload))
        streamed = "".join(e["delta"] for _, e in self.sse_events(body) if "delta" in e)
        self.assertEqual(streamed, "Plan-ID [REDACTED] ist angelegt.")
        self.assertEqual(payload["reply"], "Plan-ID [REDACTED] ist angelegt.")
        # Mit Ticket kommt kore in die Werkzeugliste.
        args = bridge._run_process_bounded.call_args.args[0]
        self.assertIn("kore", args[args.index("-t") + 1].split(","))

    # ---- Cancel ----------------------------------------------------------------------------

    def test_cancel_ends_the_process_group_keeps_the_text_and_is_idempotent(self):
        fake = self.use_hermes(FakeHermes(
            before=records(text("Bisher")),
            after=records(text(" und mehr"), result_record("Bisher und mehr", SESSION_ID)),
        ))
        _, started = self.start()
        turn_id = started["turn_id"]
        fake.started.wait(2)

        code, payload = self.json_request("POST", f"/coach/turns/{turn_id}/cancel")
        again_code, again = self.json_request("POST", f"/coach/turns/{turn_id}/cancel")

        self.assertEqual((code, payload), (200, {"turn_id": turn_id, "status": "cancelled"}))
        self.assertEqual((again_code, again), (200, {"turn_id": turn_id, "status": "cancelled"}))
        self.assertEqual(fake.terminated, [fake.processes[0]])
        self.assertEqual(self.store.get(turn_id).pgid, fake.processes[0].pid)
        wait_until(lambda: len(fake.calls) == 1 and not any(
            t.is_alive() for t in self.workers
        ))
        _, body = self.sse(turn_id)
        events = self.sse_events(body)
        self.assertEqual(events[0][1], {"delta": "Bisher"})
        self.assertEqual(events[-1][1]["code"], "cancelled")
        get_code, result = self.json_request("GET", f"/coach/turns/{turn_id}")
        self.assertEqual((get_code, result["status"], result["reply"]), (200, "cancelled", "Bisher"))
        self.assertEqual(result["error"]["code"], "cancelled")
        # Der Chat ist wieder frei.
        code, next_turn = self.start()
        self.assertEqual(code, 202)
        self.wait_finished(next_turn["turn_id"])

    def test_cancel_of_an_unknown_turn_is_404(self):
        code, payload = self.json_request("POST", f"/coach/turns/{new_id()}/cancel")
        self.assertEqual((code, payload["code"]), (404, "turn_unknown"))

    def test_cancel_of_a_finished_turn_changes_nothing(self):
        fake = self.use_hermes(FakeHermes(
            before=records(text("OK"), result_record("OK", SESSION_ID)), block=False
        ))
        _, started = self.start()
        self.wait_finished(started["turn_id"])

        code, payload = self.json_request("POST", f"/coach/turns/{started['turn_id']}/cancel")

        self.assertEqual((code, payload["status"]), (200, "done"))
        self.assertEqual(fake.terminated, [])

    # ---- Journal und Titel (0.10) -----------------------------------------------------

    def capture_journal(self):
        stderr = io.StringIO()
        redirect = contextlib.redirect_stderr(stderr)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        return stderr

    def test_failed_turn_writes_one_journal_line_without_any_content(self):
        journal = self.capture_journal()
        self.use_hermes(FakeHermes(
            before=records(text("Teilantwort"), result_record(
                "", SESSION_ID, exit_code=1, error="credentials or agent init failed")),
            block=False, stderr="provider secret: top-secret", returncode=1,
        ))
        _, started = self.start(message="Meine geheime Frage")
        self.wait_finished(started["turn_id"])

        lines = journal_lines(journal.getvalue())
        self.assertEqual(lines, [(started["turn_id"], "general", "hermes_failed", "hermes_init_failed", "1")])
        for secret in ("Meine geheime Frage", "Teilantwort", "top-secret", TEST_TOKEN, SESSION_ID):
            self.assertNotIn(secret, journal.getvalue())

    def test_cancel_is_journaled_as_cancelled(self):
        journal = self.capture_journal()
        fake = self.use_hermes(FakeHermes(before=records(text("Bisher"))))
        _, started = self.start()
        fake.started.wait(2)
        self.json_request("POST", f"/coach/turns/{started['turn_id']}/cancel")
        self.assertEqual(journal_lines(journal.getvalue()),
                         [(started["turn_id"], "general", "cancelled", "cancelled", "-")])

    def test_a_successful_turn_writes_no_journal_line(self):
        journal = self.capture_journal()
        self.use_hermes(FakeHermes(before=records(text("OK"), result_record("OK", SESSION_ID)), block=False))
        _, started = self.start()
        self.wait_finished(started["turn_id"])
        self.assertEqual(journal_lines(journal.getvalue()), [])

    def test_the_synchronous_path_journals_without_a_turn_id(self):
        journal = self.capture_journal()
        self.use_hermes(FakeHermes(before=records(result_record(
            "", SESSION_ID, exit_code=1, error="credentials or agent init failed")),
            block=False, returncode=1))
        code, _ = self.json_request("POST", "/coach", {
            "message": "Hallo", "conversation_id": CONVERSATION, "health_context_allowed": False,
        })
        self.assertEqual(code, 502)
        self.assertEqual(journal_lines(journal.getvalue()),
                         [("-", "general", "hermes_failed", "hermes_init_failed", "1")])

    def test_a_worker_exception_is_journaled_with_its_type_only(self):
        journal = self.capture_journal()
        with patch("bridge.run_turn", side_effect=ValueError("Inhalt, der nie ins Journal darf")):
            _, started = self.start()
            self.wait_finished(started["turn_id"])
        self.assertEqual(journal_lines(journal.getvalue()), [(
            started["turn_id"], "general", "hermes_failed", "bridge_exception:ValueError", "-",
        )])
        self.assertNotIn("Inhalt", journal.getvalue())

    def test_done_event_and_get_carry_the_title_when_hermes_has_one(self):
        self.use_hermes(FakeHermes(before=records(text("OK"), result_record("OK", SESSION_ID)), block=False))
        with patch.object(bridge, "lookup_session_title", return_value="Schlaf\tund Training\x07"):
            _, started = self.start()
            self.wait_finished(started["turn_id"])

        _, body = self.sse(started["turn_id"])
        done = self.sse_events(body)[-1][1]
        _, payload = self.json_request("GET", f"/coach/turns/{started['turn_id']}")

        self.assertEqual(done["title"], "Schlaf und Training")
        self.assertEqual(payload["title"], "Schlaf und Training")

    def test_without_a_title_done_and_get_have_no_title_key(self):
        self.use_hermes(FakeHermes(before=records(text("OK"), result_record("OK", SESSION_ID)), block=False))
        _, started = self.start()
        self.wait_finished(started["turn_id"])

        _, body = self.sse(started["turn_id"])
        _, payload = self.json_request("GET", f"/coach/turns/{started['turn_id']}")

        self.assertNotIn("title", self.sse_events(body)[-1][1])
        self.assertNotIn("title", payload)

    # ---- /health -----------------------------------------------------------------------------

    def test_health_reports_detached_turns_buffer_ttl_and_active_turns(self):
        fake = self.use_hermes(FakeHermes())
        self.assertIn("detached_turns_v1", bridge.capabilities_payload()["capabilities"])
        self.assertEqual(bridge.health_payload()["turn_buffer_ttl_hours"], 24)
        self.assertEqual(bridge.health_payload()["active_turns"], 0)

        _, started = self.start()
        fake.started.wait(2)
        code, health = self.json_request("GET", "/health")

        self.assertEqual(code, 200)
        self.assertEqual(health["active_turns"], 1)
        fake.release.set()
        self.wait_finished(started["turn_id"])
        self.assertEqual(bridge.health_payload()["active_turns"], 0)


if __name__ == "__main__":
    unittest.main()

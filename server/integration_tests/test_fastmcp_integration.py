from __future__ import annotations

import importlib
import importlib.util
import logging
import json
from unittest.mock import patch
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import fastmcp
from fastmcp import Client
from fastmcp.exceptions import McpError
from rich.logging import RichHandler


SERVER_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_ROOT))


class _RecordCollector(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


class FastMCPIntegrationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.secret_text = secrets.token_urlsafe(48)
        os.environ.update(
            {
                "KORE_DB_PATH": str(Path(cls.temp_dir.name) / "mcp.db"),
                "KORE_INSTANCE_ID": "mcp-integration",
                "KORE_MCP_TOKEN": secrets.token_urlsafe(32),
                "KORE_MCP_CLIENT_ID": "integration",
                "KORE_PLAN_ORIGIN_PRINCIPAL": "private-mcp",
                "KORE_PLAN_ORIGIN_SECRET": cls.secret_text,
                "KORE_PLAN_ORIGIN_MAX_TTL_SECONDS": "300",
                "KORE_PLAN_ORIGIN_CLOCK_SKEW_SECONDS": "5",
            }
        )
        os.environ.pop("FASTMCP_LOG_LEVEL", None)
        # Simulate the dangerous import order: FastMCP already configured a
        # permissive Rich logger, then logging was disabled without removing it.
        fastmcp.settings.log_enabled = False
        fastmcp.settings.log_level = "DEBUG"
        fastmcp.settings.enable_rich_logging = True
        fastmcp.settings.enable_rich_tracebacks = True
        legacy_root_rich_handler = RichHandler(rich_tracebacks=True)
        legacy_root_rich_handler.setLevel(logging.DEBUG)
        logging.getLogger().addHandler(legacy_root_rich_handler)
        for namespace in ("", "fastmcp", "mcp"):
            logger = logging.getLogger(namespace)
            logger.setLevel(logging.DEBUG)
            for handler in logger.handlers:
                handler.setLevel(logging.DEBUG)
        for name in ("mcp_server", "store", "models", "origin_ticket"):
            sys.modules.pop(name, None)
        cls.mcp_server = importlib.import_module("mcp_server")
        cls.store = importlib.import_module("store")
        cls.origin_ticket = importlib.import_module("origin_ticket")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp_dir.cleanup()

    @classmethod
    def ticket(cls, conversation_id: str | None = None) -> tuple[str, str]:
        now = int(time.time())
        conversation_id = conversation_id or str(uuid.uuid4())
        return (
            cls.origin_ticket.issue_origin_ticket(
                secret=cls.secret_text.encode("utf-8"),
                conversation_id=conversation_id,
                principal="private-mcp",
                nonce=secrets.token_urlsafe(24),
                issued_at=now,
                expires_at=now + 180,
            ),
            conversation_id,
        )

    async def test_v2_origin_per_request(self):
        plan = json.loads((SERVER_ROOT.parent / "contract/synthetic-plan.json").read_text())
        chat = str(uuid.uuid4())
        a, b = str(uuid.uuid4()), str(uuid.uuid4())
        now = int(time.time())
        def args(mid):
            ticket = self.origin_ticket.issue_origin_ticket(
                secret=self.secret_text.encode(), conversation_id=chat, client_message_id=mid,
                template_target=dict(plan_id=plan["replaces_plan_id"],
                                     base_plan_fingerprint=plan["base_plan_fingerprint"]),
                principal="private-mcp", nonce=secrets.token_urlsafe(24),
                issued_at=now, expires_at=now + 180)
            return {"plan": plan, "origin_ticket": ticket}

        with patch.dict(os.environ, KORE_PLAN_ORIGIN_V2="1"):
            spec = importlib.util.spec_from_file_location("proposal_mcp", SERVER_ROOT / "mcp_server.py")
            isolated = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(isolated)
        async with Client(isolated.mcp) as client:
            self.assertEqual([tool.name for tool in await client.list_tools()], ["propose_training_plan"])
            for invalid_set in ({}, {"weight_kg": 0}, {"reps": 10},
                                {"weight_kg": 0, "reps": 101}, {"weight_kg": 0, "reps": 10, "reps_max": 101}):
                invalid = json.loads(json.dumps(plan))
                invalid["sessions"][0]["exercises"][0].update(exercise_key="bench_press", sets=[invalid_set])
                response = await client.call_tool("propose_training_plan", dict(args(b), plan=invalid),
                                                  raise_on_error=False)
                self.assertTrue(response.is_error)
            for mid in (b, a):
                await client.call_tool("propose_training_plan", args(mid))
            replay = await client.call_tool("propose_training_plan", args(a), raise_on_error=False)
            self.assertTrue(replay.is_error)
        async with Client(self.mcp_server.mcp) as client:
            disabled = await client.call_tool("propose_training_plan", args(str(uuid.uuid4())),
                                              raise_on_error=False)
            self.assertTrue(disabled.is_error)
        pending = self.store.pending_plans("private-mcp", version=2)
        self.assertEqual([p["origin"]["client_message_id"] for p in pending], [b, a])
        self.assertTrue(all(p["origin"]["version"] == 1 for p in self.store.pending_plans("private-mcp")))
        for proposal in pending:
            self.store.ack_plan(proposal["plan_id"], False, "private-mcp")

    async def test_in_memory_tool_schema_and_origin_bound_plan_round_trip(self) -> None:
        ticket, conversation_id = self.ticket()
        exercise_id = str(uuid.uuid4())
        replacement_plan_id = str(uuid.uuid4())
        plan = {
            "schema_version": "1.0",
            "name": "Hybrid",
            "replaces_plan_id": replacement_plan_id.upper(),
            "base_plan_fingerprint": "sha256:" + "a" * 64,
            "removed_session_ids": [],
            "removed_exercise_ids": [],
            "sessions": [
                {
                    "session_id": str(uuid.uuid4()).upper(),
                    "name": "Run",
                    "kind": "cardio",
                    "cardio_target": {},
                    "exercises": [],
                },
                {
                    "session_id": str(uuid.uuid4()),
                    "name": "Strength",
                    "kind": "strength",
                    "exercises": [
                        {
                            "exercise_id": exercise_id.upper(),
                            "name": "Bench Press",
                            "note": "Barbell",
                            "rest_seconds": 180,
                            "warmup_sets": 2,
                            "warmup_weight_kg": 40,
                            "bilateral": False,
                            "sets": [
                                {"weight_kg": 80, "reps": 8, "reps_max": 12}
                            ],
                        },
                        {
                            "name": "Row",
                            "sets": [{"weight_kg": 60, "reps": 10}],
                        },
                        {
                            "name": "Fly",
                            "note": "",
                            "sets": [{"weight_kg": 15, "reps": 12}],
                        },
                    ],
                },
            ],
        }

        async with Client(self.mcp_server.mcp) as client:
            tools = await client.list_tools()
            proposal_tool = next(
                tool for tool in tools if tool.name == "propose_training_plan"
            )
            plan_read_tool = next(
                tool for tool in tools if tool.name == "get_training_plans"
            )
            self.assertIn("replaces_plan_id", plan_read_tool.description)
            self.assertIn("read-only", plan_read_tool.description)
            self.assertIn("niemals", plan_read_tool.description)
            self.assertIn("origin_ticket", proposal_tool.input_schema["required"])
            plan_schema = proposal_tool.input_schema["properties"]["plan"]
            self.assertIn("replaces_plan_id", plan_schema["properties"])
            self.assertIn("base_plan_fingerprint", plan_schema["properties"])
            self.assertIn("removed_session_ids", plan_schema["properties"])
            self.assertIn("removed_exercise_ids", plan_schema["properties"])
            self.assertNotIn("valid_from", plan_schema["properties"])
            self.assertNotIn(
                "anyOf",
                plan_schema["properties"]["replaces_plan_id"],
            )
            self.assertEqual(
                plan_schema["properties"]["sessions"]["maxItems"], 14
            )
            session_schema = plan_schema["properties"]["sessions"]["items"]
            self.assertEqual(
                session_schema["properties"]["exercises"]["maxItems"], 32
            )
            set_schema = session_schema["properties"]["exercises"]["items"][
                "properties"
            ]["sets"]
            exercise_schema = session_schema["properties"]["exercises"]["items"]
            self.assertEqual(set_schema["minItems"], 1)
            self.assertEqual(set_schema["maxItems"], 20)
            self.assertIn("exercise_id", exercise_schema["properties"])
            self.assertNotIn("note", exercise_schema["required"])
            self.assertNotIn(
                "anyOf",
                exercise_schema["properties"]["note"],
                "The published tool schema must not advertise explicit null notes.",
            )
            self.assertEqual(
                exercise_schema["properties"]["rest_seconds"]["maximum"],
                300,
            )
            self.assertNotIn(
                "anyOf",
                exercise_schema["properties"]["rest_seconds"],
                "The published tool schema must not advertise explicit null.",
            )
            self.assertNotIn("rest_seconds", exercise_schema["required"])
            self.assertIn(
                "reps_max",
                set_schema["items"]["properties"],
            )
            self.assertNotIn(
                "anyOf",
                set_schema["items"]["properties"]["reps_max"],
            )
            self.assertEqual(set(set_schema["items"]["required"]), {"weight_kg", "reps"})
            # The outer schema bound also accommodates time exercises.
            self.assertEqual(set_schema["items"]["properties"]["reps"]["maximum"], 600)
            self.assertEqual(set_schema["items"]["properties"]["reps_max"]["maximum"], 600)
            result = await client.call_tool(
                "propose_training_plan",
                {"plan": plan, "origin_ticket": ticket},
            )
            self.assertEqual(result.data["status"], "pending")

            replay = await client.call_tool(
                "propose_training_plan",
                {"plan": plan, "origin_ticket": ticket},
                raise_on_error=False,
            )
            self.assertTrue(replay.is_error)

        pending = self.store.pending_plans("private-mcp")
        self.assertEqual(len(pending), 1)
        self.assertEqual(
            pending[0]["origin"],
            {"version": 1, "conversation_id": conversation_id},
        )
        self.assertEqual(pending[0]["replaces_plan_id"], replacement_plan_id)
        self.assertEqual(
            pending[0]["base_plan_fingerprint"], "sha256:" + "a" * 64
        )
        self.assertEqual(pending[0]["removed_session_ids"], [])
        self.assertEqual(pending[0]["removed_exercise_ids"], [])
        self.assertEqual(pending[0]["sessions"][0]["cardio_target"], {})
        advanced = pending[0]["sessions"][1]["exercises"][0]
        self.assertEqual(advanced["exercise_id"], exercise_id)
        self.assertEqual(advanced["sets"][0]["reps_max"], 12)
        self.assertEqual(advanced["rest_seconds"], 180)
        self.assertEqual(advanced["warmup_sets"], 2)
        self.assertEqual(advanced["warmup_weight_kg"], 40.0)
        self.assertIs(advanced["bilateral"], False)
        self.assertNotIn(
            "note",
            pending[0]["sessions"][1]["exercises"][1],
        )
        self.assertEqual(
            pending[0]["sessions"][1]["exercises"][2]["note"],
            "",
        )

    def test_runtime_logging_is_clamped_after_fastmcp_was_imported(self) -> None:
        self.assertTrue(fastmcp.settings.log_enabled)
        self.assertEqual(fastmcp.settings.log_level, "ERROR")
        self.assertFalse(fastmcp.settings.enable_rich_tracebacks)
        self.assertFalse(fastmcp.settings.enable_rich_logging)
        self.assertFalse(fastmcp.settings.debug)
        for namespace in (
            "",
            "fastmcp",
            "fastmcp.server.server",
            "fastmcp.server.mixins.mcp_operations",
            "mcp",
            "mcp.server.lowlevel.server",
        ):
            logger = logging.getLogger(namespace)
            self.assertGreaterEqual(logger.getEffectiveLevel(), logging.ERROR)
            self.assertTrue(
                all(handler.level >= logging.ERROR for handler in logger.handlers)
            )
            self.assertFalse(
                any(isinstance(handler, RichHandler) for handler in logger.handlers)
            )

    def test_explicit_sub_error_log_levels_fail_closed_at_startup(self) -> None:
        for level in ("DEBUG", "INFO", "WARNING"):
            env = os.environ.copy()
            env["FASTMCP_LOG_LEVEL"] = level
            env["PYTHONPATH"] = os.pathsep.join(
                filter(None, (str(SERVER_ROOT), env.get("PYTHONPATH")))
            )
            completed = subprocess.run(
                [sys.executable, "-c", "import fastmcp; import mcp_server"],
                cwd=SERVER_ROOT,
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            with self.subTest(level=level):
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn(
                    "FASTMCP_LOG_LEVEL must be ERROR or CRITICAL",
                    completed.stderr,
                )

    def test_missing_mcp_client_id_has_no_max_fallback(self) -> None:
        env = os.environ.copy()
        env.pop("KORE_MCP_CLIENT_ID", None)
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, (str(SERVER_ROOT), env.get("PYTHONPATH")))
        )

        completed = subprocess.run(
            [sys.executable, "-c", "import mcp_server"],
            cwd=SERVER_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )

        self.assertNotEqual(completed.returncode, 0)
        self.assertIn(
            "required environment variable KORE_MCP_CLIENT_ID is missing",
            completed.stderr,
        )

    @staticmethod
    async def send_invalid_tool_calls(client: Client, argument_sets: tuple[dict, ...]) -> int:
        """Send `tools/call` requests the typed client would refuse to build (`name` is not a
        string), stamped the way the session's protocol era stamps its own requests, so they reach
        the server's request-validation failure path. Returns how many were answered with an error."""
        refused = 0
        for arguments in argument_sets:
            data = {"method": "tools/call", "params": {"name": 123, "arguments": arguments}}
            options: dict[str, Any] = {"timeout": 5}
            client.session._stamp(data, options)
            try:
                await client.session._dispatcher.send_raw_request(
                    data["method"], data["params"], options
                )
            except McpError:
                refused += 1
        return refused

    async def test_pydantic_and_fastmcp_reject_overlimit_before_store(self) -> None:
        ticket, _ = self.ticket()
        pending_before = len(self.store.pending_plans("private-mcp"))
        invalid = {
            "schema_version": "1.0",
            "name": "é" * 65,
            "sessions": [
                {
                    "name": "Strength",
                    "exercises": [
                        {
                            "name": "Squat",
                            "sets": [{"weight_kg": 60, "reps": 8}],
                        }
                    ],
                }
            ],
        }

        collector = _RecordCollector()
        captured_namespaces = tuple(
            logging.getLogger(namespace) for namespace in ("", "fastmcp", "mcp")
        )
        for logger in captured_namespaces:
            logger.addHandler(collector)
        raw_error_count = 0

        try:
            async with Client(self.mcp_server.mcp) as client:
                result = await client.call_tool(
                    "propose_training_plan",
                    {"plan": invalid, "origin_ticket": ticket},
                    raise_on_error=False,
                )
                foundation_blank = {
                    "schema_version": "1.0",
                    "name": "\u200b",
                    "sessions": invalid["sessions"],
                }
                foundation_blank_result = await client.call_tool(
                    "propose_training_plan",
                    {"plan": foundation_blank, "origin_ticket": ticket},
                    raise_on_error=False,
                )
                private_plan_sentinel = {
                    "schema_version": "1.0",
                    "name": "private-plan-payload-sentinel",
                    "sessions": invalid["sessions"],
                }
                private_ticket_sentinel = "private-origin-ticket-sentinel"
                invalid_ticket_result = await client.call_tool(
                    "propose_training_plan",
                    {
                        "plan": private_plan_sentinel,
                        "origin_ticket": private_ticket_sentinel,
                    },
                    raise_on_error=False,
                )
                raw_arguments = (
                    {"origin_ticket": private_ticket_sentinel},
                    {"plan": private_plan_sentinel["name"]},
                )
                raw_error_count += await self.send_invalid_tool_calls(client, raw_arguments)
            # The same requests on the handshake era, which is what an older MCP client speaks.
            async with Client(self.mcp_server.mcp, mode="legacy") as legacy_client:
                raw_error_count += await self.send_invalid_tool_calls(
                    legacy_client, raw_arguments
                )
        finally:
            for logger in captured_namespaces:
                logger.removeHandler(collector)

        self.assertTrue(result.is_error)
        self.assertTrue(foundation_blank_result.is_error)
        self.assertTrue(invalid_ticket_result.is_error)
        self.assertEqual(raw_error_count, 4)
        formatter = logging.Formatter("%(levelname)s:%(name)s:%(message)s")
        rendered_logs = "\n".join(
            formatter.format(record) for record in collector.records
        )
        self.assertNotIn(ticket, rendered_logs)
        self.assertNotIn(invalid["name"], rendered_logs)
        self.assertNotIn("\u200b", rendered_logs)
        self.assertNotIn(private_ticket_sentinel, rendered_logs)
        self.assertNotIn(private_plan_sentinel["name"], rendered_logs)
        self.assertTrue(
            all(record.levelno >= logging.ERROR for record in collector.records)
        )
        self.assertEqual(
            len(self.store.pending_plans("private-mcp")), pending_before
        )

    async def test_live_read_tool_behavior_is_preserved(self) -> None:
        self.store.save_snapshot(
            {
                "generated_at": "2026-07-14T12:00:00Z",
                "recovery": {
                    "date": "2026-07-14",
                    "readiness": 82,
                    "hrv_sdnn_ms": 55,
                    "hrv_baseline_ms": 50,
                    "hrv_method_effective": "sdnnFallbackFromRMSSD",
                    "hrv_kind": "sdnn",
                    "hrv_source": "sleepHealthKitSDNN",
                    "hrv_quality": "fallback",
                    "hrv_sample_count": 3,
                    "hrv_contributed_to_recovery": False,
                    "hrv_fallback_reason": "No valid rMSSD series.",
                },
                "hrv_trend": [{"date": "2026-07-14", "sdnn_ms": 55}],
                "sleep": [],
                "workouts": [],
                "profile": None,
                "active_plan_name": None,
                "plans": None,
            }
        )

        async with Client(self.mcp_server.mcp) as client:
            recovery = await client.call_tool("get_recovery_today")
            plans = await client.call_tool("get_training_plans")
            briefing = await client.call_tool("get_coach_briefing")

        self.assertEqual(recovery.data["readiness"], 82)
        self.assertEqual(recovery.data["hrv_sdnn_ms"], 55)
        self.assertEqual(
            recovery.data["hrv_method_effective"], "sdnnFallbackFromRMSSD"
        )
        self.assertEqual(recovery.data["hrv_kind"], "sdnn")
        self.assertEqual(recovery.data["hrv_source"], "sleepHealthKitSDNN")
        self.assertEqual(recovery.data["hrv_quality"], "fallback")
        self.assertEqual(recovery.data["hrv_sample_count"], 3)
        self.assertFalse(recovery.data["hrv_contributed_to_recovery"])
        self.assertEqual(briefing.data["recovery_today"], recovery.data)
        self.assertEqual(plans.data["plans"], [])
        self.assertEqual(
            plans.data["snapshot_generated_at"], "2026-07-14T12:00:00Z"
        )
        self.assertIsInstance(plans.data["snapshot_received_at"], float)
        self.assertEqual(
            briefing.data["snapshot_generated_at"], "2026-07-14T12:00:00Z"
        )
        self.assertEqual(
            briefing.data["snapshot_received_at"],
            plans.data["snapshot_received_at"],
        )

    # -- snapshot v2: steps, body, nutrition (contract/snapshot-v2.md) ---------------------------

    def reset_snapshot(self) -> None:
        # Absent lists keep their stored value, so every v2 test starts from an empty table.
        with sqlite3.connect(Path(self.temp_dir.name) / "mcp.db") as db:
            db.execute("DELETE FROM snapshot")

    @staticmethod
    def v2_day(offset: int) -> str:
        return (date(2026, 6, 1) + timedelta(days=offset)).isoformat()

    def v2_lists(self, count: int = 31) -> dict[str, list[dict[str, Any]]]:
        # Stored oldest last on purpose: the tools must still answer newest last.
        offsets = list(reversed(range(count)))
        return {
            "steps": [{"date": self.v2_day(i), "count": 8_000 + i} for i in offsets],
            "body": [{"date": self.v2_day(i), "weight_kg": 80.0 + i / 10} for i in offsets],
            "nutrition": [{"date": self.v2_day(i), "kcal": 2_000.0 + i} for i in offsets],
        }

    async def test_trend_tools_are_listed_and_describe_their_units(self) -> None:
        async with Client(self.mcp_server.mcp) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
        self.assertIn("get_activity_body_trend", tools)
        self.assertIn("get_nutrition_trend", tools)
        self.assertIn("get_coach_briefing", tools)
        activity = tools["get_activity_body_trend"]
        nutrition = tools["get_nutrition_trend"]
        for unit in ("Schritte", "kg", "%"):
            self.assertIn(unit, activity.description)
        for unit in ("kcal", "g", "unvollständig"):
            self.assertIn(unit, nutrition.description)
        for tool in (activity, nutrition):
            with self.subTest(tool=tool.name):
                self.assertEqual(list(tool.input_schema["properties"]), ["days"])
                self.assertEqual(tool.input_schema["properties"]["days"]["default"], 30)
                self.assertEqual(tool.input_schema.get("required", []), [])

    async def test_trend_tools_bound_days_and_answer_newest_last(self) -> None:
        self.reset_snapshot()
        lists = self.v2_lists(31)
        self.store.save_snapshot({"generated_at": "2026-07-14T12:00:00Z", **lists})
        newest_last = {key: list(reversed(entries)) for key, entries in lists.items()}

        async with Client(self.mcp_server.mcp) as client:
            for days, expected in ((None, 30), (30, 30), (7, 7), (1, 1), (0, 1), (-3, 1),
                                   (31, 30), (10_000, 30)):
                arguments = {} if days is None else {"days": days}
                activity = await client.call_tool("get_activity_body_trend", arguments)
                nutrition = await client.call_tool("get_nutrition_trend", arguments)
                with self.subTest(days=days):
                    self.assertEqual(set(activity.data), {"steps", "body"})
                    self.assertEqual(set(nutrition.data), {"nutrition"})
                    for key, result in (("steps", activity), ("body", activity),
                                        ("nutrition", nutrition)):
                        self.assertEqual(result.data[key], newest_last[key][-expected:])
            briefing = await client.call_tool("get_coach_briefing")

        self.assertEqual(briefing.data["activity_body_7d"], {
            "steps": newest_last["steps"][-7:],
            "body": newest_last["body"][-7:],
        })
        self.assertEqual(briefing.data["nutrition_7d"], newest_last["nutrition"][-7:])
        self.assertEqual(briefing.data["nutrition_7d"][-1]["date"], self.v2_day(30))

    async def test_trend_tools_and_briefing_without_data(self) -> None:
        self.reset_snapshot()
        async with Client(self.mcp_server.mcp) as client:
            for snapshot in (None, {"generated_at": "2026-07-14T12:00:00Z"}):
                if snapshot is not None:
                    self.store.save_snapshot(snapshot)
                with self.subTest(snapshot=snapshot):
                    activity = await client.call_tool("get_activity_body_trend")
                    nutrition = await client.call_tool("get_nutrition_trend", {"days": 7})
                    briefing = await client.call_tool("get_coach_briefing")
                    self.assertEqual(activity.data, {"steps": [], "body": []})
                    self.assertEqual(nutrition.data, {"nutrition": []})
                    self.assertEqual(briefing.data["activity_body_7d"], {"steps": [], "body": []})
                    self.assertEqual(briefing.data["nutrition_7d"], [])

    async def test_no_nutrition_after_the_app_switched_it_off(self) -> None:
        # Review focus 2: nutrition on, then off -> the app sends "nutrition": [] and the coach
        # sees none, also after a later snapshot that leaves the list out.
        self.reset_snapshot()
        lists = self.v2_lists(3)
        snapshots = (
            ({"generated_at": "2026-07-14T12:00:00Z", **lists}, 3),
            ({"generated_at": "2026-07-15T12:00:00Z", "steps": lists["steps"],
              "body": lists["body"], "nutrition": []}, 0),
            ({"generated_at": "2026-07-16T12:00:00Z"}, 0),
        )
        async with Client(self.mcp_server.mcp) as client:
            for snapshot, nutrition_days in snapshots:
                self.store.save_snapshot(snapshot)
                nutrition = await client.call_tool("get_nutrition_trend")
                activity = await client.call_tool("get_activity_body_trend")
                briefing = await client.call_tool("get_coach_briefing")
                with self.subTest(generated_at=snapshot["generated_at"]):
                    self.assertEqual(len(nutrition.data["nutrition"]), nutrition_days)
                    self.assertEqual(len(briefing.data["nutrition_7d"]), nutrition_days)
                    self.assertEqual(len(activity.data["steps"]), 3)
                    self.assertEqual(len(activity.data["body"]), 3)


if __name__ == "__main__":
    unittest.main()

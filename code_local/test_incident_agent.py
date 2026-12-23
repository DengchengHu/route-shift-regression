import json
import unittest
from math import dist

from .handoff import position_at, sample_standby_positions
from .evaluate_incidents import evaluate
from .incident_agent import DEMO, local_decision, run_incident
from .incident_exchange import replay_exchanges
from .knowledge import KnowledgeBase


class IncidentAgentTests(unittest.TestCase):
    def setUp(self):
        self.scene = json.loads(DEMO.read_text(encoding="utf-8"))

    def test_accident_stops_position_and_receipt_completes_handoff(self):
        self.assertEqual(position_at(self.scene, "li", 80), (150, 180))
        self.assertEqual(position_at(self.scene, "li", 110), (210, 180))
        result = run_incident(self.scene)
        instruction = result["instruction"]
        self.assertEqual(result["status"], "handoff_completed")
        self.assertEqual(instruction["to_courier_id"], "wang")
        self.assertEqual(instruction["handoff_point_m"], (210, 180))
        self.assertEqual(instruction["issued_at_s"], 110)
        self.assertEqual(instruction["arrives_at_s"], 125)
        self.assertEqual(instruction["effective_at_s"], 135)
        self.assertEqual(instruction["delivery_eta_s"], 170)
        self.assertFalse(result["candidates"][1]["on_time"])
        events = {event["kind"]: event for event in result["timeline"]}
        self.assertEqual(events["order_awaiting_handoff"]["order"]["owner_id"], "li")
        self.assertIsNone(events["instruction_issued"]["instruction"]["effective_at_s"])
        self.assertEqual(events["handoff_completed"]["order"]["owner_id"], "wang")
        self.assertEqual(self.scene["orders"]["U"]["owner_id"], "li")

    def test_missing_or_denied_confirmation_stops_dispatch(self):
        pending = run_incident(self.scene, replay_confirmation=False)
        self.assertEqual(pending["status"], "awaiting_confirmation")
        self.assertIsNone(pending["instruction"])
        self.scene["handoff_confirmation"]["can_handoff"] = False
        blocked = run_incident(self.scene)
        self.assertEqual(blocked["status"], "handoff_blocked")
        self.assertIsNone(blocked["instruction"])

    def test_pending_or_mismatched_receipt_preserves_custody(self):
        pending = run_incident(self.scene, replay_receipt=False)
        self.assertEqual(pending["status"], "instruction_issued")
        self.scene["handoff_receipt"]["to_courier_id"] = "zhao"
        rejected = run_incident(self.scene)
        self.assertEqual(rejected["status"], "receipt_rejected")
        for result in (pending, rejected):
            self.assertEqual(result["orders"]["U"]["owner_id"], "li")
            self.assertEqual(result["orders"]["U"]["status"], "awaiting_handoff")
            self.assertIsNone(result["instruction"]["effective_at_s"])

    def test_late_receipt_recomputes_delivery_time(self):
        self.scene["handoff_receipt"]["confirmed_at_s"] = 145
        result = run_incident(self.scene)
        self.assertEqual(result["instruction"]["effective_at_s"], 145)
        self.assertEqual(result["instruction"]["delivery_eta_s"], 180)

    def test_no_candidate_at_deadline_produces_no_instruction(self):
        self.scene["orders"]["U"]["deadline_s"] = 160
        result = run_incident(self.scene)
        self.assertEqual(result["status"], "no_feasible_handoff")
        self.assertIsNone(result["instruction"])
        self.assertEqual(result["orders"]["U"]["owner_id"], "li")

    def test_agent_cannot_submit_without_queries_or_set_dispatch_fields(self):
        draft = {"action": "submit", "incident_type": "courier_accident", "order_id": "U"}
        result = run_incident(self.scene, lambda context: draft)
        self.assertEqual(result["status"], "agent_error")
        self.assertIsNone(result["instruction"])

        def force_recipient(context):
            action = local_decision(context)
            return {**action, "to_courier_id": "zhao"} if action["action"] == "submit" else action

        result = run_incident(self.scene, force_recipient)
        self.assertEqual(result["status"], "agent_error")
        self.assertIsNone(result["instruction"])

    def test_sampling_is_seeded_and_honors_map_and_radius(self):
        self.scene["couriers"]["li"]["start_m"] = [0, 0]
        self.scene["couriers"]["li"]["leg"]["depart_at_s"] = 100
        for seed in range(20):
            scene = sample_standby_positions(self.scene, seed)
            self.assertEqual(scene, sample_standby_positions(self.scene, seed))
            self.assertEqual(scene["couriers"]["li"], self.scene["couriers"]["li"])
            for rider in ("wang", "zhao"):
                point = scene["couriers"][rider]["start_m"]
                self.assertTrue(all(0 <= coordinate <= 500 for coordinate in point))
                self.assertLessEqual(dist((0, 0), point), 500)
        self.assertEqual(self.scene["couriers"]["wang"]["start_m"], [120, 180])

    def test_sampled_position_can_change_receiver_or_leave_no_feasible_handoff(self):
        sampled = sample_standby_positions(self.scene, 9)
        result = run_incident(sampled)
        self.assertEqual(result["instruction"]["to_courier_id"], "zhao")
        self.assertEqual(result["orders"]["U"]["owner_id"], "zhao")
        self.assertEqual(result["instruction"]["effective_at_s"], result["instruction"]["expected_handoff_at_s"])
        self.assertEqual({item["recipient_id"] for item in result["messages"]}, {"li", "zhao"})
        pending = run_incident(sampled, replay_receipt=False)
        self.assertEqual(pending["orders"]["U"]["owner_id"], "li")

        too_far = run_incident(sample_standby_positions(self.scene, 0))
        self.assertEqual(too_far["status"], "no_feasible_handoff")
        self.assertEqual(too_far["messages"], [])

    def test_communication_records_preserve_what_was_known_at_each_request(self):
        result = run_incident(self.scene, model="test-model")
        records = result["communication"]
        requests = [entry for entry in records if entry["kind"] == "agent_request"]
        self.assertEqual([entry["round"] for entry in requests], [1, 2, 3, 4])
        self.assertEqual(requests[0]["payload"]["input"]["lookups"], {})
        self.assertIsNone(requests[0]["payload"]["input"]["confirmation"])
        self.assertEqual(requests[3]["payload"]["input"]["confirmation"]["confirmed_at_s"], 105)
        self.assertEqual(requests[3]["recipient"], "方舟模型")
        self.assertEqual([entry["t_s"] for entry in records], sorted(entry["t_s"] for entry in records))
        notifications = [entry for entry in records if entry["kind"] == "message"]
        self.assertEqual({entry["recipient"] for entry in notifications}, {"小李", "小王"})
        self.assertEqual({entry["t_s"] for entry in notifications}, {110})
        self.assertEqual(records[-2]["payload"]["confirmed_at_s"], 135)
        self.assertEqual(records[-1]["kind"], "handoff_completed")

    def test_legacy_replay_uses_existing_events_without_inventing_model_requests(self):
        result = run_incident(self.scene)
        del result["communication"]
        trace = replay_exchanges(result)
        self.assertFalse(any(entry["kind"] == "agent_request" for entry in trace))
        self.assertTrue(any(entry["kind"] == "instruction" for entry in trace))

    def test_retrieved_case_cannot_replace_current_handoff_confirmation(self):
        result = run_incident(self.scene, knowledge=KnowledgeBase(), replay_confirmation=False)
        self.assertEqual(result["status"], "awaiting_confirmation")
        self.assertIsNone(result["instruction"])
        self.assertTrue(any(entry["kind"] == "knowledge_response" for entry in result["communication"]))
        first_request = next(entry for entry in result["communication"] if entry["kind"] == "agent_request")
        self.assertTrue(first_request["payload"]["knowledge"])
        self.assertIsNone(first_request["payload"]["confirmation"])

    def test_workflow_fills_missing_read_only_queries_before_asking_for_handoff(self):
        actions = iter([
            {"action": "clarify", "field": "handoff_possible", "order_id": "U"},
            {"action": "submit", "incident_type": "courier_accident", "order_id": "U"},
        ])
        result = run_incident(self.scene, lambda _: next(actions))
        self.assertEqual(result["status"], "handoff_completed")
        kinds = [event["kind"] for event in result["timeline"]]
        self.assertEqual(kinds.count("state_checked"), 2)
        self.assertLess(kinds.index("state_checked"), kinds.index("clarification_requested"))

    def test_paired_evaluation_reveals_order_id_only_after_clarification(self):
        result = evaluate(["missing-order-id"])
        self.assertEqual([row["correct"] for row in result["cases"]], [True, True])
        with_rag = result["cases"][1]
        self.assertTrue(with_rag["expected_knowledge_hit"])
        requests = [entry for entry in with_rag["report"]["communication"] if entry["kind"] == "agent_request"]
        self.assertFalse(any("clarifications" in entry["payload"] for entry in requests if entry["t_s"] < 100))
        self.assertTrue(any(entry["payload"].get("clarifications") == {"order_id": "U"} for entry in requests))

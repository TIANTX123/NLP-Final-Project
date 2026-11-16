"""JSON → AgentDecision 解析测试。"""

import json
import unittest

from contracts import (
    AskHuman,
    CallTool,
    Delegate,
    Finish,
    RespondToDelegation,
    SendDirectMessage,
    SendMessage,
)

from agents.parse import ParseError, parse_decision


class ParseTests(unittest.TestCase):
    def test_all_seven_actions(self) -> None:
        cases = [
            (
                {"action": "send_message", "conversation_id": "g1", "text": "hi"},
                SendMessage,
            ),
            (
                {"action": "send_direct_message", "human_id": "user", "text": "hi"},
                SendDirectMessage,
            ),
            (
                {"action": "delegate", "assignee_id": "writer", "goal": "写报告"},
                Delegate,
            ),
            (
                {
                    "action": "respond_to_delegation",
                    "subtask_id": "s1",
                    "response": "accept",
                },
                RespondToDelegation,
            ),
            (
                {
                    "action": "call_tool",
                    "name": "read_file",
                    "arguments": {"path": "a.txt"},
                },
                CallTool,
            ),
            (
                {
                    "action": "ask_human",
                    "conversation_id": "d1",
                    "recipient_id": "user",
                    "question": "哪个系统？",
                },
                AskHuman,
            ),
            (
                {
                    "action": "finish",
                    "outcome": "completed",
                    "summary": "done",
                    "artifacts": [],
                },
                Finish,
            ),
        ]
        for payload, cls in cases:
            with self.subTest(action=payload["action"]):
                decision = parse_decision(json.dumps(payload, ensure_ascii=False))
                self.assertIsInstance(decision, cls)

    def test_fenced_json(self) -> None:
        text = '```json\n{"action":"finish","outcome":"failed","summary":"x"}\n```'
        decision = parse_decision(text)
        self.assertIsInstance(decision, Finish)
        self.assertEqual(decision.outcome, "failed")

    def test_rejects_unknown_action(self) -> None:
        with self.assertRaises(ParseError):
            parse_decision('{"action":"dance"}')

    def test_coerces_tool_name_as_action(self) -> None:
        decision = parse_decision(
            json.dumps(
                {
                    "action": "share_artifact",
                    "artifact_id": "a1",
                    "receiver": "writer",
                },
                ensure_ascii=False,
            )
        )
        self.assertIsInstance(decision, CallTool)
        assert isinstance(decision, CallTool)
        self.assertEqual(decision.name, "share_artifact")
        self.assertEqual(decision.arguments, {"artifact_id": "a1", "receiver": "writer"})

    def test_coerces_tool_name_with_arguments_object(self) -> None:
        decision = parse_decision(
            '{"action":"read_file","arguments":{"path":"a.txt"}}'
        )
        self.assertIsInstance(decision, CallTool)
        assert isinstance(decision, CallTool)
        self.assertEqual(decision.name, "read_file")
        self.assertEqual(decision.arguments, {"path": "a.txt"})

    def test_rejects_bad_tool_arguments_type_at_parse_level(self) -> None:
        # parse 只要求 arguments 是对象；类型细校验在 service
        decision = parse_decision(
            '{"action":"call_tool","name":"read_file","arguments":{"path":123}}'
        )
        self.assertIsInstance(decision, CallTool)
        self.assertEqual(decision.arguments["path"], 123)

    def test_rejects_invalid_respond(self) -> None:
        with self.assertRaises(ParseError):
            parse_decision(
                '{"action":"respond_to_delegation","subtask_id":"s1","response":"maybe"}'
            )


if __name__ == "__main__":
    unittest.main()

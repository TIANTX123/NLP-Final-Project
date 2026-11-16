"""角色目录与动态建组测试。"""

import unittest

from agents.roles import (
    AGENTS,
    DEFAULT_PACK,
    RoleConfig,
    ScenarioPack,
    get_agent,
    get_agent_specs,
)


class RolesTests(unittest.TestCase):
    def test_default_three_agents(self) -> None:
        specs = get_agent_specs()
        self.assertEqual(len(specs), 3)
        self.assertEqual([item.agent_id for item in specs], ["coordinator", "researcher", "writer"])
        self.assertEqual([item.agent_id for item in AGENTS], ["coordinator", "researcher", "writer"])
        self.assertEqual(DEFAULT_PACK.coordinator_id, "coordinator")

    def test_capabilities(self) -> None:
        self.assertEqual(get_agent("coordinator").capabilities, ("委派",))
        self.assertEqual(get_agent("researcher").capabilities, ("搜索", "资料交接"))
        self.assertEqual(get_agent("writer").capabilities, ("报告", "脚本"))
        self.assertIsNone(get_agent("missing"))

    def test_from_roles_dynamic(self) -> None:
        pack = ScenarioPack.from_roles(
            [
                RoleConfig("a", "Lead", "You are lead."),
                RoleConfig("b", "Dev", "You are dev."),
            ],
            coordinator_id="a",
            scenario_id="custom",
        )
        self.assertEqual([item.agent_id for item in pack.specs()], ["a", "b"])
        self.assertEqual(pack.prompt_for("a"), "You are lead.")
        self.assertEqual(pack.coordinator_id, "a")

    def test_from_roles_rejects_bad_coordinator(self) -> None:
        with self.assertRaises(ValueError):
            ScenarioPack.from_roles(
                [RoleConfig("a", "Lead", "prompt")],
                coordinator_id="missing",
            )

    def test_from_roles_rejects_empty_prompt(self) -> None:
        with self.assertRaises(ValueError):
            ScenarioPack.from_roles(
                [RoleConfig("a", "Lead", "  ")],
                coordinator_id="a",
            )


if __name__ == "__main__":
    unittest.main()

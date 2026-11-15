"""角色目录测试。"""

import unittest

from agents.roles import AGENTS, get_agent, get_agent_specs


class RolesTests(unittest.TestCase):
    def test_three_agents(self) -> None:
        specs = get_agent_specs()
        self.assertEqual(len(specs), 3)
        self.assertIs(specs, AGENTS)
        ids = [item.agent_id for item in specs]
        self.assertEqual(ids, ["coordinator", "researcher", "writer"])

    def test_capabilities(self) -> None:
        self.assertEqual(get_agent("coordinator").capabilities, ("委派",))
        self.assertEqual(get_agent("researcher").capabilities, ("搜索", "资料交接"))
        self.assertEqual(get_agent("writer").capabilities, ("报告", "脚本"))
        self.assertIsNone(get_agent("missing"))


if __name__ == "__main__":
    unittest.main()

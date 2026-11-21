"""Small, explicit assembly boundary for A; no dependency on demo implementations."""

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from contracts import TaskRun
from local_tools.docker_runner import DockerRunner
from local_tools.git_runner import DockerGitRunner
from local_tools.app_runner import DockerAppRunner
from local_tools.local_service import FileLocalTools
from local_tools.memory_service import PersistentMemory


@dataclass(frozen=True)
class CServices:
    local_tools: FileLocalTools
    memory: PersistentMemory

    def external_tools(self, delegate=None):
        """Wrap D's ExternalTools in C's Git contract and approval adapter."""
        from local_tools.git_adapter import GitToolsAdapter
        return GitToolsAdapter(self.local_tools, delegate)

    def finalize(self, run: TaskRun) -> None:
        """Publish an authenticated terminal TaskRun before UI/evaluation reads it.

        Learning is already called by A with Agent-specific outcomes. Do not pass
        the entire run to every Agent or learn twice here.
        """
        self.local_tools.publish_run(run)


def create_services(root: str | Path, agent_ids: Iterable[str], *,
                    runner: DockerRunner | None = None,
                    git_runner: DockerGitRunner | None = None,
                    app_runner: DockerAppRunner | None = None,
                    max_file_bytes: int = 2 * 1024 * 1024,
                    max_memories: int = 5) -> CServices:
    """Share a persistent root and identity domain without changing any Protocol."""
    if isinstance(agent_ids, str):
        raise ValueError("agent_ids 必须是身份集合。")
    ids = tuple(agent_ids)
    local = FileLocalTools(root, ids, max_file_bytes=max_file_bytes, runner=runner,
                          git_runner=git_runner, app_runner=app_runner)
    memory = PersistentMemory(root, ids, max_results=max_memories)
    return CServices(local, memory)

"""Public exports, loaded only when a concrete service is requested.

Importing a Protocol must not load platform-specific execution backends.
"""

from importlib import import_module

__all__ = ["FileLocalTools", "DockerRunner", "DockerGitRunner", "GitCredentials", "GitRemote",
           "PersistentMemory", "CServices", "create_services", "DockerAppRunner", "GitToolsAdapter"]

_MODULES = {"FileLocalTools": "local_service", "DockerRunner": "docker_runner",
            "DockerGitRunner": "git_runner", "GitCredentials": "git_remote",
            "GitRemote": "git_remote", "PersistentMemory": "memory_service",
            "CServices": "services", "create_services": "services", "DockerAppRunner": "app_runner",
            "GitToolsAdapter": "git_adapter"}


def __getattr__(name):
    if name not in _MODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f"{__name__}.{_MODULES[name]}"), name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))

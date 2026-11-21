"""C-owned persistent metadata and immutable artifact contents."""

from contextlib import contextmanager
from pathlib import Path
import sqlite3

from contracts import ArtifactRef


class Storage:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.database = self.root / "state.sqlite3"
        if self.database.is_symlink():
            raise PermissionError("数据库不能是符号链接。")
        with self.transaction() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2, 3, 4, 5, 6):
                raise ValueError(f"不支持的 C 存储版本：{version}")
            db.execute("""CREATE TABLE IF NOT EXISTS artifacts (
                artifact_id TEXT PRIMARY KEY,
                owner_agent_id TEXT NOT NULL,
                name TEXT NOT NULL,
                media_type TEXT NOT NULL,
                content BLOB NOT NULL,
                source_task_id TEXT
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS operations (
                task_id TEXT NOT NULL,
                action_id TEXT NOT NULL,
                request_json TEXT NOT NULL,
                result_json TEXT,
                PRIMARY KEY (task_id, action_id)
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS artifacts_owner_name ON artifacts(owner_agent_id, name)")
            db.execute("""CREATE TABLE IF NOT EXISTS publications (
                task_id TEXT PRIMARY KEY,
                manifest_json TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS evidence (
                task_id TEXT NOT NULL REFERENCES publications(task_id),
                artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
                PRIMARY KEY (task_id, artifact_id)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS memories (
                memory_id TEXT PRIMARY KEY,
                agent_id TEXT NOT NULL,
                source_task_id TEXT NOT NULL,
                signature TEXT NOT NULL,
                lesson TEXT NOT NULL,
                terms_json TEXT NOT NULL,
                priority INTEGER NOT NULL,
                UNIQUE(agent_id, signature)
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS memories_agent ON memories(agent_id)")
            db.execute("""CREATE TABLE IF NOT EXISTS memory_terms (
                memory_id TEXT NOT NULL REFERENCES memories(memory_id),
                term TEXT NOT NULL,
                PRIMARY KEY(memory_id, term)
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS memory_terms_term ON memory_terms(term)")
            db.execute("""CREATE TABLE IF NOT EXISTS memory_evidence (
                memory_id TEXT NOT NULL REFERENCES memories(memory_id),
                task_id TEXT NOT NULL,
                action_ids_json TEXT NOT NULL,
                PRIMARY KEY(memory_id, task_id)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS memory_learning (
                agent_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                update_json TEXT NOT NULL,
                PRIMARY KEY(agent_id, task_id)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS git_repositories (
                agent_id TEXT NOT NULL,
                task_key TEXT NOT NULL,
                volume TEXT NOT NULL UNIQUE,
                token TEXT NOT NULL,
                initialized INTEGER NOT NULL DEFAULT 0,
                current_fingerprint TEXT,
                PRIMARY KEY(agent_id, task_key)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS git_candidates (
                agent_id TEXT NOT NULL,
                task_key TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                input_json TEXT NOT NULL,
                result_json TEXT,
                PRIMARY KEY(agent_id, task_key, fingerprint),
                FOREIGN KEY(agent_id, task_key) REFERENCES git_repositories(agent_id, task_key)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS git_publications (
                agent_id TEXT NOT NULL,
                task_key TEXT NOT NULL,
                target_json TEXT NOT NULL,
                candidate_fingerprint TEXT NOT NULL,
                expected_oid TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('pending','confirmed','not_attempted')),
                result_json TEXT,
                PRIMARY KEY(agent_id, task_key),
                FOREIGN KEY(agent_id, task_key) REFERENCES git_repositories(agent_id, task_key)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS applications (
                agent_id TEXT NOT NULL,
                app_id TEXT NOT NULL,
                resource_id TEXT NOT NULL UNIQUE,
                image_id TEXT NOT NULL,
                initialized INTEGER NOT NULL DEFAULT 0,
                source_task_id TEXT NOT NULL,
                spec_json TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                PRIMARY KEY(agent_id, app_id)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS git_bridge_candidates (
                agent_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                commit_id TEXT NOT NULL,
                candidate_json TEXT NOT NULL,
                target_json TEXT,
                PRIMARY KEY(agent_id, task_id, commit_id)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS git_approvals (
                task_id TEXT NOT NULL,
                action_id TEXT NOT NULL,
                request_id TEXT NOT NULL UNIQUE,
                request_json TEXT NOT NULL,
                question_json TEXT NOT NULL,
                target_json TEXT NOT NULL,
                reply_json TEXT,
                state TEXT NOT NULL CHECK(state IN ('pending','approved','rejected','consumed')),
                PRIMARY KEY(task_id, action_id)
            )""")
            db.execute("PRAGMA user_version = 6")

    @contextmanager
    def transaction(self):
        # A connection per operation supports multiple service instances/threads.
        db = sqlite3.connect(self.database, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def artifact(db, artifact_id: str):
        row = db.execute(
            "SELECT * FROM artifacts WHERE artifact_id = ?", (artifact_id,)
        ).fetchone()
        if row is None:
            raise FileNotFoundError("产物不存在。")
        ref = ArtifactRef(row["artifact_id"], row["owner_agent_id"],
                          row["name"], row["media_type"])
        return ref, bytes(row["content"]), row["source_task_id"]

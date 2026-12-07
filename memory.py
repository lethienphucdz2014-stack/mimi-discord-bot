from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class MemoryStore:
    """SQLite persistence for per-user conversation history and preferences."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_db(self) -> None:
        with self._session() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope_key TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_messages_scope
                ON messages (scope_key, id);

                CREATE TABLE IF NOT EXISTS user_prefs (
                    user_id INTEGER PRIMARY KEY,
                    pronouns TEXT NOT NULL DEFAULT 'cậu - mình',
                    mood TEXT NOT NULL DEFAULT 'ngot_ngao',
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS channel_settings (
                    channel_id INTEGER PRIMARY KEY,
                    auto_reply INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(user_prefs)").fetchall()
            }
            if "mood" not in cols:
                conn.execute(
                    "ALTER TABLE user_prefs ADD COLUMN mood TEXT NOT NULL DEFAULT 'ngot_ngao'"
                )

    def add_exchange(
        self,
        scope_key: str,
        user_text: str,
        assistant_text: str,
        max_history: int,
    ) -> None:
        """Persist a completed user/assistant turn and prune older messages."""
        with self._session() as conn:
            conn.executemany(
                "INSERT INTO messages (scope_key, role, content) VALUES (?, ?, ?)",
                [
                    (scope_key, "user", user_text),
                    (scope_key, "assistant", assistant_text),
                ],
            )
            conn.execute(
                """
                DELETE FROM messages
                WHERE scope_key = ?
                  AND id NOT IN (
                      SELECT id FROM messages
                      WHERE scope_key = ?
                      ORDER BY id DESC
                      LIMIT ?
                  )
                """,
                (scope_key, scope_key, max_history),
            )

    def get_history(self, scope_key: str, limit: int) -> list[dict[str, str]]:
        """Return recent conversation turns in chronological order."""
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT role, content
                FROM messages
                WHERE scope_key = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (scope_key, limit),
            ).fetchall()
        return [{"role": row["role"], "content": row["content"]} for row in reversed(rows)]

    def clear_history(self, scope_key: str) -> int:
        """Delete stored conversation history for a scope and return deleted count."""
        with self._session() as conn:
            cursor = conn.execute(
                "DELETE FROM messages WHERE scope_key = ?",
                (scope_key,),
            )
            return cursor.rowcount

    def count_history(self, scope_key: str) -> int:
        """Return the number of stored messages for a scope."""
        with self._session() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS total FROM messages WHERE scope_key = ?",
                (scope_key,),
            ).fetchone()
            return int(row["total"]) if row else 0

    def set_user_pronouns(self, user_id: int, pronouns: str) -> None:
        """Save preferred pronouns for a user."""
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO user_prefs (user_id, pronouns, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(user_id) DO UPDATE SET
                    pronouns = excluded.pronouns,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (user_id, pronouns),
            )

    def get_user_pronouns(self, user_id: int) -> str | None:
        """Return saved pronouns for a user if set."""
        with self._session() as conn:
            row = conn.execute(
                "SELECT pronouns FROM user_prefs WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            return str(row["pronouns"]) if row else None

    def set_user_mood(self, user_id: int, mood: str) -> None:
        """Save preferred persona mood for a user."""
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO user_prefs (user_id, mood, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(user_id) DO UPDATE SET
                    mood = excluded.mood,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (user_id, mood),
            )

    def get_user_mood(self, user_id: int) -> str | None:
        """Return saved mood for a user if set."""
        with self._session() as conn:
            row = conn.execute(
                "SELECT mood FROM user_prefs WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            return str(row["mood"]) if row else None

    def set_channel_auto_reply(self, channel_id: int, enabled: bool) -> None:
        """Enable or disable automatic replies for a channel."""
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO channel_settings (channel_id, auto_reply)
                VALUES (?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET
                    auto_reply = excluded.auto_reply
                """,
                (channel_id, 1 if enabled else 0),
            )

    def is_channel_auto_reply(self, channel_id: int) -> bool:
        """Check whether a channel has auto-reply enabled in the database."""
        with self._session() as conn:
            row = conn.execute(
                "SELECT auto_reply FROM channel_settings WHERE channel_id = ?",
                (channel_id,),
            ).fetchone()
            return bool(row["auto_reply"]) if row else False

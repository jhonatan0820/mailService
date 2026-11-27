import sqlite3
from contextlib import closing
from pathlib import Path


class QuotaRepository:
    """Persists daily email usage counters in SQLite."""

    def __init__(self, database_path: Path):
        self.database_path = database_path
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS mail_send_usage_daily (
                scope TEXT NOT NULL,
                client_key TEXT NOT NULL,
                usage_date TEXT NOT NULL,
                sent INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (scope, client_key, usage_date)
            )""")
            connection.execute("""CREATE INDEX IF NOT EXISTS idx_mail_send_usage_date
                ON mail_send_usage_daily(usage_date)""")

    def get_daily_usage(self, ip: str, client_id: str, usage_date: str) -> dict:
        with closing(self._connect()) as connection:
            self._delete_older_usage(connection, usage_date)
            return {
                "ip": self._count(connection, "ip", ip, usage_date),
                "device": self._count(connection, "device", client_id, usage_date),
            }

    def consume_daily_use(self, ip: str, client_id: str, usage_date: str, limit: int, count: int = 1) -> bool:
        if count < 1:
            return False
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._delete_older_usage(connection, usage_date)
            ip_count = self._count(connection, "ip", ip, usage_date)
            device_count = self._count(connection, "device", client_id, usage_date)
            if max(ip_count, device_count) + count > limit:
                connection.execute("ROLLBACK")
                return False
            self._increment(connection, "ip", ip, usage_date, count)
            self._increment(connection, "device", client_id, usage_date, count)
            connection.execute("COMMIT")
            return True

    @staticmethod
    def _count(connection, scope: str, client_key: str, usage_date: str) -> int:
        row = connection.execute(
            "SELECT sent FROM mail_send_usage_daily "
            "WHERE scope = ? AND client_key = ? AND usage_date = ?",
            (scope, client_key, usage_date),
        ).fetchone()
        return int(row[0]) if row else 0

    @staticmethod
    def _increment(connection, scope: str, client_key: str, usage_date: str, count: int = 1) -> None:
        connection.execute(
            "INSERT INTO mail_send_usage_daily(scope, client_key, usage_date, sent) "
            "VALUES(?, ?, ?, ?) ON CONFLICT(scope, client_key, usage_date) "
            "DO UPDATE SET sent = sent + excluded.sent",
            (scope, client_key, usage_date, count),
        )

    @staticmethod
    def _delete_older_usage(connection, usage_date: str) -> None:
        connection.execute(
            "DELETE FROM mail_send_usage_daily WHERE usage_date < ?",
            (usage_date,),
        )

    def _connect(self):
        return sqlite3.connect(self.database_path, timeout=10, isolation_level=None)

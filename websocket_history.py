"""Compressed SQLite history for replaying recent WebSocket messages."""

import sqlite3
import threading
import time
import zlib
from pathlib import Path


HISTORY_SECONDS = 24 * 60 * 60
PRUNE_INTERVAL_SECONDS = 60


class SQLiteWebSocketHistory:
	def __init__(self, path, retention_seconds=HISTORY_SECONDS):
		self.path = Path(path)
		self.retention_seconds = retention_seconds
		self._lock = threading.Lock()
		self._next_prune_at = 0.0

	def initialize(self):
		self.path.parent.mkdir(parents=True, exist_ok=True)
		now = time.time()
		with self._lock:
			connection = sqlite3.connect(self.path, timeout=30)
			try:
				connection.execute("PRAGMA journal_mode=WAL")
				connection.execute(
					"""
					CREATE TABLE IF NOT EXISTS websocket_history (
						id INTEGER PRIMARY KEY AUTOINCREMENT,
						received_at REAL NOT NULL,
						payload BLOB NOT NULL
					)
					"""
				)
				connection.execute(
					"CREATE INDEX IF NOT EXISTS websocket_history_received_at "
					"ON websocket_history(received_at)"
				)
				connection.execute(
					"DELETE FROM websocket_history WHERE received_at < ?",
					(now - self.retention_seconds,),
				)
				connection.commit()
				self._next_prune_at = now + PRUNE_INTERVAL_SECONDS
			finally:
				connection.close()

	def append(self, message):
		received_at = time.time()
		payload = zlib.compress(message.encode("utf-8"), level=1)
		with self._lock:
			connection = sqlite3.connect(self.path, timeout=30)
			try:
				cursor = connection.execute(
					"INSERT INTO websocket_history(received_at, payload) VALUES (?, ?)",
					(received_at, payload),
				)
				if received_at >= self._next_prune_at:
					connection.execute(
						"DELETE FROM websocket_history WHERE received_at < ?",
						(received_at - self.retention_seconds,),
					)
				connection.commit()
				if received_at >= self._next_prune_at:
					self._next_prune_at = received_at + PRUNE_INTERVAL_SECONDS
				return cursor.lastrowid
			except Exception:
				connection.rollback()
				raise
			finally:
				connection.close()

	def open_snapshot(self):
		with self._lock:
			connection = sqlite3.connect(self.path, timeout=30)
			try:
				connection.execute("BEGIN")
				through_id = connection.execute(
					"SELECT COALESCE(MAX(id), 0) FROM websocket_history"
				).fetchone()[0]
				cursor = connection.execute(
					"""
					SELECT id, payload FROM websocket_history
					WHERE received_at >= ? AND id <= ?
					ORDER BY id
					""",
					(time.time() - self.retention_seconds, through_id),
				)
				return connection, cursor, through_id
			except Exception:
				connection.close()
				raise


def decode_history_payload(payload):
	return zlib.decompress(payload).decode("utf-8")

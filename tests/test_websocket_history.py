import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from websocket_history import SQLiteWebSocketHistory, decode_history_payload


class SQLiteWebSocketHistoryTests(unittest.TestCase):
	def test_history_persists_across_instances_and_snapshot_has_a_live_boundary(self):
		with tempfile.TemporaryDirectory() as directory:
			path = Path(directory) / "history.sqlite3"
			first_history = SQLiteWebSocketHistory(path)
			first_history.initialize()
			first_id = first_history.append('{"time":"first"}')

			connection, cursor, through_id = first_history.open_snapshot()
			try:
				second_id = first_history.append('{"time":"second"}')
				rows = cursor.fetchall()
			finally:
				cursor.close()
				connection.close()

			self.assertEqual(through_id, first_id)
			self.assertEqual(
				[(row_id, decode_history_payload(payload)) for row_id, payload in rows],
				[(first_id, '{"time":"first"}')],
			)
			self.assertGreater(second_id, through_id)

			reopened_history = SQLiteWebSocketHistory(path)
			reopened_history.initialize()
			connection, cursor, _ = reopened_history.open_snapshot()
			try:
				messages = [
					decode_history_payload(payload)
					for _, payload in cursor.fetchall()
				]
			finally:
				cursor.close()
				connection.close()
			self.assertEqual(messages, ['{"time":"first"}', '{"time":"second"}'])

	def test_initialize_removes_expired_records(self):
		with tempfile.TemporaryDirectory() as directory:
			path = Path(directory) / "history.sqlite3"
			history = SQLiteWebSocketHistory(path, retention_seconds=60)
			history.initialize()
			history.append('{"time":"expired"}')

			connection = sqlite3.connect(path)
			try:
				connection.execute(
					"UPDATE websocket_history SET received_at = ?",
					(time.time() - 61,),
				)
				connection.commit()
			finally:
				connection.close()

			history.initialize()
			connection, cursor, _ = history.open_snapshot()
			try:
				self.assertEqual(cursor.fetchall(), [])
			finally:
				cursor.close()
				connection.close()


if __name__ == "__main__":
	unittest.main()

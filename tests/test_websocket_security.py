import unittest

from websocket_security import is_allowed_websocket_origin


class WebSocketOriginTests(unittest.TestCase):
    def test_allows_local_reader_clients(self):
        for origin in (
            None,
            "null",
            "file://",
            "http://localhost:8000",
            "http://127.0.0.1:8000",
            "http://[::1]:8000",
            "https://localhost:8000",
        ):
            with self.subTest(origin=origin):
                self.assertTrue(is_allowed_websocket_origin(origin))

    def test_rejects_non_local_or_malformed_origins(self):
        for origin in (
            "https://example.com",
            "http://localhost.example.com",
            "http://example.com@localhost",
            "http://localhost/path",
            "http://localhost:99999",
            "not an origin",
        ):
            with self.subTest(origin=origin):
                self.assertFalse(is_allowed_websocket_origin(origin))

    def test_allows_origin_matching_remote_feed_host(self):
        for origin in (
            "http://146.186.163.141",
            "https://146.186.163.141",
        ):
            with self.subTest(origin=origin):
                self.assertTrue(
                    is_allowed_websocket_origin(
                        origin,
                        "146.186.163.141:8765",
                    )
                )

    def test_rejects_origin_not_matching_remote_feed_host(self):
        self.assertFalse(
            is_allowed_websocket_origin(
                "http://example.com",
                "146.186.163.141:8765",
            )
        )


if __name__ == "__main__":
    unittest.main()

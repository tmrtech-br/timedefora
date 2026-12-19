import io
import unittest
from unittest.mock import patch
from urllib.error import URLError

import check_availability as monitor


class Response(io.BytesIO):
    status = 200


class AvailabilityTests(unittest.TestCase):
    @patch.object(monitor, "urlopen")
    def test_health_ok_and_degraded(self, request):
        request.return_value = Response(b'{"status":"ok","database":true}')
        self.assertTrue(monitor.check("API", "https://example.invalid", True))
        request.return_value = Response(b'{"status":"degraded","database":false}')
        self.assertFalse(monitor.check("API", "https://example.invalid", True))
        request.return_value = Response(b'not json')
        self.assertFalse(monitor.check("API", "https://example.invalid", True))

    @patch.object(monitor, "urlopen", side_effect=URLError("offline"))
    def test_network_error(self, request):
        self.assertFalse(monitor.check("site", "https://example.invalid", False))

    @patch.object(monitor, "check", side_effect=[False, True])
    def test_checks_both_endpoints_and_fails(self, check):
        self.assertEqual(monitor.main(), 1)
        self.assertEqual(check.call_count, 2)


if __name__ == "__main__":
    unittest.main()

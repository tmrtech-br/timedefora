import io
import unittest
from unittest.mock import patch
from urllib.error import URLError

import check_availability as monitor


class Response(io.BytesIO):
    status = 200


class AvailabilityTests(unittest.TestCase):
    @patch.object(monitor, "urlopen")
    @patch.object(monitor.time, "sleep")
    def test_health_ok_and_degraded(self, sleep, request):
        request.return_value = Response(b'{"status":"ok","database":true}')
        self.assertTrue(monitor.check("API", "https://example.invalid", True))
        request.side_effect = lambda *args, **kwargs: Response(b'{"status":"degraded","database":false}')
        self.assertFalse(monitor.check("API", "https://example.invalid", True))
        request.side_effect = lambda *args, **kwargs: Response(b'not json')
        self.assertFalse(monitor.check("API", "https://example.invalid", True))

    @patch.object(monitor, "urlopen", side_effect=URLError("offline"))
    @patch.object(monitor.time, "sleep")
    def test_network_error(self, sleep, request):
        self.assertFalse(monitor.check("site", "https://example.invalid", False))
        self.assertEqual(request.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    @patch.object(monitor.time, "sleep")
    @patch.object(monitor, "urlopen", side_effect=[URLError("transitório"), Response(b'OK')])
    def test_transient_error_recovers(self, request, sleep):
        self.assertTrue(monitor.check("site", "https://example.invalid", False))
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once_with(10)

    @patch.object(monitor, "check", side_effect=[False, True])
    def test_checks_both_endpoints_and_fails(self, check):
        self.assertEqual(monitor.main(), 1)
        self.assertEqual(check.call_count, 2)


if __name__ == "__main__":
    unittest.main()

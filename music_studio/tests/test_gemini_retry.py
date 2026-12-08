import unittest
import threading
from unittest.mock import Mock, patch
from music_studio.gemini_director import request_with_retry, provider_error
from music_studio.queue import Cancelled

class RetryTests(unittest.TestCase):
    def response(self,code,headers=None):
        return Mock(status_code=code,headers=headers or {})

    def test_503_recovery(self):
        call=Mock(side_effect=[self.response(503,{"Retry-After":"9"}),self.response(503),self.response(200)])
        with patch("music_studio.gemini_director.time.sleep") as sleep:
            self.assertEqual(request_with_retry(call,"url").status_code,200)
            self.assertEqual([x.args[0] for x in sleep.call_args_list],[9,10])
        self.assertEqual(call.call_count,3)

    def test_permanent_failure_not_retried(self):
        for code in (400,403,404,429):
            call=Mock(return_value=self.response(code))
            self.assertEqual(request_with_retry(call,"url").status_code,code)
            call.assert_called_once()

    def test_retry_exhausted(self):
        call=Mock(return_value=self.response(503))
        with patch("music_studio.gemini_director.time.sleep"):
            self.assertEqual(request_with_retry(call,"url").status_code,503)
        self.assertEqual(call.call_count,5)

    def test_cancel_during_delay(self):
        cancel=Mock()
        cancel.is_set.return_value=False
        cancel.wait.return_value=True
        call=Mock(return_value=self.response(503))
        with self.assertRaises(Cancelled):
            request_with_retry(call,"url",cancel=cancel)
        call.assert_called_once()

    def test_safe_error(self):
        response=self.response(503)
        response.json.return_value={"error":{"status":"UNAVAILABLE","message":"secret user content"}}
        error=provider_error(response,"gemini-test")
        self.assertIn("UNAVAILABLE",error)
        self.assertNotIn("secret user content",error)

if __name__=="__main__": unittest.main()

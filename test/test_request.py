"""Offline tests for request handling: status codes, retries and URLs."""

import math
import unittest
from unittest import mock

import requests

import pybomwater.bom_water as bm


def _response(status_code, text=''):
    response = requests.Response()
    response.status_code = status_code
    response._content = text.encode()
    response.url = 'https://www.bom.gov.au/waterdata/services'
    return response


class TestRequestStatusHandling(unittest.TestCase):
    """Issue #5: response status codes are checked."""

    def setUp(self):
        self.bom = bm.BomWater(request_interval=0, max_retries=2)
        self.bom.session = mock.Mock()
        sleep = mock.patch.object(bm.time, 'sleep')
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def test_ok_response_is_returned(self):
        ok = _response(200, '<ok/>')
        self.bom.session.post.return_value = ok

        result = self.bom.request(self.bom.actions.GetFeatureOfInterest)

        self.assertIs(result, ok)
        self.bom.session.post.assert_called_once()

    def test_client_error_raises_with_status_and_body(self):
        self.bom.session.post.return_value = _response(400, 'bad query')

        with self.assertRaises(requests.exceptions.HTTPError) as ctx:
            self.bom.request(self.bom.actions.GetFeatureOfInterest)

        self.assertIn('HTTP 400', str(ctx.exception))
        self.assertIn('bad query', str(ctx.exception))
        self.assertEqual(ctx.exception.response.status_code, 400)
        self.bom.session.post.assert_called_once()  # 4xx is not retried

    def test_server_error_is_retried_then_succeeds(self):
        ok = _response(200, '<ok/>')
        self.bom.session.post.side_effect = [_response(503), ok]

        result = self.bom.request(self.bom.actions.GetFeatureOfInterest)

        self.assertIs(result, ok)
        self.assertEqual(self.bom.session.post.call_count, 2)

    def test_rate_limit_honours_retry_after(self):
        limited = _response(429)
        limited.headers['Retry-After'] = '7'
        self.bom.session.post.side_effect = [limited, _response(200)]

        self.bom.request(self.bom.actions.GetFeatureOfInterest)

        self.sleep.assert_any_call(7.0)

    def test_server_error_raises_after_retries_run_out(self):
        self.bom.session.post.return_value = _response(503, 'unavailable')

        with self.assertRaises(requests.exceptions.HTTPError) as ctx:
            self.bom.request(self.bom.actions.GetFeatureOfInterest)

        self.assertIn('HTTP 503', str(ctx.exception))
        self.assertEqual(self.bom.session.post.call_count, 3)  # 1 + max_retries


class TestUrls(unittest.TestCase):
    """Issue #14: BoM is served over https only."""

    def setUp(self):
        self.bom = bm.BomWater(request_interval=0)

    def test_kvp_builder_uses_https(self):
        url = self.bom.bom_url_KVP_builder('GetDataAvailability', 'a=b')
        self.assertTrue(url.startswith('https://www.bom.gov.au/'), url)
        self.assertTrue(url.endswith('&a=b'), url)

    def test_requests_go_to_https_endpoints(self):
        self.bom.session = mock.Mock()
        self.bom.session.get.return_value = _response(200)
        self.bom.session.post.return_value = _response(200)

        self.bom.request(self.bom.actions.GetCapabilities)
        self.bom.request(self.bom.actions.GetFeatureOfInterest)

        get_url = self.bom.session.get.call_args.args[0]
        post_url = self.bom.session.post.call_args.args[0]
        self.assertTrue(get_url.startswith('https://'), get_url)
        self.assertTrue(post_url.startswith('https://'), post_url)


class TestParseFloat(unittest.TestCase):

    def setUp(self):
        self.bom = bm.BomWater(request_interval=0)

    def test_numbers_parse(self):
        self.assertEqual(self.bom._parse_float('1.5'), 1.5)
        self.assertEqual(self.bom._parse_float(2), 2.0)

    def test_missing_or_invalid_values_are_nan(self):
        for value in (None, '', 'abc', [1]):
            with self.subTest(value=value):
                self.assertTrue(math.isnan(self.bom._parse_float(value)))


if __name__ == '__main__':
    unittest.main()

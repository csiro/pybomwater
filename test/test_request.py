"""Offline tests for request handling: status codes, retries and URLs."""

import math
from unittest import mock

import pytest
import requests

import pybomwater.bom_water as bm


def _response(status_code, text=''):
    response = requests.Response()
    response.status_code = status_code
    response._content = text.encode()
    response.url = 'https://www.bom.gov.au/waterdata/services'
    return response


@pytest.fixture
def bom():
    return bm.BomWater(request_interval=0)


@pytest.fixture
def sleep():
    with mock.patch.object(bm.time, 'sleep') as sleep:
        yield sleep


@pytest.fixture
def retrying_bom(sleep):
    """A client with a mocked session that retries twice without sleeping."""
    bom = bm.BomWater(request_interval=0, max_retries=2)
    bom.session = mock.Mock()
    return bom


class TestRequestStatusHandling:
    """Issue #5: response status codes are checked."""

    def test_ok_response_is_returned(self, retrying_bom):
        ok = _response(200, '<ok/>')
        retrying_bom.session.post.return_value = ok

        result = retrying_bom.request(retrying_bom.actions.GetFeatureOfInterest)

        assert result is ok
        retrying_bom.session.post.assert_called_once()

    def test_client_error_raises_with_status_and_body(self, retrying_bom):
        retrying_bom.session.post.return_value = _response(400, 'bad query')

        with pytest.raises(requests.exceptions.HTTPError) as error:
            retrying_bom.request(retrying_bom.actions.GetFeatureOfInterest)

        assert 'HTTP 400' in str(error.value)
        assert 'bad query' in str(error.value)
        assert error.value.response.status_code == 400
        retrying_bom.session.post.assert_called_once()  # 4xx is not retried

    def test_server_error_is_retried_then_succeeds(self, retrying_bom):
        ok = _response(200, '<ok/>')
        retrying_bom.session.post.side_effect = [_response(503), ok]

        result = retrying_bom.request(retrying_bom.actions.GetFeatureOfInterest)

        assert result is ok
        assert retrying_bom.session.post.call_count == 2

    def test_rate_limit_honours_retry_after(self, retrying_bom, sleep):
        limited = _response(429)
        limited.headers['Retry-After'] = '7'
        retrying_bom.session.post.side_effect = [limited, _response(200)]

        retrying_bom.request(retrying_bom.actions.GetFeatureOfInterest)

        sleep.assert_any_call(7.0)

    def test_server_error_raises_after_retries_run_out(self, retrying_bom):
        retrying_bom.session.post.return_value = _response(503, 'unavailable')

        with pytest.raises(requests.exceptions.HTTPError) as error:
            retrying_bom.request(retrying_bom.actions.GetFeatureOfInterest)

        assert 'HTTP 503' in str(error.value)
        assert retrying_bom.session.post.call_count == 3  # 1 + max_retries


class TestUrls:
    """Issue #14: BoM is served over https only."""

    def test_kvp_builder_uses_https(self, bom):
        url = bom.bom_url_KVP_builder('GetDataAvailability', 'a=b')
        assert url.startswith('https://www.bom.gov.au/'), url
        assert url.endswith('&a=b'), url

    def test_requests_go_to_https_endpoints(self, bom):
        bom.session = mock.Mock()
        bom.session.get.return_value = _response(200)
        bom.session.post.return_value = _response(200)

        bom.request(bom.actions.GetCapabilities)
        bom.request(bom.actions.GetFeatureOfInterest)

        get_url = bom.session.get.call_args.args[0]
        post_url = bom.session.post.call_args.args[0]
        assert get_url.startswith('https://'), get_url
        assert post_url.startswith('https://'), post_url


class TestParseFloat:

    def test_numbers_parse(self, bom):
        assert bom._parse_float('1.5') == 1.5
        assert bom._parse_float(2) == 2.0

    @pytest.mark.parametrize('value', [None, '', 'abc', [1]])
    def test_missing_or_invalid_values_are_nan(self, bom, value):
        assert math.isnan(bom._parse_float(value))

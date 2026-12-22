"""Offline tests for BoM error reports, time validation and response parsing (#12)."""

import types
from unittest import mock

import pandas as pd
import pytest
import requests

import pybomwater.bom_water as bm


def _response(status_code, text=''):
    response = requests.Response()
    response.status_code = status_code
    response._content = text.encode()
    response.url = 'https://www.bom.gov.au/waterdata/services'
    return response


# What BoM returns for a GetObservation with an unparseable date.
INVALID_DATE_REPORT = (
    '<?xml version="1.0" ?><ExceptionReport><Exception exceptionCode="InvalidParameterValue">'
    '<ExceptionText>Could not parse date.</ExceptionText></Exception></ExceptionReport>'
)
# What BoM returns when end is before begin.
DATASOURCE_REPORT = (
    '<?xml version="1.0" ?><ExceptionReport><Exception exceptionCode="DatasourceError">'
    '<ExceptionText>Error occured in WDP.</ExceptionText></Exception></ExceptionReport>'
)

SOAP_HEAD = (
    '<soap12:Envelope xmlns:soap12="http://www.w3.org/2003/05/soap-envelope" '
    'xmlns:sos="http://www.opengis.net/sos/2.0" xmlns:gda="http://www.opengis.net/sosgda/1.0" '
    'xmlns:gml="http://www.opengis.net/gml/3.2" xmlns:xlink="http://www.w3.org/1999/xlink">'
    '<soap12:Body>'
)
SOAP_TAIL = '</soap12:Body></soap12:Envelope>'

EMPTY_FOI_RESPONSE = SOAP_HEAD + '<sos:GetFeatureOfInterestResponse></sos:GetFeatureOfInterestResponse>' + SOAP_TAIL
EMPTY_GDA_RESPONSE = SOAP_HEAD + '<gda:GetDataAvailabilityResponse></gda:GetDataAvailabilityResponse>' + SOAP_TAIL
GDA_RESPONSE = SOAP_HEAD + (
    '<gda:GetDataAvailabilityResponse>'
    '<gda:dataAvailabilityMember gml:id="Ki.DAM.0">'
    '<gda:procedure xlink:href="http://bom.gov.au/waterdata/services/tstypes/R_PC_1ST" xlink:title="Received.Combined.AsStored.1"/>'
    '<gda:observedProperty xlink:href="http://bom.gov.au/waterdata/services/parameters/Water Course Discharge" xlink:title="Water Course Discharge"/>'
    '<gda:featureOfInterest xlink:href="http://bom.gov.au/waterdata/services/stations/410779" xlink:title="Tugg. Ck. U/S Sewer"/>'
    '<gda:phenomenonTime nilReason="missing"/>'
    '</gda:dataAvailabilityMember>'
    '<gda:dataAvailabilityMember gml:id="Ki.DAM.2">'
    '<gda:procedure xlink:href="http://bom.gov.au/waterdata/services/tstypes/Pat4_C_B_1_DailyMean" xlink:title="DMQaQc.Merged.DailyMean.24HR"/>'
    '<gda:observedProperty xlink:href="http://bom.gov.au/waterdata/services/parameters/Water Course Discharge" xlink:title="Water Course Discharge"/>'
    '<gda:featureOfInterest xlink:href="http://bom.gov.au/waterdata/services/stations/410779" xlink:title="Tugg. Ck. U/S Sewer"/>'
    '<gda:phenomenonTime><gml:TimePeriod gml:id="Ki.TP.2">'
    '<gml:beginPosition>1986-02-04T00:00:00.000+10:00</gml:beginPosition>'
    '<gml:endPosition>2026-12-19T00:00:00.000+10:00</gml:endPosition>'
    '</gml:TimePeriod></gda:phenomenonTime>'
    '</gda:dataAvailabilityMember>'
    '</gda:GetDataAvailabilityResponse>'
) + SOAP_TAIL


@pytest.fixture
def bom():
    return bm.BomWater(request_interval=0)


@pytest.fixture
def no_sleep():
    with mock.patch.object(bm.time, 'sleep') as sleep:
        yield sleep


@pytest.fixture
def mocked_bom(no_sleep):
    """A client with a mocked session that retries twice without sleeping."""
    bom = bm.BomWater(request_interval=0, max_retries=2)
    bom.session = mock.Mock()
    return bom


class TestExceptionReports:

    def test_client_error_report_raises_without_retry(self, mocked_bom):
        mocked_bom.session.post.return_value = _response(500, INVALID_DATE_REPORT)

        with pytest.raises(bm.BomWaterError) as ctx:
            mocked_bom.request(mocked_bom.actions.GetFeatureOfInterest)

        assert ctx.value.code == 'InvalidParameterValue'
        assert ctx.value.text == 'Could not parse date.'
        assert 'Could not parse date.' in str(ctx.value)
        assert '<ExceptionReport>' not in str(ctx.value)
        assert isinstance(ctx.value, requests.exceptions.HTTPError)
        mocked_bom.session.post.assert_called_once()

    def test_server_error_report_is_retried_then_raised(self, mocked_bom):
        mocked_bom.session.post.return_value = _response(500, DATASOURCE_REPORT)

        with pytest.raises(bm.BomWaterError) as ctx:
            mocked_bom.request(mocked_bom.actions.GetFeatureOfInterest)

        assert ctx.value.code == 'DatasourceError'
        assert mocked_bom.session.post.call_count == 3  # 1 + max_retries

    def test_namespaced_report_is_parsed(self):
        text = (
            '<ows:ExceptionReport xmlns:ows="http://www.opengis.net/ows/1.1">'
            '<ows:Exception exceptionCode="MissingParameterValue">'
            '<ows:ExceptionText>procedure is required</ows:ExceptionText>'
            '</ows:Exception></ows:ExceptionReport>'
        )
        assert bm._parse_exception_report(text) == \
            ('MissingParameterValue', 'procedure is required')

    @pytest.mark.parametrize('text', ['', 'Service Unavailable', '<html><body>error</body></html>'])
    def test_non_report_bodies_are_ignored(self, text):
        assert bm._parse_exception_report(text) is None

    def test_request_observations_propagates_errors(self, mocked_bom):
        # Previously turned into AssertionError, hiding BoM's message.
        mocked_bom.session.post.return_value = _response(500, INVALID_DATE_REPORT)

        with pytest.raises(bm.BomWaterError):
            mocked_bom.request_observations(
                ['http://bom.gov.au/waterdata/services/stations/410779'],
                'Water Temperature', 'Pat1_C_B_1_DailyMean',
                '2020-01-01T00:00:00+10', '2020-01-31T00:00:00+10',
            )


class TestTimeRangeValidation:

    @pytest.fixture
    def bom(self):
        bom = bm.BomWater(request_interval=0)
        bom.session = mock.Mock()
        return bom

    def test_unparseable_time_is_rejected_before_sending(self, bom):
        with pytest.raises(ValueError, match='ISO 8601'):
            bom.request(bom.actions.GetObservation, ['x'], 'p', 'q',
                        'not-a-date', '2020-01-31T00:00:00+10')
        bom.session.post.assert_not_called()

    def test_end_before_begin_is_rejected_before_sending(self, bom):
        with pytest.raises(ValueError, match='before begin'):
            bom.request(bom.actions.GetObservation, ['x'], 'p', 'q',
                        '2020-02-01T00:00:00+10', '2020-01-01T00:00:00+10')
        bom.session.post.assert_not_called()

    def test_valid_or_absent_times_are_sent(self, bom):
        bom.session.post.return_value = _response(200)
        bom.request(bom.actions.GetObservation, ['x'], 'p', 'q',
                    '2020-01-01T00:00:00+10', '2020-01-01T00:00:00+10')
        bom.request(bom.actions.GetFeatureOfInterest)
        assert bom.session.post.call_count == 2


class TestFeatureOfInterestParsing:

    def test_empty_response_gives_empty_collection(self, bom):
        features = bom.create_feature_list(bom.xml_to_json(EMPTY_FOI_RESPONSE), None)
        assert features['features'] == []

    def test_wrong_response_type_names_what_was_found(self, bom):
        with pytest.raises(ValueError, match='GetFeatureOfInterestResponse.*GetDataAvailabilityResponse'):
            bom.create_feature_list(bom.xml_to_json(EMPTY_GDA_RESPONSE), None)

    def test_non_soap_response_is_rejected(self, bom):
        with pytest.raises(ValueError, match='Not a BoM SOS SOAP response'):
            bom.create_feature_list({'html': {}}, None)


class TestDataAvailabilityParsing:

    def test_members_become_rows(self, bom):
        df = bom.parse_data_availability(types.SimpleNamespace(text=GDA_RESPONSE))

        assert len(df) == 2
        assert list(df.columns) == \
            ['station', 'station_name', 'property', 'procedure', 'procedure_title', 'begin', 'end']
        daily = df[df.procedure == 'Pat4_C_B_1_DailyMean'].iloc[0]
        assert daily.station == 'http://bom.gov.au/waterdata/services/stations/410779'
        assert daily.property == 'Water Course Discharge'
        assert daily.begin == pd.Timestamp('1986-02-03T14:00:00Z')
        assert daily.end == pd.Timestamp('2026-12-18T14:00:00Z')

    def test_missing_period_is_nat(self, bom):
        df = bom.parse_data_availability(types.SimpleNamespace(text=GDA_RESPONSE))
        received = df[df.procedure == 'R_PC_1ST'].iloc[0]
        assert pd.isna(received.begin)
        assert pd.isna(received.end)

    def test_empty_response_gives_empty_frame_with_columns(self, bom):
        df = bom.parse_data_availability(types.SimpleNamespace(text=EMPTY_GDA_RESPONSE))
        assert len(df) == 0
        assert 'procedure' in df.columns

    def test_wrong_response_type_is_rejected(self, bom):
        with pytest.raises(ValueError, match='GetDataAvailabilityResponse'):
            bom.parse_data_availability(types.SimpleNamespace(text=EMPTY_FOI_RESPONSE))


def _availability(rows):
    df = pd.DataFrame(rows, columns=['station', 'station_name', 'property', 'procedure',
                                     'procedure_title', 'begin', 'end'])
    for col in ('begin', 'end'):
        df[col] = pd.to_datetime(df[col], utc=True)
    return df


class TestAvailabilityCheck:
    """#12 part 2: skip stations without the series before requesting observations."""

    STATIONS = [f'http://bom.gov.au/waterdata/services/stations/{n}' for n in ('A', 'B', 'C', 'D')]

    def _check(self, bom, availability, begin='2020-01-01T00:00:00+10', end='2020-12-31T00:00:00+10'):
        with mock.patch.object(bom, 'get_data_availability', return_value=availability) as gda:
            result = bom._stations_with_data(self.STATIONS, 'Water Temperature',
                                             'Pat1_C_B_1_DailyMean', begin, end)
        gda.assert_called_once_with(self.STATIONS, 'Water Temperature', 'Pat1_C_B_1_DailyMean')
        return result

    def test_keeps_only_stations_whose_period_overlaps(self, bom):
        a, b, c, d = self.STATIONS
        result = self._check(bom, _availability([
            {'station': a, 'begin': '2010-01-01T00:00:00Z', 'end': '2026-01-01T00:00:00Z'},  # overlaps
            {'station': b, 'begin': '2000-01-01T00:00:00Z', 'end': '2019-06-30T00:00:00Z'},  # ends before
            {'station': c, 'begin': '2021-06-01T00:00:00Z', 'end': '2026-01-01T00:00:00Z'},  # starts after
            # d: BoM doesn't list the series at all
        ]))
        assert result == [a]

    def test_keeps_stations_with_missing_period(self, bom):
        a = self.STATIONS[0]
        result = self._check(bom, _availability([{'station': a, 'begin': None, 'end': None}]))
        assert result == [a]

    def test_keeps_station_order(self, bom):
        a, b, c, d = self.STATIONS
        period = {'begin': '2000-01-01T00:00:00Z', 'end': '2026-01-01T00:00:00Z'}
        result = self._check(bom, _availability([{'station': s, **period} for s in (d, b, a)]))
        assert result == [a, b, d]

    def test_no_time_range_keeps_any_listed_series(self, bom):
        a, b, c, d = self.STATIONS
        result = self._check(bom, _availability([
            {'station': b, 'begin': '2000-01-01T00:00:00Z', 'end': '2001-01-01T00:00:00Z'},
        ]), begin=None, end=None)
        assert result == [b]

    def test_failed_check_keeps_all_stations(self, bom, caplog):
        with mock.patch.object(bom, 'get_data_availability',
                               side_effect=requests.exceptions.HTTPError('403')):
            with caplog.at_level('WARNING', logger='pybomwater.bom_water'):
                result = bom._stations_with_data(self.STATIONS, 'p', 'q', None, None)
        assert result == self.STATIONS
        assert any(r.levelname == 'WARNING' and r.name == 'pybomwater.bom_water'
                   for r in caplog.records)

    def test_check_can_be_turned_off(self):
        bom = bm.BomWater(request_interval=0, check_availability=False)
        with mock.patch.object(bom, 'get_data_availability') as gda:
            assert bom._stations_with_data(self.STATIONS, 'p', 'q', None, None) == self.STATIONS
        gda.assert_not_called()

    def test_no_stations_with_data_means_no_observation_requests(self, bom):
        with mock.patch.object(bom, '_stations_with_data', return_value=[]), \
                mock.patch.object(bom, 'request_observations') as obs:
            result = bom.batch_request_observations(
                'p', 'q', None, None,
                {'features': [{'properties': {'long_name': s}} for s in self.STATIONS]})
        assert result == []
        obs.assert_not_called()


class TestRequestBatching:
    """BoM's edge rejects request bodies over ~16 KB (~150 stations) with HTTP 403."""

    STATIONS = [f'http://bom.gov.au/waterdata/services/stations/S{n:04d}' for n in range(250)]

    @pytest.fixture
    def bom(self, no_sleep):
        bom = bm.BomWater(request_interval=0)
        bom.session = mock.Mock()
        return bom

    @staticmethod
    def _stations_per_request(bom):
        return [call.args[1].count('<sos:featureOfInterest>') for call in bom.session.post.call_args_list]

    def test_data_availability_is_batched(self, bom):
        bom.session.post.return_value = _response(200, EMPTY_GDA_RESPONSE)
        df = bom.get_data_availability(self.STATIONS)
        assert self._stations_per_request(bom) == [100, 100, 50]
        assert len(df) == 0

    def test_data_availability_of_no_stations_sends_nothing(self, bom):
        df = bom.get_data_availability([])
        bom.session.post.assert_not_called()
        assert 'procedure' in df.columns

    def test_station_search_is_batched(self, bom):
        bom.session.post.return_value = _response(200, EMPTY_FOI_RESPONSE)
        bom._request_features(self.STATIONS, 'p', 'q', None, None, [None, None])
        assert self._stations_per_request(bom) == [100, 100, 50]

    def test_observation_chunks_are_capped(self, bom):
        features = {'features': [{'properties': {'long_name': s}} for s in self.STATIONS]}
        with mock.patch.object(bom, '_stations_with_data', side_effect=lambda s, *a: s), \
                mock.patch.object(bom, 'define_request_chunking_size', return_value=10_000), \
                mock.patch.object(bom, 'request_observations') as obs, \
                mock.patch.object(bom, 'parse_data', return_value={}):
            bom.batch_request_observations('p', 'q', None, None, features)
        assert [len(call.args[0]) for call in obs.call_args_list] == [100, 100, 50]

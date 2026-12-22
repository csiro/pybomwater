"""Offline tests for BoM error reports, time validation and response parsing (#12)."""

import types
import unittest
from unittest import mock

import pandas as pd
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


class TestExceptionReports(unittest.TestCase):

    def setUp(self):
        self.bom = bm.BomWater(request_interval=0, max_retries=2)
        self.bom.session = mock.Mock()
        sleep = mock.patch.object(bm.time, 'sleep')
        sleep.start()
        self.addCleanup(sleep.stop)

    def test_client_error_report_raises_without_retry(self):
        self.bom.session.post.return_value = _response(500, INVALID_DATE_REPORT)

        with self.assertRaises(bm.BomWaterError) as ctx:
            self.bom.request(self.bom.actions.GetFeatureOfInterest)

        self.assertEqual(ctx.exception.code, 'InvalidParameterValue')
        self.assertEqual(ctx.exception.text, 'Could not parse date.')
        self.assertIn('Could not parse date.', str(ctx.exception))
        self.assertNotIn('<ExceptionReport>', str(ctx.exception))
        self.assertIsInstance(ctx.exception, requests.exceptions.HTTPError)
        self.bom.session.post.assert_called_once()

    def test_server_error_report_is_retried_then_raised(self):
        self.bom.session.post.return_value = _response(500, DATASOURCE_REPORT)

        with self.assertRaises(bm.BomWaterError) as ctx:
            self.bom.request(self.bom.actions.GetFeatureOfInterest)

        self.assertEqual(ctx.exception.code, 'DatasourceError')
        self.assertEqual(self.bom.session.post.call_count, 3)  # 1 + max_retries

    def test_namespaced_report_is_parsed(self):
        text = (
            '<ows:ExceptionReport xmlns:ows="http://www.opengis.net/ows/1.1">'
            '<ows:Exception exceptionCode="MissingParameterValue">'
            '<ows:ExceptionText>procedure is required</ows:ExceptionText>'
            '</ows:Exception></ows:ExceptionReport>'
        )
        self.assertEqual(
            bm._parse_exception_report(text),
            ('MissingParameterValue', 'procedure is required'),
        )

    def test_non_report_bodies_are_ignored(self):
        for text in ('', 'Service Unavailable', '<html><body>error</body></html>'):
            with self.subTest(text=text):
                self.assertIsNone(bm._parse_exception_report(text))

    def test_request_observations_propagates_errors(self):
        # Previously turned into AssertionError, hiding BoM's message.
        self.bom.session.post.return_value = _response(500, INVALID_DATE_REPORT)

        with self.assertRaises(bm.BomWaterError):
            self.bom.request_observations(
                ['http://bom.gov.au/waterdata/services/stations/410779'],
                'Water Temperature', 'Pat1_C_B_1_DailyMean',
                '2020-01-01T00:00:00+10', '2020-01-31T00:00:00+10',
            )


class TestTimeRangeValidation(unittest.TestCase):

    def setUp(self):
        self.bom = bm.BomWater(request_interval=0)
        self.bom.session = mock.Mock()

    def test_unparseable_time_is_rejected_before_sending(self):
        with self.assertRaisesRegex(ValueError, 'ISO 8601'):
            self.bom.request(self.bom.actions.GetObservation, ['x'], 'p', 'q',
                             'not-a-date', '2020-01-31T00:00:00+10')
        self.bom.session.post.assert_not_called()

    def test_end_before_begin_is_rejected_before_sending(self):
        with self.assertRaisesRegex(ValueError, 'before begin'):
            self.bom.request(self.bom.actions.GetObservation, ['x'], 'p', 'q',
                             '2020-02-01T00:00:00+10', '2020-01-01T00:00:00+10')
        self.bom.session.post.assert_not_called()

    def test_valid_or_absent_times_are_sent(self):
        self.bom.session.post.return_value = _response(200)
        self.bom.request(self.bom.actions.GetObservation, ['x'], 'p', 'q',
                         '2020-01-01T00:00:00+10', '2020-01-01T00:00:00+10')
        self.bom.request(self.bom.actions.GetFeatureOfInterest)
        self.assertEqual(self.bom.session.post.call_count, 2)


class TestFeatureOfInterestParsing(unittest.TestCase):

    def setUp(self):
        self.bom = bm.BomWater(request_interval=0)

    def test_empty_response_gives_empty_collection(self):
        features = self.bom.create_feature_list(self.bom.xml_to_json(EMPTY_FOI_RESPONSE), None)
        self.assertEqual(features['features'], [])

    def test_wrong_response_type_names_what_was_found(self):
        with self.assertRaisesRegex(ValueError, 'GetFeatureOfInterestResponse.*GetDataAvailabilityResponse'):
            self.bom.create_feature_list(self.bom.xml_to_json(EMPTY_GDA_RESPONSE), None)

    def test_non_soap_response_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Not a BoM SOS SOAP response'):
            self.bom.create_feature_list({'html': {}}, None)


class TestDataAvailabilityParsing(unittest.TestCase):

    def setUp(self):
        self.bom = bm.BomWater(request_interval=0)

    def test_members_become_rows(self):
        df = self.bom.parse_data_availability(types.SimpleNamespace(text=GDA_RESPONSE))

        self.assertEqual(len(df), 2)
        self.assertEqual(
            list(df.columns),
            ['station', 'station_name', 'property', 'procedure', 'procedure_title', 'begin', 'end'],
        )
        daily = df[df.procedure == 'Pat4_C_B_1_DailyMean'].iloc[0]
        self.assertEqual(daily.station, 'http://bom.gov.au/waterdata/services/stations/410779')
        self.assertEqual(daily.property, 'Water Course Discharge')
        self.assertEqual(daily.begin, pd.Timestamp('1986-02-03T14:00:00Z'))
        self.assertEqual(daily.end, pd.Timestamp('2026-12-18T14:00:00Z'))

    def test_missing_period_is_nat(self):
        df = self.bom.parse_data_availability(types.SimpleNamespace(text=GDA_RESPONSE))
        received = df[df.procedure == 'R_PC_1ST'].iloc[0]
        self.assertTrue(pd.isna(received.begin))
        self.assertTrue(pd.isna(received.end))

    def test_empty_response_gives_empty_frame_with_columns(self):
        df = self.bom.parse_data_availability(types.SimpleNamespace(text=EMPTY_GDA_RESPONSE))
        self.assertEqual(len(df), 0)
        self.assertIn('procedure', df.columns)

    def test_wrong_response_type_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'GetDataAvailabilityResponse'):
            self.bom.parse_data_availability(types.SimpleNamespace(text=EMPTY_FOI_RESPONSE))


if __name__ == '__main__':
    unittest.main()

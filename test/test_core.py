import functools
import gzip
import json
import unittest
from unittest import mock
from datetime import datetime, timedelta
from dateutil import parser
import types
import pytest
import requests
import pybomwater.bom_water as bm
import os
from pathlib import Path
from pybomwater.spatial_util import spatail_utilty
from geojson import Feature, FeatureCollection, Point
import json
import xarray as xr
import shapely
import numpy as np
import vcr
from vcr.persisters.filesystem import CassetteNotFoundError
from vcr.serialize import deserialize as vcr_deserialize, serialize as vcr_serialize

import requests
import xmltodict
import pandas as pd

FTEST = Path(__file__).resolve().parent

# Tests use station IDs: BoM renames stations (3,119 names changed between the
# 2023 cache and December 2026), so bm.features.<name> isn't stable.
STATION = 'http://bom.gov.au/waterdata/services/stations/{}'.format

RUN_LIVE = os.environ.get('PYBOMWATER_RUN_LIVE') == '1'
RECORD = os.environ.get('PYBOMWATER_RECORD') == '1'
CASSETTES = FTEST / 'cassettes'

# Requests are SOAP POSTs to one URL, so the body identifies them.
MATCH_ON = ['method', 'scheme', 'host', 'path', 'query', 'body']


class GzipPersister:
    """Store vcrpy cassettes gzipped: BoM's XML compresses about 35 times."""

    @classmethod
    def load_cassette(cls, cassette_path, serializer):
        path = Path(cassette_path)
        if not path.is_file():
            raise CassetteNotFoundError()
        with gzip.open(path, 'rt', encoding='utf-8') as f:
            return vcr_deserialize(f.read(), serializer)

    @staticmethod
    def save_cassette(cassette_path, cassette_dict, serializer):
        path = Path(cassette_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = vcr_serialize(cassette_dict, serializer).encode('utf-8')
        with path.open('wb') as raw, \
                gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0) as f:
            f.write(data)  # mtime=0: identical recordings give identical files


def _vcr(record_mode):
    recorder = vcr.VCR(
        record_mode=record_mode,
        match_on=MATCH_ON,
        decode_compressed_response=True,
    )
    recorder.register_persister(GzipPersister)
    return recorder


def bom_service(test=None, *, live_only=False):
    """Mark a test that talks to the BoM SOS service.

    - Default: replay the recorded responses in test/cassettes/<test>.yaml.gz,
      offline. Skipped if there is no recording yet.
    - PYBOMWATER_RUN_LIVE=1: call the live service instead.
    - PYBOMWATER_RECORD=1: call the live service and rewrite the recording.

    live_only=True is for tests whose responses are too large to keep in the
    repo: they run only with PYBOMWATER_RUN_LIVE=1.

    Works under pytest and unittest; select with `pytest -m bom_service`.
    """
    if test is None:
        return functools.partial(bom_service, live_only=live_only)

    cassette = CASSETTES / f'{test.__name__}.yaml.gz'

    if live_only:
        wrapped = unittest.skipUnless(
            RUN_LIVE,
            'live-only BoM test (responses too large to record); '
            'set PYBOMWATER_RUN_LIVE=1 to run',
        )(test)
    elif RECORD:
        @functools.wraps(test)
        def wrapped(*args, **kwargs):
            cassette.unlink(missing_ok=True)
            with _vcr('all').use_cassette(str(cassette)):
                return test(*args, **kwargs)
    elif RUN_LIVE:
        wrapped = test
    elif not cassette.exists():
        wrapped = unittest.skip(
            f'no recorded BoM responses ({cassette.name}); '
            'set PYBOMWATER_RECORD=1 to record or PYBOMWATER_RUN_LIVE=1 to run live'
        )(test)
    else:
        @functools.wraps(test)
        def wrapped(*args, **kwargs):
            # Replays need no rate limiting or retry back-off.
            with _vcr('none').use_cassette(str(cassette)), \
                    mock.patch.object(bm.BomWater, '_wait_for_request_slot', lambda self: None), \
                    mock.patch.object(bm.time, 'sleep'):
                return test(*args, **kwargs)

    return pytest.mark.bom_service(wrapped)


# BoM's answer to a GetObservation query that matches no data (#10).
EMPTY_GET_OBSERVATION_RESPONSE = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<soap12:Envelope xmlns:soap12="http://www.w3.org/2003/05/soap-envelope" '
    'xmlns:sos="http://www.opengis.net/sos/2.0" '
    'xmlns:wsa="http://www.w3.org/2005/08/addressing">'
    '<soap12:Header>'
    '<wsa:To>http://www.w3.org/2005/08/addressing/anonymous</wsa:To>'
    '<wsa:Action>http://www.opengis.net/def/serviceOperation/sos/core/2.0/GetObservationResponse</wsa:Action>'
    '<wsa:RelatesTo>0</wsa:RelatesTo>'
    '</soap12:Header>'
    '<soap12:Body><sos:GetObservationResponse/></soap12:Body>'
    '</soap12:Envelope>'
)


class test_core(unittest.TestCase):

    # def __init__(self):
    #     super(test_core, self).__init__(self)
    #     self.setUp()

    @classmethod
    def setUpClass(self):
        print('Dont do this for a moment')
        # remove_file = Path.home() / "bom_water" / "cache" / \
        #                     "waterML_GetCapabilities.json"
        # if remove_file.exists():
        #     remove_file.unlink()

    # def test_user_path(self):
    #     from pathlib import Path
    #     print(Path.home())



    @bom_service
    def test_bom_service(self):
        '''Test that the service is up
        :rtype: None
        '''
        _bm = bm.BomWater()
        try:
            response = _bm.request(_bm.actions.GetCapabilities)
            if response.status_code == 200:
                assert True, "Test BoM service passed"
            else:
                assert False, f'Test BoM service failed with status_code: {response.status_code}'
        except requests.exceptions.RequestException as e:
            assert False, f'Test BoM service failed with RequestException: {e}'
        except requests.exceptions.ConnectionError as ece:
            assert False, f'Test BoM service failed with ConnectionError: {ece}'
        except requests.exceptions.Timeout as et:
            assert False, f'Test BoM service failed with Timeout: {et}'

    @bom_service
    def test_get_capabilities(self):
        '''Get Capabilities test'''
        _bm = bm.BomWater()
        response = _bm.request(_bm.actions.GetCapabilities)
        test_json = _bm.xml_to_json(response.text)#, f'test_GetCapabilities.json')
        actions = test_json['sos:Capabilities']['ows:OperationsMetadata']['ows:Operation']
        for action in actions:
            for property, value in vars(_bm.actions).items():
                if not action['@name'] == 'DescribeSensor':
                    if property == action['@name']:
                        print(value)
                        assert True, f'Test GetCapabilities passed'
                        continue

                assert False, f'Test GetCapabilities, falied to get action: expected {action}'

    @bom_service
    def test_get_feature_of_interest(self):
        '''Get Feature of interest test'''
        _bm = bm.BomWater()
        '''Todo: Need a small bounding box with known stations contained'''
        response = _bm.request(_bm.actions.GetFeatureOfInterest, "http://bom.gov.au/waterdata/services/stations/GW036501.2.2")
        test_json = _bm.xml_to_json(response.text)#, f'test_GetFeatureOfInterest.json')
        features = test_json['soap12:Envelope']['soap12:Body']['sos:GetFeatureOfInterestResponse']['sos:featureMember']
        long_statioId = features['wml2:MonitoringPoint']['gml:identifier']['#text']
        if os.path.basename(long_statioId) == 'GW036501.2.2':
            assert True, "Test GetFeatureOfInterest passed"
        else:
            assert False, "Test GetFeatureOfInterest falied"

    def test_parse_get_data(self):
        '''Test parsing time series'''
        # Generate fictive response object
        with (FTEST / "test_data" / "response.xml").open("r") as fo:
            resp_text = fo.read()
        response = types.SimpleNamespace()
        response.text = resp_text

        _bm = bm.BomWater()
        result = _bm.parse_data(response)
        ts = result['http://bom.gov.au/waterdata/services/stations/915011A']

        # assert ts.shape[1] == 3
        assert ts.data_vars.__contains__('Water Course Discharge [cumec]'), "Values not found"
        assert (ts.Interpolation == "Continuous").all(), "Interpolation not continuous"
        assert len(ts.dims) == 1

        qual = xr.CFTimeIndex.value_counts(ts.Quality.values)
        assert qual[90] == 1075
        assert qual[10] == 295
        assert qual[110] == 172

    @bom_service
    def test_get_feature_of_interest_unknown_station(self):
        """#12: a station search that matches nothing gives an empty collection."""
        _bm = bm.BomWater()
        response = _bm.request(_bm.actions.GetFeatureOfInterest,
                               ['http://bom.gov.au/waterdata/services/stations/NOPE999'])
        features = _bm.create_feature_list(_bm.xml_to_json(response.text), None)
        assert features['features'] == []

    def test_parse_data_empty_response(self):
        """#10: a query with no data returns an empty result, not IndexError."""
        response = types.SimpleNamespace(text=EMPTY_GET_OBSERVATION_RESPONSE)
        _bm = bm.BomWater()
        assert _bm.parse_data(response) == {}
        assert _bm.values_count(response) == 0

    @bom_service
    def test_get_observations_with_no_data(self):
        """#10: station 410779 has no Pat4 daily-mean water temperature."""
        _bm = bm.BomWater()
        station = 'http://bom.gov.au/waterdata/services/stations/410779'
        results = _bm.get_observations(
            [station],
            _bm.properties.Water_Temperature,
            _bm.procedures.Pat4_C_B_1_DailyMean,
            "2020-01-01T00:00:00+10",
            "2020-01-31T00:00:00+10",
            [None, None],
        )
        # GetDataAvailability shows the series is missing, so nothing is requested.
        assert results == []

    def test_sample_time_windows_do_not_exceed_requested_range(self):
        _bm = bm.BomWater()

        windows = _bm._sample_time_windows(
            "2020-01-01T00:00:00+10",
            "2020-01-01T12:00:00+10"
        )

        assert len(windows) == 1
        assert windows[0][1] - windows[0][0] == timedelta(hours=12)

    def test_sample_time_windows_are_bounded_across_long_range(self):
        _bm = bm.BomWater(chunk_sample_size=3)

        windows = _bm._sample_time_windows(
            "2020-01-01T00:00:00+10",
            "2020-10-27T00:00:00+10"
        )

        assert len(windows) == 3
        assert all(end - start == timedelta(days=2) for start, end in windows)
        assert windows[0][0] == _bm._parse_request_datetime("2020-01-01T00:00:00+10")
        assert windows[-1][1] == _bm._parse_request_datetime("2020-10-27T00:00:00+10")

    def test_values_count_counts_all_observation_blocks(self):
        response = types.SimpleNamespace()
        response.text = """
        <soap12:Envelope
            xmlns:soap12="http://www.w3.org/2003/05/soap-envelope"
            xmlns:sos="http://www.opengis.net/sos/2.0"
            xmlns:wml2="http://www.opengis.net/waterml/2.0">
            <soap12:Body>
                <sos:GetObservationResponse>
                    <sos:observationData>
                        <wml2:MeasurementTVP />
                        <wml2:MeasurementTVP />
                    </sos:observationData>
                    <sos:observationData>
                        <wml2:MeasurementTVP />
                    </sos:observationData>
                </sos:GetObservationResponse>
            </soap12:Body>
        </soap12:Envelope>
        """

        _bm = bm.BomWater()

        assert _bm._values_count_by_observation(response) == [2, 1]
        assert _bm.values_count(response) == 3

    def test_define_request_chunking_size_uses_short_time_samples(self):
        _bm = bm.BomWater(chunk_sample_size=3)
        features = [f"http://bom.gov.au/waterdata/services/stations/{index}" for index in range(10)]
        calls = []

        def fake_request_observations(features, property, procedure, t_begin, t_end):
            calls.append((features, t_begin, t_end))
            return types.SimpleNamespace(text="")

        _bm.request_observations = fake_request_observations
        _bm._values_count_by_observation = lambda response: [4, 2]

        chunk_size = _bm.define_request_chunking_size(
            features,
            property="Water_Temperature",
            procedure="Pat1_C_B_1_DailyMean",
            start_date="2020-01-01T00:00:00+10",
            end_date="2020-10-27T00:00:00+10"
        )

        assert chunk_size == 375
        assert len(calls) == 3
        assert all(call[0] == features for call in calls)
        for _, t_begin, t_end in calls:
            begin = _bm._parse_request_datetime(t_begin)
            end = _bm._parse_request_datetime(t_end)
            assert end - begin == timedelta(days=2)


    @bom_service
    def test_get_data_availability(self):
        '''Get Data availability test'''
        _bm = bm.BomWater()
        t_begin = "1930-01-01T00:00:00+10"
        t_end = "2024-12-31T00:00:00+10"

        features = []
        features.append('http://bom.gov.au/waterdata/services/stations/410061')
        procedure = _bm.procedures.Pat4_C_B_1_DailyMean
        prop = _bm.properties.Water_Course_Discharge

        response = _bm.request(_bm.actions.GetDataAvailability, features, prop=None, proced=None, begin=t_begin, end=t_end, lower_corner=None, upper_corner=None)
        availability = _bm.parse_data_availability(response)

        assert len(availability) > 0, 'No data availability returned'
        assert (availability.station == features[0]).all()
        daily = availability[(availability.procedure == procedure) & (availability.property == prop)]
        assert len(daily) == 1, f'Expected one {procedure} {prop} series'
        assert daily.begin.iloc[0] < daily.end.iloc[0]

    @bom_service
    def test_get_observation(self):
        '''Get Observation test'''
        _bm = bm.BomWater()
        t_begin = "2016-01-01T00:00:00+10"
        t_end = "2019-12-31T00:00:00+10"

        features = []
        west_of_dellapool = STATION('GW403571.2.2')
        lk_vic = STATION('GW500594.1.1')
        features.append(west_of_dellapool)
        features.append(lk_vic)
        prop = _bm.properties.Ground_Water_Level
        proced = _bm.procedures.Pat9_C_B_1
        bbox = [None, None]
        results = _bm.get_observations(features, prop, proced, t_begin, t_end, bbox)
        assert len(results) > 0, "No observational data found"
        for result in results:
            da = result[west_of_dellapool]
            assert da.property == prop
            assert da.procedure == proced
            assert len(da.time) > 0
            # LK_VIC's Pat9_C_B_1 series ends in 2002 (per GetDataAvailability and
            # GetObservation), so the availability check leaves it out.
            assert lk_vic not in result

    @bom_service
    def test_get_observation_check_daily(self):
        '''Get Observation test'''
        _bm = bm.BomWater()
        t_begin = "1800-01-01T00:00:00+10"
        t_end = "2030-12-31T00:00:00+10"

        features = []
        f = STATION('222027')  # MOWAMBA @ LYNWOOD
        features.append(f)

        prop = _bm.properties.Water_Temperature
        proced = _bm.procedures.Pat1_C_B_1_DailyMean
        bbox = [None,None]
        results = _bm.get_observations(features, prop, proced, t_begin, t_end, bbox=bbox)
        for result in results:
            da = result[f]
            assert len(results) > 0, "No observational data found"
            assert da.property == prop
            assert da.procedure == proced
            assert len(np.unique(da.time)) == len(da.time), 'Multiple values for daily data, there should be unique daily values!'

        #test slicing
        t_begin = "2002-01-20"
        t_end = "2002-01-26"
        one_week = da.sel(time=slice(t_begin, t_end))
        df_week = _bm.get_observations(features, prop, proced, f'{t_begin}T00:00:00+10', f'{t_end}T00:00:00+10', bbox)
        da_week = df_week[0][f]
        assert one_week == da_week

        # data = xr.open_dataset('./test/test_data/mdb_water_temp/222027.nc')
        # assert data.equals( df['http://bom.gov.au/waterdata/services/stations/222027'])

    @bom_service(live_only=True)
    def test_create_feature_geojson_list(self):
        _bom = bm.BomWater()
        response = _bom.request(_bom.actions.GetFeatureOfInterest, None, None, None, None, None, "-37.505032 140.999283", "-28.157021 153.638824"  )
        response_json = _bom.xml_to_json(response.text)
        fsta = FTEST / "test_data" / "test_station.json"
        fsta.parent.mkdir(exist_ok=True)
        _bom.create_feature_list(response_json, str(fsta) )

    def test_list_features(self):
        _bom = bm.BomWater()
        all_features = _bom.features.__dict__
        assert len(all_features) > 0, "Not features found"
        for key in all_features:
            print(f'Key: {key}, Value: {all_features[key]}')


    @bom_service
    def test_get_features_of_interest(self):
        _bm = bm.BomWater()
        procedure = _bm.procedures.Pat1_C_B_1_DailyMean
        prop = _bm.properties.Water_Temperature
        features = []
        features.append(STATION('410746'))  # Long Gully at Philip
        features.append(STATION('A4261081'))  # Loveday Disposal Basin at Cobdogla Swamp
        response = _bm.request(_bm.actions.GetFeatureOfInterest, features, None, None, None, None, None, None  )
        response_json = _bm.xml_to_json(response.text)
        '''bomwater creates a FeatureCollection which can be used for mapping'''
        feature_list = _bm.create_feature_list(response_json, None )
        su = spatail_utilty()
        mdb_sites = su.filter_feature_list(feature_list, './test/test_data/Spatial/mdb_buffer_1km.shp', False)

        for site in mdb_sites['features']:
            if features.__contains__(site['properties']['long_name']):
                assert True
            else:
                assert False, "Feature not found"

    @bom_service
    def test_check_what_available(self):
        '''Get Data availability test'''
        _bm = bm.BomWater()
        t_begin = "1930-01-01T00:00:00+10"
        t_end = "2024-12-31T00:00:00+10"
        # Setup bounding box for BoM api spatial filter query
        low_left_lat = -37.505032
        low_left_long = 138.00
        upper_right_lat = -24.00
        upper_right_long = 154.00

        lower_left_coords = f'{low_left_lat} {low_left_long}'
        upper_right_coords = f'{upper_right_lat} {upper_right_long}'

        features = []
        feat = 'http://bom.gov.au/waterdata/services/stations/410061'
        features.append(feat)
        response =  _bm.request(_bm.actions.GetDataAvailability, features)
        # response = _bm.request(_bm.actions.GetDataAvailability, features, prop=None, proced=None, begin=t_begin, end=t_end, lower_corner=lower_left_coords, upper_corner=upper_right_coords)
        assert response.status_code == 200, "Response error"
        response_json = _bm.xml_to_json( response.text)
        features_availabilities = response_json['soap12:Envelope']['soap12:Body']['gda:GetDataAvailabilityResponse']['gda:dataAvailabilityMember']
        for feature in features_availabilities: 
            procedure_title = feature['gda:procedure']['@xlink:title']
            observation_property_title = feature['gda:observedProperty']['@xlink:title']
            feature_of_interest_title = feature['gda:featureOfInterest']['@xlink:title']
            feature_of_interest_href = feature['gda:featureOfInterest']['@xlink:href']
            if 'gml:TimePeriod' in feature['gda:phenomenonTime']:
                start_period = feature['gda:phenomenonTime']['gml:TimePeriod']['gml:beginPosition']
            else:
                start_period = '1900-01-01T00:00:00.000+10:00'
            if 'gml:TimePeriod' in feature['gda:phenomenonTime']:
                end_period = feature['gda:phenomenonTime']['gml:TimePeriod']['gml:endPosition']
            else:
                end_period = '1900-01-02T00:00:00.000+10:00'

            assert feature_of_interest_href == feat, 'Feature not found'
            assert procedure_title, 'Procedure is None'
            assert observation_property_title, 'Property is None'
            assert feature_of_interest_title, 'FOI is None'
            assert start_period, 'Start period is None'
            assert end_period, 'End period is None'
            assert self.is_positive_date_period(start_period, end_period), 'Date periods error' 
        
    def is_positive_date_period(self, start_period, end_period):
        # Convert string dates to datetime objects
        start = parser.parse(start_period)
        end = parser.parse(end_period)
        
        # Calculate the difference
        date_diff = end - start
        
        # Check if the difference is positive
        return date_diff.total_seconds() >= 0
       
    def dont_test_list_index_out_of_range(self):
        _bm = bm.BomWater()
        procedure = _bm.procedures.Pat1_C_B_1_DailyMean
        prop = _bm.properties.Water_Temperature

        # Setup bounding box for BoM api spatial filter query
        low_left_lat = -37.505032
        low_left_long = 138.00
        upper_right_lat = -24.00
        upper_right_long = 154.00

        lower_left_coords = f'{low_left_lat} {low_left_long}'
        upper_right_coords = f'{upper_right_lat} {upper_right_long}'
        coords = tuple((lower_left_coords, upper_right_coords))

        t_begin = "1800-01-01T00:00:00+10"
        t_end = "2030-12-31T00:00:00+10"

        spat_dir = r'.\\test\\test_data\\Spatial'
        spatial_path = os.path.join( spat_dir, 'mdb_buffer_1km.shp')#'./test/test_data/Spatial/mdb_buffer_1km.shp'#
        assert os.path.exists(spatial_path)

        results = _bm.get_spatially_filtered_observations( None, str(spatial_path), coords, prop, procedure, t_begin, t_end)
        assert len(results) > 0, 'No results found'

    def divide_chunks(self, l, n):
        # looping till length l
        for i in range(0, len(l), n):
            yield l[i:i + n]

    def test_coords(self):
        low_left_lat =  -35.413204
        low_left_long = 149.047814
        upper_right_lat = -35.406226
        upper_right_long = 149.064809

        lower_left_coords = f'{low_left_lat} {low_left_long}'
        upper_right_coords = f'{upper_right_lat} {upper_right_long}'
        coords = tuple((lower_left_coords, upper_right_coords))
        assert coords[0] == lower_left_coords
        assert coords[1] == upper_right_coords
    

    @bom_service(live_only=True)
    def test_duplicate_dates(self):
        _bm = bm.BomWater()
        procedure = _bm.procedures.Pat4_C_B_1_DailyMean
        prop = _bm.properties.Water_Course_Discharge
        low_left_lat = -37.505032
        low_left_long = 138.00
        upper_right_lat = -24.00
        upper_right_long = 154.00

        lower_left_coords = f'{low_left_lat} {low_left_long}'
        upper_right_coords = f'{upper_right_lat} {upper_right_long}'
        coords = tuple((lower_left_coords, upper_right_coords))
        t_begin = "2000-01-01T00:00:00+10"
        t_end = "2024-12-31T00:00:00+10"

        spatial_path = './test/test_data/Spatial/test_filter_layer.shp'#os.path.join(spatial_test_data_path, 'mdb_buffer_1km.shp')
        results = _bm.get_spatially_filtered_observations( None, spatial_path, coords, prop, procedure, t_begin, t_end)
        for r in results:
            for d in r:
                assert f'{len(np.unique(r[d].time)) == len(r[d].time)} {d}', f'Station: {d} does not have unique daily values, { xr.CFTimeIndex.value_counts(r[d].time)}'

    @bom_service(live_only=True)
    def test_single_feature_obs(self):
        '''Get Observation test'''
        _bm = bm.BomWater()
        t_begin = "1930-01-01T00:00:00+10"
        t_end = "2024-12-31T00:00:00+10"

        features = []
        features.append('http://bom.gov.au/waterdata/services/stations/410061')
        features.append('http://bom.gov.au/waterdata/services/stations/410733')
        features.append('http://bom.gov.au/waterdata/services/stations/410071')
        features.append('http://bom.gov.au/waterdata/services/stations/410700')
        features.append('http://bom.gov.au/waterdata/services/stations/410747')
        features.append('http://bom.gov.au/waterdata/services/stations/410752')
        features.append('http://bom.gov.au/waterdata/services/stations/410070')
        features.append('http://bom.gov.au/waterdata/services/stations/410750')
        features.append('http://bom.gov.au/waterdata/services/stations/410719')
        features.append('http://bom.gov.au/waterdata/services/stations/410038')
        features.append('http://bom.gov.au/waterdata/services/stations/410061')
        features.append('http://bom.gov.au/waterdata/services/stations/41000269')

        procedure = _bm.procedures.Pat4_C_B_1_DailyMean
        prop = _bm.properties.Water_Course_Discharge
        bbox = [None, None]
        results = _bm.get_observations(features, prop, procedure, t_begin, t_end, bbox)
        for r in results:
            for station in r:
                da = r[station]
                assert len(da) > 0, "No observational data found"
                assert da.property == prop, f'Station: {station} properties are incorrect'
                assert len(np.unique(da.time)) == len(da.time), f'Station: {station} does not have unique daily values, { xr.CFTimeIndex.value_counts(da.time)}'


    @bom_service
    def test_filtered_get_observations(self):
        _bm = bm.BomWater()
        procedure = _bm.procedures.Pat1_C_B_1_DailyMean
        prop = _bm.properties.Water_Temperature
        #Single gauge 
        stationNo = "410779"
        coordinates = [ 149.057806, -35.406972]
        #Bounding for single station
        low_left_lat =  -35.413204
        low_left_long = 149.047814
        upper_right_lat = -35.406226
        upper_right_long = 149.064809
        #Whole of the MDB
        # low_left_lat = -37.505032
        # low_left_long = 138.00
        # upper_right_lat = -24.00
        # upper_right_long = 154.00

        lower_left_coords = f'{low_left_lat} {low_left_long}'
        upper_right_coords = f'{upper_right_lat} {upper_right_long}'
        coords = tuple((lower_left_coords, upper_right_coords))

        t_begin = "1930-01-01T00:00:00+10"
        t_end = "2024-12-31T00:00:00+10"

        spatial_path = './test/test_data/Spatial/test_filter_layer.shp'#./test/test_data/Spatial/mdb_buffer_1km.shp'
        results = _bm.get_spatially_filtered_observations( None, spatial_path, coords, prop, procedure, t_begin, t_end)
        
        # This test can be used on a local machine for writing to disk
        #a_path = ''
        # for r in results:
        #     paths = []
        #     for set in r:
        #         base_path = f'./test/test_data/mdb_water_temp'
        #         file_name = f'{os.path.basename(set)}.nc'
        #         paths.append(os.path.join(base_path, file_name))
        #     a_path = paths[0]
        #     xr.save_mfdataset(r.values(), paths, mode='w', format="NETCDF4", groups=None, engine=None, compute=True )

        data = results[0]['http://bom.gov.au/waterdata/services/stations/410779']#xr.open_dataset(a_path)
        #Correct coordinates and station found
        assert all([a == b for a, b in zip(data.coordinates, coordinates)]), "Not expected coordinates"
        assert stationNo == os.path.basename(data.station_no), "Not expected station"
        assert len(data.dims) == 1


    def load_nc_file(self):
        path = './test/test_data/mdb_water_temp/222027.nc'
        data = xr.open_dataset(path)
        assert data != None

    def test_list_bomWater_metadata(self):
        #Use this is debug mode to obtain print statements in the Debug console
        # _bm = bm.BomWater()
        # print(_bm.actions.__dict__)
        # print(_bm.properties.__dict__)
        # print(_bm.procedures.__dict__)
        # print(_bm.feature_of_interest.__dict__)
        # self.write_json_features(_bm.feature_of_interest.__dict__, './test_data/features.json')
        assert True

    def test_load_json_stations(self):
        # {'geometry': {'coordinates': [149.315944, -33.956499], 'type': 'Point'}, 'properties': {'long_name': 'http://bom.gov.au/waterdata/services/stations/41200209', 'name': 'ABERCROMBIE_@_ABER#2', 'stationId': None, 'stationNo': '41200209'}, 'type': 'Feature'}
        result = [149.057806, -35.406972]
        target = '410779'
        answer = spatail_utilty.find_station_coordinates_from(target, None, './test/test_data/mdb_Watertemp_stations.json')
        assert answer == result, 'Incorrect find'

        with open('./test/test_data/mdb_Watertemp_stations.json') as json_file:
            stations =  json.load(json_file)
        answer = spatail_utilty.find_station_coordinates_from(target, stations, None)
        assert answer == result, 'Incorrect find'

        target = '410779'
        with pytest.raises(Exception):
            answer = spatail_utilty.find_station_coordinates_from(target, None, None)

        target = 'not_in_list'
        with pytest.raises(Exception):
            answer = spatail_utilty.find_station_coordinates_from(target, stations=stations, path=None)


    def get_capabilities(self, url):
        response = requests.get(url)
        # Parse the XML response
        data = xmltodict.parse(response.content)

        # Extracting service metadata
        capabilities_info = data.get('sos:Capabilities', {})
        
        # Extracting service identification and provider details
        service_info = capabilities_info.get('ows:ServiceIdentification', {})
        provider_info = capabilities_info.get('ows:ServiceProvider', {})

        # Extracting available offerings (e.g., observations)
        offerings = capabilities_info.get('sos:contents', {}).get('sos:Contents', {}).get('swes:offering', {})# capabilities_info.get('sos:Contents', {}).get('swes:offering', {}).get('sos:ObservationOffering', [])

        # Convert offerings to a more user-friendly format (e.g., DataFrame)
        offerings_list = []
        for offering in offerings:
            offering_details = {
                'Offering ID': offering.get('@gml:id', 'N/A'),
                'Procedure': offering.get('sos:procedure', 'N/A'),
                'ObservableProperty': offering.get('sos:observableProperty', 'N/A'),
                'FeatureOfInterest': offering.get('sos:featureOfInterest', 'N/A'),
                'TimePeriod': offering.get('gml:timePeriod', {}).get('gml:beginPosition', 'N/A') + " to " +
                            offering.get('gml:timePeriod', {}).get('gml:endPosition', 'N/A')
            }
            offerings_list.append(offering_details)

        # Create DataFrame for offerings
        offerings_df = pd.DataFrame(offerings_list)

        # Service info as a summary
        service_summary = {
            'Title': service_info.get('ows:Title', 'N/A'),
            'Abstract': service_info.get('ows:Abstract', 'N/A'),
            'Provider Name': provider_info.get('ows:ProviderName', 'N/A'),
            'Service Type': service_info.get('ows:ServiceType', 'N/A'),
            'Service Version': capabilities_info.get('@version', 'N/A'),
        }

        return service_summary, offerings_df
    
    def future_test_get_cap(self):
        #TODO In the future the response text needs to be parsed into something usable.  Continue this test with intent to parse the xml into pandas tables
        url = "http://www.bom.gov.au/waterdata/services?service=SOS&request=GetCapabilities"
        service_summary, offerings_df = self.get_capabilities(url)
        print(service_summary)
        print(offerings_df)

    def future_test_get_feature_of_interest(self):
        #TODO In the future the response text needs to be parsed into something usable.  Continue this test with intent to parse the xml into pandas tables
        print("Results")

    def future_test_data_availability(self):
        #TODO In the future the response text needs to be parsed into something usable.  Continue this test with intent to parse the xml into pandas tables
        print("Results")

    def future_test_get_observation(self):
        #TODO In the future the response text needs to be parsed into something usable.  Continue this test with intent to parse the xml into pandas tables
        print("Results")

if __name__ == '__main__':
    unittest.main()

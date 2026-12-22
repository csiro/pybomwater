"""Offline tests for the station cache: age, choice of cache, and refresh."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import requests

import pybomwater.bom_water as bm

CAPABILITIES = (
    '<sos:Capabilities xmlns:sos="http://www.opengis.net/sos/2.0" '
    'xmlns:swes="http://www.opengis.net/swes/2.0"><sos:contents><sos:Contents>'
    '<swes:offering><sos:ObservationOffering><swes:procedure>'
    'http://bom.gov.au/waterdata/services/tstypes/Pat1_C_B_1_DailyMean'
    '</swes:procedure></sos:ObservationOffering></swes:offering>'
    '<swes:offering><sos:ObservationOffering><swes:procedure>'
    'http://bom.gov.au/waterdata/services/tstypes/Pat4_C_B_1_DailyMean'
    '</swes:procedure></sos:ObservationOffering></swes:offering>'
    '<swes:observableProperty>http://bom.gov.au/waterdata/services/parameters/Water Temperature</swes:observableProperty>'
    '<swes:observableProperty>http://bom.gov.au/waterdata/services/parameters/Rainfall</swes:observableProperty>'
    '</sos:Contents></sos:contents></sos:Capabilities>'
)


def _station(station_id, name, pos):
    return (
        '<sos:featureMember><wml2:MonitoringPoint>'
        f'<gml:identifier codeSpace="x">http://bom.gov.au/waterdata/services/stations/{station_id}</gml:identifier>'
        f'<gml:name>{name}</gml:name>'
        f'<sams:shape><gml:Point><gml:pos srsName="EPSG:4326">{pos}</gml:pos></gml:Point></sams:shape>'
        '</wml2:MonitoringPoint></sos:featureMember>'
    )


def _stations_response(*stations):
    return (
        '<soap12:Envelope xmlns:soap12="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:sos="http://www.opengis.net/sos/2.0" xmlns:wml2="http://www.opengis.net/waterml/2.0" '
        'xmlns:gml="http://www.opengis.net/gml/3.2" xmlns:sams="http://www.opengis.net/samplingSpatial/2.0">'
        '<soap12:Body><sos:GetFeatureOfInterestResponse>'
        + ''.join(stations)
        + '</sos:GetFeatureOfInterestResponse></soap12:Body></soap12:Envelope>'
    )


TWO_STATIONS = _stations_response(
    _station('A4261081', 'Loveday Disposal Basin at Cobdogla Swamp', '-34.2477 140.399'),
    _station('410746', 'Long Gully at Philip', '-35.351361 149.099806'),
)


def _response(text):
    response = requests.Response()
    response.status_code = 200
    response._content = text.encode()
    return response


def _write_cache(cache_dir, created=None):
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    for name in bm.CACHE_FILES:
        (cache_dir / name).write_text('{}')
    if created is not None:
        (cache_dir / bm.CACHE_INFO).write_text(json.dumps({'created': created.isoformat()}))
    return cache_dir


class CacheTestCase(unittest.TestCase):

    def setUp(self):
        self.bom = bm.BomWater(request_interval=0)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.now = datetime.now(timezone.utc)


class TestCacheAge(CacheTestCase):

    def test_created_is_read_from_cache_info(self):
        cache = _write_cache(self.tmp / 'c', created=self.now - timedelta(days=10))
        self.assertEqual(self.bom._cache_created(cache), self.now - timedelta(days=10))

    def test_without_cache_info_the_station_file_time_is_used(self):
        cache = _write_cache(self.tmp / 'c')
        stamp = (self.now - timedelta(days=3)).timestamp()
        os.utime(cache / 'stations.json', (stamp, stamp))
        self.assertAlmostEqual(self.bom._cache_created(cache).timestamp(), stamp, places=0)

    def test_unreadable_cache_info_falls_back_with_a_warning(self):
        cache = _write_cache(self.tmp / 'c')
        (cache / bm.CACHE_INFO).write_text('not json')
        with self.assertLogs('pybomwater.bom_water', 'WARNING'):
            self.assertIsNotNone(self.bom._cache_created(cache))

    def test_incomplete_cache_has_no_age(self):
        cache = self.tmp / 'c'
        cache.mkdir()
        (cache / 'stations.json').write_text('{}')
        self.assertIsNone(self.bom._cache_created(cache))

    def test_shipped_cache_has_a_date(self):
        self.assertIsNotNone(self.bom._cache_created(self.bom.package_cache))


class TestCacheChoice(CacheTestCase):

    def _select(self, user_created, package_created):
        self.bom.cache = str(_write_cache(self.tmp / 'user', user_created))
        self.bom.package_cache = _write_cache(self.tmp / 'package', package_created)
        self.bom._select_cache()
        return Path(self.bom.stations).parent.name

    def test_newer_user_cache_is_used(self):
        self.assertEqual(self._select(self.now, self.now - timedelta(days=100)), 'user')

    def test_newer_package_cache_is_used(self):
        # e.g. after upgrading to a release that ships a fresher cache
        self.assertEqual(self._select(self.now - timedelta(days=100), self.now), 'package')


class TestAutomaticRefresh(CacheTestCase):

    def _refresh_if_stale(self, age_days, max_age_days=90):
        self.bom.cache_created = self.now - timedelta(days=age_days)
        self.bom.cache_max_age_days = max_age_days
        with mock.patch.object(self.bom, 'refresh_cache') as refresh:
            self.bom._refresh_cache_if_stale()
        return refresh.called

    def test_stale_cache_is_refreshed(self):
        with self.assertLogs('pybomwater.bom_water', 'WARNING') as logs:
            self.assertTrue(self._refresh_if_stale(age_days=91))
        self.assertIn('91 days old', logs.output[0])

    def test_fresh_cache_is_not_refreshed(self):
        self.assertFalse(self._refresh_if_stale(age_days=89))

    def test_none_turns_automatic_refresh_off(self):
        self.assertFalse(self._refresh_if_stale(age_days=5000, max_age_days=None))

    def test_environment_variable_turns_it_off(self):
        with mock.patch.dict(os.environ, {'PYBOMWATER_CACHE_REFRESH': '0'}):
            self.assertIsNone(bm.BomWater(cache_max_age_days=1).cache_max_age_days)

    def test_failed_refresh_keeps_the_cache(self):
        self.bom.cache_created = self.now - timedelta(days=400)
        self.bom.cache_max_age_days = 90
        with mock.patch.object(self.bom, 'refresh_cache', side_effect=requests.ConnectionError('offline')):
            with self.assertLogs('pybomwater.bom_water', 'WARNING') as logs:
                self.bom._refresh_cache_if_stale()  # doesn't raise
        self.assertIn('Could not refresh', logs.output[-1])


class TestRefreshCache(CacheTestCase):

    def _bom_answering(self, stations_xml):
        self.bom.session = mock.Mock()
        self.bom.session.get.return_value = _response(CAPABILITIES)
        self.bom.session.post.return_value = _response(stations_xml)
        return self.bom

    def test_refresh_writes_the_cache_and_reloads_names(self):
        cache = self.tmp / 'fresh'
        self._bom_answering(TWO_STATIONS).refresh_cache(cache)

        self.assertEqual(sorted(p.name for p in cache.iterdir()),
                         sorted([*bm.CACHE_FILES, bm.CACHE_INFO]))
        info = json.loads((cache / bm.CACHE_INFO).read_text())
        self.assertEqual(info['stations'], 2)
        self.assertLess(self.now - datetime.fromisoformat(info['created']), timedelta(minutes=1))

        # Names are reloaded from the new list; old ones are gone.
        self.assertEqual(
            self.bom.features.Loveday_Disposal_Basin_at_Cobdogla_Swamp,
            'http://bom.gov.au/waterdata/services/stations/A4261081',
        )
        self.assertEqual(len(self.bom.features.__dict__), 2)
        self.assertEqual(self.bom.procedures.Pat4_C_B_1_DailyMean, 'Pat4_C_B_1_DailyMean')
        self.assertEqual(self.bom.properties.Water_Temperature, 'Water Temperature')

    def test_empty_station_list_keeps_the_existing_cache(self):
        cache = _write_cache(self.tmp / 'existing', created=self.now - timedelta(days=200))
        before = {p.name: p.read_text() for p in cache.iterdir()}

        with self.assertRaisesRegex(ValueError, 'no stations'):
            self._bom_answering(_stations_response()).refresh_cache(cache)

        self.assertEqual({p.name: p.read_text() for p in cache.iterdir()}, before)


if __name__ == '__main__':
    unittest.main()

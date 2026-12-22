"""Offline tests for the station cache: age, choice of cache, and refresh."""

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest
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


@pytest.fixture
def bom():
    return bm.BomWater(request_interval=0)


@pytest.fixture
def now():
    return datetime.now(timezone.utc)


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records
            if r.name == 'pybomwater.bom_water' and r.levelname == 'WARNING']


class TestCacheAge:

    def test_created_is_read_from_cache_info(self, bom, tmp_path, now):
        cache = _write_cache(tmp_path / 'c', created=now - timedelta(days=10))
        assert bom._cache_created(cache) == now - timedelta(days=10)

    def test_without_cache_info_the_station_file_time_is_used(self, bom, tmp_path, now):
        cache = _write_cache(tmp_path / 'c')
        stamp = (now - timedelta(days=3)).timestamp()
        os.utime(cache / 'stations.json', (stamp, stamp))
        assert bom._cache_created(cache).timestamp() == pytest.approx(stamp, abs=1)

    def test_unreadable_cache_info_falls_back_with_a_warning(self, bom, tmp_path, caplog):
        cache = _write_cache(tmp_path / 'c')
        (cache / bm.CACHE_INFO).write_text('not json')
        assert bom._cache_created(cache) is not None
        assert _warnings(caplog)

    def test_incomplete_cache_has_no_age(self, bom, tmp_path):
        cache = tmp_path / 'c'
        cache.mkdir()
        (cache / 'stations.json').write_text('{}')
        assert bom._cache_created(cache) is None

    def test_shipped_cache_has_a_date(self, bom):
        assert bom._cache_created(bom.package_cache) is not None


class TestCacheChoice:

    @staticmethod
    def _select(bom, tmp_path, user_created, package_created):
        bom.cache = str(_write_cache(tmp_path / 'user', user_created))
        bom.package_cache = _write_cache(tmp_path / 'package', package_created)
        bom._select_cache()
        return Path(bom.stations).parent.name

    def test_newer_user_cache_is_used(self, bom, tmp_path, now):
        assert self._select(bom, tmp_path, now, now - timedelta(days=100)) == 'user'

    def test_newer_package_cache_is_used(self, bom, tmp_path, now):
        # e.g. after upgrading to a release that ships a fresher cache
        assert self._select(bom, tmp_path, now - timedelta(days=100), now) == 'package'


class TestAutomaticRefresh:

    @staticmethod
    def _refresh_if_stale(bom, now, age_days, max_age_days=90):
        bom.cache_created = now - timedelta(days=age_days)
        bom.cache_max_age_days = max_age_days
        with mock.patch.object(bom, 'refresh_cache') as refresh:
            bom._refresh_cache_if_stale()
        return refresh.called

    def test_stale_cache_is_refreshed(self, bom, now, caplog):
        assert self._refresh_if_stale(bom, now, age_days=91)
        assert '91 days old' in _warnings(caplog)[0]

    def test_fresh_cache_is_not_refreshed(self, bom, now):
        assert not self._refresh_if_stale(bom, now, age_days=89)

    def test_none_turns_automatic_refresh_off(self, bom, now):
        assert not self._refresh_if_stale(bom, now, age_days=5000, max_age_days=None)

    def test_environment_variable_turns_it_off(self, monkeypatch):
        monkeypatch.setenv('PYBOMWATER_CACHE_REFRESH', '0')
        assert bm.BomWater(cache_max_age_days=1).cache_max_age_days is None

    def test_failed_refresh_keeps_the_cache(self, bom, now, caplog):
        bom.cache_created = now - timedelta(days=400)
        bom.cache_max_age_days = 90
        with mock.patch.object(bom, 'refresh_cache', side_effect=requests.ConnectionError('offline')):
            bom._refresh_cache_if_stale()  # doesn't raise
        assert 'Could not refresh' in _warnings(caplog)[-1]


class TestRefreshCache:

    @staticmethod
    def _answering(bom, stations_xml):
        bom.session = mock.Mock()
        bom.session.get.return_value = _response(CAPABILITIES)
        bom.session.post.return_value = _response(stations_xml)
        return bom

    def test_refresh_writes_the_cache_and_reloads_names(self, bom, tmp_path, now):
        cache = tmp_path / 'fresh'
        self._answering(bom, TWO_STATIONS).refresh_cache(cache)

        assert sorted(p.name for p in cache.iterdir()) == sorted([*bm.CACHE_FILES, bm.CACHE_INFO])
        info = json.loads((cache / bm.CACHE_INFO).read_text())
        assert info['stations'] == 2
        assert now - datetime.fromisoformat(info['created']) < timedelta(minutes=1)

        # Names are reloaded from the new list; old ones are gone.
        assert bom.features.Loveday_Disposal_Basin_at_Cobdogla_Swamp == \
            'http://bom.gov.au/waterdata/services/stations/A4261081'
        assert len(bom.features.__dict__) == 2
        assert bom.procedures.Pat4_C_B_1_DailyMean == 'Pat4_C_B_1_DailyMean'
        assert bom.properties.Water_Temperature == 'Water Temperature'

    def test_empty_station_list_keeps_the_existing_cache(self, bom, tmp_path, now):
        cache = _write_cache(tmp_path / 'existing', created=now - timedelta(days=200))
        before = {p.name: p.read_text() for p in cache.iterdir()}

        with pytest.raises(ValueError, match='no stations'):
            self._answering(bom, _stations_response()).refresh_cache(cache)

        assert {p.name: p.read_text() for p in cache.iterdir()} == before

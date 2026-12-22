"""Offline tests for property and procedure names (BoM doesn't validate them)."""

import json
from unittest import mock

import pytest
import requests

import pybomwater.bom_water as bm

STATION = 'http://bom.gov.au/waterdata/services/stations/410779'


@pytest.fixture
def bom():
    bom = bm.BomWater(request_interval=0)
    response = requests.Response()
    response.status_code = 200
    bom.session = mock.Mock()
    bom.session.post.return_value = response
    return bom


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records
            if r.name == 'pybomwater.bom_water' and r.levelname == 'WARNING']


def test_known_names_do_not_warn(bom, caplog):
    bom.request(bom.actions.GetObservation, [STATION],
                bom.properties.Water_Temperature, bom.procedures.Pat1_C_B_1_DailyMean)
    assert _warnings(caplog) == []


def test_unknown_property_warns_with_suggestion(bom, caplog):
    bom.request(bom.actions.GetObservation, [STATION],
                'Water_Temperature', bom.procedures.Pat1_C_B_1_DailyMean)
    [message] = _warnings(caplog)
    assert "'Water_Temperature' isn't a property BoM lists" in message
    assert "Did you mean 'Water Temperature'" in message
    bom.session.post.assert_called_once()  # still sent: the cache may be out of date


def test_unknown_procedure_warns(bom, caplog):
    bom.request(bom.actions.GetDataAvailability, [STATION], None, 'Pat1_C_B_1_DailyMaen')
    [message] = _warnings(caplog)
    assert "'Pat1_C_B_1_DailyMaen' isn't a procedure BoM lists" in message
    assert "'Pat1_C_B_1_DailyMean'" in message


def test_each_unknown_name_warns_once(bom, caplog):
    for _ in range(3):
        bom.request(bom.actions.GetObservation, [STATION], 'Nope', 'Nada')
    assert len(_warnings(caplog)) == 2


def test_no_names_no_warning(bom, caplog):
    bom.request(bom.actions.GetFeatureOfInterest, [STATION])
    assert _warnings(caplog) == []


def test_procedure_values_are_bom_names(bom):
    # Attribute names must be identifiers, but requests must send BoM's name.
    assert bom.procedures.Day_Mean == 'Day.Mean'
    assert bom.procedures.Pat4_C_B_1_DailyMean == 'Pat4_C_B_1_DailyMean'
    assert set(bom.procedures.__dict__.values()) == bom._known_procedures


def test_property_values_are_bom_names(bom):
    assert set(bom.properties.__dict__.values()) == bom._known_properties


# Station names (#40)

def _stations(*stations):
    return {'type': 'FeatureCollection', 'features': [
        {'type': 'Feature', 'geometry': None,
         'properties': {'name': name, 'long_name': STATION_URI + number}}
        for name, number in stations
    ]}


STATION_URI = 'http://bom.gov.au/waterdata/services/stations/'


@pytest.fixture
def features(bom, tmp_path):
    """bm.features loaded from a small station list."""
    path = tmp_path / 'stations.json'
    path.write_text(json.dumps(_stations(
        ('Long Gully at Philip', '410746'),
        ('0.4 Alcoa', '61400916'),
        ('LK_VIC', 'GW500594.1.1'),
        ('LK VIC', 'GW500593.1.1'),      # same identifier as LK_VIC
        ('LK_VIC', 'GW500594.1.1'),      # the same station listed twice
        ('Bore', 'A.1'),
        ('Bore', 'A_1'),                 # station numbers that normalise alike
        ('Bore_A_1', '999'),             # a unique name a number name would take
        ('class', '123'),
    )))
    bom.stations = str(path)
    bom.init_properties()
    return bom.features


def test_unique_names_are_attributes(features):
    assert features.Long_Gully_at_Philip == STATION_URI + '410746'
    assert features.class_ == STATION_URI + '123'


def test_leading_digit_gets_underscore(features):
    assert features._0_4_Alcoa == STATION_URI + '61400916'


def test_all_names_are_identifiers_and_all_stations_reachable(features):
    assert all(name.isidentifier() for name in features.__dict__)
    assert len(set(features.__dict__.values())) == 8  # 9 entries, one listed twice


def test_shared_name_is_not_an_attribute(features):
    with pytest.raises(AttributeError) as error:
        features.LK_VIC
    message = str(error.value)
    assert "2 stations are named 'LK_VIC'" in message
    assert 'LK_VIC_GW500594_1_1' in message
    assert "bm.station('GW500594.1.1')" in message
    assert not hasattr(features, 'LK_VIC')


def test_shared_name_stations_get_number_names(features):
    assert features.LK_VIC_GW500594_1_1 == STATION_URI + 'GW500594.1.1'
    assert features.LK_VIC_GW500593_1_1 == STATION_URI + 'GW500593.1.1'
    assert features.shared_name('LK VIC') == {
        'LK_VIC_GW500594_1_1': STATION_URI + 'GW500594.1.1',
        'LK_VIC_GW500593_1_1': STATION_URI + 'GW500593.1.1',
    }


def test_number_names_never_take_another_name(features):
    assert features.Bore_A_1 == STATION_URI + '999'
    assert set(features.shared_name('Bore').values()) == {STATION_URI + 'A.1', STATION_URI + 'A_1'}
    assert features.__dict__.keys() >= set(features.shared_name('Bore'))


def test_unknown_name_error(features):
    with pytest.raises(AttributeError, match="no station named 'Nope'"):
        features.Nope


def test_station_by_number(bom, features, caplog):
    assert bom.station('410746') == STATION_URI + '410746'
    assert _warnings(caplog) == []
    assert bom.station(410746) == STATION_URI + '410746'
    assert bom.station('NOPE') == STATION_URI + 'NOPE'
    assert "'NOPE' is not in the station cache" in _warnings(caplog)[0]


def test_names_with_symbols_are_identifiers(bom):
    assert bom.properties.Electrical_Conductivity_25C == 'Electrical Conductivity @ 25C'
    assert bom.procedures._1m_CmdTotal_MovTot1h == '1m.CmdTotal.MovTot1h'
    for names in (bom.properties, bom.procedures, bom.features):
        assert all(name.isidentifier() for name in names.__dict__)

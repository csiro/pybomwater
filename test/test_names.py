"""Offline tests for property and procedure names (BoM doesn't validate them)."""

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

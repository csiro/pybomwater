import gzip
import os
from pathlib import Path
from unittest import mock

import pytest
import vcr
from vcr.persisters.filesystem import CassetteNotFoundError
from vcr.serialize import deserialize as vcr_deserialize, serialize as vcr_serialize

import pybomwater.bom_water as bm

# Tests must not download BoM's 80 MB station list: use the shipped cache.
os.environ.setdefault('PYBOMWATER_CACHE_REFRESH', '0')

RUN_LIVE = os.environ.get('PYBOMWATER_RUN_LIVE') == '1'
RECORD = os.environ.get('PYBOMWATER_RECORD') == '1'
CASSETTES = Path(__file__).resolve().parent / 'cassettes'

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


@pytest.fixture(autouse=True)
def bom_service(request):
    """Run tests marked @pytest.mark.bom_service against recorded responses.

    - Default: replay test/cassettes/<test name>.yaml.gz, offline. Skipped if
      there is no recording yet.
    - PYBOMWATER_RUN_LIVE=1: call the live service instead.
    - PYBOMWATER_RECORD=1: call the live service and rewrite the recording.

    @pytest.mark.bom_service(live_only=True) is for tests whose responses are
    too large to keep in the repo: they run only with PYBOMWATER_RUN_LIVE=1.
    """
    marker = request.node.get_closest_marker('bom_service')
    if marker is None:
        yield
        return

    cassette = CASSETTES / f'{request.node.originalname}.yaml.gz'

    if marker.kwargs.get('live_only', False):
        if not RUN_LIVE:
            pytest.skip('live-only BoM test (responses too large to record); '
                        'set PYBOMWATER_RUN_LIVE=1 to run')
        yield
    elif RECORD:
        cassette.unlink(missing_ok=True)
        with _vcr('all').use_cassette(str(cassette)):
            yield
    elif RUN_LIVE:
        yield
    elif not cassette.exists():
        pytest.skip(f'no recorded BoM responses ({cassette.name}); '
                    'set PYBOMWATER_RECORD=1 to record or PYBOMWATER_RUN_LIVE=1 to run live')
    else:
        # Replays need no rate limiting or retry back-off.
        with _vcr('none').use_cassette(str(cassette)), \
                mock.patch.object(bm.BomWater, '_wait_for_request_slot', lambda self: None), \
                mock.patch.object(bm.time, 'sleep'):
            yield


def pytest_collection_modifyitems(config, items):
    run_load = os.environ.get('PYBOMWATER_RUN_LOAD') == '1'
    run_notebooks = os.environ.get('PYBOMWATER_RUN_NOTEBOOKS') == '1'
    skip_load = pytest.mark.skip(
        reason='live BoM load test; set PYBOMWATER_RUN_LOAD=1 to run'
    )
    skip_notebooks = pytest.mark.skip(
        reason=(
            'live notebook integration test; set '
            'PYBOMWATER_RUN_NOTEBOOKS=1 to run'
        )
    )
    for item in items:
        if 'notebook_bom' in item.keywords:
            if not run_notebooks:
                item.add_marker(skip_notebooks)
            continue

        if 'load_bom' in item.keywords:
            if not run_load:
                item.add_marker(skip_load)

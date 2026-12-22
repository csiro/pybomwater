import os

import pytest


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

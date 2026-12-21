# pybomwater maintenance working bee

Started 2026-12-22. Tick items off as they land; add findings under each phase.

**Decisions**
- Poetry is removed; [uv](https://docs.astral.sh/uv/) is the project and environment tool.
- `pyproject.toml` (PEP 621 `[project]`, hatchling backend) is the single source of truth for metadata and dependencies. `pybomwater/_version.py` is the single source of the version.
- CI is fixed first; nothing else merges until CI runs green on PRs.

**Baseline (2026-12-22)**
- Offline tests: 9 passed, 14 skipped.
- Live tests (`PYBOMWATER_RUN_LIVE=1 pytest -m live_bom`): 3 failed, 9 passed (see Phase 4).
- 33 open Dependabot alerts (22 high).
- CI has not run since 2026-09-29; PRs #17 and #18 merged untested.

---

## Phase 1: CI (blocker)

Cause of `startup_failure`: the `csiro` org restricts Actions to an allow-list.
`abatilo/actions-poetry` is not on it. `astral-sh/*`, `actions/*`, `pypa/*` and
`softprops/action-gh-release@v2*` are.

- [x] Find the cause of the CI startup failures
- [x] Convert `pyproject.toml` from Poetry to PEP 621 with hatchling; dev tools to a `dev` dependency group
- [x] Replace `poetry.lock` / `poetry.toml` with `uv.lock`
- [x] Rewrite `main.yml` with `astral-sh/setup-uv`; Python matrix 3.10 to 3.13; fix `workflow_dispatch` (misplaced under `env:`); drop unused `PYTEST_RUN_PATH`
- [x] CI green on the PR (#21; Python 3.10 to 3.13)

Phase 1 notes (branch `ci/uv-migration`):
- Fresh lock resolves to current versions (geopandas 1.x, xmltodict 1.x, xarray 2026.12). Offline tests pass on 3.10 and 3.13; live tests show only the known Phase 4 failures.
- Runtime deps are now what the package imports. Dropped: json5, owslib, scipy, netcdf4, codecov, wheel, setuptools.
- The wheel built from `pyproject.toml` includes `pybomwater/cache/*.json`.
- CI triggers: push to `main` and all PRs (previously every branch push plus PRs to main, which ran twice).
- Actions bumped to Node 24 versions (`checkout@v7`, `setup-uv` v10.4.2, pinned by SHA because setup-uv no longer publishes floating major tags) after a Node 20 deprecation warning.
- `setup.py` is kept until Phase 2 because the release workflows still call it.
- [ ] Re-run or recreate Dependabot PRs #19 (idna) and #20 (lxml) so they get checks
- [ ] Add a branch protection rule requiring CI before merge

## Phase 2: release pipeline

- [ ] `release.yml` / `release_test.yml`: build with `uv build`, publish with `pypa/gh-action-pypi-publish` (trusted publishing), `softprops/action-gh-release@v2`, current `actions/*` versions
- [ ] Stop the TestPyPI workflow firing on every tag (e.g. manual dispatch only)
- [ ] Remove `setup.py` once release builds from `pyproject.toml`
- [ ] **Bug:** `setup.py` `install_requires` omits `xarray` and `geopandas`, which the package imports, so the PyPI 0.1.5 install is likely broken. Verify in a clean venv; fixed by building from `pyproject.toml`.

## Phase 3: dependencies and packaging cleanup

- [ ] Clear the Dependabot alerts (urllib3, geopandas, wheel, lxml, setuptools, idna, requests, pytest) via `uv lock --upgrade`
- [ ] Add `.github/dependabot.yml` with `package-ecosystem: uv` and grouped updates
- [x] Remove `requirements.txt` and `build_requirements.sh` (Poetry export); pip users install with `pip install .` (done in Phase 1). Binder is unaffected: it builds from the notebook repo's own `environment.yml` + `requirements.txt`, which installs `pybomwater` from PyPI.
- [ ] Remove `environment.yml`, `.travis.yml`, `test/Untitled-1.json`
- [ ] `requirements-notebooks.txt` (used only by the gated notebook test) has drifted from the notebook repo: `pint==0.20`, `numpy<2` here vs `pint==0.26.1`, `numpy==2.5.3` there. Option: have `test_notebooks.py` install the notebook repo's own `requirements.txt`, then delete this file.
- [ ] One license statement: `setup.py` says BSD, the README badge says MIT, `pyproject.toml` says "CSIRO Open Source..."
- [ ] Close #13 (overly specific Python version requirements) once the new ranges ship

## Phase 4: code and tests

- [ ] #14: `bom_url_KVP_builder` (`pybomwater/bom_water.py`) still uses `http://www.bom.gov.au`
- [ ] Replace the bare `except:` in `_parse_float`; replace `print` with `logging`
- [x] Register the `load_bom` and `notebook_bom` markers in `pytest.ini` (done in #21)
- [x] Live test fixture: `Loveday_Disposal_Basin_at_Cobdogla_Swamp` no longer exists at BoM; replaced with `Cobdogla_Swp` (A4261081), also in the MDB buffer
- [ ] Live-test gating lives in `conftest.py`, so it only works under pytest. Under unittest (e.g. VS Code's unittest runner) every live test runs. Either set VS Code to pytest, or move the gating into the tests (`unittest.skipUnless`)
- [ ] The shipped station cache (`pybomwater/cache/stations.json`) dates from 2023-10; refresh it and decide how tests should cope with BoM renaming or removing stations
- [ ] Live tests `test_bom_service` and `test_get_capabilities` fail in the full live run but pass alone (rate limiting?)
- [ ] Recorded responses: only 9 of 23 tests run by default; the 12 live `test_core.py` tests (request building and parsing for GetCapabilities, GetFeatureOfInterest, GetDataAvailability, GetObservation) never run in CI. Save real BoM responses once (files in `test/test_data/`, as `test_parse_get_data` already does with `response.xml`, or `pytest-recording`) and replay them, so most of these run offline on every PR. Keep a way to re-record when BoM changes.
- [ ] Scheduled live run: a CI workflow on a weekly `schedule` (plus `workflow_dispatch`) that runs `PYBOMWATER_RUN_LIVE=1 pytest -m live_bom` on one Python version, to catch BoM-side changes (removed stations, response format changes). Not a required check; open an issue or notify on failure. Mind BoM rate limits (see above).
- [ ] #5: check that response status codes are now checked; close if so
- [ ] #10: `IndexError` on a water temperature query
- [ ] #12: stronger parsing of responses

## Phase 5: docs

- [ ] README: update install instructions for uv; fix links to the old `bom_water` repo and `http://` BoM pages
- [ ] Move anything still wanted from `tasklist.md` into issues, then delete it
- [ ] #2: docstrings and a readthedocs site
- [ ] #11: describe the main way to get observation data

- [ ] GitHub Pages site: API docs (#2) plus the demo notebooks rendered with their outputs (executed in CI), each with a "Launch Binder" button. Interactive notebooks in the browser (JupyterLite) won't work: BoM returns 403 with no CORS headers to browser requests (checked 2026-12-22), so Binder stays the interactive option.

## Wrap-up

- [ ] Notebook repo (`csiro-hydroinformatics/bomwater-notebook`): after 0.2.0, bump its `pybomwater` pin and the pins 0.2.0 needs (`geopandas` 0.14.4 to >=1.0), then rebuild Binder

- [ ] Release 0.2.0 (the dependency changes alter what `pip install` pulls in)
- [ ] Delete this file or move what is left into issues

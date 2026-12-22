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
- [x] Dependabot PRs #19 (idna) and #20 (lxml): closed by Dependabot once #21 deleted their manifests; `uv.lock` already has fixed versions
- [x] Require CI before merge: repo ruleset "Require CI on main" requires `test (3.10)` to `test (3.13)`. Org rulesets already require PRs and block force-push and deletion on main.

## Phase 2: release pipeline

- [x] `release.yml` / `release_test.yml`: build with `uv build` via a reusable `build.yml`, publish with `pypa/gh-action-pypi-publish` (trusted publishing), GitHub release with the `gh` CLI (avoids `softprops/action-gh-release`: v3 is not on the allow-list and v2 runs on Node 20)
- [x] TestPyPI workflow is manual dispatch only
- [x] Remove `setup.py`
- [x] **Bug:** `setup.py` `install_requires` omits `xarray` and `geopandas`, which the package imports. Confirmed 2026-12-22: a clean `pip install pybomwater==0.1.5` fails on import (`No module named 'xarray'`). Binder hides it because the notebook repo pins both. Fixed from the next release; CI's `build` job now imports the built wheel in a clean environment on every PR.

- [x] Add `build / build` to the "Require CI on main" ruleset
- PyPI trusted publishing setup and the TestPyPI dry run are deferred to the wrap-up, so the release includes all phases. **Don't push a `v*` tag before then:** the build would pass and the PyPI upload fail, leaving a tag with no release.

Phase 2 notes:
- sdist now contains only the package, tests, test data, README, LICENSE, `pytest.ini` and `pyproject.toml` (it was picking up everything, including the BoM PDF). Tests pass from the unpacked sdist.
- `test/test_data` is in `.gitignore` but its files are tracked; `artifacts` in `pyproject.toml` keeps them in the sdist.
- Release tags must be `v*` and match `_version.py`; the build fails otherwise.

## Phase 3: dependencies and packaging cleanup

- [x] Clear the Dependabot alerts: 33 to 0 after #21 merged (2026-12-22)
- [x] Add `.github/dependabot.yml`: weekly grouped updates for `uv` and `github-actions` (check action bumps against the org allow-list)
- [x] Remove `requirements.txt` and `build_requirements.sh` (Poetry export); pip users install with `pip install .` (done in Phase 1). Binder is unaffected: it builds from the notebook repo's own `environment.yml` + `requirements.txt`, which installs `pybomwater` from PyPI.
- [x] Remove `environment.yml`, `.travis.yml`, `test/Untitled-1.json`
- [x] `requirements-notebooks.txt` replaced by a `notebooks` dependency group in `pyproject.toml` (`uv sync --group notebooks`), ranges following the notebook repo. Added `netcdf4`, which the notebook test needs and which used to come in via the old Poetry dependencies. All three notebooks pass against this checkout (2026-12-22); the default environment's versions are unchanged.
- [x] Security follow-up: merging the `notebooks` group added 50 Dependabot alerts in `uv.lock` (Pillow, tornado, soupsieve, via matplotlib / Jupyter / nbconvert). The patched releases need Python 3.11+ (soupsieve 3.11.5+), so the lock kept vulnerable versions for older Pythons. Fixed by limiting the group to Python 3.12+ (`[tool.uv.dependency-groups]`), matching the notebook repo. `pip-audit` over every locked version: no known vulnerabilities. The package itself still supports 3.10.
- [x] Drop Python 3.10 (end of life since 2026-10): `requires-python = ">=3.11"`; CI matrix 3.11 to 3.14. Needed because Dependabot pins each upgrade for every supported Python, and current geopandas, pandas, shapely and xarray need 3.11+, so its core updates all failed. Ruleset: `test (3.10)` removed, `test (3.14)` added. Resolves #13 at release.
- [ ] After the next Dependabot run: review the pandas 3 upgrade carefully (copy-on-write, new string dtype) rather than merging on green CI alone
- [x] One license statement: `LICENSE` (CSIRO Open Source Software Licence, a BSD / MIT variation) is authoritative and `pyproject.toml` points to it; README badge and text corrected from "MIT"
- [ ] Close #13 (overly specific Python version requirements) once the new ranges ship (moved to wrap-up)

## Phase 4: code and tests

- [x] #14: `bom_url_KVP_builder` (`pybomwater/bom_water.py`) still uses `http://www.bom.gov.au`; now https, with tests that every request URL is https
- [x] Replace the bare `except:` in `_parse_float` (now `TypeError, ValueError`); replace `print` with `logging` (`logging.getLogger("pybomwater.bom_water")`; cache-creation messages are INFO, so no longer shown by default)
- [x] Register the `load_bom` and `notebook_bom` markers in `pytest.ini` (done in #21)
- [x] Live test fixture: `Loveday_Disposal_Basin_at_Cobdogla_Swamp` wasn't in the shipped cache; replaced with `Cobdogla_Swp` (A4261081). See the station cache correction below: it's the same station under an older name
- [x] Live-test gating moved from `conftest.py` into `test_core.py` (`@live_bom`: `unittest.skipUnless` + `pytest.mark.live_bom`), so it works under VS Code's unittest runner too
- [x] Station cache: automatic refresh. `BomWater(cache_max_age_days=90)` refreshes a cache older than 90 days from BoM into `~/pybomwater/cache` (80 MB, ~2.5 minutes, warning logged first); a failed refresh keeps the old cache. `refresh_cache()` and `cache_age()` are public. Age comes from a new `cache_info.json`; the newer of the user and package caches is used. Tests and CI set `PYBOMWATER_CACHE_REFRESH=0` (in `test/conftest.py`)
- [x] Correction: the Loveday station (A4261081) was never removed from BoM. BoM lists it as `Loveday_Disposal_Basin_at_Cobdogla_Swamp`; the shipped 2023 cache has an older name, `Cobdogla_Swp`. 3,119 stations were renamed between the 2023 cache and December 2026, and 15,036 added (23 removed). Tests now use station IDs, not `bm.features` names
- [ ] Live tests `test_bom_service` and `test_get_capabilities` fail in the full live run but pass alone (rate limiting?). Full live run passed 12/12 on 2026-12-22; watch for recurrence in the weekly live run
- [x] Recorded responses: 9 of the 12 BoM tests now replay responses recorded with vcrpy (`test/cassettes/*.yaml.gz`, 136 KB, gzipped by a custom persister) and run offline in CI and VS Code: default run 27 passed, 5 skipped (was 18 / 14). `@bom_service` in `test_core.py`: replay by default, `PYBOMWATER_RUN_LIVE=1` for live, `PYBOMWATER_RECORD=1` to re-record. Three tests (`test_duplicate_dates`, `test_single_feature_obs`, `test_create_feature_geojson_list`) are live-only: their responses are 25 to 128 MB raw (0.9 to 3.5 MB gzipped).
- [x] Tests are pytest only: `unittest.TestCase` classes became plain functions and classes with fixtures (`tmp_path`, `caplog`, `monkeypatch`, `parametrize` instead of `subTest`). `@bom_service` became the `bom_service` marker plus an autouse fixture in `test/conftest.py`, which also sets `PYBOMWATER_CACHE_REFRESH=0`. `.vscode/settings.json` (no longer gitignored) selects the pytest runner. Offline run: 75 passed, 5 skipped (was 70 / 5; the extra five are `subTest` cases now reported separately)
- [x] #40: every name on `bm.features`, `bm.properties` and `bm.procedures` is a Python identifier (leading digit gets `_`: `_0_4_Alcoa`). A name several stations share raises `AttributeError` listing them; each of those stations is named `<name>_<station number>` (`LK_VIC_GW500594_1_1`). All 139,577 stations are now reachable (was ~105,000). New `bm.station(number)`. **Breaking:** the notebooks' `bm.features.LK_VIC`, `West_of_Dellapool` and `Cowra_Back_Ck_Nth_P2` are shared names (and already gave different stations with the shipped and a refreshed cache)
- [ ] Consider smaller variants of the three live-only tests (e.g. a 2-year range) that can be recorded
- [x] Some replayed tests assert little: `test_get_data_availability` now checks the parsed availability (#12 part 1)
- [x] Scheduled live run: `.github/workflows/live.yml`, weekly (Sunday 21:00 UTC) and on demand: BoM tests live (`PYBOMWATER_RUN_LIVE=1 pytest -m bom_service`, Python 3.13) plus the companion notebooks against main. A failure opens or comments on a "Live BoM tests failing" issue (label `bug`); the next pass closes it. Not a required check. Also runs on PRs that change the workflow file.
- [ ] Note: GitHub disables scheduled workflows after 60 days without repository activity; re-enable from the Actions tab if that happens
- [x] #5: `request()` raises `HTTPError` (status and body) on errors and retries 429/5xx; every BoM call goes through it. Offline tests added (`test/test_request.py`)
- [x] #10: `IndexError` on a water temperature query. Still reproducible on 2026-12-22, now in `parse_data`: BoM answers a query with no data with an empty `<sos:GetObservationResponse/>` (no `generationDate`), and `parse_data` indexed `[0]` into it. Fixed; offline and recorded tests added. The issue's query now completes (167 requests, about 3 minutes, no stations with data)
- [x] #12 part 2: `get_observations` / `get_spatially_filtered_observations` check `GetDataAvailability` (filtered by property and procedure, batches of 100) and request only stations with the series in the period. #10's query: 167 requests / 184 s down to 6 / 7 s. A dense query (432 of 821 stations with data) costs about 25% more requests, with identical stations returned. Stations without data are no longer in the results. `BomWater(check_availability=False)` turns it off; a failed check falls back to all stations
- [x] Found while doing part 2: BoM's edge returns HTTP 403 for request bodies over ~16 KB (between 100 and 200 stations). Station searches, availability checks and observation chunks are now capped at 100 stations (`MAX_FEATURES_PER_REQUEST`)
- [x] #12: stronger parsing of responses. Part 1 done (2026-12-22), after probing BoM's real error and empty responses:
  - BoM's OGC `ExceptionReport` (sent with HTTP 500, e.g. "Could not parse date.") raises `BomWaterError` (an `HTTPError`) with `code` and `text`; client-error codes such as `InvalidParameterValue` are no longer retried
  - times that aren't ISO 8601, or end before begin, raise `ValueError` before sending
  - empty or single-station GetFeatureOfInterest responses no longer crash `create_feature_list`; a non-SOAP or wrong response raises a `ValueError` naming what was found
  - new `parse_data_availability` / `get_data_availability` (DataFrame)
  - `request_observations` no longer turns errors into `assert False`
  - tests: `test/test_parsing.py` (offline), recorded unknown-station test, `test_get_data_availability` checks content
  - Part 2: done, see below
- [x] BoM doesn't validate property or procedure names (a typo gives an empty result). `request()` now logs a warning, once per name, with close matches, when a name isn't in the cached capabilities; the request is still sent. Also fixed: `bm.procedures` values for BoM names with dots were the underscored attribute names (`Day_Mean`), not BoM's (`Day.Mean`); 51 of 193 procedures were affected. No station with data for a dotted procedure was found in 400 sampled, so this is unverified against data

## Phase 5: docs

- [x] README: install instructions (Python 3.11+, PyPI, uv from source); badges point at `csiro/pybomwater` (stale codecov badge removed: CI doesn't upload coverage; Python-versions badge added, with 3.11–3.14 classifiers in `pyproject.toml`); SOS guide links point at `doc/` in this repo; BoM links are https; the BoM Notes metadata link was removed (BoM returns HTTP 500 for it)
- [x] `tasklist.md` deleted. Most of it was done; two items became issues: #39 (more time filters) and #40 (names that don't work with dot notation: a third of station names start with a digit, and 34,285 stations share a name with another, so `bm.features` can't reach them)
- [ ] #2: docstrings and a readthedocs site
- [ ] #11: describe the main way to get observation data

- [ ] GitHub Pages site: API docs (#2) plus the demo notebooks rendered with their outputs (executed in CI), each with a "Launch Binder" button. Interactive notebooks in the browser (JupyterLite) won't work: BoM returns 403 with no CORS headers to browser requests (checked 2026-12-22), so Binder stays the interactive option.

## Wrap-up: release 0.2.0

In order:
- [x] Refresh the shipped station cache (done 2026-12-22: 139,577 stations, `stations.json` 33 MB, was 60 MB because the old file was indented): `BomWater(cache_max_age_days=None).refresh_cache('pybomwater/cache')` (rewrites `stations.json`, ~33 MB, and `cache_info.json`), so new installs don't refresh on first use
- [x] Bump `pybomwater/_version.py` to `0.2.0rc1` (PR); status badge and classifier Alpha -> Beta; website badge relabelled "BoM Water Data: online/offline"
- [x] **You, on pypi.org:** add a trusted publisher for `pybomwater` (Manage > Publishing): owner `csiro`, repository `pybomwater`, workflow `release.yml`, environment `pypi`. Same on test.pypi.org with workflow `release_test.yml`, environment `testpypi`.
- [x] Dry run: run "Release to TestPyPI" from the Actions tab; install from TestPyPI in a clean venv and import it (2026-12-22: 0.2.0rc1 on TestPyPI; installed in a clean Python 3.11 venv, imports, live GetCapabilities OK. Two runs started a minute apart; the second re-uploaded identical files, which TestPyPI accepts without change. Both release workflows now have a `concurrency` group)
- [ ] Optional: add a required reviewer to the `pypi` environment so publishing waits for approval
- [ ] Bump to `0.2.0` (PR), then tag `v0.2.0` on main and push the tag
- [ ] Delete the old `PYPI_API_TOKEN` and `PYPI_TEST_API_TOKEN` secrets
- [ ] Close #13, #5 and #14, and any other issues the release fixes
- [ ] Notebook repo (`csiro-hydroinformatics/bomwater-notebook`): replace the shared station names (#40) with station URIs if not done already; bump its `pybomwater` pin and the pins 0.2.0 needs (`geopandas` 0.14.4 to >=1.0), then rebuild Binder. The notebooks already pass against these dependency versions (Phase 3).
- [ ] Delete this file or move what is left into issues

# BoM Water
A python tool for requesting data from BoM Sensor Observation Service (SOS2, as WaterML 2.0 format)

[![BoM Water Data](https://img.shields.io/website?url=https%3A%2F%2Fwww.bom.gov.au%2Fwaterdata%2F&label=BoM%20Water%20Data&up_message=online&down_message=offline)](https://www.bom.gov.au/waterdata/)
![license](https://img.shields.io/badge/license-CSIRO%20BSD%2FMIT-blue.svg) ![status](https://img.shields.io/badge/status-beta-blue.svg) [![CI](https://github.com/csiro/pybomwater/actions/workflows/main.yml/badge.svg)](https://github.com/csiro/pybomwater/actions/workflows/main.yml) [![pypi](https://img.shields.io/pypi/v/pybomwater.svg?logo=python&logoColor=white)](https://pypi.org/project/pybomwater/) ![python](https://img.shields.io/pypi/pyversions/pybomwater.svg)

pybomwater accesses the BoM Water Data Sensor Observation Service (SOS), so its data can be brought easily and efficiently into scientific workflows.

## License
CSIRO Open Source Software Licence Agreement, a variation of the BSD / MIT licence (see [LICENSE](LICENSE))

## Installation
Requires Python 3.11 or later.

From PyPI:

`pip install pybomwater` (or `uv add pybomwater` in a uv project)

From source, for development, using [`uv`](https://docs.astral.sh/uv/):

```
git clone https://github.com/csiro/pybomwater.git
cd pybomwater
uv sync
```

`uv sync` creates `.venv` in the project directory and installs the
dependencies pinned in `uv.lock`, including the `dev` group (pytest).
`uv run pytest` runs the tests in that environment. VS Code picks up `.venv`
through the repo's `.vscode/settings.json`.

Without uv: `pip install .` (or `pip install -e .`).

## Usage
See the [example notebooks](https://github.com/csiro-hydroinformatics/bomwater-notebook), which also run on Binder.

### Station cache
`BomWater()` loads BoM's capabilities and full station list (about 140,000
stations) from a cache. The package ships one; if the cache in use is more than
90 days old, `BomWater()` refreshes it from BoM into `~/pybomwater/cache`. That
downloads about 80 MB and takes a few minutes, and it logs a warning first. If
the refresh fails (for example, offline), it keeps using the old cache.

- `BomWater(cache_max_age_days=None)` (or the environment variable
  `PYBOMWATER_CACHE_REFRESH=0`) turns automatic refresh off; another number
  changes the limit.
- `bm.refresh_cache()` refreshes on demand; `bm.cache_age()` says how old the
  cache in use is.

### Names
`bm.features`, `bm.properties` and `bm.procedures` hold BoM's stations,
properties and procedures as attributes, for dot notation and autocomplete:
`bm.features.Long_Gully_at_Philip`, `bm.properties.Water_Temperature`,
`bm.procedures.Pat4_C_B_1_DailyMean`. Each attribute's value is BoM's name or
station URI.

- Characters that can't be in a Python name become `_`, and a name starting
  with a digit gets a leading `_`: station `0.4 Alcoa` is
  `bm.features._0_4_Alcoa`; property `Electrical Conductivity @ 25C` is
  `bm.properties.Electrical_Conductivity_25C`.
- About 41,000 stations share their name with another station (10,866 are
  named `Bore`). A shared name doesn't pick one: `bm.features.LK_VIC` raises
  `AttributeError` listing the stations. Each of them is named with its
  station number instead, e.g. `bm.features.LK_VIC_GW500594_1_1`.
  `bm.features.shared_name('LK_VIC')` lists them.
- `bm.station('410779')` gives the URI for a station number.

BoM renames stations from time to time (3,119 between 2023 and 2026), so
names on `bm.features` can change when the cache refreshes. In code that
should keep working, use station numbers: `bm.station('410779')`.

### Data availability
`get_data_availability` lists the time series BoM holds for one or more stations,
as a pandas DataFrame (station, property, procedure, begin, end):

```python
from pybomwater.bom_water import BomWater

bm = BomWater()
availability = bm.get_data_availability(["http://bom.gov.au/waterdata/services/stations/410779"])
```

`get_observations` and `get_spatially_filtered_observations` use it first: they
request observations only for stations that hold the series in the requested
period, so stations without data aren't in the results. This saves many requests
for sparse series. Turn it off with `BomWater(check_availability=False)`.

Station lists are sent in batches of 100: BoM rejects larger requests (about
150 stations or more) with HTTP 403.

### Errors and empty results
- A query that matches no data (no stations, or no observations for the series)
  returns an empty result rather than raising.
- BoM does not validate property or procedure names: a misspelt name also gives
  an empty result, so use the values on `bm.properties` and `bm.procedures`.
  pybomwater logs a warning, with close matches, the first time a request uses
  a name that isn't in the station cache's capabilities, and sends the request
  anyway.
- Procedure attribute names replace characters that can't be in a Python name
  with `_`, but the value is BoM's name: `bm.procedures.Day_Mean == 'Day.Mean'`.
- Times that aren't ISO 8601, or an end before the begin, raise `ValueError`
  before any request is sent.
- When BoM rejects a request it raises `pybomwater.bom_water.BomWaterError`
  (a `requests.HTTPError`) with BoM's exception `code` and `text`.

## Running tests
`uv run pytest` runs offline. Tests that call the BoM SOS service (marked
`bom_service`) replay responses recorded from BoM, stored gzipped in
`test/cassettes/`, so they need no network and don't load BoM's servers.

The tests are plain pytest. In VS Code, the repo's `.vscode/settings.json`
selects the pytest runner and the `.venv` interpreter, so the Testing panel
runs the same tests as `uv run pytest`.

To mark a new test that calls BoM, use `@pytest.mark.bom_service` (or
`@pytest.mark.bom_service(live_only=True)` if its responses are too large to
record). The recording is `test/cassettes/<test name>.yaml.gz`.

To run them against the live service instead:

`PYBOMWATER_RUN_LIVE=1 uv run pytest -m bom_service`

Three of them request too much data to record (tens of MB each) and only run live.

A [weekly workflow](.github/workflows/live.yml) runs them live, with the
companion notebooks, and opens an issue if they fail.

When BoM changes its responses (for example, a station is removed), re-record:

`PYBOMWATER_RECORD=1 uv run pytest -m bom_service`

then review and commit the changed files in `test/cassettes/`.

The progressive observation load test is gated separately. It makes five
increasingly large requests, stops immediately on HTTP 429, and prints timings,
response sizes, observation counts, and any rate-limit headers:

`PYBOMWATER_RUN_LOAD=1 pytest -m load_bom -s`

The companion notebook test is also gated separately. It clones
`bomwater-notebook` into a temporary directory and executes every notebook
against the current `pybomwater` checkout. Install its optional runtime (the
`notebooks` dependency group, Python 3.12+) and run it with:

`uv sync --group notebooks`

`PYBOMWATER_RUN_NOTEBOOKS=1 uv run --group notebooks pytest -m notebook_bom -s`

## Documentation
Bureau of Meteorology (BoM) documentation on using their SOS service:
* [BoM Water Data service](https://www.bom.gov.au/waterdata/services)
* [BoM Guide to Sensor Observation Services (SOS2) for Water Data Online](doc/Guide_to_Sensor_Observation_Services_%28SOS2%29_for_Water_Data_Online_v1.0.1.pdf) (v1.0.1, in this repo)

### [The SOS2 requests pybomwater uses](doc/Guide_to_Sensor_Observation_Services_%28SOS2%29_for_Water_Data_Online_v1.0.1.pdf#page=14)
### GetCapabilities
Lists services available and the filters that can be used to select data output by those services. It also provides an overview of parameters, time series types and geographic area covered by the services.
### GetFeatureOfInterest
Provides details about a set of geographical features or locations at which observations are measured. They can be selected according to the parameter measured, type of time series available, and area or point location.
### GetDataAvailability
Lists the type of data available for a ‘feature of interest’ and its coverage. This includes a list of parameters, the time series types available for each of the parameters, and the observed period of record for each time series type.
### GetObservation
Returns observations of a specified ‘feature of interest’ and parameter, within a specific time series type. Each observation has a datetime, value, quality and interpolation type.

### [Parameter currently available via SOS2](doc/Guide_to_Sensor_Observation_Services_%28SOS2%29_for_Water_Data_Online_v1.0.1.pdf#page=13)
|Parameter | Water regulation Data Subcategory |
|:--- |:--- |
|Dry Air Temperature  |  4f  |
|Electrical Conductivity @ 25C  | 9a  |
|Evaporation  | 4c  |
|Ground Water Level  | 2a  |
|Rainfall  | 4a  |
|Relative Humidity  | 4h  |
|Storage Level  | 3a  |
|Storage Volume  | 3b  |
|Turbidity  | 9d  |
|Water Course Discharge (standard time series types)  | 1b  |
|Water Course Discharge (flood warning time series types)  | 11b  |
|Water Course Level (standard time series types)  | 1a  |
|Water Course Level (flood warning time series types)   | 11a  |
|Water pH  | 9g  |
|Water Temperature  | 9h  |
|Wind Direction  | 4  |
### [Time series patterns and aggregations available](doc/Guide_to_Sensor_Observation_Services_%28SOS2%29_for_Water_Data_Online_v1.0.1.pdf#page=37)
|Time series name | Procedure | Identifier Time series description |
|:---|:---|:---|
|DMQaQc.Merged.DailyMean.24HR| Pat1_C_B_1_DailyMean or Pat9_C_B_1_DailyMean | DMQaQc.Merged.AsStored.1 timeseries aggregated to daily means, reported from midnight to midnight. |
|DMQaQc.Merged.DailyMax.24HR | Pat1_C_B_1_DailyMax or Pat9_C_B_1_DailyMax | Maximum of values in the DMQaQc.Merged.AsStored.1 timeseries - from midnight to midnight |
|DMQaQc.Merged.DailyMin.24HR | Pat1_C_B_1_DailyMin or Pat9_C_B_1_DailyMin | Minimum of values in the DMQaQc.Merged.AsStored.1 timeseries - from midnight to midnight.  |
|DMQaQc.Merged.MonthlyMean.CalMonth| Pat1_C_B_1_MonthlyMean or Pat9_C_B_1_MonthlyMean | DMQaQc.Merged.AsStored.1 timeseries aggregated to monthly means. |
|DMQaQc.Merged.YearlyMean.CalYear | Pat1_C_B_1_YearlyMean or Pat9_C_B_1_YearlyMean | DMQaQc.Merged.AsStored.1 timeseries aggregated to yearly means. |
|DMQaQc.Merged.DailyTotal.09HR | Pat2_C_B_1_DailyTot09 | DMQaQc.Merged.AsStored.1 timeseries aggregated to daily totals, reported from 9am to 9am. |
|DMQaQc.Merged.DailyTotal.24HR|Pat2_C_B_1_DailyTot24 | DMQaQc.Merged.AsStored.1 timeseries aggregated to daily totals,reported from midnight to midnight.|
|DMQaQc.Merged.MonthlyTotal.CalMonth|Pat2_C_B_1_MonthlyTot24 | DMQaQc.Merged.AsStored.1 timeseries aggregated to monthly totals.|
|DMQaQc.Merged.YearlyTotal.CalYear|Pat2_C_B_1_YearlyTot24 | DMQaQc.Merged.AsStored.1 timeseries aggregated to yearly totals.|
|DMQaQc.Merged.HourlyMean.HR|Pat3_C_B_1_HourlyMean | DMQaQc.Merged.AsStored.1 timeseries aggregated to hourly means.|
|DMQaQc.Merged.DailyMean.24HR|Pat3_C_B_1_DailyMean | DMQaQc.Merged.AsStored.1 timeseries aggregated to daily means, reported from midnight to midnight.|
|DMQaQc.Merged.DailyMax.24HR |Pat3_C_B_1_DailyMax | Maximum of values in the DMQaQc.Merged.AsStored.1 timeseries - from midnight to midnight.|
|DMQaQc.Merged.DailyMin.24HR|Pat3_C_B_1_DailyMin | Minimum of values in the DMQaQc.Merged.AsStored.1 timeseries - from midnight to midnight.|
|DMQaQc.Merged.MonthlyMean.CalMonth|Pat3_C_B_1_MonthlyMean | DMQaQc.Merged.AsStored.1 timeseries aggregated to monthly means.|
|DMQaQc.Merged.YearlyMean.CalYear|Pat3_C_B_1_YearlyMean | DMQaQc.Merged.AsStored.1 timeseries aggregated to yearly means.|
|DMQaQc.Merged.HourlyMean.HR|Pat4_C_B_1_HourlyMean | DMQaQc.Merged.AsStored.1 timeseries aggregated to hourly means.|
|DMQaQc.Merged.DailyMean.09HR| Pat4_C_B_1_DailyMean09 | DMQaQc.Merged.AsStored.1 timeseries aggregated to daily means, reported from 9am to 9am.|
|DMQaQc.Merged.DailyMax.24HR|Pat4_C_B_1_DailyMax | Maximum of values in the DMQaQc.Merged.AsStored.1 timeseries - from midnight to midnight.|
|DMQaQc.Merged.DailyMin.24HR|Pat4_C_B_1_DailyMin | Minimum of values in the DMQaQc.Merged.AsStored.1 timeseries - from midnight to midnight.|
|DMQaQc.Merged.DailyMean.24HR|Pat4_C_B_1_DailyMean | DMQaQc.Merged.AsStored.1 timeseries aggregated to daily means, reported from midnight to midnight.|
|DMQaQc.Merged.MonthlyMean.CalMonth|Pat4_C_B_1_MonthlyMean | DMQaQc.Merged.AsStored.1 timeseries aggregated to monthly means.|
|DMQaQc.Merged.YearlyMean.CalYear|Pat4_C_B_1_YearlyMean| DMQaQc.Merged.AsStored.1 timeseries aggregated to yearly means.|
|DMQaQc.Merged.HourlyMean.HR|Pat6_C_B_1_HourlyMean or Pat7_C_B_1_HourlyMean | DMQaQc.Merged.AsStored.1 timeseries aggregated to hourly means.|
|DMQaQc.Merged.DailyMean.24HR|Pat6_C_B_1_DailyMean or Pat7_C_B_1_DailyMean|DMQaQc.Merged.AsStored.1 timeseries aggregated to daily means, reported from midnight to midnight.|
|DMQaQc.Merged.DailyMax.24HR|Pat6_C_B_1_DailyMax or Pat7_C_B_1_DailyMax | Maximum of values in theDMQaQc.Merged.AsStored.1 timeseries - from midnight to midnight.|
|DMQaQc.Merged.DailyMin.24HR|Pat6_C_B_1_DailyMin or Pat7_C_B_1_DailyMin | Minimum of values in the DMQaQc.Merged.AsStored.1 timeseries - from midnight to midnight.|
|DMQaQc.Merged.MonthlyMean.CalMonth|Pat6_C_B_1_MonthlyMean or Pat7_C_B_1_MonthlyMean | DMQaQc.Merged.AsStored.1 timeseries aggregated to monthly means.|
|DMQaQc.Merged.YearlyMean.CalYear |Pat6_C_B_1_YearlyMean or Pat7_C_B_1_YearlyMean | DMQaQc.Merged.AsStored.1 timeseries aggregated to yearly means.|

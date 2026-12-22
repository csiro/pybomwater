import logging
import requests
import iso8601
import pytz
import json
import xmltodict
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import time
import types
import pandas as pd
import xml.etree.ElementTree as ET
import xarray as xr
from pybomwater._version import __version__
from pybomwater.spatial_util import spatail_utilty
import math
import random
import difflib
import keyword
from statistics import mean

logger = logging.getLogger(__name__)

CACHE_FILES = ('waterML_GetCapabilities.json', 'stations.json')
CACHE_INFO = 'cache_info.json'
DEFAULT_CACHE_MAX_AGE_DAYS = 90

# BoM's network edge rejects request bodies over about 16 KB with HTTP 403,
# which is roughly 150 stations. Keep every station list below that.
MAX_FEATURES_PER_REQUEST = 100

# OGC exception codes that mean the request itself is wrong, so retrying won't help.
_CLIENT_ERROR_CODES = {
    'InvalidParameterValue',
    'MissingParameterValue',
    'InvalidRequest',
    'OptionNotSupported',
    'OperationNotSupported',
    'VersionNegotiationFailed',
}


class BomWaterError(requests.exceptions.HTTPError):
    """The BoM SOS service rejected a request with an OGC ExceptionReport.

    `code` is the OGC exception code (e.g. 'InvalidParameterValue') and
    `text` is BoM's message. Subclasses HTTPError, so code that catches
    requests' HTTPError still catches it.
    """

    def __init__(self, message, *, code=None, text=None, response=None):
        super().__init__(message, response=response)
        self.code = code
        self.text = text


def _parse_exception_report(text):
    """Return (code, message) from an OGC ExceptionReport body, or None."""
    if not text or 'ExceptionReport' not in text:
        return None
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    for element in root.iter():
        if element.tag.split('}')[-1] == 'Exception':
            code = element.get('exceptionCode')
            message = ' '.join(
                (child.text or '').strip()
                for child in element
                if child.tag.split('}')[-1] == 'ExceptionText'
            ).strip()
            return code, message or None
    return None


def _utc_timestamp(value):
    """A tz-aware UTC pandas Timestamp; naive times are taken as UTC."""
    ts = pd.Timestamp(value)
    return ts.tz_localize('UTC') if ts.tzinfo is None else ts.tz_convert('UTC')


_EMPTY_GDA_RESPONSE = (
    '<soap12:Envelope xmlns:soap12="http://www.w3.org/2003/05/soap-envelope" '
    'xmlns:gda="http://www.opengis.net/sosgda/1.0"><soap12:Body>'
    '<gda:GetDataAvailabilityResponse/></soap12:Body></soap12:Envelope>'
)


STATION_URI = 'http://bom.gov.au/waterdata/services/stations/'
_NON_WORD = re.compile(r'\W+')


def _identifier(name):
    """A Python identifier for a BoM name, for dot notation.

    Runs of other characters become `_`; a name starting with a digit gets a
    leading `_` (`0_4_Alcoa` -> `_0_4_Alcoa`); a keyword gets a trailing `_`.
    """
    ident = _NON_WORD.sub('_', str(name))
    if not ident or ident[0].isdigit():
        ident = '_' + ident
    if keyword.iskeyword(ident):
        ident += '_'
    return ident


def _as_list(value):
    """xmltodict gives a dict for one repeated element and a list for several."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


class Builder_Property():
    def __init__(self):
        pass

    def set_value(self, varname, value):
        self.__dict__[varname] = value


class Action:
    def __init__(self):
        pass

    # GetDescribeSensor = 'https://www.bom.gov.au/waterdata/services?service=SOS&version=2.0&request=DescribeSensor'
    GetCapabilities = 'https://www.bom.gov.au/waterdata/services?service=SOS&version=2.0&request=GetCapabilities'
    GetDataAvailability = "http://www.opengis.net/def/serviceOperation/sos/daRetrieval/2.0/GetDataAvailability"
    GetObservation = "http://www.opengis.net/def/serviceOperation/sos/core/2.0/GetObservation"
    GetFeatureOfInterest = "http://www.opengis.net/def/serviceOperation/sos/foiRetrieval/2.0/GetFeatureOfInterest"


class Feature(Builder_Property):
    """Station URIs by name: bm.features.Long_Gully_at_Philip.

    A name several stations share isn't an attribute: each of those stations
    is named with its station number instead (LK_VIC_GW500594_1_1), and the
    shared name raises AttributeError listing them.
    """
    __slots__ = ('_shared',)  # kept out of __dict__, which holds only stations

    def __init__(self):
        self._shared = {}  # shared name -> attribute names of its stations

    def __getattr__(self, name):
        # Only called when normal lookup fails.
        if name == '_shared':
            raise AttributeError(name)
        names = self._shared.get(name)
        if names is None:
            raise AttributeError(f"no station named {name!r} in the station cache")
        listed = ', '.join(names[:5]) + (f' and {len(names) - 5} more' if len(names) > 5 else '')
        number = os.path.basename(self.__dict__[names[0]])
        raise AttributeError(
            f"{len(names)} stations are named {name!r}, so the name doesn't identify one. "
            f"Use a name with the station number ({listed}), e.g. bm.features.{names[0]}, "
            f"or bm.station({number!r})."
        )

    def shared_name(self, name):
        """{attribute name: station URI} for the stations sharing a name."""
        return {n: self.__dict__[n] for n in self._shared.get(_identifier(name), [])}

class Property(Builder_Property):
    def __init__(self):
        pass

    def set_value(self, varname, value):
        self.__dict__[_identifier(varname)] = value


class Procedure(Builder_Property):
    def __init__(self):
        pass


class BomWater():

    def __init__(self, request_interval=1.0, request_timeout=120, max_retries=3, chunk_sample_size=5, check_availability=True,
                 cache_max_age_days=DEFAULT_CACHE_MAX_AGE_DAYS):
        self._module_dir = Path(__file__).resolve().parent
        self.actions = Action()
        self.features = Feature()
        self.properties = Property()
        self.procedures = Procedure()
        self.session = requests.Session()
        self.session.headers.update({'User-Agent': f'pybomwater/{__version__}'})
        self.request_interval = request_interval
        # Before requesting observations, skip stations that GetDataAvailability
        # says don't have the series in the requested period.
        self.check_availability = check_availability
        self.request_timeout = request_timeout
        self.max_retries = max_retries
        self.chunk_sample_size = chunk_sample_size
        self._last_request_at = 0

        # Station list and capabilities. The package ships a copy; refreshes go
        # to the user cache, and the newer of the two is used.
        self.cache = os.path.join(str(os.path.expanduser("~")), 'pybomwater', 'cache')
        self.package_cache = self._module_dir / 'cache'
        # Refresh the cache when it's older than this many days; None never refreshes
        # automatically. PYBOMWATER_CACHE_REFRESH=0 also turns it off (tests and CI).
        self.cache_max_age_days = cache_max_age_days
        if os.environ.get('PYBOMWATER_CACHE_REFRESH') == '0':
            self.cache_max_age_days = None
        self._properties_loaded = False
        self._known_properties = set()
        self._known_procedures = set()
        self._warned_names = set()
        self._station_uris = set()
        self._select_cache()
        self.check_cache_status()
        self._refresh_cache_if_stale()
        if not self._properties_loaded:  # a refresh has already loaded them
            self.init_properties()

    def _cache_created(self, cache_dir):
        """When the cache in cache_dir was created, or None if it's incomplete.

        Read from cache_info.json; caches written before it existed use the
        station file's modification time.
        """
        cache_dir = Path(cache_dir)
        if not all((cache_dir / name).is_file() for name in CACHE_FILES):
            return None
        info = cache_dir / CACHE_INFO
        if info.is_file():
            try:
                created = datetime.fromisoformat(json.loads(info.read_text())['created'])
                return created if created.tzinfo else created.replace(tzinfo=timezone.utc)
            except (ValueError, KeyError, TypeError):
                logger.warning('Ignoring unreadable %s', info)
        return datetime.fromtimestamp((cache_dir / 'stations.json').stat().st_mtime, timezone.utc)

    def _select_cache(self):
        """Use the newer complete cache: the user's or the one shipped with the package."""
        candidates = [
            (created, Path(cache_dir))
            for cache_dir in (self.cache, self.package_cache)
            if (created := self._cache_created(cache_dir)) is not None
        ]
        if candidates:
            self.cache_created, cache_dir = max(candidates, key=lambda c: c[0])
        else:
            self.cache_created, cache_dir = None, Path(self.cache)
        self.waterML_GetCapabilities = str(cache_dir / 'waterML_GetCapabilities.json')
        self.stations = str(cache_dir / 'stations.json')

    def cache_age(self):
        """How old the station cache in use is, as a timedelta (None if there's none)."""
        if self.cache_created is None:
            return None
        return datetime.now(timezone.utc) - self.cache_created

    def check_cache_status(self):
        """Create the cache if there's none (normally the package ships one)."""
        if self.cache_created is None:
            logger.warning('No pybomwater cache found; creating one in %s. '
                           'This downloads about 80 MB from BoM and takes a few minutes.', self.cache)
            self.refresh_cache()

    def _refresh_cache_if_stale(self):
        if self.cache_max_age_days is None:
            return
        age = self.cache_age()
        if age is None or age <= timedelta(days=self.cache_max_age_days):
            return
        logger.warning(
            'The pybomwater station cache is %d days old (limit %s); refreshing it from BoM. '
            'This downloads about 80 MB and takes a few minutes. '
            'BomWater(cache_max_age_days=None) skips this.',
            age.days, self.cache_max_age_days)
        try:
            self.refresh_cache()
        except Exception as e:  # never stop BomWater() from working
            logger.warning('Could not refresh the station cache (%s); using the cache from %s.',
                           e, self.cache_created.date())

    def refresh_cache(self, cache_dir=None):
        """Download BoM's capabilities and full station list into the cache.

        Writes to cache_dir (default: the user cache, ~/pybomwater/cache)
        and reloads bm.properties, bm.procedures and bm.features. Existing
        files are replaced only once everything has downloaded. Returns the
        cache directory.
        """
        cache_dir = Path(cache_dir or self.cache)
        capabilities = self.xml_to_json(self.request(self.actions.GetCapabilities).text)
        stations = self.create_feature_list(
            self.xml_to_json(self.request(self.actions.GetFeatureOfInterest).text), None)
        if not stations['features']:
            raise ValueError('BoM returned no stations; keeping the existing cache')
        info = {
            'created': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'stations': len(stations['features']),
            'pybomwater': __version__,
        }

        cache_dir.mkdir(parents=True, exist_ok=True)
        contents = {
            'waterML_GetCapabilities.json': json.dumps(capabilities, indent=4, sort_keys=True),
            'stations.json': str(stations),
            CACHE_INFO: json.dumps(info, indent=4),
        }
        for name, text in contents.items():  # cache_info.json last
            tmp = cache_dir / f'.{name}.tmp'
            tmp.write_text(text, encoding='utf-8')
            os.replace(tmp, cache_dir / name)
        logger.info('Refreshed the pybomwater cache in %s: %d stations', cache_dir, info['stations'])

        # Use the cache just written, wherever it is.
        self.cache_created = datetime.fromisoformat(info['created'])
        self.waterML_GetCapabilities = str(cache_dir / 'waterML_GetCapabilities.json')
        self.stations = str(cache_dir / 'stations.json')
        self.features = Feature()
        self.properties = Property()
        self.procedures = Procedure()
        self.init_properties()
        return cache_dir

    def init_properties(self):
        self._properties_loaded = True
        getCap_json = ''
        with open(self.waterML_GetCapabilities) as json_file:
            getCap_json = json.load(json_file)

        '''actions'''
        #         operations = getCap_json['sos:Capabilities']['ows:OperationsMetadata']['ows:Operation']
        #         for ops in operations:
        #         #     water_ml_b.actions.set_value(ops['@name'],ops['@name'])

        '''Properties'''
        properties = getCap_json['sos:Capabilities']['sos:contents']['sos:Contents']['swes:observableProperty']
        self._known_properties = set()
        for prop in properties:
            p = os.path.basename(prop)
            self.properties.set_value(p, p)
            self._known_properties.add(p)

        '''Procedures'''
        offerings = getCap_json['sos:Capabilities']['sos:contents']['sos:Contents']['swes:offering']
        self._known_procedures = set()
        for off in offerings:
            proc = os.path.basename(off['sos:ObservationOffering']['swes:procedure'])
            # The attribute name must be an identifier (Day.Mean -> Day_Mean);
            # the value is BoM's name, which is what requests must send.
            self.procedures.set_value(_identifier(proc), proc)
            self._known_procedures.add(proc)

        '''Features'''
        with open(self.stations) as json_file:
            getfeature_json = json.load(json_file)
        self.features = Feature()
        first = {}   # identifier -> first station URI with it
        shared = {}  # identifier -> {station URI: None}, for names stations share
        for feature in getfeature_json['features']:
            properties = feature['properties']
            name, uri = _identifier(properties['name']), properties['long_name']
            other = first.setdefault(name, uri)
            if other != uri:
                shared.setdefault(name, {other: None})[uri] = None
        self._station_uris = set(first.values()).union(*shared.values())

        # Unique names first, so a station-number name never takes one.
        stations = self.features.__dict__
        for name, uri in first.items():
            if name not in shared:
                stations[name] = uri
        for name, uris in shared.items():
            names = []
            for uri in uris:
                number = _NON_WORD.sub('_', os.path.basename(uri))
                attr = base = f'{name}_{number}'
                n = 2
                while attr in stations:  # e.g. numbers 'A.1' and 'A_1'
                    attr, n = f'{base}_{n}', n + 1
                stations[attr] = uri
                names.append(attr)
            self.features._shared[name] = names

    def station(self, number):
        """The station URI for a BoM station number: bm.station('410779').

        Station numbers don't change when BoM renames a station, so they are
        safer in code than names on bm.features. Warns if the number isn't in
        the station cache.
        """
        uri = f'{STATION_URI}{number}'
        if self._station_uris and uri not in self._station_uris:
            logger.warning('Station %r is not in the station cache; BoM may not have it, '
                           'or the cache may need refreshing (refresh_cache())', str(number))
        return uri

    def xml(self):
        ''' XML payload builder'''
        return '''<?xml version="1.0" encoding="UTF-8"?>'''

    def envelope_head(self):
        return """<soap12:Envelope xmlns:soap12="http://www.w3.org/2003/05/soap-envelope" xmlns:sos="http://www.opengis.net/sos/2.0" xmlns:wsa="http://www.w3.org/2005/08/addressing" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:fes="http://www.opengis.net/fes/2.0" xmlns:gml="http://www.opengis.net/gml/3.2" xmlns:swes="http://www.opengis.net/swes/2.0" xsi:schemaLocation="http://www.w3.org/2003/05/soap-envelope http://www.w3.org/2003/05/soap-envelope/soap-envelope.xsd http://www.opengis.net/sos/2.0 http://schemas.opengis.net/sos/2.0/sos.xsd">"""

    def envelope_tail(self):
        return "</soap12:Envelope>"

    def header_action(self, action):
        return f"<soap12:Header><wsa:To>http://www.ogc.org/SOS</wsa:To><wsa:Action>{action}</wsa:Action><wsa:ReplyTo><wsa:Address>http://www.w3.org/2005/08/addressing/anonymous</wsa:Address></wsa:ReplyTo><wsa:MessageID>0</wsa:MessageID></soap12:Header>"

    def body(self, action, feature, prop, proced, begin, end, lower_corner, upper_corner):

        act = os.path.basename(action)

        proc = ''
        if not proced == None:
            proc = self.procedure(proced)
        obs = ''
        if not prop == None:
            obs = self.observed_property(prop)
        feat = ''  # feature_of_interest(feature)
        if not feature == None:
            feat = self.feature_of_interest(feature)
        temp_f = ''
        if not begin == None and not end == None:
            temp_f = self.temp_filter(begin, end)

        spatial_filter = ''
        if not lower_corner == None and not upper_corner == None:
            spatial_filter = self.spatial(action, lower_corner, upper_corner)

        return f"<soap12:Body><sos:{act} service=\"SOS\" version=\"2.0.0\">{proc}{obs}{spatial_filter}{feat}{temp_f}</sos:{act}></soap12:Body>"

    def temp_filter(self, begin, end):
        temporal_filter = f"<sos:temporalFilter>"
        during = f"<fes:During>"

        value_ref = f"<fes:ValueReference>om:phenomenonTime</fes:ValueReference>"

        t_period = f"<gml:TimePeriod gml:id=\"tp1\">"
        begin_pos = f"<gml:beginPosition>{begin}</gml:beginPosition>"
        end_pos = f"<gml:endPosition>{end}</gml:endPosition>"
        time_per_close = f"</gml:TimePeriod>"

        during_close = f"</fes:During>"
        temp_filter_close = f"</sos:temporalFilter>"

        return temporal_filter + during + value_ref + t_period + begin_pos + end_pos + time_per_close + during_close + temp_filter_close

    # def feature_of_interest(self, station_id):
    #     return f"<sos:featureOfInterest>{station_id}</sos:featureOfInterest>"
    def feature_of_interest(self, station_id):
        if type(station_id) is list:
            feature_list = ''
            for stat_id in station_id:
                logger.debug('Adding feature of interest %s', stat_id)
                feature_list += f"<sos:featureOfInterest>{stat_id}</sos:featureOfInterest>"
            return feature_list
        return f"<sos:featureOfInterest>{station_id}</sos:featureOfInterest>"
    
    def observed_property(self, prop):
        return f"<sos:observedProperty>http://bom.gov.au/waterdata/services/parameters/{prop}</sos:observedProperty>"

    def procedure(self, proc):
        return f"<sos:procedure>http://bom.gov.au/waterdata/services/tstypes/{proc}</sos:procedure>"

    def spatial(self, action, lower_corner, upper_corner):
        # corner string is made up of lat long values eg -37.505032 140.999283
        spatial_filter = f"<sos:spatialFilter>"
        contains = f"<fes:Contains>"

        value_ref = f"<fes:ValueReference>om:{action}/*/sams:shape</fes:ValueReference>"
        envelope = f"<gml:Envelope srsName=\"http://www.opengis.net/def/crs/EPSG/0/4326\">"
        l_corner = f"<gml:lowerCorner>{lower_corner}</gml:lowerCorner>"
        u_corner = f"<gml:upperCorner>{upper_corner}</gml:upperCorner>"
        envelope_end = f"</gml:Envelope>"
        contains_end = f"</fes:Contains>"
        spatial_filter_end = f"</sos:spatialFilter>"

        return spatial_filter + contains + value_ref + envelope + l_corner + u_corner + envelope_end + contains_end + spatial_filter_end

    def bom_url_KVP_builder(self, action, query):
        '''KVP URL builder'''
        endpoint = f'https://www.bom.gov.au/waterdata/services?service=SOS&version=2.0&request={action}'
        return f"{endpoint}&{query}"

    def build_payload(self, action, feature=None, prop=None, proced=None, begin=None, end=None, lower_corner=None,
                      upper_corner=None):
        '''
        Payload builder

        Note that only action is required.

        However if you need another arg you still need to keep the correct order.
        eg water_ml_builder( GetAction, None, 'Water Course Level', None)
        '''
        return self.xml() + self.envelope_head() + self.header_action(action) + self.body(action, feature, prop, proced,
                                                                                          begin, end, lower_corner,
                                                                                          upper_corner) + self.envelope_tail()

    # def request(self, action, feature=None, prop=None, proced=None, begin=None, end=None, lower_corner=None,
    #             upper_corner=None):
    #     endpoint = f"https://www.bom.gov.au/waterdata/services?service=SOS&version=2.0&request={os.path.basename(action)}"
    #     payload = self.build_payload(action, feature, prop, proced, begin, end, lower_corner, upper_corner)
    #     if action == Action.GetCapabilities:
    #         return requests.get(action)
    #     return requests.post(endpoint, payload)

    def _wait_for_request_slot(self):
        elapsed = time.monotonic() - self._last_request_at
        wait = self.request_interval - elapsed
        if wait > 0:
            time.sleep(wait)

    def _retry_delay(self, response, attempt):
        retry_after = response.headers.get('Retry-After') if response is not None else None
        if retry_after:
            try:
                return max(0, float(retry_after))
            except ValueError:
                pass

        return min(60, (2 ** attempt) + random.uniform(0, 1))

    def _check_names(self, prop, proced):
        """Warn when a property or procedure isn't one BoM lists.

        BoM doesn't validate these names: an unknown one returns no data
        rather than an error. Each unknown name is warned about once.
        """
        for kind, name, known, attrs in (
            ('property', prop, self._known_properties, 'bm.properties'),
            ('procedure', proced, self._known_procedures, 'bm.procedures'),
        ):
            if name is None or not known or name in known or (kind, name) in self._warned_names:
                continue
            self._warned_names.add((kind, name))
            close = difflib.get_close_matches(str(name), sorted(known), n=3, cutoff=0.6)
            hint = f' Did you mean {" or ".join(repr(c) for c in close)}?' if close else ''
            logger.warning(
                "%r isn't a %s BoM lists, so BoM will return no data for it.%s "
                "Use the values in %s; the station cache may need refreshing "
                "(refresh_cache()) if BoM added it recently.",
                name, kind, hint, attrs,
            )

    def request(self, action, feature=None, prop=None, proced=None, begin=None, end=None, lower_corner=None, upper_corner=None):
        endpoint = f"https://www.bom.gov.au/waterdata/services?service=SOS&version=2.0&request={os.path.basename(action)}"
        self._check_time_range(begin, end)
        self._check_names(prop, proced)
        payload = self.build_payload(action, feature, prop, proced, begin, end, lower_corner, upper_corner)
        retriable_status_codes = {429, 500, 502, 503, 504}

        for attempt in range(self.max_retries + 1):
            self._wait_for_request_slot()
            try:
                if action == Action.GetCapabilities:
                    response = self.session.get(action, timeout=self.request_timeout)
                else:
                    response = self.session.post(endpoint, payload, timeout=self.request_timeout)
                self._last_request_at = time.monotonic()
            except requests.exceptions.RequestException:
                self._last_request_at = time.monotonic()
                if attempt < self.max_retries:
                    time.sleep(self._retry_delay(None, attempt))
                    continue
                raise

            if response.ok:
                return response

            report = _parse_exception_report(response.text)
            client_error = report is not None and report[0] in _CLIENT_ERROR_CODES

            if response.status_code in retriable_status_codes and attempt < self.max_retries and not client_error:
                time.sleep(self._retry_delay(response, attempt))
                continue

            if report is not None:
                code, text = report
                raise BomWaterError(
                    f'BoM SOS rejected the request (HTTP {response.status_code}, {code}): {text}',
                    code=code, text=text, response=response,
                )

            message = f'BoM SOS request failed with HTTP {response.status_code}'
            if response.text:
                message = f'{message}: {response.text[:500]}'
            raise requests.exceptions.HTTPError(message, response=response)


    def _check_time_range(self, begin, end):
        """Raise ValueError for times BoM would reject, before sending the request."""
        if begin is None or end is None:
            return
        try:
            begin_dt = self._parse_request_datetime(begin)
            end_dt = self._parse_request_datetime(end)
        except (iso8601.ParseError, TypeError, ValueError) as e:
            raise ValueError(
                f'begin and end must be ISO 8601 times, e.g. "2020-01-01T00:00:00+10"; '
                f'got begin={begin!r}, end={end!r}'
            ) from e
        if end_dt < begin_dt:
            raise ValueError(f'end ({end}) is before begin ({begin})')

    def _parse_float(self, x):
        try:
            if x is None:
                return float('nan')
            return float(x)
        except (TypeError, ValueError):
            return float('nan')

    def _parse_time(self, x):
        t = iso8601.parse_date(x).astimezone(pytz.utc)
        return t.replace(tzinfo=None)

    def _parse_quality_code(self, node, qdefault=-1, idefault=""):
        qcodes = [qdefault, idefault]
        if len(node) == 0:
            return qcodes

        if len(node[0]) == 0:
            return qcodes

        for nd in node[0]:
            for key, field in nd.items():
                value = re.sub(".*/", "", field)
                if re.search("interpolation", field):
                    # Found interpolation field
                    qcodes[1] = value
                    break
                elif re.search("qualifier", field):
                    # Found qualifier field
                    qcodes[0] = int(value)
                    break

        return qcodes

    def _parse_default_node(self, default_node):
        default_props = {\
            "quality_code": -1, \
            "unit": "", \
            "interpolation": ""
        }
        if len(default_node)>0:
            if len(default_node[0])>0:
                for nd in default_node[0][0]:
                    for key, field in nd.items():
                        value = re.sub(".*/", "", field)
                        if re.search("interpolation", field):
                            # Found interpolation field
                            default_props["interpolation"] = value
                            break
                        elif re.search("qualifier", field):
                            # Found qualifier field
                            default_props["quality_code"] = int(value)
                            break
                        elif key == 'code':
                            default_props["unit"] = value

        return default_props
    
    def divide_chunks(self, l, n):
        # looping till length l
        for i in range(0, len(l), n):
            yield l[i:i + n]
   
    def _parse_request_datetime(self, value):
        if isinstance(value, datetime):
            return value

        return iso8601.parse_date(value)

    def _format_request_datetime(self, value):
        return value.isoformat(timespec='seconds')

    def _sample_window_duration(self, requested_duration):
        if requested_duration.total_seconds() <= 0:
            return timedelta(0)

        one_day = timedelta(days=1)
        two_days = timedelta(days=2)

        if requested_duration <= one_day:
            return requested_duration

        one_percent = requested_duration * 0.01
        if one_percent < one_day:
            return one_day
        if one_percent > two_days:
            return two_days
        return one_percent

    def _sample_time_windows(self, start_date, end_date):
        start = self._parse_request_datetime(start_date)
        end = self._parse_request_datetime(end_date)
        requested_duration = end - start
        sample_duration = self._sample_window_duration(requested_duration)

        if sample_duration.total_seconds() <= 0:
            return []

        max_offset = requested_duration - sample_duration
        sample_count = max(1, int(self.chunk_sample_size))

        if max_offset.total_seconds() <= 0:
            return [(start, end)]

        if sample_count == 1:
            sample_start = start + (max_offset / 2)
            return [(sample_start, sample_start + sample_duration)]

        windows = []
        for index in range(sample_count):
            offset = max_offset * (index / (sample_count - 1))
            sample_start = start + offset
            windows.append((sample_start, sample_start + sample_duration))
        return windows

    def _values_count_by_observation(self, response):
        root = ET.fromstring(response.text)
        prefix = './/{http://www.opengis.net/waterml/2.0}'
        sos_prefix = './/{http://www.opengis.net/sos/2.0}'
        query_observationData = f'{sos_prefix}observationData'
        query_measurement = f'{prefix}MeasurementTVP'

        return [
            len(obs.findall(query_measurement))
            for obs in root.findall(query_observationData)
        ]

    def _define_request_chunking_size_from_feature_samples(self, features, property, procedure, start_date, end_date, request_values_limit):
        feat_count = len(features)
        sample_count = min(feat_count, max(2, min(int(self.chunk_sample_size), math.floor(feat_count*0.05))))
        sample_indexes = random.sample(range(0, feat_count), sample_count)
        sample_sizes = []
        for s_indx in sample_indexes:
            feature = features[s_indx]
            response = self.request_observations( feature, property=property, procedure=procedure, t_begin=start_date, t_end=end_date)
            values_count = self.values_count(response)
            # size = request_values_limit/(values_count)#*len(features)
            sample_sizes.append(values_count)
        if max(sample_sizes) > 0:
            return max(1, math.floor((request_values_limit/max(sample_sizes)*0.9)/2))
        else:
            return 3


    def define_request_chunking_size(self, features, property, procedure, start_date, end_date ):
        """
        This is a rough stab at determining a chunk size.
        Trying to balance between making too many requests and a response size which is too large
        """
        request_values_limit = 500000#BoM have a Constraint of 2000000 values specified however this does not seem real as the request fails if we try to get close to this value.
        size = 2
        feat_count = len(features)

        if feat_count > size:
            try:
                requested_duration = self._parse_request_datetime(end_date) - self._parse_request_datetime(start_date)
                requested_seconds = requested_duration.total_seconds()
                sample_windows = self._sample_time_windows(start_date, end_date)
            except Exception:
                return self._define_request_chunking_size_from_feature_samples(features, property, procedure, start_date, end_date, request_values_limit)

            sample_sizes = []

            for sample_start, sample_end in sample_windows:
                sample_seconds = (sample_end - sample_start).total_seconds()
                if sample_seconds <= 0:
                    continue

                try:
                    response = self.request_observations(
                        features,
                        property=property,
                        procedure=procedure,
                        t_begin=self._format_request_datetime(sample_start),
                        t_end=self._format_request_datetime(sample_end)
                    )
                except Exception:
                    return self._define_request_chunking_size_from_feature_samples(features, property, procedure, start_date, end_date, request_values_limit)

                observation_sizes = self._values_count_by_observation(response)
                if len(observation_sizes) == 0:
                    continue

                sample_sizes.append(max(observation_sizes) * (requested_seconds / sample_seconds))

            if len(sample_sizes) > 0 and max(sample_sizes) > 0:
                return max(1, math.floor((request_values_limit/max(sample_sizes)*0.9)/2))
            else:
                return 3
        return size
    
    def _request_features(self, features, property, procedure, t_begin, t_end, bbox):
        """GetFeatureOfInterest as a FeatureCollection, in batches of stations."""
        batches = [None] if features is None else list(
            self.divide_chunks(_as_list(features), MAX_FEATURES_PER_REQUEST))
        found = []
        for batch in batches:
            response = self.request(self.actions.GetFeatureOfInterest, batch, property, procedure,
                                    t_begin, t_end, bbox[0], bbox[1])
            found.extend(self.create_feature_list(self.xml_to_json(response.text), None)['features'])
        return spatail_utilty().get_feature_collection(found)

    def get_spatially_filtered_observations(self, features, spatial_path, bbox, property, procedure, t_begin, t_end):
        #Get feature details based on bounding box
        feature_list = self._request_features(features, property, procedure, t_begin, t_end, bbox)
        #Filter based on shape file
        su = spatail_utilty()
        filtered_features = su.filter_feature_list(feature_list, spatial_path, None)
        #Segment into chunks for requests

        return self.batch_request_observations(property, procedure, t_begin, t_end, filtered_features)

    def batch_request_observations(self, property, procedure, t_begin, t_end, filtered_features):
        station_no = []
        for site in filtered_features['features']:
            station_no.append(site['properties']['long_name'])
        datasets = []
        station_no = self._stations_with_data(station_no, property, procedure, t_begin, t_end)
        if not station_no:
            return datasets
        chunk_size = min(
            self.define_request_chunking_size(station_no, property, procedure, t_begin, t_end),
            MAX_FEATURES_PER_REQUEST,
        )
        station_chunkes = list(self.divide_chunks(station_no, chunk_size))

        for chunk in station_chunkes:
            response = self.request_observations( chunk, property=property, procedure=procedure, t_begin=t_begin, t_end=t_end, )
            data = self.parse_data(response, filtered_features)
            datasets.append(data)

        return datasets

    def get_observations(self, features, property, procedure, t_begin, t_end, bbox):
        feature_list = self._request_features(features, property, procedure, t_begin, t_end, bbox)
        # station_no = []
        # for site in feature_list['features']:
        #     station_no.append(site['properties']['long_name'])
        # datasets = []
        # chunkes = self.define_request_chunking_size( features, property, procedure, t_begin, t_end )
        # station_chunkes = list(self.divide_chunks(station_no, chunkes))

        # for chunk in station_chunkes:
        #     response = self.request_observations( chunk, property=property, procedure=procedure, t_begin=t_begin, t_end=t_end, )
        #     data = self.parse_data(response, feature_list)
        #     datasets.append(data)

        # return datasets
        return self.batch_request_observations(property, procedure, t_begin, t_end, feature_list)

    # def get_observations(self, features, property, procedure, t_begin, t_end, bbox):
    #     response = self.request(self.actions.GetFeatureOfInterest, features, property, procedure, t_begin, t_end, bbox[0], bbox[1]  )
    #     response_json = self.xml_to_json(response.text)
    #     feature_list = self.create_feature_list(response_json, None )
    #     response = self.request_observations(features, property, procedure, t_begin, t_end)

    #     dataframes = self.parse_data(response, feature_list)
    #     return dataframes

    def request_observations(self, features, property, procedure, t_begin, t_end):
        return self.request(self.actions.GetObservation, features,
                            property, procedure, t_begin, t_end)


    def parse_node_attributes(self, node):
        attribs = {}
        for element in node[0].attrib:
            attribs[element] = node[0].attrib[element]    
        return attribs

    def values_count(self, response):
        return sum(self._values_count_by_observation(response))
    
    def parse_data(self, response, stations=None):
        root = ET.fromstring(response.text)

        # Unit and default quality code
        prefix = './/{http://www.opengis.net/waterml/2.0}'
        sos_prefix = './/{http://www.opengis.net/sos/2.0}'
        om_prefix = './/{http://www.opengis.net/om/2.0}'
        xlink_prefix = '{http://www.w3.org/1999/xlink}'
        # Parse time series data
        query_observationData = f'{sos_prefix}observationData'
        query_measurement = f'{prefix}MeasurementTVP'
        q_prop = f'{om_prefix}observedProperty'
        q_foi = f'{om_prefix}featureOfInterest'
        q_proc = f'{om_prefix}procedure'
        q_gen_date = f'{prefix}generationDate'
        
        ds = {}
        # BoM answers a query with no data with an empty
        # <sos:GetObservationResponse/>: no generationDate and no observations (#10).
        gen_nodes = root.findall(q_gen_date)
        gen_date = gen_nodes[0].text if gen_nodes else None

        for ob in root.findall(query_observationData):
            data = []
            #Observation Meta data
            default_node = ob.findall(f'{prefix}defaultPointMetadata')
            default_properties = self._parse_default_node(default_node)
            unit = default_properties["unit"]
            qdefault = default_properties["quality_code"]
            idefault = default_properties["interpolation"]

            proc_href = self.parse_node_attributes(ob.findall(q_proc))[f'{xlink_prefix}href']
            prop_href = self.parse_node_attributes(ob.findall(q_prop))[f'{xlink_prefix}href']
            foi_href = self.parse_node_attributes(ob.findall(q_foi))[f'{xlink_prefix}href']
            proc_val = self.parse_node_attributes(ob.findall(q_proc))[f'{xlink_prefix}title']
            prop_val = self.parse_node_attributes(ob.findall(q_prop))[f'{xlink_prefix}title']
            foi_val = self.parse_node_attributes(ob.findall(q_foi))[f'{xlink_prefix}title']
            #Measurement values and associated metadata
            for e in ob.findall(query_measurement):
                info = [None, float('nan'), qdefault, idefault]
                for node in e:
                    if node.tag.endswith("time"):
                        info[0] = self._parse_time(node.text)
                    elif node.tag.endswith("value"):
                        info[1] = self._parse_float(node.text)
                    elif node.tag.endswith("metadata"):
                        qcodes = self._parse_quality_code(node, \
                                            qdefault, idefault)
                        info[2] = qcodes[0]
                        info[3] = qcodes[1]
  
                data.append(info)
            values_name = f'{prop_val} [{unit}]'
            pd_df = pd.DataFrame(data, columns=('time', values_name, 'Quality', 'Interpolation'))
            pd_df = pd_df.set_index('time')
            da = pd_df.to_xarray()
            description = f'Property: {prop_val} [{unit}], Procedure: {proc_val} for Feature: {foi_val}'
            if stations != None:
                coordinates = spatail_utilty.find_station_coordinates_from(os.path.basename(foi_href), stations, None)
            else:
                coordinates = ''
            da = da.assign_attrs(
                units=unit, 
                description=description,
                procedure = os.path.basename(proc_href),
                property = prop_val,
                generated_date = f'{gen_date}',
                station_no = f'{foi_href}',
                coordinates = coordinates,
                long_name=f'{foi_val}:{prop_val}', 
                missing_data_value = 'nan')

            ds[f'{foi_href}'] = da
 
        return ds

    def xml_to_json(self, xml_text):
        return dict(xmltodict.parse(xml_text))


    def xml_to_json_via_file(self, xml_text, file):
        data_dict = dict(xmltodict.parse(xml_text))
        with open(file, 'w+') as json_file:
            json.dump(data_dict, json_file, indent=4, sort_keys=True)

        with open(file) as json_file:
            return json.load(json_file)

    def create_feature_list(self, bom_response_foi, path):
        '''This is used to create a feature list for reuse'''

        # feature_list = []
        # with open('all_GetFeatureOfInterest.json', 'r') as fin:
        #     getfeature_json = json.load(fin)
        su = spatail_utilty()
        response = self._soap_body_element(bom_response_foi, 'sos:GetFeatureOfInterestResponse')
        # No matching stations gives an empty response element.
        features = _as_list((response or {}).get('sos:featureMember'))
        geojson_feature = []
        for feat in features:
            self.extract_feature(su, geojson_feature, feat)
        if not path == None:
            su.write_features(geojson_feature, path)

        return su.get_feature_collection(geojson_feature)

    def _soap_body_element(self, response_json, name):
        """Return the named element of a SOAP response parsed by xml_to_json.

        Raises ValueError, naming the element, if the response isn't one.
        """
        try:
            body = response_json['soap12:Envelope']['soap12:Body']
        except (KeyError, TypeError):
            raise ValueError(f'Not a BoM SOS SOAP response: expected {name}') from None
        if not isinstance(body, dict) or name not in body:
            found = ', '.join(body) if isinstance(body, dict) else 'nothing'
            raise ValueError(f'Expected {name} in the BoM SOS response, found {found}')
        return body[name]

    def parse_data_availability(self, response):
        """Parse a GetDataAvailability response into a DataFrame.

        One row per station, property and time series, with columns station,
        station_name, property, procedure (the BoM procedure id, e.g.
        Pat4_C_B_1_DailyMean), procedure_title, begin and end. begin and end
        are NaT when BoM reports the period as missing.
        """
        columns = ['station', 'station_name', 'property', 'procedure',
                   'procedure_title', 'begin', 'end']
        root = ET.fromstring(response.text)
        gda = '{http://www.opengis.net/sosgda/1.0}'
        gml = '{http://www.opengis.net/gml/3.2}'
        xlink = '{http://www.w3.org/1999/xlink}'
        if root.find(f'.//{gda}GetDataAvailabilityResponse') is None:
            raise ValueError('Expected a GetDataAvailabilityResponse in the BoM SOS response')

        rows = []
        for member in root.iter(f'{gda}dataAvailabilityMember'):
            procedure = member.find(f'{gda}procedure')
            prop = member.find(f'{gda}observedProperty')
            foi = member.find(f'{gda}featureOfInterest')
            begin = member.find(f'{gda}phenomenonTime/{gml}TimePeriod/{gml}beginPosition')
            end = member.find(f'{gda}phenomenonTime/{gml}TimePeriod/{gml}endPosition')
            rows.append({
                'station': foi.get(f'{xlink}href') if foi is not None else None,
                'station_name': foi.get(f'{xlink}title') if foi is not None else None,
                'property': prop.get(f'{xlink}title') if prop is not None else None,
                'procedure': os.path.basename(procedure.get(f'{xlink}href', '')) if procedure is not None else None,
                'procedure_title': procedure.get(f'{xlink}title') if procedure is not None else None,
                'begin': begin.text if begin is not None else None,
                'end': end.text if end is not None else None,
            })

        df = pd.DataFrame(rows, columns=columns)
        for col in ('begin', 'end'):
            df[col] = pd.to_datetime(df[col], utc=True)
        return df

    def get_data_availability(self, features, property=None, procedure=None):
        """Request and parse data availability for one or more stations.

        property and procedure, if given, limit the result to that series.
        Stations are requested in batches of MAX_FEATURES_PER_REQUEST.
        """
        frames = [
            self.parse_data_availability(
                self.request(self.actions.GetDataAvailability, batch, property, procedure)
            )
            for batch in self.divide_chunks(_as_list(features), MAX_FEATURES_PER_REQUEST)
        ]
        if not frames:
            return self.parse_data_availability(types.SimpleNamespace(text=_EMPTY_GDA_RESPONSE))
        return pd.concat(frames, ignore_index=True)

    def _stations_with_data(self, stations, property, procedure, t_begin, t_end):
        """Keep the stations that hold the series in [t_begin, t_end].

        Stations whose period BoM reports as missing are kept, to be safe. If
        the availability check fails, all stations are kept.
        """
        if not self.check_availability or not stations:
            return stations
        try:
            availability = self.get_data_availability(stations, property, procedure)
        except requests.RequestException as e:
            logger.warning('Data availability check failed (%s); requesting all %d stations', e, len(stations))
            return stations

        keep = availability.begin.isna()
        if t_begin is not None and t_end is not None:
            begin = _utc_timestamp(self._parse_request_datetime(t_begin))
            end = _utc_timestamp(self._parse_request_datetime(t_end))
            keep |= (availability.begin <= end) & (availability.end >= begin)
        else:
            keep |= availability.begin.notna()
        with_data = set(availability.station[keep])
        filtered = [s for s in stations if s in with_data]
        logger.info('%d of %d stations have %s %s data in the requested period',
                    len(filtered), len(stations), property, procedure)
        return filtered

    def extract_feature(self, su, geojson_feature, feat):
        long_station_no = feat['wml2:MonitoringPoint']['gml:identifier']['#text']
        if '#text' in feat['wml2:MonitoringPoint']['sams:shape']['gml:Point']['gml:pos']:
            pos = feat['wml2:MonitoringPoint']['sams:shape']['gml:Point']['gml:pos']['#text']
        else:
            lat = ''
            long = ''
            pos = ''
        if not pos == '':
            lat = pos.split(' ')[0]
            long = pos.split(' ')[1]

        name = feat['wml2:MonitoringPoint']['gml:name'].replace(' ', '_').replace('-', '_')
        station_no = os.path.basename(long_station_no)
        stat = {'stationID': station_no, 'name': name, 'longName': long_station_no, 'coords': pos}
            # feature_list.append(stat)
        geojson_feature.append(su.create_geojson_feature(lat, long, station_no, None, name, long_station_no))

        # with open('stations.json', 'w') as fout:
        #     json.dump(feature_list, fout)

    # def find_all_keys(self, dictionary):
    #     for key, value in dictionary.items():
    #         if type(value) is dict:
    #             yield key
    #             yield from self.find_all_keys(value)
    #         if type(value) is list:
    #             yield key
    #             yield from self.find_keys_in_list(value)
    #         else:
    #             yield key

    # def find_keys_in_list(self, list):
    #     for item in list:
    #         if type(item) is dict:
    #             yield from self.find_all_keys(item)
    #         if type(item) is list:
    #             yield from self.find_keys_in_list(item)
    #         else:
    #             yield item

    # def find_keys(self, j_response):
    #     dummy_item = "dummy"
    #     keys = {dummy_item}
    #     for key in self.find_all_keys(j_response):
    #         if type(key) is dict:
    #             k = key.keys()
    #             for i in k:
    #                 keys.add(i)
    #         else:
    #             keys.add(key)

    #     keys.remove(dummy_item)
    #     return keys

    # def parse_data(self, response):
    #     json_response = self.xml_to_json(response.text)
    #     df = []
    #     neededKeys = []
    #     keys = {"soap12:Envelope", "soap12:Body", "sos:GetObservationResponse", "sos:observationData", "om:OM_Observation", "om:result", "wml2:MeasurementTimeseries", "wml2:point"}
       
    #     if self.find_keys(json_response) >= keys:
    #         print('Goodo')
    #         data_list = json_response['soap12:Envelope']['soap12:Body']['sos:GetObservationResponse']['sos:observationData']
    #         if type(data_list) is list:
    #             for data_point in data_list:
    #                 ts_data = data_point['om:OM_Observation']['om:result']['wml2:MeasurementTimeseries']['wml2:point']
    #                 self.get_data_values_as_dataframe(data_point, df, ts_data)
    #         else:
    #             ts_data = data_list['om:OM_Observation']['om:result']['wml2:MeasurementTimeseries']['wml2:point']
    #             self.get_data_values_as_dataframe(data_list, df, ts_data)
    #     return df

    # def get_data_values_as_dataframe(self, data_point, df, ts_data):
    #     time = []
    #     values = []
    #     for step in ts_data:
    #         time.append(self._parse_time(step['wml2:MeasurementTVP']['wml2:time']))
    #         values.append(self._parse_float(step['wml2:MeasurementTVP']['wml2:value']))
    #     # ts = list(zip(time, values))
    #     prop = data_point['om:OM_Observation']['om:observedProperty']['@xlink:title']
    #     current_dataframe = pd.DataFrame(values, index=time, columns=[prop])
    #     current_dataframe.attrs['meta_data'] = {}
    #     self.create_meta_data(data_point, current_dataframe.attrs['meta_data'])
    #     current_dataframe.attrs['feature_id'] = os.path.basename(
    #         data_point['om:OM_Observation']['om:featureOfInterest']['@xlink:href'])
    #     df.append(current_dataframe)

    # def create_meta_data(self, record_bundle, meta_data):
    #     meta_data['om:phenomenonTime'] = record_bundle['om:OM_Observation']['om:phenomenonTime']
    #     meta_data['om:resultTime'] = record_bundle['om:OM_Observation']['om:resultTime']
    #     meta_data['om:procedure'] = record_bundle['om:OM_Observation']['om:procedure']
    #     meta_data['om:observedProperty'] = record_bundle['om:OM_Observation']['om:observedProperty']
    #     meta_data['om:featureOfInterest'] = record_bundle['om:OM_Observation']['om:featureOfInterest']
    #     meta_data['@gml:id'] = record_bundle['om:OM_Observation']['om:result']['wml2:MeasurementTimeseries']['@gml:id']
    #     meta_data['wml2:defaultPointMetadata'] = record_bundle['om:OM_Observation']['om:result']['wml2:MeasurementTimeseries']['wml2:defaultPointMetadata']

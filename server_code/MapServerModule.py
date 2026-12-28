import anvil.files
from anvil.files import data_files
from .MapUserModule import require_admin_or_password
import anvil.secrets
import datetime
import math
import random
import time
import anvil.server
import anvil.tables as tables
from anvil.tables import app_tables, query as q
import pycountry
from pycountry_convert import country_alpha2_to_continent_code
from country_state_city import Country, State, City
from geopy.geocoders import Nominatim
from .MapUserModule import get_authenticated_user_row, get_authenticated_user_name
from . import crypto_service

try:
    from .ScorecardModule import rebuild_scorecard_rollups
except ImportError:
    try:
        from .ScorecardModule import rebuild_scorecard_rollup as rebuild_scorecard_rollups
    except ImportError:
        rebuild_scorecard_rollups = None

geolocator = Nominatim(user_agent="NaturistMappingProject")

MAX_RENDER_MARKERS = 400
USER_LIST_CLUSTER_COLOR = '#9370DB'
DEFAULT_ZOOM_BOUNDS = {
    'south': 32.0,
    'north': 42.5,
    'west': -125.0,
    'east': -114.0,
}

# Set to True to resolve 'uh_...' hashes back to registered user_name strings
# in the map's "Cluster Users" popup while keeping DB tables disguised.
# Set to False to display raw stored values/hashes instead.
DISPLAY_USERNAMES_IN_CLUSTER_POPUP = True


def get_target_table(use_test_table):
    """Helper to return the correct Data Table based on the flag."""
    return app_tables.mapitems_test if use_test_table else app_tables.mapitems


def _get_target_table_name(use_test_table):
    return "mapitems_test" if use_test_table else "mapitems"


def _get_target_user_column(use_test_table):
    return "user" if use_test_table else "user_name"


def _resolve_display_users(raw_user_values):
    """Resolves hashed user IDs in cluster results back to Users.user_name when enabled."""
    cleaned = [u for u in (raw_user_values or []) if u]
    if not cleaned or not DISPLAY_USERNAMES_IN_CLUSTER_POPUP:
        return sorted(list(set(cleaned)))

    needed_hashes = [u for u in set(cleaned) if crypto_service.is_hashed_user_id(u)]
    if not needed_hashes:
        return sorted(list(set(cleaned)))

    hash_to_name = {}
    try:
        for u_row in app_tables.users.search(
            q.fetch_only('user_name_hash', 'user_name'),
            user_name_hash=q.any_of(*needed_hashes),
        ):
            uh = u_row.get('user_name_hash')
            uname = u_row.get('user_name')
            if uname and crypto_service.is_encrypted_value(uname):
                uname = crypto_service.decrypt_value('users', 'user_name', uname)
            if uh and uname:
                hash_to_name[uh] = str(uname).strip().lower()
    except Exception:
        pass

    # Legacy fallback only if any needed hashes belong to rows not yet migrated
    missing_hashes = set(needed_hashes) - set(hash_to_name.keys())
    if missing_hashes:
        try:
            for u_row in app_tables.users.search(q.fetch_only('user_name')):
                uname = u_row.get('user_name')
                if not uname:
                    continue
                if crypto_service.is_encrypted_value(uname):
                    uname = crypto_service.decrypt_value('users', 'user_name', uname)
                uname_clean = str(uname or '').strip().lower()
                if uname_clean:
                    uh = crypto_service.hash_user_id(uname_clean)
                    if uh in missing_hashes:
                        hash_to_name[uh] = uname_clean
        except Exception:
            pass

    resolved = set()
    for val in cleaned:
        if crypto_service.is_hashed_user_id(val):
            resolved.add(hash_to_name.get(val, val))
        else:
            resolved.add(val)

    return sorted(list(resolved))


def generate_coded_datetime_id(dt=None):
    """Generates a sortable integer ID in YYYYMMDDHHMMSS format (UTC)."""
    ts = dt or datetime.datetime.now(datetime.timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=datetime.timezone.utc)
    else:
        ts = ts.astimezone(datetime.timezone.utc)
    return int(ts.strftime("%Y%m%d%H%M%S"))


def get_region_from_country_code(country_code):
    """Maps a country code to a global region using pycountry_convert."""
    if not country_code:
        return "Other"
    try:
        continent_code = country_alpha2_to_continent_code(country_code.strip().upper())
        continent_map = {
            "NA": "North America",
            "SA": "South America",
            "EU": "Europe",
            "AS": "Asia",
            "AF": "Africa",
            "OC": "Oceania"
        }
        return continent_map.get(continent_code, "Other")
    except Exception:
        return "Other"


def calculate_haversine_distance_km(lat1, lon1, lat2, lon2):
    """Calculates great-circle distance between two points in kilometers."""
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2 +
         math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) *
         math.sin(dlon / 2) ** 2)
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c


def _viewport_width_in_unit(bounds, unit_type):
    """Returns east-west viewport width in miles or km for the given bounds."""
    if not bounds:
        return None
    try:
        north = float(bounds['north'])
        south = float(bounds['south'])
        east = float(bounds['east'])
        west = float(bounds['west'])
        mid_lat = (north + south) / 2.0
        dlon_deg = east - west
        if dlon_deg <= 0:
            dlon_deg += 360.0
        earth_circ_km = 2.0 * math.pi * 6371.0 * max(0.05, math.cos(math.radians(mid_lat)))
        width_km = earth_circ_km * (dlon_deg / 360.0)
        if unit_type in ['miles', 'mi']:
            return width_km / 1.60934
        return width_km
    except Exception:
        return None


def get_marker_color(count):
    """Determines marker hex color based on record/user count tiers."""
    if count <= 999:
        return '#ADD8E6'
    elif count <= 9999:
        return '#87CEEB'
    elif count <= 99999:
        return '#1E90FF'
    elif count <= 249999:
        return '#4169E1'
    elif count <= 999999:
        return '#0000CD'
    else:
        return '#000080'


def get_marker_scale(count):
    """Determines marker symbol scale based on record/user count tiers."""
    if count <= 999:
        return 8
    elif count <= 9999:
        return 10
    elif count <= 99999:
        return 12
    elif count <= 249999:
        return 16
    elif count <= 999999:
        return 18
    else:
        return 20


def _sanitize_coords(lat, lon, state=''):
    """Validates and normalizes latitude/longitude floats, returning (lat, lon) or None."""
    if lat is None or lon is None:
        return None
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (ValueError, TypeError):
        return None

    if not (-90.0 <= lat_f <= 90.0):
        return None

    if 0.0 < lon_f <= 90.0:
        if (state or '').strip().upper() == 'CA':
            lon_f = -119.4179
        else:
            lon_f = -abs(lon_f)

    if not (-180.0 <= lon_f <= 180.0):
        return None

    return lat_f, lon_f


def _in_bounds(lat, lon, bounds):
    """Checks whether (lat, lon) falls inside a {'north','south','east','west'} dict."""
    if not bounds:
        return True
    north = bounds.get('north')
    south = bounds.get('south')
    east = bounds.get('east')
    west = bounds.get('west')

    if north is not None and lat > float(north):
        return False
    if south is not None and lat < float(south):
        return False

    if west is not None and east is not None:
        w, e = float(west), float(east)
        if w <= e:
            if not (w <= lon <= e):
                return False
        else:
            if not (lon >= w or lon <= e):
                return False
    return True


def _bbox_overlaps_point_radius(row, center_lat, center_lon, radius_km):
    """Checks if a postal summary row's center or bbox falls within radius_km of center."""
    plat = row.get('center_lat')
    plon = row.get('center_lon')
    if plat is None or plon is None:
        return False
    plat_f, plon_f = float(plat), float(plon)

    lat_pad = max(0.5, (radius_km / 111.0) + 0.25)
    cos_lat = max(0.1, math.cos(math.radians(center_lat)))
    lon_pad = max(0.5, (radius_km / (111.0 * cos_lat)) + 0.25)

    min_lat = row.get('min_lat')
    max_lat = row.get('max_lat')
    min_lon = row.get('min_lon')
    max_lon = row.get('max_lon')

    if min_lat is not None and max_lat is not None and min_lon is not None and max_lon is not None:
        if (float(max_lat) < center_lat - lat_pad or
                float(min_lat) > center_lat + lat_pad or
                float(max_lon) < center_lon - lon_pad or
                float(min_lon) > center_lon + lon_pad):
            return False

    return calculate_haversine_distance_km(center_lat, center_lon, plat_f, plon_f) <= (radius_km + 15.0)


def _users_for_postal_pairs(postal_pairs):
    """Fetches distinct user values from map_user_lookup for matching (country_code, postal_code) pairs."""
    users = set()
    lookup_table = app_tables.map_user_lookup
    for cc, pc in postal_pairs:
        filters = {'postal_code': pc}
        if cc:
            filters['country_code'] = cc
        try:
            for r in lookup_table.search(q.fetch_only('user'), **filters):
                u = r.get('user')
                if u:
                    users.add(u)
        except Exception:
            pass
    return users


def _zoom_tier_spec(zoom_level, focus_tier=None):
    """Determines clustering mode and grid cell size for the current zoom level."""
    z = None
    if zoom_level is not None:
        try:
            z = float(zoom_level)
        except (ValueError, TypeError):
            z = None

    if focus_tier == 'postal':
        return {'mode': 'postal', 'cell': None, 'tag': f'Z{z}:Postal'}

    if z is None or z <= 5:
        return {'mode': 'state', 'cell': None, 'tag': f'Z{z}:State'}
    elif z <= 7:
        return {'mode': 'grid', 'cell': 2.5, 'tag': f'Z{z}:SubRegion'}
    elif z <= 9:
        return {'mode': 'grid', 'cell': 0.8, 'tag': f'Z{z}:Metro'}
    elif z <= 11:
        return {'mode': 'grid', 'cell': 0.2, 'tag': f'Z{z}:CityBand'}
    else:
        if focus_tier == 'city':
            return {'mode': 'grid', 'cell': 0.05, 'tag': f'Z{z}:City'}
        return {'mode': 'postal', 'cell': None, 'tag': f'Z{z}:Postal'}


def _state_level_markers(bounds=None):
    """Returns one marker per state from map_state_summary."""
    fetch_cols = ('country_code', 'state', 'center_lat', 'center_lon', 'user_count')
    try:
        rows = list(app_tables.map_state_summary.search(q.fetch_only(*fetch_cols)))
    except Exception:
        rows = []

    markers = []
    for row in rows:
        lat = row.get('center_lat')
        lon = row.get('center_lon')
        count = row.get('user_count', 0)
        if lat is None or lon is None or count <= 0:
            continue

        lat_f, lon_f = float(lat), float(lon)
        if not _in_bounds(lat_f, lon_f, bounds):
            continue

        state_name = (row.get('state') or 'State').strip().upper()
        country_code = (row.get('country_code') or '').strip().upper()
        keys = {'state': state_name}
        if country_code:
            keys['country_code'] = country_code

        markers.append({
            'lat': lat_f,
            'lon': lon_f,
            'color': get_marker_color(count),
            'scale': get_marker_scale(count),
            'title': f"{state_name} ({count} users)",
            'user_count': count,
            'keys': keys
        })
    markers.sort(key=lambda m: m['user_count'], reverse=True)
    return markers[:MAX_RENDER_MARKERS]


def _city_grid_markers(bounds=None, cell_size=0.8, tag='Metro', focus_tier='city'):
    """Aggregates map_city_summary rows into spatial grid buckets."""
    effective_bounds = bounds or DEFAULT_ZOOM_BOUNDS
    fetch_cols = ('country_code', 'state', 'city', 'center_lat', 'center_lon', 'user_count')

    try:
        rows = list(app_tables.map_city_summary.search(q.fetch_only(*fetch_cols)))
    except Exception:
        rows = []

    grid_buckets = {}
    for row in rows:
        lat = row.get('center_lat')
        lon = row.get('center_lon')
        count = int(row.get('user_count') or 0)
        if lat is None or lon is None or count <= 0:
            continue

        state_val = (row.get('state') or '').strip().upper()
        coords = _sanitize_coords(lat, lon, state=state_val)
        if not coords:
            continue

        lat_f, lon_f = coords
        if not _in_bounds(lat_f, lon_f, effective_bounds):
            continue

        lat_idx = math.floor(lat_f / cell_size)
        lon_idx = math.floor(lon_f / cell_size)
        bucket_key = (lat_idx, lon_idx)

        if bucket_key not in grid_buckets:
            grid_buckets[bucket_key] = {
                'weighted_lat': 0.0,
                'weighted_lon': 0.0,
                'user_count': 0,
                'cities': set(),
                'states': set(),
                'country_codes': set(),
            }

        b = grid_buckets[bucket_key]
        b['weighted_lat'] += lat_f * count
        b['weighted_lon'] += lon_f * count
        b['user_count'] += count

        city_val = (row.get('city') or '').strip()
        cc_val = (row.get('country_code') or '').strip().upper()
        if city_val:
            b['cities'].add(city_val)
        if state_val:
            b['states'].add(state_val)
        if cc_val:
            b['country_codes'].add(cc_val)

    markers = []
    for b in grid_buckets.values():
        count = b['user_count']
        if count <= 0:
            continue

        center_lat = b['weighted_lat'] / count
        center_lon = b['weighted_lon'] / count

        if len(b['cities']) == 1:
            place_label = next(iter(b['cities'])).title()
        elif len(b['states']) == 1:
            place_label = f"{next(iter(b['states']))} ({len(b['cities'])} cities)"
        elif len(b['country_codes']) == 1:
            place_label = next(iter(b['country_codes']))
        else:
            place_label = "Region"

        cluster_keys = {}
        if len(b['country_codes']) == 1:
            cluster_keys['country_code'] = next(iter(b['country_codes']))
        if len(b['states']) == 1:
            cluster_keys['state'] = next(iter(b['states']))
        if len(b['cities']) == 1:
            cluster_keys['city'] = next(iter(b['cities']))

        is_user_list_level = bool(cluster_keys.get('city') or cluster_keys.get('postal_code'))
        dot_color = USER_LIST_CLUSTER_COLOR if is_user_list_level else get_marker_color(count)

        markers.append({
            'lat': center_lat,
            'lon': center_lon,
            'color': dot_color,
            'scale': get_marker_scale(count),
            'title': f"{place_label} ({count} users) [{tag}]",
            'user_count': count,
            'keys': cluster_keys
        })

    markers.sort(key=lambda m: m['user_count'], reverse=True)
    return markers[:MAX_RENDER_MARKERS]


def _postal_level_markers(bounds=None, tag='Postal'):
    """Returns postal-level cluster markers from map_postal_summary inside viewport bounds."""
    effective_bounds = bounds or DEFAULT_ZOOM_BOUNDS
    fetch_cols = ('country_code', 'postal_code', 'center_lat', 'center_lon', 'user_count')

    try:
        rows = list(app_tables.map_postal_summary.search(q.fetch_only(*fetch_cols)))
    except Exception:
        rows = []

    markers = []
    for row in rows:
        lat = row.get('center_lat')
        lon = row.get('center_lon')
        count = int(row.get('user_count') or 0)
        postal_code = (row.get('postal_code') or '').strip()
        if lat is None or lon is None or count <= 0 or not postal_code:
            continue

        lat_f, lon_f = float(lat), float(lon)
        if not _in_bounds(lat_f, lon_f, effective_bounds):
            continue

        country_code = (row.get('country_code') or '').strip().upper()
        keys = {'postal_code': postal_code}
        if country_code:
            keys['country_code'] = country_code

        markers.append({
            'lat': lat_f,
            'lon': lon_f,
            'color': USER_LIST_CLUSTER_COLOR,
            'scale': get_marker_scale(count),
            'title': f"Postal {postal_code.upper()} ({count} users) [{tag}]",
            'user_count': count,
            'keys': keys
        })

    markers.sort(key=lambda m: m['user_count'], reverse=True)
    return markers[:MAX_RENDER_MARKERS]


def _build_progressive_markers(bounds=None, zoom_level=None, focus_tier=None):
    """Builds progressive markers across zoom levels from pre-aggregated summary tables."""
    spec = _zoom_tier_spec(zoom_level, focus_tier=focus_tier)
    mode = spec['mode']
    cell_size = spec['cell']
    tag = spec['tag']

    if mode == 'state':
        return _state_level_markers(bounds=bounds)

    if mode == 'postal':
        return _postal_level_markers(bounds=bounds, tag=tag)

    return _city_grid_markers(
        bounds=bounds,
        cell_size=cell_size,
        tag=tag,
        focus_tier=focus_tier
    )


@anvil.server.callable
def get_clustered_map_markers(
    cluster_type='region',
    distance_value=None,
    distance_unit='miles',
    active_record_id=None,
    use_test_table=False,
    bounds=None,
    zoom_level=None
):
    cluster_type = (cluster_type or 'region').strip().lower()

    if cluster_type in ['city', 'postal code', 'postal']:
        focus = 'postal' if cluster_type in ['postal code', 'postal'] else 'city'
        return _build_progressive_markers(
            bounds=bounds,
            zoom_level=zoom_level,
            focus_tier=focus
        )

    if cluster_type in ['country', 'state', 'region']:
        if cluster_type == 'region':
            table = app_tables.map_region_summary
            fetch_cols = ('region', 'center_lat', 'center_lon', 'min_lat', 'max_lat', 'min_lon', 'max_lon', 'user_count')
            label_key = 'region'
        elif cluster_type == 'country':
            table = app_tables.map_country_summary
            fetch_cols = ('country_code', 'center_lat', 'center_lon', 'min_lat', 'max_lat', 'min_lon', 'max_lon', 'user_count')
            label_key = 'country_code'
        else:
            table = app_tables.map_state_summary
            fetch_cols = ('country_code', 'state', 'center_lat', 'center_lon', 'min_lat', 'max_lat', 'min_lon', 'max_lon', 'user_count')
            label_key = 'state'

        try:
            all_summary = list(table.search(q.fetch_only(*fetch_cols)))
        except Exception:
            all_summary = []

        markers = []
        for row in all_summary:
            lat = row.get('center_lat')
            lon = row.get('center_lon')
            count = row.get('user_count', 0)
            if lat is None or lon is None or count <= 0:
                continue

            lat_f, lon_f = float(lat), float(lon)
            if not _in_bounds(lat_f, lon_f, bounds):
                continue

            name = row.get(label_key) or 'Cluster'
            markers.append({
                'lat': lat_f,
                'lon': lon_f,
                'color': get_marker_color(count),
                'scale': get_marker_scale(count),
                'title': f"{str(name).title()} ({count} users)",
                'user_count': count,
                'keys': {
                    k: row[k] for k in fetch_cols
                    if k in row and k not in ['center_lat', 'center_lon', 'min_lat', 'max_lat', 'min_lon', 'max_lon', 'user_count']
                }
            })
        markers.sort(key=lambda m: m['user_count'], reverse=True)
        return markers[:MAX_RENDER_MARKERS]

    elif cluster_type in ['miles', 'kilometers', 'mi', 'km']:
        if distance_value is None or str(distance_value).strip() == '':
            return []
        try:
            radius = float(distance_value)
        except (TypeError, ValueError):
            return []
        if radius <= 0:
            return []

        win_width = _viewport_width_in_unit(bounds, cluster_type)
        if win_width is None or win_width > (2.0 * radius):
            return []

        radius_km = radius * 1.60934 if cluster_type in ['miles', 'mi'] else radius

        postal_cols = ('country_code', 'postal_code', 'center_lat', 'center_lon', 'min_lat', 'max_lat', 'min_lon', 'max_lon', 'user_count')
        try:
            postal_rows = list(app_tables.map_postal_summary.search(q.fetch_only(*postal_cols)))
        except Exception:
            postal_rows = []

        in_view_postals = []
        for prow in postal_rows:
            plat = prow.get('center_lat')
            plon = prow.get('center_lon')
            pcode = (prow.get('postal_code') or '').strip()
            pcount = int(prow.get('user_count') or 0)
            if plat is None or plon is None or not pcode or pcount <= 0:
                continue
            plat_f, plon_f = float(plat), float(plon)
            if _in_bounds(plat_f, plon_f, bounds):
                in_view_postals.append({
                    'country_code': (prow.get('country_code') or '').strip().upper(),
                    'postal_code': pcode,
                    'lat': plat_f,
                    'lon': plon_f,
                    'raw_row': prow,
                })

        clusters = []
        for p in in_view_postals:
            lat, lon = p['lat'], p['lon']
            added_to_cluster = False
            for cluster in clusters:
                if calculate_haversine_distance_km(cluster['lat'], cluster['lon'], lat, lon) <= radius_km:
                    cluster['postal_items'].append(p)
                    cluster['lats'].append(lat)
                    cluster['lons'].append(lon)
                    cluster['lat'] = (min(cluster['lats']) + max(cluster['lats'])) / 2.0
                    cluster['lon'] = (min(cluster['lons']) + max(cluster['lons'])) / 2.0
                    added_to_cluster = True
                    break
            if not added_to_cluster:
                clusters.append({
                    'lat': lat,
                    'lon': lon,
                    'lats': [lat],
                    'lons': [lon],
                    'postal_items': [p],
                })

        markers = []
        unit_label = 'miles' if cluster_type in ['miles', 'mi'] else 'km'
        for i, cluster in enumerate(clusters, 1):
            c_lat, c_lon = cluster['lat'], cluster['lon']
            matching_pairs = set()
            for prow in postal_rows:
                pcode = (prow.get('postal_code') or '').strip()
                if not pcode:
                    continue
                if _bbox_overlaps_point_radius(prow, c_lat, c_lon, radius_km):
                    matching_pairs.add(((prow.get('country_code') or '').strip().upper(), pcode))

            user_set = _users_for_postal_pairs(matching_pairs)
            user_list = _resolve_display_users(user_set)
            count = len(user_list)
            markers.append({
                'lat': c_lat,
                'lon': c_lon,
                'color': USER_LIST_CLUSTER_COLOR,
                'scale': get_marker_scale(count),
                'title': f"Cluster {i} ({count} users within {radius:g} {unit_label})",
                'users': user_list
            })

        markers.sort(key=lambda m: len(m['users']), reverse=True)
        return markers[:MAX_RENDER_MARKERS]

    else:
        return []


def _normalize_postal(val):
    return "".join(ch for ch in str(val or "").upper() if ch.isalnum())


@anvil.server.callable
def validate_manual_city_entry(
    country_code=None, state=None, city=None, postal_code=None, address_1=None
):
    """
    Validates that a manually entered city, address, and postal code represent
    a plausible matching location via Nominatim structured lookup and distance check.
    Returns {'valid': bool, 'reason': str}.
    """
    city_clean = (city or "").strip()
    cc_upper = (country_code or "").strip().upper()
    cc_lower = cc_upper.lower()
    st_upper = (state or "").strip().upper()
    pc_clean = (postal_code or "").strip()
    street_clean = (address_1 or "").strip()

    if not city_clean:
        return {"valid": False, "reason": "Manual city name is empty."}
    if not cc_upper:
        return {"valid": False, "reason": "Country is required."}

    _, resolved_state_name = _resolve_names_via_pycountry(
        country_code=cc_upper, state=st_upper
    )
    state_query_val = resolved_state_name or st_upper

    full_query = {"city": city_clean, "country": cc_lower}
    if street_clean:
        full_query["street"] = street_clean
    if state_query_val:
        full_query["state"] = state_query_val
    if pc_clean:
        full_query["postalcode"] = pc_clean

    try:
        full_loc = geolocator.geocode(full_query, addressdetails=True, timeout=10)
    except Exception as e:
        return {"valid": False, "reason": f"Location lookup error: {e}"}

    if full_loc and isinstance(full_loc.raw, dict):
        addr = full_loc.raw.get("address", {})
        osm_cc = str(addr.get("country_code") or "").strip().upper()
        osm_pc = _normalize_postal(addr.get("postcode"))
        entered_pc = _normalize_postal(pc_clean)
        osm_places = {
            str(addr.get(k) or "").strip().casefold()
            for k in (
                "city",
                "town",
                "village",
                "hamlet",
                "municipality",
                "suburb",
                "city_district",
            )
            if addr.get(k)
        }

        cc_matches = (not osm_cc) or (osm_cc == cc_upper)
        city_matches = city_clean.casefold() in osm_places
        pc_matches = (
            (not entered_pc)
            or (not osm_pc)
            or osm_pc.startswith(entered_pc)
            or entered_pc.startswith(osm_pc)
        )
        road_matches = (not street_clean) or bool(addr.get("road"))

        if cc_matches and city_matches and pc_matches and road_matches:
            return {"valid": True, "reason": "Full structured match confirmed."}

    time.sleep(1.1)
    city_query = {"city": city_clean, "country": cc_lower}
    if state_query_val:
        city_query["state"] = state_query_val
    try:
        city_loc = geolocator.geocode(city_query, addressdetails=True, timeout=10)
    except Exception:
        city_loc = None

    if city_loc is None:
        return {
            "valid": False,
            "reason": (
                f"City '{city_clean}' could not be found in "
                f"{state_query_val or cc_upper}."
            ),
        }

    if not pc_clean and not street_clean:
        return {"valid": True, "reason": "City verified in selected state/country."}

    time.sleep(1.1)
    anchor_query = {"country": cc_lower}
    if street_clean:
        anchor_query["street"] = street_clean
    if state_query_val:
        anchor_query["state"] = state_query_val
    if pc_clean:
        anchor_query["postalcode"] = pc_clean

    try:
        anchor_loc = geolocator.geocode(anchor_query, addressdetails=True, timeout=10)
    except Exception:
        anchor_loc = None

    if anchor_loc is None:
        return {
            "valid": False,
            "reason": "The entered address and postal code could not be matched.",
        }

    anchor_addr = (
        anchor_loc.raw.get("address", {})
        if isinstance(anchor_loc.raw, dict)
        else {}
    )
    anchor_pc = _normalize_postal(anchor_addr.get("postcode"))
    entered_pc = _normalize_postal(pc_clean)
    if (
        entered_pc
        and anchor_pc
        and not (anchor_pc.startswith(entered_pc) or entered_pc.startswith(anchor_pc))
    ):
        return {
            "valid": False,
            "reason": f"Postal code '{pc_clean}' did not match the geocoded address.",
        }

    dist_km = calculate_haversine_distance_km(
        anchor_loc.latitude,
        anchor_loc.longitude,
        city_loc.latitude,
        city_loc.longitude,
    )
    if dist_km > 50.0:
        return {
            "valid": False,
            "reason": (
                f"'{city_clean}' is {dist_km:.1f} km from the entered "
                "address/postal code."
            ),
        }

    return {
        "valid": True,
        "reason": f"City verified within {dist_km:.1f} km of address/postal anchor.",
    }


@anvil.server.callable
def check_existing_map_item(use_test_table=True):
    user_name = get_authenticated_user_name()
    if not user_name:
        return None

    table = get_target_table(use_test_table)
    table_name = _get_target_table_name(use_test_table)
    user_col = _get_target_user_column(use_test_table)
    user_hash = crypto_service.hash_user_id(user_name)

    matches = list(table.search(**{user_col: user_hash}))
    if not matches:
        matches = list(table.search(**{user_col: user_name}))
    if not matches:
        return None

    row = matches[0]
    decrypted = crypto_service.decrypt_row(
        table_name, row, user_or_id=user_hash, allow_plaintext_legacy=True
    )
    return {
        'id': decrypted['id'],
        'address_1': decrypted.get('address_1') or '',
        'city': decrypted.get('city') or '',
        'state': decrypted.get('state') or '',
        'postal_code': decrypted.get('postal_code') or '',
        'formatted_address': decrypted.get('formatted_address') or '',
    }


@anvil.server.callable
def save_map_item(item_id, item_data, use_test_table=True):
    auth_user = get_authenticated_user_row()
    if auth_user is None:
        raise anvil.server.PermissionDenied("You must be logged in to save a map item.")

    user_name = get_authenticated_user_name()
    if not user_name:
        raise ValueError("Authenticated user account is missing a valid user_name.")

    user_hash = crypto_service.hash_user_id(user_name)

    table = get_target_table(use_test_table)
    table_name = _get_target_table_name(use_test_table)
    user_col = _get_target_user_column(use_test_table)

    item_data = dict(item_data or {})
    is_manual_city = bool(item_data.pop('is_manual_city', False))
    item_data[user_col] = user_hash

    country = (item_data.get('country_code') or '').strip().upper()
    state = (item_data.get('state') or '').strip().upper()
    city = (item_data.get('city') or '').strip()
    postal_code = (item_data.get('postal_code') or '').strip()
    address_1 = item_data.get('address_1')
    address_2 = item_data.get('address_2')

    item_data['country_code'] = country
    item_data['state'] = state
    item_data['city'] = city
    item_data['postal_code'] = postal_code

    country_name, state_name = _resolve_names_via_pycountry(
        country_code=country,
        state=state,
    )
    item_data['country_name'] = country_name
    item_data['state_name'] = state_name

    region = item_data.get('region') or get_region_from_country_code(country)
    item_data['region'] = region

    query_parts = [address_1, address_2, city, state, country, postal_code]
    query_string = ", ".join([str(p) for p in query_parts if p])

    lat = item_data.get('latitude')
    lon = item_data.get('longitude')
    formatted_address = item_data.get('formatted_address', '')

    try:
        if query_string.strip() and (lat is None or lon is None):
            location = geolocator.geocode(query_string)
            if location:
                lat = location.latitude
                lon = location.longitude
                formatted_address = location.address
                item_data['latitude'] = lat
                item_data['longitude'] = lon
                item_data['formatted_address'] = formatted_address
    except Exception:
        pass

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    item_data['created_time'] = now_utc
    if 'date_time' not in item_data or not item_data['date_time']:
        item_data['date_time'] = now_utc

    existing_row = None
    if item_id is not None and str(item_id).strip() != '':
        try:
            numeric_id = int(item_id)
            candidates = list(table.search(id=numeric_id))
            if candidates:
                candidate = candidates[0]
                cand_user = (candidate[user_col] or '').strip()
                if cand_user not in (user_hash, user_name):
                    raise anvil.server.PermissionDenied("You can only replace your own map record.")
                existing_row = candidate
        except (ValueError, TypeError):
            existing_row = None

    if existing_row is not None:
        generated_id = int(existing_row['id'])
        item_data['id'] = generated_id
        prepared_item = crypto_service.prepare_row_for_save(
            table_name, item_data, user_or_id=user_hash
        )
        existing_row.update(**prepared_item)
    else:
        generated_id = generate_coded_datetime_id(now_utc)
        while list(table.search(id=generated_id)):
            generated_id += 1
        item_data['id'] = generated_id
        prepared_item = crypto_service.prepare_row_for_save(
            table_name, item_data, user_or_id=user_hash
        )
        table.add_row(**prepared_item)

    # ManualCity is an append-only shared city log; never overwritten or deleted
    # when a user changes their MapItems_Test address.
    if is_manual_city and city:
        already_listed = any(
            (r.get('city') or '').strip().casefold() == city.casefold()
            for r in app_tables.manualcity.search(country_code=country, state=state)
        )
        if not already_listed:
            manual_id = generate_coded_datetime_id(now_utc)
            while list(app_tables.manualcity.search(id=manual_id)):
                manual_id += 1

            manual_row = {
                'id': manual_id,
                'user': user_hash,
                'date_time': now_utc,
                'country_code': country,
                'state': state,
                'city': city,
                'latitude': float(lat) if lat is not None else None,
                'longitude': float(lon) if lon is not None else None,
                'mapitems_id': generated_id,
            }
            app_tables.manualcity.add_row(
                **crypto_service.prepare_row_for_save("manualcity", manual_row, user_or_id=user_hash)
            )

    if lat is not None and lon is not None:
        try:
            lat_f, lon_f = float(lat), float(lon)
            summary_targets = [
                (app_tables.map_region_summary, {'region': region}),
                (app_tables.map_country_summary, {'country_code': country}),
                (app_tables.map_state_summary, {'country_code': country, 'state': state}),
                (app_tables.map_city_summary, {'country_code': country, 'state': state, 'city': city}),
                (app_tables.map_postal_summary, {'country_code': country, 'postal_code': postal_code}),
            ]
            for s_table, s_query in summary_targets:
                if existing_row is None or (
                    all(v is not None and str(v).strip() != "" for v in s_query.values())
                    and not list(s_table.search(**s_query))
                ):
                    update_summary_tier(s_table, s_query, lat_f, lon_f)
        except Exception:
            pass

    lookup_table = app_tables.map_user_lookup

    # Remove any stale lookup rows for this user (hashed or legacy unhashed)
    for stale_user_val in (user_hash, user_name):
        for stale_row in list(lookup_table.search(user=stale_user_val)):
            if stale_row['id'] != generated_id:
                stale_row.delete()

    lookup_data = crypto_service.prepare_row_for_save(
        "map_user_lookup",
        {
            'id': generated_id,
            'user': user_hash,
            'region': region,
            'country_code': country,
            'state': state,
            'city': city,
            'postal_code': postal_code
        },
        user_or_id=user_hash,
    )

    existing_lookups = list(lookup_table.search(id=generated_id))
    if existing_lookups:
        existing_lookups[0].update(**lookup_data)
        for dup in existing_lookups[1:]:
            dup.delete()
    else:
        lookup_table.add_row(**lookup_data)

    return generated_id


def update_summary_tier(summary_table, query_dict, lat, lon):
    if not query_dict or any(
        v is None or str(v).strip() == "" for v in query_dict.values()
    ):
        return

    coords = _sanitize_coords(lat, lon, state=query_dict.get("state", ""))
    if not coords:
        return
    lat_f, lon_f = coords

    summary_row = summary_table.get(**query_dict)
    if summary_row is None:
        summary_table.add_row(
            **query_dict,
            center_lat=lat_f,
            center_lon=lon_f,
            min_lat=lat_f,
            max_lat=lat_f,
            min_lon=lon_f,
            max_lon=lon_f,
            user_count=1,
        )
        return

    cur_min_lat = summary_row["min_lat"]
    cur_max_lat = summary_row["max_lat"]
    cur_min_lon = summary_row["min_lon"]
    cur_max_lon = summary_row["max_lon"]
    cur_count = summary_row["user_count"]

    if (
        cur_min_lat is None
        or cur_max_lat is None
        or cur_min_lon is None
        or cur_max_lon is None
    ):
        min_lat = max_lat = lat_f
        min_lon = max_lon = lon_f
    else:
        min_lat = min(float(cur_min_lat), lat_f)
        max_lat = max(float(cur_max_lat), lat_f)
        min_lon = min(float(cur_min_lon), lon_f)
        max_lon = max(float(cur_max_lon), lon_f)

    new_count = (int(cur_count) + 1) if cur_count is not None else 1

    summary_row.update(
        center_lat=(min_lat + max_lat) / 2.0,
        center_lon=(min_lon + max_lon) / 2.0,
        min_lat=min_lat,
        max_lat=max_lat,
        min_lon=min_lon,
        max_lon=max_lon,
        user_count=new_count,
    )


@anvil.server.callable
def get_country_list():
    region_order = ["North America", "South America", "Europe", "Asia", "Africa", "Oceania", "Other"]
    continent_code_mapping = {
        "NA": "North America", "SA": "South America", "EU": "Europe",
        "AS": "Asia", "AF": "Africa", "OC": "Oceania"
    }
    country_list = [("<Select Country>", None)]
    try:
        countries = list(pycountry.countries)
        if countries:
            grouped_countries = {region: [] for region in region_order}
            for c in countries:
                region_name = "Other"
                try:
                    continent_code = country_alpha2_to_continent_code(c.alpha_2)
                    region_name = continent_code_mapping.get(continent_code, "Other")
                except Exception:
                    region_name = "Other"
                grouped_countries[region_name].append((c.name, c.alpha_2))

            for region in region_order:
                sorted_region_countries = sorted(grouped_countries[region], key=lambda x: x[0])
                for name, code in sorted_region_countries:
                    country_list.append((f"[{region}] {name}", code))
    except Exception:
        pass
    return country_list


@anvil.server.callable
def get_states_for_country(country_code):
    state_list = [("<Select State>", None)]
    if not country_code:
        return state_list
    try:
        states = State.get_states_of_country(country_code)
        if states:
            sorted_states = sorted([(s.name, s.iso_code) for s in states], key=lambda x: x[0])
            for state_name, state_code in sorted_states:
                state_list.append((state_name, state_code))
    except Exception:
        pass
    return state_list


def _escape_like(val):
    return val.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@anvil.server.callable
def get_cities_for_state(country_code, state_code):
    city_list = [
        ("<Select City>", None),
        ("If you can't find your city on this list, you can enter it manually at the end of the list.", None),
    ]
    if not country_code or not state_code:
        return city_list

    cc_clean = str(country_code).strip().upper()
    sc_clean = str(state_code).strip().upper()

    merged_cities = {}
    try:
        cities = City.get_cities_of_state(country_code, state_code)
        if cities:
            for c in cities:
                c_name = (getattr(c, "name", "") or "").strip()
                if c_name:
                    merged_cities.setdefault(c_name.casefold(), c_name)
    except Exception:
        pass

    try:
        manual_rows = app_tables.manualcity.search(
            q.fetch_only("city", "country_code", "state"),
            country_code=q.ilike(_escape_like(cc_clean)),
            state=q.ilike(_escape_like(sc_clean)),
        )
        for row in manual_rows:
            decrypted = crypto_service.decrypt_row(
                "manualcity", row, allow_plaintext_legacy=True
            )
            m_name = (decrypted.get("city") or "").strip()
            if m_name:
                merged_cities.setdefault(m_name.casefold(), m_name)
    except Exception:
        pass

    for c_name in sorted(merged_cities.values(), key=lambda x: x.casefold()):
        city_list.append((c_name, c_name))

    city_list.append(("Enter City Manually", "MANUAL_ENTRY"))
    return city_list


@anvil.server.callable
def geocode_address(address_query):
    parts = [
        address_query.get('address_1'), address_query.get('address_2'),
        address_query.get('city'), address_query.get('state'),
        address_query.get('country'), address_query.get('postal_code')
    ]
    query_string = ", ".join([str(p) for p in parts if p])
    try:
        if query_string.strip():
            location = geolocator.geocode(query_string)
            if location:
                return {
                    'latitude': location.latitude,
                    'longitude': location.longitude,
                    'formatted_address': location.address
                }
    except Exception:
        pass
    return {'latitude': None, 'longitude': None, 'formatted_address': ''}


@anvil.server.callable
def get_users_for_cluster(cluster_keys, page=1, page_size=100, use_test_table=False):
    """
    Restricted to City and Postal Code level clusters only.
    Macro levels (country, state, region) return a guidance notice instead of querying massive row sets.
    """
    if not cluster_keys.get('city') and not cluster_keys.get('postal_code'):
        return {
            'users': [],
            'total_count': 0,
            'page': 1,
            'total_pages': 1,
            'restricted': True
        }

    lookup_table = app_tables.map_user_lookup

    query_filters = {}
    for k, v in cluster_keys.items():
        if k in ['country_code', 'state', 'city', 'postal_code'] and v:
            query_filters[k] = v

    matching_rows = lookup_table.search(q.fetch_only('user'), **query_filters)
    raw_users = {row['user'] for row in matching_rows if row.get('user')}
    unique_users = _resolve_display_users(raw_users)
    total_count = len(unique_users)

    if not unique_users:
        return {
            'users': ['Unknown User'],
            'total_count': 0,
            'page': 1,
            'total_pages': 1,
            'restricted': False
        }

    total_pages = max(1, math.ceil(total_count / page_size))
    page = max(1, min(page, total_pages))

    start_idx = (page - 1) * page_size
    end_idx = start_idx + page_size

    paginated_users = unique_users[start_idx:end_idx]

    return {
        'users': paginated_users,
        'total_count': total_count,
        'page': page,
        'total_pages': total_pages,
        'restricted': False
    }


def _resolve_names_via_pycountry(
    country_code=None, state=None, country_name=None, state_name=None
):
    resolved_country = str(country_name).strip() if country_name else ""
    resolved_state = str(state_name).strip() if state_name else ""

    code_clean = str(country_code).strip().upper() if country_code else ""
    state_clean = str(state).strip().upper() if state else ""

    if resolved_country.upper() == code_clean:
        resolved_country = ""
    if resolved_state.upper() == state_clean:
        resolved_state = ""

    if not resolved_country and code_clean:
        c_obj = None
        if len(code_clean) == 2 and code_clean.isalpha():
            c_obj = pycountry.countries.get(alpha_2=code_clean)
        elif len(code_clean) == 3 and code_clean.isalpha():
            c_obj = pycountry.countries.get(alpha_3=code_clean)
        if c_obj and getattr(c_obj, "name", None):
            resolved_country = c_obj.name

    if not resolved_country and code_clean:
        try:
            c_csc = Country.get_country_by_code(code_clean)
            if c_csc and getattr(c_csc, "name", None):
                resolved_country = c_csc.name.strip()
        except Exception:
            pass

    if not resolved_state and state_clean:
        sub_code = (
            state_clean
            if "-" in state_clean
            else (f"{code_clean}-{state_clean}" if code_clean else state_clean)
        )
        sub_obj = pycountry.subdivisions.get(code=sub_code)
        if sub_obj and getattr(sub_obj, "name", None):
            resolved_state = sub_obj.name

    if not resolved_state and state_clean and code_clean:
        try:
            for s in State.get_states_of_country(code_clean) or []:
                if (getattr(s, "iso_code", "") or "").strip().upper() == state_clean:
                    resolved_state = (getattr(s, "name", "") or "").strip()
                    break
        except Exception:
            pass

    return (resolved_country or None), (resolved_state or None)


@anvil.server.background_task
def randomize_mapitem_dates_task():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    max_seconds = 120 * 24 * 60 * 60
    updated_count = 0

    for row in app_tables.mapitems_test.search(q.fetch_only()):
        offset_seconds = random.uniform(0, max_seconds)
        random_dt = now_utc - datetime.timedelta(seconds=offset_seconds)
        row.update(date_time=random_dt)
        updated_count += 1
        if updated_count % 100 == 0:
            print(f"Updated {updated_count} rows in MapItems_test...")

    print(
        f"Finished updating {updated_count} total rows in MapItems_test. "
        "Triggering rebuild_scorecard_rollups..."
    )
    anvil.server.task_state['updated_count'] = updated_count

    if callable(rebuild_scorecard_rollups):
        rebuild_scorecard_rollups()
        print("rebuild_scorecard_rollups complete.")
    else:
        task = anvil.server.launch_background_task('rebuild_scorecard_rollups')
        print(
            f"Launched rebuild_scorecard_rollups background task "
            f"(Task ID: {task.get_id()})."
        )


@anvil.server.callable
@require_admin_or_password
def start_randomize_mapitem_dates():
    task = anvil.server.launch_background_task('randomize_mapitem_dates_task')
    return f"Started date randomization & scorecard rollup task (Task ID: {task.get_id()})."


def _compute_zoom_from_bbox(min_lat, max_lat, min_lon, max_lon, default_zoom=6):
    try:
        mid_lat = (float(min_lat) + float(max_lat)) / 2.0
        lat_span = abs(float(max_lat) - float(min_lat))
        lon_span = abs(float(max_lon) - float(min_lon)) * max(0.1, math.cos(math.radians(mid_lat)))
        span = max(lat_span, lon_span, 0.04)
        zoom = int(math.floor(math.log2(700.0 / span)))
        return max(3, min(14, zoom))
    except Exception:
        return default_zoom


@anvil.server.callable
def search_map_location_markers(country_code, state, city=None):
    """
    Returns center, zoom, and blue dot markers for Search_Button:
    - If city is None/blank (State focus): all cities in that state from map_city_summary.
    - If city is provided (City focus): all postal codes for that city from map_user_lookup + map_postal_summary.
    """
    cc = (country_code or '').strip().upper()
    st = (state or '').strip().upper()
    ct = (city or '').strip()

    if not cc or not st:
        raise ValueError("Country and State are required.")

    markers = []
    lats, lons = [], []
    min_lats, max_lats, min_lons, max_lons = [], [], [], []

    if not ct:
        # ---- STATE FOCUS: blue dots for all cities in this state ----
        city_rows = list(
            app_tables.map_city_summary.search(
                q.fetch_only('country_code', 'state', 'city', 'center_lat', 'center_lon',
                             'min_lat', 'max_lat', 'min_lon', 'max_lon', 'user_count'),
                country_code=cc,
                state=st,
            )
        )
        for row in city_rows:
            count = int(row.get('user_count') or 0)
            coords = _sanitize_coords(row.get('center_lat'), row.get('center_lon'), state=st)
            city_name = (row.get('city') or '').strip()
            if not coords or count <= 0 or not city_name:
                continue

            lat_f, lon_f = coords
            lats.append(lat_f)
            lons.append(lon_f)
            min_lats.append(float(row['min_lat']) if row.get('min_lat') is not None else lat_f)
            max_lats.append(float(row['max_lat']) if row.get('max_lat') is not None else lat_f)
            min_lons.append(float(row['min_lon']) if row.get('min_lon') is not None else lon_f)
            max_lons.append(float(row['max_lon']) if row.get('max_lon') is not None else lon_f)

            markers.append({
                'lat': lat_f,
                'lon': lon_f,
                'color': get_marker_color(count),
                'scale': get_marker_scale(count),
                'title': f"{city_name.title()} ({count} users)",
                'user_count': count,
                'keys': {
                    'country_code': cc,
                    'state': st,
                    'city': city_name,
                },
            })

        markers.sort(key=lambda m: m['user_count'], reverse=True)
        markers = markers[:MAX_RENDER_MARKERS]

        state_row = None
        state_rows = list(app_tables.map_state_summary.search(country_code=cc, state=st))
        if state_rows:
            state_row = state_rows[0]

        if state_row and state_row.get('center_lat') is not None and state_row.get('center_lon') is not None:
            center_lat = float(state_row['center_lat'])
            center_lon = float(state_row['center_lon'])
            zoom = _compute_zoom_from_bbox(
                state_row.get('min_lat') or center_lat,
                state_row.get('max_lat') or center_lat,
                state_row.get('min_lon') or center_lon,
                state_row.get('max_lon') or center_lon,
                default_zoom=6,
            )
        elif lats:
            min_la, max_la = min(min_lats), max(max_lats)
            min_lo, max_lo = min(min_lons), max(max_lons)
            center_lat = (min_la + max_la) / 2.0
            center_lon = (min_lo + max_lo) / 2.0
            zoom = _compute_zoom_from_bbox(min_la, max_la, min_lo, max_lo, default_zoom=6)
        else:
            center_lat, center_lon, zoom = 39.5, -98.35, 6
            try:
                _, st_name = _resolve_names_via_pycountry(country_code=cc, state=st)
                loc = geolocator.geocode({"state": st_name or st, "country": cc.lower()}, timeout=10)
                if loc:
                    center_lat, center_lon = float(loc.latitude), float(loc.longitude)
            except Exception:
                pass

        return {
            'focus': 'state',
            'center': {'lat': center_lat, 'lon': center_lon},
            'zoom': zoom,
            'markers': markers,
        }

    # ---- CITY FOCUS: blue dots for all postal codes in this city ----
    city_pattern = _escape_like(ct)
    lookup_rows = list(
        app_tables.map_user_lookup.search(
            q.fetch_only('postal_code', 'user'),
            country_code=cc,
            state=st,
            city=q.ilike(city_pattern),
        )
    )

    postal_users = {}
    for r in lookup_rows:
        pc = (r.get('postal_code') or '').strip()
        if pc:
            postal_users.setdefault(pc, set())
            if r.get('user'):
                postal_users[pc].add(r['user'])

    for pc, u_set in postal_users.items():
        p_rows = list(app_tables.map_postal_summary.search(country_code=cc, postal_code=pc))
        p_row = p_rows[0] if p_rows else None

        lat_f = lon_f = None
        if p_row and p_row.get('center_lat') is not None and p_row.get('center_lon') is not None:
            coords = _sanitize_coords(p_row['center_lat'], p_row['center_lon'], state=st)
            if coords:
                lat_f, lon_f = coords

        if lat_f is None or lon_f is None:
            # Fallback to mapitems_test if postal summary row is missing
            item_rows = list(
                app_tables.mapitems_test.search(
                    q.fetch_only('latitude', 'longitude'),
                    country_code=cc,
                    state=st,
                    postal_code=pc,
                )
            )
            valid_pts = [
                _sanitize_coords(ir.get('latitude'), ir.get('longitude'), state=st)
                for ir in item_rows
            ]
            valid_pts = [pt for pt in valid_pts if pt is not None]
            if valid_pts:
                lat_f = sum(p[0] for p in valid_pts) / len(valid_pts)
                lon_f = sum(p[1] for p in valid_pts) / len(valid_pts)

        if lat_f is None or lon_f is None:
            continue

        count = int(p_row.get('user_count') or 0) if p_row else len(u_set)
        count = max(count, len(u_set), 1)

        lats.append(lat_f)
        lons.append(lon_f)
        min_lats.append(float(p_row['min_lat']) if (p_row and p_row.get('min_lat') is not None) else lat_f)
        max_lats.append(float(p_row['max_lat']) if (p_row and p_row.get('max_lat') is not None) else lat_f)
        min_lons.append(float(p_row['min_lon']) if (p_row and p_row.get('min_lon') is not None) else lon_f)
        max_lons.append(float(p_row['max_lon']) if (p_row and p_row.get('max_lon') is not None) else lon_f)

        markers.append({
            'lat': lat_f,
            'lon': lon_f,
            'color': get_marker_color(count),
            'scale': get_marker_scale(count),
            'title': f"Postal {pc.upper()} ({count} users)",
            'user_count': count,
            'keys': {
                'country_code': cc,
                'postal_code': pc,
            },
        })

    markers.sort(key=lambda m: m['user_count'], reverse=True)
    markers = markers[:MAX_RENDER_MARKERS]

    if lats:
        min_la, max_la = min(min_lats), max(max_lats)
        min_lo, max_lo = min(min_lons), max(max_lons)
        center_lat = (min_la + max_la) / 2.0
        center_lon = (min_lo + max_lo) / 2.0
        zoom = _compute_zoom_from_bbox(min_la, max_la, min_lo, max_lo, default_zoom=11)
    else:
        city_rows = list(
            app_tables.map_city_summary.search(
                country_code=cc, state=st, city=q.ilike(city_pattern)
            )
        )
        if city_rows and city_rows[0].get('center_lat') is not None:
            center_lat = float(city_rows[0]['center_lat'])
            center_lon = float(city_rows[0]['center_lon'])
            zoom = 11
        else:
            center_lat, center_lon, zoom = 39.5, -98.35, 11
            try:
                loc = geolocator.geocode({"city": ct, "state": st, "country": cc.lower()}, timeout=10)
                if loc:
                    center_lat, center_lon = float(loc.latitude), float(loc.longitude)
            except Exception:
                pass

    return {
        'focus': 'city',
        'center': {'lat': center_lat, 'lon': center_lon},
        'zoom': zoom,
        'markers': markers,
    }
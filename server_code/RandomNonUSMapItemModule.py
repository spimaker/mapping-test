from datetime import datetime, timedelta, timezone
import itertools
import math
import random
import re
import time
import requests
import anvil.server
import anvil.tables as tables
from anvil.tables import app_tables, query as q
import pycountry
from pycountry_convert import country_alpha2_to_continent_code
from country_state_city import Country, State

from .MapUserModule import require_admin_or_password
from . import crypto_service


CRON_TASK_NAME = "non_us_random_mapitem_cron_task"
BATCH_TASK_NAME = "run_non_us_random_batch_task"
CRON_ENABLED_KEY = "non_us_random_cron_enabled"
CRON_LOCK_KEY = "non_us_random_cron_lock"
LOCK_LEASE_MINUTES = 4

OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]
_ENDPOINT_CYCLE = itertools.cycle(OVERPASS_ENDPOINTS)
_ENDPOINT_COOLDOWN_UNTIL = {}
_LAST_OVERPASS_CALL_BY_URL = {}
OVERPASS_MIN_INTERVAL_SEC = 4.0

_PHOTON_COOLDOWN_UNTIL = 0.0
_LAST_PHOTON_CALL_AT = 0.0

# In-memory cache (preserved when server_persist=true)
_POSTAL_POOL_CACHE = {
    "loaded_at": 0.0,
    "by_country": {},
    "countries": [],
}
POSTAL_CACHE_TTL_SECONDS = 1800


# ==============================================================================
# CRON CONTROL (ENABLE / INTERRUPT / LOCK)
# ==============================================================================

def _normalize_dt(dt_val):
    if dt_val is None:
        return None
    if getattr(dt_val, "tzinfo", None):
        return dt_val.astimezone(timezone.utc)
    return dt_val.replace(tzinfo=timezone.utc)


def is_non_us_cron_enabled():
    """Returns True unless explicitly paused/stopped in scorecard_status."""
    row = app_tables.scorecard_status.get(key=CRON_ENABLED_KEY)
    if row is None:
        return True
    return bool(row["is_running"])


def _set_non_us_cron_enabled(enabled: bool):
    now_dt = datetime.now(timezone.utc)
    row = app_tables.scorecard_status.get(key=CRON_ENABLED_KEY)
    if row is None:
        app_tables.scorecard_status.add_row(
            key=CRON_ENABLED_KEY,
            is_running=bool(enabled),
            expires_at=None,
            last_completed_at=now_dt,
            time_run_seconds=0,
        )
    else:
        row.update(is_running=bool(enabled), last_completed_at=now_dt)


@anvil.tables.in_transaction
def _try_acquire_cron_lock():
    now_dt = datetime.now(timezone.utc)
    row = app_tables.scorecard_status.get(key=CRON_LOCK_KEY)
    if row is None:
        app_tables.scorecard_status.add_row(
            key=CRON_LOCK_KEY,
            is_running=True,
            expires_at=now_dt + timedelta(minutes=LOCK_LEASE_MINUTES),
            last_completed_at=None,
            time_run_seconds=None,
        )
        return True

    expires_at = _normalize_dt(row["expires_at"])
    if row["is_running"] and expires_at is not None and expires_at > now_dt:
        return False

    row.update(
        is_running=True,
        expires_at=now_dt + timedelta(minutes=LOCK_LEASE_MINUTES),
    )
    return True


@anvil.tables.in_transaction
def _release_cron_lock(completed_at=None, elapsed_sec=None):
    row = app_tables.scorecard_status.get(key=CRON_LOCK_KEY)
    updates = {"is_running": False, "expires_at": None}
    if elapsed_sec is not None:
        updates["time_run_seconds"] = elapsed_sec
    if completed_at is not None:
        updates["last_completed_at"] = completed_at

    if row is not None:
        row.update(**updates)
    else:
        app_tables.scorecard_status.add_row(
            key=CRON_LOCK_KEY,
            is_running=False,
            expires_at=None,
            last_completed_at=completed_at,
            time_run_seconds=elapsed_sec,
        )


def _kill_running_tasks(task_names):
    """Kills any active Anvil background tasks matching task_names."""
    killed = 0
    try:
        tasks = anvil.server.list_background_tasks(all_environments=True)
    except TypeError:
        tasks = anvil.server.list_background_tasks()

    for t in tasks:
        try:
            if t.get_task_name() in task_names and t.is_running():
                t.kill()
                killed += 1
        except Exception as e:
            print(f"Error killing task: {e}")
    return killed


# ==============================================================================
# GEO / NAME HELPERS
# ==============================================================================

def _get_region(country_code):
    cc = (country_code or "").strip().upper()
    if not cc:
        return "Other"
    try:
        cont = country_alpha2_to_continent_code(cc)
        return {
            "NA": "North America",
            "SA": "South America",
            "EU": "Europe",
            "AS": "Asia",
            "AF": "Africa",
            "OC": "Oceania",
        }.get(cont, "Other")
    except Exception:
        return "Other"


def _resolve_country_and_state_names(country_code, state_code, fallback_state_name=None):
    cc = (country_code or "").strip().upper()
    st = (state_code or "").strip().upper()
    c_name = ""
    s_name = (fallback_state_name or "").strip()

    if cc:
        c_obj = pycountry.countries.get(alpha_2=cc)
        if c_obj and getattr(c_obj, "name", None):
            c_name = c_obj.name
        if not c_name:
            try:
                c_csc = Country.get_country_by_code(cc)
                if c_csc and getattr(c_csc, "name", None):
                    c_name = c_csc.name.strip()
            except Exception:
                pass

    if not s_name and st and st != cc:
        sub_code = st if "-" in st else (f"{cc}-{st}" if cc else st)
        sub_obj = pycountry.subdivisions.get(code=sub_code)
        if sub_obj and getattr(sub_obj, "name", None):
            s_name = sub_obj.name
        if not s_name and cc:
            try:
                for s in State.get_states_of_country(cc) or []:
                    if (getattr(s, "iso_code", "") or "").strip().upper() == st:
                        s_name = (getattr(s, "name", "") or "").strip()
                        break
            except Exception:
                pass

    return (c_name or cc), (s_name or st)


def _generate_unique_mapitem_id(now_utc):
    candidate = int(now_utc.strftime("%Y%m%d%H%M%S"))
    while app_tables.mapitems_test.get(id=candidate) is not None:
        candidate += 1
    return candidate


def _random_date_last_120_days(now_utc):
    max_seconds = 120 * 24 * 3600
    return now_utc - timedelta(seconds=random.randint(0, max_seconds))


def _build_formatted_address(raw_user, address_1, city, state, postal_code, country_name):
    state_zip = " ".join(p for p in (state, postal_code) if p).strip()
    if city and state_zip:
        city_line = f"{city}, {state_zip}"
    else:
        city_line = city or state_zip
    return "/".join(seg for seg in (raw_user, address_1, city_line, country_name) if seg)


# ==============================================================================
# NON-US POSTAL CODE SELECTION
# ==============================================================================

def _row_to_postal_entry(row, source="geonames"):
    if source == "geonames":
        cc = (row["Country_code"] or "").strip().upper()
        pc = (row["Postal_code"] or "").strip()
        if not cc or cc == "US" or not pc:
            return None
        try:
            lat = float(row["Latitude"]) if row["Latitude"] is not None else None
            lon = float(row["Longitude"]) if row["Longitude"] is not None else None
        except (TypeError, ValueError):
            lat, lon = None, None
        return {
            "country_code": cc,
            "postal_code": pc,
            "state_code": (row["State_code"] or "").strip().upper(),
            "state_name": (row["State_name"] or "").strip(),
            "place": (row["Place"] or row["Community_name"] or "").strip(),
            "lat": lat,
            "lon": lon,
        }

    cc = (row["Country_Code"] or "").strip().upper()
    pc = (row["Postal_Code"] or "").strip()
    if not cc or cc == "US" or not pc:
        return None
    try:
        lat = float(row["center_lat"]) if row["center_lat"] is not None else None
        lon = float(row["center_lon"]) if row["center_lon"] is not None else None
    except (TypeError, ValueError):
        lat, lon = None, None
    return {
        "country_code": cc,
        "postal_code": pc,
        "state_code": (row["State_Code"] or "").strip().upper(),
        "state_name": "",
        "place": (row["City_code"] or "").strip(),
        "lat": lat,
        "lon": lon,
    }


def _load_non_us_postal_pool(force_refresh=False):
    now_mono = time.monotonic()
    if (
        not force_refresh
        and _POSTAL_POOL_CACHE["countries"]
        and (now_mono - _POSTAL_POOL_CACHE["loaded_at"]) < POSTAL_CACHE_TTL_SECONDS
    ):
        return _POSTAL_POOL_CACHE["countries"], _POSTAL_POOL_CACHE["by_country"]

    by_country = {}

    geo_iter = app_tables.data_geonames_postal.search(
        q.fetch_only(
            "Country_code", "Postal_code", "Place",
            "State_name", "State_code", "Community_name",
            "Latitude", "Longitude",
        ),
        Country_code=q.not_("US"),
    )

    total_geo = len(geo_iter)
    if 0 < total_geo <= 60000:
        for r in geo_iter:
            entry = _row_to_postal_entry(r, source="geonames")
            if entry and entry["lat"] is not None and entry["lon"] is not None:
                by_country.setdefault(entry["country_code"], []).append(entry)
    elif total_geo > 60000:
        for c_obj in pycountry.countries:
            cc = c_obj.alpha_2.upper()
            if cc == "US":
                continue
            if app_tables.data_geonames_postal.get(Country_code=cc) is not None:
                by_country[cc] = None

    if not by_country:
        hub_iter = app_tables.datahub_postal_codes.search(
            q.fetch_only("Country_Code", "State_Code", "Postal_Code", "City_code", "center_lat", "center_lon"),
            Country_Code=q.not_("US"),
        )
        for r in hub_iter:
            entry = _row_to_postal_entry(r, source="datahub")
            if entry and entry["lat"] is not None and entry["lon"] is not None:
                by_country.setdefault(entry["country_code"], []).append(entry)

    countries = sorted(by_country.keys())
    _POSTAL_POOL_CACHE["loaded_at"] = now_mono
    _POSTAL_POOL_CACHE["by_country"] = by_country
    _POSTAL_POOL_CACHE["countries"] = countries
    return countries, by_country


def _pick_random_non_us_postal():
    countries, by_country = _load_non_us_postal_pool()
    if not countries:
        raise RuntimeError(
            "No non-US postal codes with coordinates found in Data_Geonames_Postal or Datahub_postal_codes."
        )

    cc = random.choice(countries)
    bucket = by_country.get(cc)
    if bucket is None:
        rows = app_tables.data_geonames_postal.search(
            q.fetch_only(
                "Country_code", "Postal_code", "Place",
                "State_name", "State_code", "Community_name",
                "Latitude", "Longitude",
            ),
            Country_code=cc,
        )
        bucket = []
        for r in rows:
            entry = _row_to_postal_entry(r, source="geonames")
            if entry and entry["lat"] is not None and entry["lon"] is not None:
                bucket.append(entry)
        by_country[cc] = bucket

    if not bucket:
        return None
    return random.choice(bucket)


# ==============================================================================
# ADDRESS FETCHING (PHOTON + OVERPASS WITH PER-MIRROR WAIT & COOLDOWNS)
# ==============================================================================

def _haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def _fetch_photon_addresses(postal_entry, max_distance_km=50.0):
    """Queries Photon (/structured then /reverse) for house-level OSM addresses."""
    global _PHOTON_COOLDOWN_UNTIL, _LAST_PHOTON_CALL_AT

    now = time.time()
    if _PHOTON_COOLDOWN_UNTIL > now:
        return []

    cc = postal_entry["country_code"]
    pc = postal_entry["postal_code"]
    lat = postal_entry["lat"]
    lon = postal_entry["lon"]
    target_pc_norm = re.sub(r"\s+", "", pc).upper()

    headers = {"User-Agent": "NaturistMapNonUSHarvester/1.2"}

    def _call_photon(url, params):
        global _PHOTON_COOLDOWN_UNTIL, _LAST_PHOTON_CALL_AT
        wait = 1.25 - (time.time() - _LAST_PHOTON_CALL_AT)
        if wait > 0:
            time.sleep(wait)
        _LAST_PHOTON_CALL_AT = time.time()
        try:
            resp = requests.get(url, params=params, headers=headers, timeout=10)
            if resp.status_code in (429, 403, 502, 503, 504):
                _PHOTON_COOLDOWN_UNTIL = time.time() + 45
                return []
            resp.raise_for_status()
            return resp.json().get("features", [])
        except Exception:
            _PHOTON_COOLDOWN_UNTIL = time.time() + 30
            return []

    def _parse_features(features, allow_untagged=False):
        out = []
        for feat in features:
            props = feat.get("properties") or {}
            coords = (feat.get("geometry") or {}).get("coordinates") or []
            if len(coords) < 2:
                continue
            lon_f, lat_f = float(coords[0]), float(coords[1])

            house_no = str(props.get("housenumber") or "").strip()
            street = str(props.get("street") or "").strip()
            if not house_no or not street:
                continue

            feat_cc = str(props.get("countrycode") or "").strip().upper()
            if feat_cc and feat_cc != cc:
                continue

            feat_pc = str(props.get("postcode") or "").strip()
            if feat_pc:
                feat_pc_norm = re.sub(r"\s+", "", feat_pc).upper()
                if not (feat_pc_norm == target_pc_norm or feat_pc_norm.startswith(target_pc_norm)):
                    continue
            elif not allow_untagged:
                continue

            if lat is not None and lon is not None:
                if _haversine_km(lat, lon, lat_f, lon_f) > max_distance_km:
                    continue

            city = str(
                props.get("city")
                or props.get("town")
                or props.get("village")
                or props.get("district")
                or props.get("locality")
                or ""
            ).strip()
            osm_state = str(props.get("state") or "").strip()
            out.append({
                "address_1": f"{house_no} {street}".strip(),
                "address_2": "",
                "city": city,
                "osm_state": osm_state,
                "lat": lat_f,
                "lon": lon_f,
            })
        return out

    feats = _call_photon(
        "https://photon.komoot.io/structured",
        {
            "countrycode": cc,
            "postcode": pc,
            "lat": lat,
            "lon": lon,
            "layer": "house",
            "limit": 20,
        },
    )
    hits = _parse_features(feats, allow_untagged=False)
    if hits:
        return hits

    feats_rev = _call_photon(
        "https://photon.komoot.io/reverse",
        {
            "lat": lat,
            "lon": lon,
            "radius": 3,
            "layer": "house",
            "limit": 20,
        },
    )
    return _parse_features(feats_rev, allow_untagged=True)


def _overpass_available():
    now = time.time()
    return any(_ENDPOINT_COOLDOWN_UNTIL.get(u, 0) <= now for u in OVERPASS_ENDPOINTS)


def _post_overpass(query, connect_timeout=5, read_timeout=15, cooldown_sec=65):
    headers = {"User-Agent": "NaturistMapNonUSHarvester/1.2"}
    now = time.time()
    start_url = next(_ENDPOINT_CYCLE)
    start_idx = OVERPASS_ENDPOINTS.index(start_url)
    rotated = OVERPASS_ENDPOINTS[start_idx:] + OVERPASS_ENDPOINTS[:start_idx]

    candidates = [u for u in rotated if _ENDPOINT_COOLDOWN_UNTIL.get(u, 0) <= now]
    if not candidates:
        raise RuntimeError("All Overpass endpoints in cooldown.")

    last_err = None
    for url in candidates:
        elapsed_since_last = time.time() - _LAST_OVERPASS_CALL_BY_URL.get(url, 0.0)
        if elapsed_since_last < OVERPASS_MIN_INTERVAL_SEC:
            time.sleep(OVERPASS_MIN_INTERVAL_SEC - elapsed_since_last)
        _LAST_OVERPASS_CALL_BY_URL[url] = time.time()

        try:
            resp = requests.post(
                url,
                data={"data": query},
                headers=headers,
                timeout=(connect_timeout, read_timeout),
            )
            resp.raise_for_status()
            payload = resp.json()
            remark = str(payload.get("remark") or "").lower()
            if "timed out" in remark or "out of memory" in remark:
                raise RuntimeError(f"Overpass remark at {url}: {remark}")
            _ENDPOINT_COOLDOWN_UNTIL.pop(url, None)
            return payload
        except Exception as e:
            last_err = e
            _ENDPOINT_COOLDOWN_UNTIL[url] = time.time() + cooldown_sec
            print(f"[Overpass skip] {url}: {e}")

    raise last_err


def _build_postcode_filter(pcode, country_code):
    clean = pcode.strip().upper()
    compact = re.sub(r"\s+", "", clean)
    if country_code == "CA" and len(compact) == 6:
        spaced = f"{compact[:3]}\\s*{compact[3:]}"
        return f'["addr:postcode"~"^{spaced}$",i]'
    if country_code in ("CA", "GB", "IE") and len(compact) <= 4 and " " not in clean:
        escaped = re.escape(compact)
        return f'["addr:postcode"~"^{escaped}(\\s|$)",i]'
    escaped_exact = re.escape(clean)
    return f'["addr:postcode"~"^{escaped_exact}$",i]'


def _extract_valid_addresses(data, postal_entry, max_distance_km=50.0, allow_untagged_postcode=False):
    geo_lat = postal_entry["lat"]
    geo_lon = postal_entry["lon"]
    target_pc_norm = re.sub(r"\s+", "", postal_entry["postal_code"]).upper()

    valid = []
    for el in data.get("elements", []):
        tags = el.get("tags") or {}
        house_no = str(tags.get("addr:housenumber") or "").strip()
        street = str(tags.get("addr:street") or "").strip()
        if not house_no or not street:
            continue

        lat = el.get("lat")
        lon = el.get("lon")
        if lat is None or lon is None:
            center = el.get("center") or {}
            lat = center.get("lat") if lat is None else lat
            lon = center.get("lon") if lon is None else lon
        if lat is None or lon is None:
            continue
        try:
            lat_f, lon_f = float(lat), float(lon)
        except (TypeError, ValueError):
            continue

        if geo_lat is not None and geo_lon is not None:
            if _haversine_km(geo_lat, geo_lon, lat_f, lon_f) > max_distance_km:
                continue

        el_pc = str(tags.get("addr:postcode") or "").strip()
        if allow_untagged_postcode and el_pc:
            el_pc_norm = re.sub(r"\s+", "", el_pc).upper()
            if not (el_pc_norm == target_pc_norm or el_pc_norm.startswith(target_pc_norm)):
                continue

        city = str(
            tags.get("addr:city")
            or tags.get("addr:town")
            or tags.get("addr:village")
            or tags.get("addr:suburb")
            or tags.get("addr:municipality")
            or tags.get("addr:hamlet")
            or ""
        ).strip()
        addr_2 = str(tags.get("addr:unit") or tags.get("addr:flats") or "").strip()
        osm_state = str(tags.get("addr:state") or tags.get("addr:province") or "").strip()

        valid.append({
            "address_1": f"{house_no} {street}".strip(),
            "address_2": addr_2,
            "city": city,
            "osm_state": osm_state,
            "lat": lat_f,
            "lon": lon_f,
        })
    return valid


def _fetch_addresses_for_postal(postal_entry):
    cc = postal_entry["country_code"]
    pc = postal_entry["postal_code"]
    lat = postal_entry["lat"]
    lon = postal_entry["lon"]

    # 1. Try Overpass if at least one mirror is not in cooldown
    if _overpass_available():
        deg_pad = 0.10
        bbox_clause = f"({lat - deg_pad:.4f},{lon - deg_pad:.4f},{lat + deg_pad:.4f},{lon + deg_pad:.4f})"
        pc_filter = _build_postcode_filter(pc, cc)

        direct_query = f"""
        [out:json][timeout:12];
        (
          node{pc_filter}["addr:street"]["addr:housenumber"]{bbox_clause};
          way{pc_filter}["addr:street"]["addr:housenumber"]{bbox_clause};
        );
        out center tags;
        """
        data = _post_overpass(direct_query)
        hits = _extract_valid_addresses(data, postal_entry, allow_untagged_postcode=False)
        if hits:
            return hits

        if _overpass_available():
            time.sleep(1.2)
            around_query = f"""
            [out:json][timeout:12];
            (
              node(around:2000,{lat:.5f},{lon:.5f})["addr:street"]["addr:housenumber"];
              way(around:2000,{lat:.5f},{lon:.5f})["addr:street"]["addr:housenumber"];
            );
            out center tags;
            """
            data_around = _post_overpass(around_query)
            hits_around = _extract_valid_addresses(
                data_around, postal_entry, allow_untagged_postcode=True
            )
            if hits_around:
                return hits_around

    # 2. Fallback to Photon when Overpass is in cooldown or returned 0 hits
    return _fetch_photon_addresses(postal_entry)


# ==============================================================================
# SUMMARY & LOOKUP SYNC (SAFE FOR ALL HEMISPHERES)
# ==============================================================================

def _upsert_summary_row(summary_table, match_query, lat_f, lon_f):
    if not match_query or any(v is None or str(v).strip() == "" for v in match_query.values()):
        return
    row = summary_table.get(**match_query)
    if row is None:
        summary_table.add_row(
            **match_query,
            center_lat=lat_f,
            center_lon=lon_f,
            min_lat=lat_f,
            max_lat=lat_f,
            min_lon=lon_f,
            max_lon=lon_f,
            user_count=1,
        )
        return

    min_lat = lat_f if row["min_lat"] is None else min(float(row["min_lat"]), lat_f)
    max_lat = lat_f if row["max_lat"] is None else max(float(row["max_lat"]), lat_f)
    min_lon = lon_f if row["min_lon"] is None else min(float(row["min_lon"]), lon_f)
    max_lon = lon_f if row["max_lon"] is None else max(float(row["max_lon"]), lon_f)
    new_count = (int(row["user_count"]) + 1) if row["user_count"] is not None else 1

    row.update(
        center_lat=(min_lat + max_lat) / 2.0,
        center_lon=(min_lon + max_lon) / 2.0,
        min_lat=min_lat,
        max_lat=max_lat,
        min_lon=min_lon,
        max_lon=max_lon,
        user_count=new_count,
    )


# ==============================================================================
# CORE SINGLE-RECORD INSERTION
# ==============================================================================

def add_random_non_us_map_item(max_postal_attempts=15):
    """
    1. Selects a random postal code from any country other than US.
    2. Selects a random address within that postal code (Overpass + Photon fallback).
    3. Inserts a record into MapItems_Test with encrypted address_1/address_2/formatted_address
       and hashed user, plus syncs Map_user_lookup and summary tables.
    """
    for attempt in range(1, max_postal_attempts + 1):
        postal_entry = _pick_random_non_us_postal()
        if not postal_entry:
            continue

        addresses = []
        try:
            addresses = _fetch_addresses_for_postal(postal_entry)
        except Exception as e:
            print(f"[Attempt {attempt}] Overpass error for {postal_entry['country_code']} {postal_entry['postal_code']}: {e}")
            addresses = _fetch_photon_addresses(postal_entry)

        if not addresses:
            if not _overpass_available() and _PHOTON_COOLDOWN_UNTIL > time.time():
                print("[Backoff] All Overpass mirrors and Photon in cooldown; sleeping 15s...")
                time.sleep(15)
            else:
                time.sleep(1.0)
            continue

        random.shuffle(addresses)

        cc = postal_entry["country_code"]
        pc = postal_entry["postal_code"]
        region = _get_region(cc)

        for addr in addresses:
            state = postal_entry["state_code"] or (addr["osm_state"].upper() if addr["osm_state"] else "") or cc
            country_name, state_name = _resolve_country_and_state_names(
                cc, state, fallback_state_name=postal_entry["state_name"] or addr["osm_state"]
            )
            city = addr["city"] or postal_entry["place"] or state_name or state
            address_1 = addr["address_1"]
            address_2 = addr["address_2"] or ""

            raw_user = f"{cc}/{state}/{city}/{pc}/{address_1}"
            user_hash = crypto_service.hash_user_id(raw_user)

            if app_tables.mapitems_test.get(user=user_hash) is not None:
                continue

            now_utc = datetime.now(timezone.utc)
            rec_id = _generate_unique_mapitem_id(now_utc)
            rand_dt = _random_date_last_120_days(now_utc)
            formatted_address = _build_formatted_address(
                raw_user=raw_user,
                address_1=address_1,
                city=city,
                state=state,
                postal_code=pc,
                country_name=country_name,
            )

            raw_row = {
                "id": rec_id,
                "user": user_hash,
                "date_time": rand_dt,
                "created_time": now_utc,
                "region": region,
                "country_code": cc,
                "country_name": country_name,
                "state": state,
                "state_name": state_name,
                "city": city,
                "address_1": address_1,
                "address_2": address_2,
                "postal_code": pc,
                "formatted_address": formatted_address,
                "latitude": addr["lat"],
                "longitude": addr["lon"],
            }

            prepared_row = crypto_service.prepare_row_for_save(
                "mapitems_test", raw_row, user_or_id=user_hash
            )
            app_tables.mapitems_test.add_row(**prepared_row)

            lookup_prepared = crypto_service.prepare_row_for_save(
                "map_user_lookup",
                {
                    "id": rec_id,
                    "user": user_hash,
                    "region": region,
                    "country_code": cc,
                    "state": state,
                    "city": city,
                    "postal_code": pc,
                },
                user_or_id=user_hash,
            )
            app_tables.map_user_lookup.add_row(**lookup_prepared)

            for s_tbl, s_query in (
                (app_tables.map_region_summary, {"region": region}),
                (app_tables.map_country_summary, {"country_code": cc}),
                (app_tables.map_state_summary, {"country_code": cc, "state": state}),
                (app_tables.map_city_summary, {"country_code": cc, "state": state, "city": city}),
                (app_tables.map_postal_summary, {"country_code": cc, "postal_code": pc}),
            ):
                try:
                    _upsert_summary_row(s_tbl, s_query, addr["lat"], addr["lon"])
                except Exception as sum_err:
                    print(f"Summary update warning ({s_query}): {sum_err}")

            return {
                "id": rec_id,
                "country_code": cc,
                "country_name": country_name,
                "state": state,
                "city": city,
                "postal_code": pc,
                "user_hash": user_hash,
                "address_1_encrypted_prefix": str(prepared_row["address_1"])[:16],
                "address_2_encrypted_prefix": str(prepared_row["address_2"])[:16],
                "date_time": rand_dt.isoformat(),
                "created_time": now_utc.isoformat(),
            }

    raise RuntimeError(
        f"Could not find an available non-US address after {max_postal_attempts} postal code attempts."
    )


# ==============================================================================
# SCHEDULED CRON TASK (EVERY 5 MINUTES)
# ==============================================================================

@anvil.server.background_task
def non_us_random_mapitem_cron_task():
    """Scheduled every 5 minutes in Anvil. Exits immediately if stopped/interrupted."""
    if not is_non_us_cron_enabled():
        print("[CRON] non_us_random_mapitem_cron_task skipped (cron is stopped/paused).")
        return {"skipped": True, "reason": "disabled"}

    if not _try_acquire_cron_lock():
        print("[CRON] non_us_random_mapitem_cron_task skipped (previous run still active).")
        return {"skipped": True, "reason": "locked"}

    start_mono = time.monotonic()
    try:
        if not is_non_us_cron_enabled():
            _release_cron_lock()
            return {"skipped": True, "reason": "disabled"}

        result = add_random_non_us_map_item()
        elapsed = round(time.monotonic() - start_mono, 2)
        _release_cron_lock(completed_at=datetime.now(timezone.utc), elapsed_sec=elapsed)
        print(f"[CRON] Added MapItems_Test record {result['id']} ({result['country_code']} {result['postal_code']}) in {elapsed}s")
        return result
    except Exception as e:
        elapsed = round(time.monotonic() - start_mono, 2)
        _release_cron_lock(completed_at=None, elapsed_sec=elapsed)
        print(f"[CRON ERROR] {e}")
        raise


# ==============================================================================
# 100-RUN TEST TASK (OUTSIDE CRON) & VERIFICATION
# ==============================================================================

@anvil.server.background_task
def run_non_us_random_batch_task(count=100, pause_seconds=2.0):
    """Runs add_random_non_us_map_item() `count` times outside the cron job."""
    target = int(count)
    added_ids = []
    errors = []
    samples = []

    anvil.server.task_state.update({
        "status": "running",
        "target": target,
        "completed": 0,
        "error_count": 0,
        "added_ids": added_ids,
        "samples": samples,
    })

    start_ts = time.monotonic()
    for idx in range(1, target + 1):
        try:
            res = add_random_non_us_map_item()
            added_ids.append(res["id"])
            if len(samples) < 10:
                samples.append(res)
        except Exception as e:
            errors.append(f"Run {idx}: {e}")
            print(f"[BATCH] Run {idx}/{target} error: {e}")

        anvil.server.task_state.update({
            "status": "running",
            "target": target,
            "completed": len(added_ids),
            "attempt": idx,
            "error_count": len(errors),
            "added_ids": added_ids,
            "samples": samples,
            "elapsed_sec": round(time.monotonic() - start_ts, 1),
        })

        if idx % 10 == 0 or idx == target:
            print(f"[BATCH] Progress {idx}/{target} | added={len(added_ids)} | errors={len(errors)}")

        if pause_seconds and idx < target:
            time.sleep(pause_seconds)

    elapsed = round(time.monotonic() - start_ts, 1)
    summary = {
        "status": "completed",
        "target": target,
        "completed": len(added_ids),
        "error_count": len(errors),
        "errors": errors[:10],
        "added_ids": added_ids,
        "samples": samples,
        "elapsed_sec": elapsed,
    }
    anvil.server.task_state.update(summary)
    print(f"[BATCH] Finished in {elapsed}s -> added={len(added_ids)}/{target}, errors={len(errors)}")
    return summary


# ==============================================================================
# ADMIN-PROTECTED CALLABLES FOR UI
# ==============================================================================

@anvil.server.callable
@require_admin_or_password
def stop_non_us_cron(kill_batch_too=False):
    """Disables future 5-min cron runs and kills any currently executing cron task."""
    _set_non_us_cron_enabled(False)
    targets = {CRON_TASK_NAME}
    if kill_batch_too:
        targets.add(BATCH_TASK_NAME)
    killed = _kill_running_tasks(targets)
    _release_cron_lock()
    return {
        "enabled": False,
        "killed_tasks": killed,
        "message": f"Cron stopped/paused. Killed {killed} running background task(s).",
    }


@anvil.server.callable
@require_admin_or_password
def enable_non_us_cron():
    """Re-enables the 5-minute scheduled cron job."""
    _set_non_us_cron_enabled(True)
    return {"enabled": True, "message": "5-minute cron job enabled."}


@anvil.server.callable
@require_admin_or_password
def run_non_us_cron_once_now():
    """Launches a single background run immediately."""
    task = anvil.server.launch_background_task(CRON_TASK_NAME)
    return {"task_id": task.get_id(), "message": f"Launched single run (Task: {task.get_id()})."}


@anvil.server.callable
@require_admin_or_password
def start_non_us_random_batch(count=100):
    """Starts the 100-run test batch outside the cron."""
    task = anvil.server.launch_background_task(BATCH_TASK_NAME, count=int(count))
    return {
        "task_id": task.get_id(),
        "message": f"Started {int(count)}-run test batch (Task: {task.get_id()}).",
    }


@anvil.server.callable
@require_admin_or_password
def get_non_us_cron_status(batch_task_id=None):
    """Returns cron enable/lock status and optional batch task progress."""
    enabled = is_non_us_cron_enabled()
    lock_row = app_tables.scorecard_status.get(key=CRON_LOCK_KEY)
    last_completed = lock_row["last_completed_at"].isoformat() if (lock_row and lock_row["last_completed_at"]) else None
    lock_running = bool(lock_row and lock_row["is_running"])

    batch_info = None
    if batch_task_id:
        try:
            t = anvil.server.get_background_task(batch_task_id)
            batch_info = {
                "is_running": t.is_running(),
                "termination_status": t.get_termination_status(),
                "state": dict(t.get_state() or {}),
            }
        except Exception as e:
            batch_info = {"error": str(e)}

    return {
        "cron_enabled": enabled,
        "cron_lock_active": lock_running,
        "last_completed_at": last_completed,
        "batch": batch_info,
    }


@anvil.server.callable
@require_admin_or_password
def verify_recent_non_us_map_items(added_ids=None, limit=100):
    """
    Verifies the latest MapItems_Test records:
    - country_code != 'US'
    - user is hashed ('uh_...')
    - address_1, address_2, formatted_address are encrypted ('enc_v1:...')
    - all fields decrypt cleanly via crypto_service.decrypt_row
    """
    if added_ids:
        rows = list(app_tables.mapitems_test.search(id=q.any_of(*added_ids)))
    else:
        rows = list(
            app_tables.mapitems_test.search(
                tables.order_by("created_time", ascending=False)
            )
        )[: int(limit)]

    total = len(rows)
    non_us_ok = 0
    user_hashed_ok = 0
    addr1_enc_ok = 0
    addr2_enc_ok = 0
    fmt_enc_ok = 0
    decrypt_ok = 0
    countries = set()
    previews = []

    for r in rows:
        cc = (r["country_code"] or "").strip().upper()
        if cc and cc != "US":
            non_us_ok += 1
        if cc:
            countries.add(cc)

        if crypto_service.is_hashed_user_id(r["user"]):
            user_hashed_ok += 1
        if crypto_service.is_encrypted_value(r["address_1"]):
            addr1_enc_ok += 1
        if crypto_service.is_encrypted_value(r["address_2"]):
            addr2_enc_ok += 1
        if crypto_service.is_encrypted_value(r["formatted_address"]):
            fmt_enc_ok += 1

        try:
            dec = crypto_service.decrypt_row("mapitems_test", r)
            decrypt_ok += 1
            if len(previews) < 10:
                previews.append({
                    "id": dec["id"],
                    "country_code": dec["country_code"],
                    "country_name": dec["country_name"],
                    "state": dec["state"],
                    "city": dec["city"],
                    "postal_code": dec["postal_code"],
                    "address_1_decrypted": dec["address_1"],
                    "address_2_decrypted": dec["address_2"],
                    "formatted_address_decrypted": dec["formatted_address"],
                    "user_stored_hash": r["user"],
                    "date_time": str(dec["date_time"]),
                    "lat_lon": (dec["latitude"], dec["longitude"]),
                })
        except Exception as e:
            if len(previews) < 10:
                previews.append({"id": r["id"], "decrypt_error": str(e)})

    return {
        "total_checked": total,
        "non_us_ok": non_us_ok,
        "user_hashed_ok": user_hashed_ok,
        "address_1_encrypted_ok": addr1_enc_ok,
        "address_2_encrypted_ok": addr2_enc_ok,
        "formatted_address_encrypted_ok": fmt_enc_ok,
        "decrypt_ok": decrypt_ok,
        "distinct_countries": sorted(countries),
        "previews": previews,
    }
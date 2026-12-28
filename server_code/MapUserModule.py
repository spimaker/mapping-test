import anvil.files
from anvil.files import data_files
from datetime import datetime, timedelta, timezone
import functools
import hmac
import random
import re
import time
import anvil.email
import anvil.secrets
import anvil.server
import anvil.tables as tables
from anvil.tables import app_tables, query as q
import anvil.users
from . import crypto_service


ROLE_LEVELS = {
    "user": 1,
    "superuser": 2,
    "moderator": 3,
    "admin": 4,
}
ADMIN_SESSION_TTL_SECONDS = 7200  # 2 hours


def is_valid_email(email):
  """Strict structural check for valid email formatting."""
  if not email:
    return False
  pattern = r"^[\w\.-]+@[\w\.-]+\.\w+$"
  return bool(re.match(pattern, str(email).strip()))


def _safe_get(row, col_name):
  """Safely reads a column/attribute/key from an Anvil Row, dict, or object."""
  if row is None:
    return None
  try:
    return row[col_name]
  except Exception:
    pass
  return getattr(row, col_name, None)


def _get_table(name):
  """Gets a table from app_tables using exact name first, then case-insensitive match."""
  tbl = getattr(app_tables, name, None)
  if tbl is not None:
    return tbl
  target = name.lower()
  for attr in dir(app_tables):
    if attr.lower() == target:
      return getattr(app_tables, attr)
  return None


def _find_user_by_email(email):
  """Lookup in app_tables.users by email_hash (with legacy plaintext fallback)."""
  target = (email or "").strip().lower()
  if not target:
    return None

  email_hash = crypto_service.hash_email(target)

  # 1. Primary lookup via email_hash
  try:
    row = app_tables.users.get(email_hash=email_hash)
    if row is not None:
      return row
  except Exception:
    pass

  # 2. Legacy fallback for rows not yet migrated to email_hash
  try:
    row = app_tables.users.get(email=target)
    if row is not None:
      return row
  except Exception:
    pass

  for row in app_tables.users.search():
    raw_email = row["email"]
    if raw_email and not crypto_service.is_encrypted_value(raw_email):
      if str(raw_email).strip().lower() == target:
        return row
  return None


def _find_user_by_username(user_name):
  """Strict lowercase lookup in app_tables.users by user_name_hash (with legacy fallback)."""
  target = (user_name or "").strip().lower()
  if not target:
    return None

  user_hash = crypto_service.hash_user_id(target)

  # 1. Primary lookup via user_name_hash
  try:
    row = app_tables.users.get(user_name_hash=user_hash)
    if row is not None:
      return row
  except Exception:
    pass

  # 2. Legacy fallback for rows not yet migrated to user_name_hash
  try:
    row = app_tables.users.get(user_name=target)
    if row is not None:
      return row
  except Exception:
    pass

  for row in app_tables.users.search():
    raw_name = row["user_name"]
    if raw_name and not crypto_service.is_encrypted_value(raw_name):
      if str(raw_name).strip().lower() == target:
        return row
  return None


def _find_user_profile_row(user_name):
  """Lookup in User_profile by hashed user ID (with legacy plaintext fallback)."""
  clean_user = (user_name or "").strip().lower()
  if not clean_user:
    return None

  profile_tbl = _get_table("User_profile")
  if profile_tbl is None:
    return None

  user_hash = crypto_service.hash_user_id(clean_user)

  try:
    row = profile_tbl.get(user=user_hash)
    if row is not None:
      return row
  except Exception:
    pass

  try:
    row = profile_tbl.get(user=clean_user)
    if row is not None:
      return row
  except Exception:
    pass

  try:
    return next(
        (
            r
            for r in profile_tbl.search()
            if str(_safe_get(r, "user") or "").strip().lower()
            in (user_hash, clean_user)
        ),
        None,
    )
  except Exception:
    return None


def _sync_user_profile(user_name, qr_media=None):
  """Creates or updates the User_profile row with hashed user ID and encrypted policy fields."""
  clean_user = (user_name or "").strip().lower()
  if not clean_user:
    return None

  profile_tbl = _get_table("User_profile")
  if profile_tbl is None:
    return None

  user_hash = crypto_service.hash_user_id(clean_user)
  row = _find_user_profile_row(clean_user)

  if row is None:
    row_data = {"user": user_hash}
    if qr_media is not None:
      row_data["qr_code"] = qr_media
    prepared = crypto_service.prepare_row_for_save(
        "user_profile", row_data, user_or_id=user_hash
    )
    return profile_tbl.add_row(**prepared)

  updates = {}
  if _safe_get(row, "user") != user_hash:
    updates["user"] = user_hash
  if qr_media is not None:
    updates["qr_code"] = qr_media

  if updates:
    prepared = crypto_service.prepare_row_for_save(
        "user_profile", updates, user_or_id=user_hash
    )
    row.update(**prepared)
  return row


def save_user_qr_code(user_name, qr_media):
  """Saves generated QR Media into User_profile.qr_code for user_name."""
  return _sync_user_profile(user_name, qr_media=qr_media)


def _generate_and_send_otp(user, email, expiry_minutes=15):
  """Generates a 6-digit OTP, stores UTC expiry, and emails the code."""
  code = f"{random.randint(100000, 999999):06d}"
  expiry = datetime.now(timezone.utc) + timedelta(minutes=expiry_minutes)

  user.update(otp_code=code, otp_expiry=expiry)

  anvil.email.send(
      to=email,
      from_address="naturist-map@teleweb-pub.com",
      from_name="Naturist Map",
      bcc="naturist-map@teleweb-pub.com",
      subject="Naturist Map: Your Verification Code",
      text=(
          f"Your 6-digit verification code is: {code}\n"
          f"This code will expire in {expiry_minutes} minutes."
      ),
  )

  return {
      "status": "success",
      "message": "Verification code sent to your email!",
  }

@anvil.server.callable
def get_auth_context():
  """Returns login status, decrypted user_name, and role in a single server call."""
  user_row = get_authenticated_user_row()
  if user_row is None or _safe_get(user_row, "enabled") is False:
    return {
        "is_logged_in": False,
        "user_name": None,
        "role": None,
    }

  raw_name = _safe_get(user_row, "user_name")
  if raw_name and crypto_service.is_encrypted_value(raw_name):
    raw_name = crypto_service.decrypt_value("users", "user_name", raw_name)
  user_name = (raw_name or "").strip().lower() or None

  return {
      "is_logged_in": True,
      "user_name": user_name,
      "role": get_user_role(user_row),
  }
  

@anvil.server.callable
def register_user(
    email, user_name, first_name="", last_name="", mobile_phone=""
):
  """Validates input, enforces strict lowercase uniqueness, creates user, and sends OTP."""
  clean_email = (email or "").strip().lower()
  clean_user_name = (user_name or "").strip().lower()

  if not clean_email or not clean_user_name:
    return {
        "status": "error",
        "message": "Email and user name are required.",
    }

  if not is_valid_email(clean_email):
    return {
        "status": "error",
        "message": (
            "Please enter a valid email address format (e.g., name@example.com)."
        ),
    }

  if _find_user_by_username(clean_user_name) is not None:
    return {
        "status": "error",
        "message": (
            "That user name is already taken (usernames are not"
            " case-sensitive)."
        ),
    }

  if _find_user_by_email(clean_email) is not None:
    return {
        "status": "error",
        "message": "An account with that email address already exists.",
    }

  now_utc = datetime.now(timezone.utc)
  raw_user_data = {
      "email": clean_email,
      "user_name": clean_user_name,
      "first_name": (first_name or "").strip(),
      "last_name": (last_name or "").strip(),
      "mobile_phone": (mobile_phone or "").strip(),
      "role": "user",
      "confirmed_email": False,
      "enabled": True,
      "signed_up": now_utc,
  }
  prepared_user = crypto_service.prepare_row_for_save("users", raw_user_data)
  user = app_tables.users.add_row(**prepared_user)

  _sync_user_profile(clean_user_name)

  return _generate_and_send_otp(user, clean_email)


@anvil.server.callable
def request_login_otp(email):
  """Validates login email, checks account status, and sends an OTP code."""
  if not email or not str(email).strip():
    return {
        "status": "error",
        "message": "Please enter your email address to log in.",
    }

  clean_email = str(email).strip().lower()

  if not is_valid_email(clean_email):
    return {
        "status": "error",
        "message": "Please enter a valid email address format.",
    }

  user = _find_user_by_email(clean_email)
  if user is None:
    return {
        "status": "error",
        "message": (
            "No account found with this email address. Please register first."
        ),
    }

  if user["enabled"] is False:
    return {
        "status": "error",
        "message": "This account is disabled.",
    }

  return _generate_and_send_otp(user, clean_email)


@anvil.server.callable
def verify_email_otp(email, code_entered=None, code=None):
  """Verifies the 6-digit OTP code, marks email confirmed, and logs the user in."""
  submitted_code = code_entered if code_entered is not None else code

  if not email or not str(email).strip():
    return {
        "status": "error",
        "is_logged_in": False,
        "message": "Email address is missing.",
    }

  clean_email = str(email).strip().lower()
  clean_code = str(submitted_code or "").strip()

  user = _find_user_by_email(clean_email)
  if user is None:
    return {
        "status": "error",
        "is_logged_in": False,
        "message": "Account not found.",
    }

  if user["enabled"] is False:
    return {
        "status": "error",
        "is_logged_in": False,
        "message": "This account is disabled.",
    }

  if not user["otp_code"]:
    return {
        "status": "error",
        "is_logged_in": False,
        "message": "No active verification request found.",
    }

  if user["otp_code"] != clean_code:
    return {
        "status": "invalid",
        "is_logged_in": False,
        "message": "Incorrect verification code.",
    }

  if user["otp_expiry"] is not None:
    now_utc = datetime.now(timezone.utc)
    expiry = user["otp_expiry"]
    if expiry.tzinfo is None:
      expiry = expiry.replace(tzinfo=timezone.utc)
    if now_utc > expiry:
      return {
          "status": "expired",
          "is_logged_in": False,
          "message": (
              "Verification code has expired. Please request a new one."
          ),
      }

  now_utc = datetime.now(timezone.utc)
  user.update(
      confirmed_email=True,
      otp_code=None,
      otp_expiry=None,
      last_login=now_utc,
  )

  anvil.server.session["logged_in_email"] = clean_email

  return {
      "status": "success",
      "is_logged_in": True,
      "message": "Successfully authenticated!",
  }


@anvil.server.callable
def get_authenticated_user():
  """Returns the authenticated user's normalized email if active, else None."""
  session_email = anvil.server.session.get("logged_in_email")
  if not session_email:
    return None

  clean_email = str(session_email).strip().lower()
  user = _find_user_by_email(clean_email)
  if user is None or user["enabled"] is False:
    clear_authenticated_user()
    return None

  return clean_email


@anvil.server.callable
def get_authenticated_user_name():
  """Returns the logged-in user's decrypted strict lowercase user_name from Users table, or None."""
  user_row = get_authenticated_user_row()
  if user_row is None:
    return None
  raw_name = _safe_get(user_row, "user_name")
  if not raw_name:
    return None
  if crypto_service.is_encrypted_value(raw_name):
    raw_name = crypto_service.decrypt_value("users", "user_name", raw_name)
  user_name = (raw_name or "").strip().lower()
  return user_name or None


def get_authenticated_user_row():
  """Returns the active app_tables.users row for the logged-in session, or None."""
  email = get_authenticated_user()
  if email:
    return _find_user_by_email(email)
  return anvil.users.get_user()


def get_user_role(user_row=None):
  """Returns lowercase role ('user', 'superuser', 'moderator', 'admin') or None if not logged in."""
  row = user_row if user_row is not None else get_authenticated_user_row()
  if row is None or _safe_get(row, "enabled") is False:
    return None
  role = str(_safe_get(row, "role") or "user").strip().lower()
  return role if role in ROLE_LEVELS else "user"


@anvil.server.callable
def get_authenticated_user_role():
  """Returns the logged-in user's role, or None if not logged in."""
  return get_user_role()


def is_current_user_admin():
  return get_user_role() == "admin"


@anvil.server.callable
def clear_admin_authorized():
  """Clears the session-level admin_password authorization."""
  for key in ("admin_authorized", "admin_authorized_at"):
    try:
      if key in anvil.server.session:
        del anvil.server.session[key]
    except Exception:
      pass
  return {"authorized": False}


@anvil.server.callable
def unlock_admin_session(password):
  """Verifies admin_password from App Secrets and sets session['admin_authorized'] = True."""
  expected = anvil.secrets.get_secret("admin_password")
  if not expected:
    return {
        "authorized": False,
        "message": "Server secret 'admin_password' is not configured.",
    }

  entered = "" if password is None else str(password)
  if hmac.compare_digest(entered.encode("utf-8"), str(expected).encode("utf-8")):
    anvil.server.session["admin_authorized"] = True
    anvil.server.session["admin_authorized_at"] = time.time()
    return {
        "authorized": True,
        "message": "Admin tools unlocked for this session.",
    }

  time.sleep(1.0)
  return {
      "authorized": False,
      "message": "Invalid admin password.",
  }


@anvil.server.callable
def is_admin_authorized():
  """Option 1 (Password OR Admin): True if logged in as 'admin' OR admin_password unlocked in session."""
  if is_current_user_admin():
    return True

  if anvil.server.session.get("admin_authorized") is True:
    auth_at = anvil.server.session.get("admin_authorized_at")
    if ADMIN_SESSION_TTL_SECONDS and auth_at is not None:
      if (time.time() - float(auth_at)) > ADMIN_SESSION_TTL_SECONDS:
        clear_admin_authorized()
        return False
    return True

  return False


def _is_trusted_non_browser_caller():
  """Allows Server Console, Background Tasks, and Scheduled Tasks without browser session."""
  remote_caller = getattr(anvil.server.context, "remote_caller", None)
  if remote_caller is None:
    return True
  return bool(getattr(remote_caller, "is_trusted", False))


def require_admin_or_password(fn):
  """Decorator for @anvil.server.callable functions requiring Admin role OR admin_password."""
  @functools.wraps(fn)
  def wrapper(*args, **kwargs):
    if not _is_trusted_non_browser_caller() and not is_admin_authorized():
      raise anvil.server.PermissionDenied(
          "Admin login or admin password is required to run this operation."
      )
    return fn(*args, **kwargs)

  return wrapper


def require_min_role(min_role):
  """Decorator enforcing minimum role hierarchy ('user' < 'superuser' < 'moderator' < 'admin')."""
  required_rank = ROLE_LEVELS.get(str(min_role).strip().lower(), 999)

  def decorator(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
      if not _is_trusted_non_browser_caller():
        role = get_user_role()
        if ROLE_LEVELS.get(role, 0) < required_rank:
          raise anvil.server.PermissionDenied(
              f"Role '{min_role}' or higher is required."
          )
      return fn(*args, **kwargs)

    return wrapper

  return decorator


@anvil.server.callable
def clear_authenticated_user():
  """Clears custom session login and admin authorization state safely."""
  for key in ("logged_in_email", "admin_authorized", "admin_authorized_at"):
    try:
      if key in anvil.server.session:
        del anvil.server.session[key]
    except Exception:
      pass
  return {"status": "success", "is_logged_in": False}


def _find_row_by_user_name(table, user_name):
  """Finds a row matching hashed user ID (with legacy plaintext fallback)."""
  if table is None or not user_name:
    return None
  target = str(user_name).strip().lower()
  if not target:
    return None

  user_hash = crypto_service.hash_user_id(target)

  for search_val in (user_hash, target):
    for col in ("user", "user_name", "username"):
      try:
        row = table.get(**{col: search_val})
        if row is not None:
          return row
      except Exception:
        pass

  for col in ("user", "user_name", "username"):
    try:
      matched = next(
          (
              r
              for r in table.search()
              if str(_safe_get(r, col) or "").strip().lower()
              in (user_hash, target)
          ),
          None,
      )
      if matched is not None:
        return matched
    except Exception:
      continue

  return None


def _coords_from_postal_summary(postal_code):
  """Resolves (center_lat, center_lon) from Map_postal_summary by postal_code."""
  if not postal_code:
    return None, None

  code_clean = str(postal_code).strip()
  summary_tbl = _get_table("Map_postal_summary")
  if summary_tbl is None:
    return None, None

  for col in ("postal_code", "Postal_code"):
    try:
      row = summary_tbl.get(**{col: code_clean})
      if row is not None:
        lat = _safe_get(row, "center_lat")
        lon = _safe_get(row, "center_lon")
        if lat is not None and lon is not None:
          return float(lat), float(lon)
    except Exception:
      continue

  return None, None


@anvil.server.callable
def get_logged_in_user_postal_location(use_test_table=True):
  """Finds user_name from users, locates postal_code in MapItems_Test or Map_user_lookup,
  and resolves coordinates from Map_postal_summary (or MapItems_Test lat/lon)."""
  user_name = get_authenticated_user_name()
  if not user_name:
    return None

  user_hash = crypto_service.hash_user_id(user_name)
  postal_code = None
  lat = None
  lon = None

  items_tbl_name = "mapitems_test" if use_test_table else "mapitems"
  items_row = _find_row_by_user_name(_get_table(items_tbl_name), user_name)
  if items_row is not None:
    decrypted_item = crypto_service.decrypt_row(
        items_tbl_name,
        items_row,
        user_or_id=user_hash,
        allow_plaintext_legacy=True,
    )
    raw_postal = decrypted_item.get("postal_code")
    if raw_postal:
      postal_code = str(raw_postal).strip()
    lat = decrypted_item.get("latitude")
    lon = decrypted_item.get("longitude")

  if not postal_code:
    lookup_row = _find_row_by_user_name(
        _get_table("Map_user_lookup"), user_name
    )
    if lookup_row is not None:
      decrypted_lookup = crypto_service.decrypt_row(
          "map_user_lookup",
          lookup_row,
          user_or_id=user_hash,
          allow_plaintext_legacy=True,
      )
      raw_postal = decrypted_lookup.get("postal_code")
      if raw_postal:
        postal_code = str(raw_postal).strip()

  if postal_code and (lat is None or lon is None):
    summary_lat, summary_lon = _coords_from_postal_summary(postal_code)
    if lat is None:
      lat = summary_lat
    if lon is None:
      lon = summary_lon

  if lat is None or lon is None:
    return None

  return {
      "lat": float(lat),
      "lon": float(lon),
      "postal_code": postal_code or "My Postal Code",
  }


@anvil.server.callable
def is_email_registered(email):
  return _find_user_by_email(email) is not None


@anvil.server.callable
def is_user_logged_in():
  """Checks custom session login (and falls back to anvil.users)."""
  return get_authenticated_user_row() is not None
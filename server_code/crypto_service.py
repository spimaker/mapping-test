import anvil.files
from anvil.files import data_files
import base64
from datetime import date, datetime
import hashlib
import hmac
import json
import time
import anvil
import anvil.secrets
import anvil.server
import anvil.tables as tables
from anvil.tables import app_tables, query as q
import anvil.users


# ==============================================================================
# CONFIGURATION
# ==============================================================================

PEPPER_SECRET_NAME = "user_hash_pepper"
ENCRYPTION_KEY_NAME = "data_encryption_key"

USER_HASH_PREFIX = "uh_"
EMAIL_HASH_PREFIX = "emh_"
CIPHER_PREFIX = "enc_v1:"

# Users.user_name is encrypted; Users.user_name_hash stores hash_user_id(user_name).
# All other user-scoped tables store user = hash_user_id(user_name).
USER_ROW_IDENTIFIER = "user_name"
CASE_INSENSITIVE_USER_ID = True

ENCRYPTION_POLICY = {
    "map_user_lookup": {
        "hash_user_column": "user",
        "bind_to_user": True,
        "encrypted_columns": [],
    },
    "mapitems_test": {
        "hash_user_column": "user",
        "bind_to_user": True,
        "encrypted_columns": [
            "address_1",
            "address_2",
            "formatted_address",
        ],
    },
    "mapitems": {
        "hash_user_column": "user_name",
        "bind_to_user": True,
        "encrypted_columns": [],
    },
    "manualcity": {
        "hash_user_column": "user",
        "bind_to_user": True,
        "encrypted_columns": [],
    },
    "user_profile": {
        "hash_user_column": "user",
        "bind_to_user": True,
        "encrypted_columns": [
            "first_name",
            "last_name",
            "pronouns",
            "nudity_means",
            "birth_date",
        ],
    },
    "user_profile_have": {
        "hash_user_column": "user",
        "bind_to_user": True,
        "encrypted_columns": [],
    },
    "users": {
        "hash_user_column": None,
        "hash_email_column": "email_hash",
        "hash_username_column": "user_name_hash",
        "bind_to_user": False,
        "encrypted_columns": [
            "email",
            "user_name",
            "first_name",
            "last_name",
            "mobile_phone",
        ],
    },
}


# ==============================================================================
# OBJECTIVE 1: USER ID & EMAIL HASHING (HMAC-SHA256)
# ==============================================================================


def _get_pepper_bytes():
  pepper = anvil.secrets.get_secret(PEPPER_SECRET_NAME)
  if not pepper:
    raise ValueError(f"App Secret '{PEPPER_SECRET_NAME}' is missing or empty.")
  return pepper.encode("utf-8")


def is_hashed_user_id(value):
  return isinstance(value, str) and value.startswith(USER_HASH_PREFIX)


def is_hashed_email(value):
  return isinstance(value, str) and value.startswith(EMAIL_HASH_PREFIX)


def extract_raw_user_id(user_or_id):
  """Accepts an Anvil Users row or a string identifier and normalizes it."""
  if user_or_id is None:
    raise ValueError("user_or_id cannot be None.")

  if hasattr(user_or_id, "get_id") and callable(user_or_id.get_id):
    if USER_ROW_IDENTIFIER == "user_name":
      raw = user_or_id["user_name"]
      if is_encrypted_value(raw):
        raw = decrypt_value("users", "user_name", raw)
      if not raw:
        raise ValueError("User row has no user_name.")
      raw = str(raw).strip()
      return raw.lower() if CASE_INSENSITIVE_USER_ID else raw
    if USER_ROW_IDENTIFIER == "email":
      email = user_or_id["email"]
      if is_encrypted_value(email):
        email = decrypt_value("users", "email", email)
      if not email:
        raise ValueError("User row has no email.")
      return str(email).strip().lower()
    return str(user_or_id.get_id())

  raw = str(user_or_id).strip()
  if not raw:
    raise ValueError("User identifier cannot be empty.")
  if USER_ROW_IDENTIFIER in ("user_name", "email") and CASE_INSENSITIVE_USER_ID:
    return raw.lower()
  return raw


def hash_user_id(user_or_id):
  """
  Returns a deterministic, one-way keyed hash of a user identifier.
  Idempotent: if already prefixed with 'uh_', returns it unchanged.
  If passed a Users row with 'user_name_hash' populated, returns it directly.
  """
  if isinstance(user_or_id, str) and is_hashed_user_id(user_or_id):
    return user_or_id

  if hasattr(user_or_id, "get_id") and callable(user_or_id.get_id):
    try:
      existing_hash = user_or_id["user_name_hash"]
      if is_hashed_user_id(existing_hash):
        return existing_hash
    except Exception:
      pass

  raw_id = extract_raw_user_id(user_or_id)
  digest = hmac.new(
      _get_pepper_bytes(),
      raw_id.encode("utf-8"),
      hashlib.sha256,
  ).hexdigest()
  return f"{USER_HASH_PREFIX}{digest}"


def hash_email(email):
  """
  Returns a deterministic, one-way keyed hash of an email address for indexed lookup.
  Idempotent: if already prefixed with 'emh_', returns it unchanged.
  """
  if email is None:
    raise ValueError("email cannot be None.")
  if isinstance(email, str) and is_hashed_email(email):
    return email

  normalized = str(email).strip().lower()
  if not normalized:
    raise ValueError("email cannot be empty.")

  digest = hmac.new(
      _get_pepper_bytes(),
      f"email:{normalized}".encode("utf-8"),
      hashlib.sha256,
  ).hexdigest()
  return f"{EMAIL_HASH_PREFIX}{digest}"


def get_current_user_hash(require_login=True):
  """Convenience helper for Server Modules to get the logged-in user's hash."""
  user = None
  try:
    from . import MapUserModule

    user = MapUserModule.get_authenticated_user_row()
  except Exception:
    user = anvil.users.get_user()

  if user is None:
    if require_login:
      raise anvil.users.AuthenticationFailed("User must be logged in.")
    return None
  return hash_user_id(user)


# ==============================================================================
# SERIALIZATION HELPERS (PRESERVES PYTHON & ANVIL TYPES)
# ==============================================================================


def _serialize_value(value):
  if isinstance(value, str):
    return "str", value
  if isinstance(value, bool):  # Must check bool before int
    return "bool", value
  if isinstance(value, int):
    return "int", value
  if isinstance(value, float):
    return "float", value
  if isinstance(value, datetime):  # Must check datetime before date
    return "datetime", value.isoformat()
  if isinstance(value, date):
    return "date", value.isoformat()
  if isinstance(value, (dict, list)):
    return "json", value
  if isinstance(value, anvil.Media):
    raw_bytes = value.get_bytes()
    return "media", {
        "name": value.name,
        "content_type": value.content_type,
        "data_b64": base64.b64encode(raw_bytes).decode("ascii"),
    }
  raise TypeError(f"Unsupported type for encryption: {type(value).__name__}")


def _deserialize_value(val_type, payload):
  if val_type == "str":
    return str(payload)
  if val_type == "bool":
    return bool(payload)
  if val_type == "int":
    return int(payload)
  if val_type == "float":
    return float(payload)
  if val_type == "datetime":
    return datetime.fromisoformat(payload)
  if val_type == "date":
    return date.fromisoformat(payload)
  if val_type == "json":
    return payload
  if val_type == "media":
    raw_bytes = base64.b64decode(payload["data_b64"].encode("ascii"))
    return anvil.BlobMedia(
        payload.get("content_type") or "application/octet-stream",
        raw_bytes,
        name=payload.get("name"),
    )
  raise ValueError(f"Unknown serialized type '{val_type}'.")


def is_encrypted_value(value):
  """Checks whether a string or BlobMedia was encrypted by this facility."""
  if isinstance(value, str):
    return value.startswith(CIPHER_PREFIX)
  if isinstance(value, anvil.Media):
    if (
        value.name == "encrypted.bin"
        and value.content_type == "application/octet-stream"
    ):
      return value.get_bytes().startswith(CIPHER_PREFIX.encode("utf-8"))
  return False


# ==============================================================================
# OBJECTIVE 2: STAND-ALONE ENCRYPTION BY (table_name, column_name)
# ==============================================================================


def _normalize_table_name(table_name):
  if not table_name or not isinstance(table_name, str):
    raise ValueError("table_name must be a non-empty string.")
  return table_name.strip().lower()


def _normalize_column_name(column_name):
  if not column_name or not isinstance(column_name, str):
    raise ValueError("column_name must be a non-empty string.")
  return column_name.strip()


def encrypt_value(table_name, column_name, value, user_or_id=None):
  """
  Encrypts a single value bound to (table_name, column_name) and optionally user.
  Returns None if value is None.
  Returns BlobMedia if value is anvil.Media; otherwise returns an 'enc_v1:...' string.
  """
  if value is None:
    return None

  t_name = _normalize_table_name(table_name)
  c_name = _normalize_column_name(column_name)
  user_hash = hash_user_id(user_or_id) if user_or_id is not None else None

  val_type, serialized = _serialize_value(value)

  envelope = json.dumps(
      {
          "t": t_name,
          "c": c_name,
          "u": user_hash,
          "type": val_type,
          "v": serialized,
      },
      separators=(",", ":"),
  )

  ciphertext = anvil.secrets.encrypt_with_key(ENCRYPTION_KEY_NAME, envelope)
  token = f"{CIPHER_PREFIX}{ciphertext}"

  if val_type == "media":
    return anvil.BlobMedia(
        "application/octet-stream",
        token.encode("utf-8"),
        name="encrypted.bin",
    )
  return token


def decrypt_value(table_name, column_name, encrypted_value, user_or_id=None):
  """
  Decrypts a value encrypted by encrypt_value().
  Verifies that table_name, column_name, and (if provided/bound) user_hash match.
  Returns None if encrypted_value is None.
  """
  if encrypted_value is None:
    return None

  t_name = _normalize_table_name(table_name)
  c_name = _normalize_column_name(column_name)
  expected_user_hash = hash_user_id(user_or_id) if user_or_id is not None else None

  if isinstance(encrypted_value, anvil.Media):
    token = encrypted_value.get_bytes().decode("utf-8")
  elif isinstance(encrypted_value, str):
    token = encrypted_value
  else:
    raise TypeError("encrypted_value must be a string, anvil.Media, or None.")

  if not token.startswith(CIPHER_PREFIX):
    raise ValueError(
        f"Value for {t_name}.{c_name} is not encrypted with '{CIPHER_PREFIX}'."
    )

  raw_ciphertext = token[len(CIPHER_PREFIX) :]
  try:
    envelope_json = anvil.secrets.decrypt_with_key(
        ENCRYPTION_KEY_NAME, raw_ciphertext
    )
  except anvil.secrets.SecretError as e:
    raise ValueError("Decryption failed: invalid or tampered ciphertext.") from e

  envelope = json.loads(envelope_json)

  if envelope.get("t") != t_name or envelope.get("c") != c_name:
    raise ValueError(
        f"Context mismatch: expected {t_name}.{c_name}, "
        f"got {envelope.get('t')}.{envelope.get('c')}."
    )

  bound_user = envelope.get("u")
  if bound_user is not None or expected_user_hash is not None:
    if bound_user != expected_user_hash:
      raise ValueError("User binding mismatch: unauthorized decryption attempt.")

  return _deserialize_value(envelope["type"], envelope["v"])


# ==============================================================================
# POLICY-DRIVEN TABLE & ROW HELPERS
# ==============================================================================


def get_table(table_name):
  """Returns the Anvil app_tables object for a registered table."""
  t_name = _normalize_table_name(table_name)
  if t_name not in ENCRYPTION_POLICY:
    raise ValueError(f"Table '{t_name}' is not registered in ENCRYPTION_POLICY.")
  table = getattr(app_tables, t_name, None)
  if table is None:
    raise ValueError(f"Table '{t_name}' was not found in app_tables.")
  return table


def _get_policy(table_name):
  t_name = _normalize_table_name(table_name)
  if t_name not in ENCRYPTION_POLICY:
    raise ValueError(f"Table '{t_name}' is not registered in ENCRYPTION_POLICY.")
  return t_name, ENCRYPTION_POLICY[t_name]


def prepare_row_for_save(table_name, data, user_or_id=None):
  """
  Given a dict of column values for table_name:
  - Normalizes Users.email and Users.user_name to lowercase before hashing/encrypting.
  - Hashes the configured user column (using user_or_id or data[user_col]).
  - Hashes email into hash_email_column (e.g., Users.email_hash) before encrypting email.
  - Hashes user_name into hash_username_column (e.g., Users.user_name_hash) before encrypting user_name.
  - Encrypts all columns configured in ENCRYPTION_POLICY[table_name]['encrypted_columns'].
  Returns a new dict ready for table.add_row(**prepared) or row.update(**prepared).
  """
  t_name, policy = _get_policy(table_name)
  prepared = dict(data)

  if t_name == "users":
    for lc_col in ("email", "user_name"):
      if (
          lc_col in prepared
          and prepared[lc_col] is not None
          and not is_encrypted_value(prepared[lc_col])
      ):
        prepared[lc_col] = str(prepared[lc_col]).strip().lower()

  user_col = policy.get("hash_user_column")
  email_hash_col = policy.get("hash_email_column")
  username_hash_col = policy.get("hash_username_column")
  enc_cols = policy.get("encrypted_columns", [])
  user_hash = None

  if user_col:
    raw_user = user_or_id if user_or_id is not None else prepared.get(user_col)
    if raw_user is not None:
      user_hash = hash_user_id(raw_user)
      prepared[user_col] = user_hash

  bind_user = None
  if policy.get("bind_to_user"):
    has_values_to_encrypt = any(
        col in prepared
        and prepared[col] is not None
        and not is_encrypted_value(prepared[col])
        for col in enc_cols
    )
    if has_values_to_encrypt and user_hash is None:
      raise ValueError(
          f"'{t_name}' requires user_or_id (or '{user_col}' in data) "
          "to bind encrypted columns."
      )
    bind_user = user_hash

  if email_hash_col and "email" in prepared and prepared["email"] is not None:
    raw_email = prepared["email"]
    plain_email = (
        decrypt_value(t_name, "email", raw_email, user_or_id=bind_user)
        if is_encrypted_value(raw_email)
        else raw_email
    )
    if plain_email is not None and str(plain_email).strip():
      prepared[email_hash_col] = hash_email(plain_email)

  if (
      username_hash_col
      and "user_name" in prepared
      and prepared["user_name"] is not None
  ):
    raw_username = prepared["user_name"]
    plain_username = (
        decrypt_value(t_name, "user_name", raw_username, user_or_id=bind_user)
        if is_encrypted_value(raw_username)
        else raw_username
    )
    if plain_username is not None and str(plain_username).strip():
      prepared[username_hash_col] = hash_user_id(plain_username)

  for col in enc_cols:
    if col in prepared and prepared[col] is not None:
      if not is_encrypted_value(prepared[col]):
        prepared[col] = encrypt_value(
            t_name, col, prepared[col], user_or_id=bind_user
        )

  return prepared


def decrypt_row(table_name, row, user_or_id=None, allow_plaintext_legacy=False):
  """
  Converts an Anvil row to a dict and decrypts any configured encrypted_columns.
  If user_or_id is supplied on a user-bound table, also verifies row ownership.
  """
  if row is None:
    return None

  t_name, policy = _get_policy(table_name)
  result = dict(row)

  user_col = policy.get("hash_user_column")
  bind_user = None

  if policy.get("bind_to_user") and user_col:
    row_user_val = result.get(user_col)
    if user_or_id is not None:
      expected_hash = hash_user_id(user_or_id)
      if allow_plaintext_legacy and not is_hashed_user_id(row_user_val):
        raw_row_val = str(row_user_val or "").strip()
        if CASE_INSENSITIVE_USER_ID:
          raw_row_val = raw_row_val.lower()
        if raw_row_val != extract_raw_user_id(user_or_id):
          raise ValueError("Row ownership mismatch for the supplied user.")
      elif row_user_val != expected_hash:
        raise ValueError("Row ownership mismatch for the supplied user.")
      bind_user = expected_hash
    else:
      bind_user = row_user_val

  for col in policy.get("encrypted_columns", []):
    if col in result and result[col] is not None:
      if allow_plaintext_legacy and not is_encrypted_value(result[col]):
        continue
      result[col] = decrypt_value(
          t_name, col, result[col], user_or_id=bind_user
      )

  return result


def encrypt_table_cell(table_name, row_id, column_name, value, user_or_id=None):
  """Directly encrypts and saves a single cell in app_tables."""
  t_name, policy = _get_policy(table_name)
  c_name = _normalize_column_name(column_name)
  table = get_table(t_name)
  row = table.get_by_id(row_id)
  if row is None:
    raise ValueError(f"Row '{row_id}' not found in '{t_name}'.")

  if t_name == "users" and c_name in ("email", "user_name") and value is not None:
    value = str(value).strip().lower()

  bind_user = None
  user_col = policy.get("hash_user_column")
  if policy.get("bind_to_user") and user_col:
    bind_user = user_or_id if user_or_id is not None else row[user_col]
    if bind_user is None and value is not None:
      raise ValueError(
          f"Cannot bind encrypted value: '{t_name}.{user_col}' is empty."
      )

  updates = {c_name: encrypt_value(t_name, c_name, value, user_or_id=bind_user)}

  email_hash_col = policy.get("hash_email_column")
  if (
      email_hash_col
      and c_name == "email"
      and value is not None
      and str(value).strip()
  ):
    updates[email_hash_col] = hash_email(value)

  username_hash_col = policy.get("hash_username_column")
  if (
      username_hash_col
      and c_name == "user_name"
      and value is not None
      and str(value).strip()
  ):
    updates[username_hash_col] = hash_user_id(value)

  row.update(**updates)


def decrypt_table_cell(table_name, row_id, column_name, user_or_id=None):
  """Directly reads and decrypts a single cell from app_tables."""
  t_name, policy = _get_policy(table_name)
  c_name = _normalize_column_name(column_name)
  table = get_table(t_name)
  row = table.get_by_id(row_id)
  if row is None:
    raise ValueError(f"Row '{row_id}' not found in '{t_name}'.")

  bind_user = None
  user_col = policy.get("hash_user_column")
  if policy.get("bind_to_user") and user_col:
    row_user_hash = row[user_col]
    if user_or_id is not None:
      expected_hash = hash_user_id(user_or_id)
      if row_user_hash != expected_hash:
        raise ValueError("Row ownership mismatch for the supplied user.")
      bind_user = expected_hash
    else:
      bind_user = row_user_hash

  return decrypt_value(t_name, c_name, row[c_name], user_or_id=bind_user)


# ==============================================================================
# MIGRATION HELPERS (SAFE / IDEMPOTENT)
# ==============================================================================


def migrate_table(table_name, dry_run=True):
  """
  Safely converts existing rows in table_name:
  1. Hashes unhashed values in hash_user_column.
  2. Populates hash_email_column (e.g., Users.email_hash) from email.
  3. Populates hash_username_column (e.g., Users.user_name_hash) from user_name.
  4. Lowercases Users.email / Users.user_name and encrypts unencrypted values.
  Run with dry_run=True first to inspect counts before committing changes.
  """
  t_name, policy = _get_policy(table_name)
  table = get_table(t_name)

  user_col = policy.get("hash_user_column")
  email_hash_col = policy.get("hash_email_column")
  username_hash_col = policy.get("hash_username_column")
  enc_cols = policy.get("encrypted_columns", [])
  bind_to_user = policy.get("bind_to_user", False)

  stats = {
      "table": t_name,
      "dry_run": dry_run,
      "rows_scanned": 0,
      "rows_updated": 0,
      "users_hashed": 0,
      "emails_hashed": 0,
      "usernames_hashed": 0,
      "fields_encrypted": 0,
  }

  for row in table.search():
    stats["rows_scanned"] += 1
    updates = {}

    user_hash = None
    if user_col:
      current_user_val = row[user_col]
      if current_user_val is not None:
        if is_hashed_user_id(current_user_val):
          user_hash = current_user_val
        else:
          user_hash = hash_user_id(current_user_val)
          updates[user_col] = user_hash
          stats["users_hashed"] += 1

    bind_user = user_hash if bind_to_user else None

    if email_hash_col:
      raw_email = row["email"]
      if raw_email is not None:
        plain_email = (
            decrypt_value(t_name, "email", raw_email, user_or_id=bind_user)
            if is_encrypted_value(raw_email)
            else raw_email
        )
        if plain_email is not None and str(plain_email).strip():
          expected_emh = hash_email(plain_email)
          if row[email_hash_col] != expected_emh:
            updates[email_hash_col] = expected_emh
            stats["emails_hashed"] += 1

    if username_hash_col:
      raw_username = row["user_name"]
      if raw_username is not None:
        plain_username = (
            decrypt_value(
                t_name, "user_name", raw_username, user_or_id=bind_user
            )
            if is_encrypted_value(raw_username)
            else raw_username
        )
        if plain_username is not None and str(plain_username).strip():
          expected_uh = hash_user_id(plain_username)
          if row[username_hash_col] != expected_uh:
            updates[username_hash_col] = expected_uh
            stats["usernames_hashed"] += 1

    for col in enc_cols:
      val = row[col]
      if val is not None and not is_encrypted_value(val):
        if t_name == "users" and col in ("email", "user_name"):
          val = str(val).strip().lower()
        updates[col] = encrypt_value(t_name, col, val, user_or_id=bind_user)
        stats["fields_encrypted"] += 1

    if updates:
      stats["rows_updated"] += 1
      if not dry_run:
        row.update(**updates)

  return stats


def migrate_typed_column_to_text(
    table_name, source_col_name, temp_text_col_name, dry_run=True
):
  """
  Copies and encrypts values from an existing Date/Number column (source_col_name)
  into a new Text column (temp_text_col_name), binding the ciphertext to
  source_col_name so decryption works seamlessly after you rename the column.
  """
  t_name, policy = _get_policy(table_name)
  table = get_table(t_name)

  user_col = policy.get("hash_user_column")
  bind_to_user = policy.get("bind_to_user", False)

  stats = {
      "table": t_name,
      "source_col": source_col_name,
      "temp_col": temp_text_col_name,
      "dry_run": dry_run,
      "rows_scanned": 0,
      "fields_converted": 0,
  }

  for row in table.search():
    stats["rows_scanned"] += 1
    val = row[source_col_name]
    existing_temp = row[temp_text_col_name]

    if val is None or (
        existing_temp is not None and is_encrypted_value(existing_temp)
    ):
      continue

    bind_user = None
    if bind_to_user and user_col and row[user_col] is not None:
      bind_user = hash_user_id(row[user_col])

    encrypted = encrypt_value(
        t_name, source_col_name, val, user_or_id=bind_user
    )
    stats["fields_converted"] += 1
    if not dry_run:
      row[temp_text_col_name] = encrypted

  return stats


@anvil.server.background_task
def migrate_table_background(
    table_name,
    dry_run=True,
    batch_size=250,
    limit_rows=None,
    log_every=1000,
):
  """
  Background migration for large tables (e.g., mapitems_test, map_user_lookup).
  Uses fetch_only, cached pepper, and tables.batch_update.
  Idempotent: skips already-hashed user IDs and already-encrypted columns.
  """
  t_name, policy = _get_policy(table_name)
  table = get_table(t_name)

  user_col = policy.get("hash_user_column")
  email_hash_col = policy.get("hash_email_column")
  username_hash_col = policy.get("hash_username_column")
  enc_cols = policy.get("encrypted_columns", [])
  bind_to_user = policy.get("bind_to_user", False)

  pepper_bytes = _get_pepper_bytes()

  def _fast_hash_user(val):
    if isinstance(val, str) and is_hashed_user_id(val):
      return val
    raw_id = extract_raw_user_id(val)
    digest = hmac.new(
        pepper_bytes, raw_id.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"{USER_HASH_PREFIX}{digest}"

  def _fast_hash_email(val):
    if isinstance(val, str) and is_hashed_email(val):
      return val
    normalized = str(val).strip().lower()
    digest = hmac.new(
        pepper_bytes, f"email:{normalized}".encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"{EMAIL_HASH_PREFIX}{digest}"

  cols_to_fetch = list(enc_cols)
  if user_col and user_col not in cols_to_fetch:
    cols_to_fetch.append(user_col)
  if email_hash_col:
    for c in ("email", email_hash_col):
      if c not in cols_to_fetch:
        cols_to_fetch.append(c)
  if username_hash_col:
    for c in ("user_name", username_hash_col):
      if c not in cols_to_fetch:
        cols_to_fetch.append(c)

  search_iter = (
      table.search(q.fetch_only(*cols_to_fetch))
      if cols_to_fetch
      else table.search()
  )

  stats = {
      "table": t_name,
      "dry_run": dry_run,
      "rows_scanned": 0,
      "rows_updated": 0,
      "users_hashed": 0,
      "emails_hashed": 0,
      "usernames_hashed": 0,
      "fields_encrypted": 0,
  }
  anvil.server.task_state.update(stats)

  start_ts = time.time()
  pending_batch = []

  def _flush_batch():
    if not pending_batch or dry_run:
      pending_batch.clear()
      return
    with tables.batch_update:
      for row_obj, upd in pending_batch:
        row_obj.update(**upd)
    pending_batch.clear()

  for row in search_iter:
    if limit_rows is not None and stats["rows_scanned"] >= limit_rows:
      break

    stats["rows_scanned"] += 1
    updates = {}

    user_hash = None
    if user_col:
      current_user_val = row[user_col]
      if current_user_val is not None:
        if is_hashed_user_id(current_user_val):
          user_hash = current_user_val
        else:
          user_hash = _fast_hash_user(current_user_val)
          updates[user_col] = user_hash
          stats["users_hashed"] += 1

    bind_user = user_hash if bind_to_user else None

    if email_hash_col:
      raw_email = row["email"]
      if raw_email is not None:
        plain_email = (
            decrypt_value(t_name, "email", raw_email, user_or_id=bind_user)
            if is_encrypted_value(raw_email)
            else raw_email
        )
        if plain_email is not None and str(plain_email).strip():
          expected_emh = _fast_hash_email(plain_email)
          if row[email_hash_col] != expected_emh:
            updates[email_hash_col] = expected_emh
            stats["emails_hashed"] += 1

    if username_hash_col:
      raw_username = row["user_name"]
      if raw_username is not None:
        plain_username = (
            decrypt_value(
                t_name, "user_name", raw_username, user_or_id=bind_user
            )
            if is_encrypted_value(raw_username)
            else raw_username
        )
        if plain_username is not None and str(plain_username).strip():
          expected_uh = _fast_hash_user(plain_username)
          if row[username_hash_col] != expected_uh:
            updates[username_hash_col] = expected_uh
            stats["usernames_hashed"] += 1

    for col in enc_cols:
      val = row[col]
      if val is not None and not is_encrypted_value(val):
        if t_name == "users" and col in ("email", "user_name"):
          val = str(val).strip().lower()
        updates[col] = encrypt_value(t_name, col, val, user_or_id=bind_user)
        stats["fields_encrypted"] += 1

    if updates:
      stats["rows_updated"] += 1
      if not dry_run:
        pending_batch.append((row, updates))
        if len(pending_batch) >= batch_size:
          _flush_batch()

    if log_every and stats["rows_scanned"] % log_every == 0:
      elapsed = time.time() - start_ts
      anvil.server.task_state.update(stats)
      print(
          f"[migrate:{t_name}] scanned={stats['rows_scanned']:,}, "
          f"updated={stats['rows_updated']:,}, "
          f"users_hashed={stats['users_hashed']:,}, "
          f"usernames_hashed={stats['usernames_hashed']:,}, "
          f"fields_encrypted={stats['fields_encrypted']:,} "
          f"({elapsed:.1f}s)",
          flush=True,
      )

  _flush_batch()
  elapsed = round(time.time() - start_ts, 1)
  stats["elapsed_seconds"] = elapsed
  anvil.server.task_state.update(stats)
  print(f"[migrate:{t_name}] DONE in {elapsed}s -> {stats}", flush=True)
  return stats


def start_migrate_table_bg(
    table_name,
    dry_run=True,
    batch_size=250,
    limit_rows=None,
    log_every=1000,
):
  """Launches migrate_table_background from the Server Console or server code."""
  return anvil.server.launch_background_task(
      "migrate_table_background",
      table_name=table_name,
      dry_run=dry_run,
      batch_size=batch_size,
      limit_rows=limit_rows,
      log_every=log_every,
  )
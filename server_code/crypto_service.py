import base64
from datetime import date, datetime
import hashlib
import hmac
import json
import anvil
import anvil.secrets
import anvil.users
from anvil.tables import app_tables


# ==============================================================================
# CONFIGURATION
# ==============================================================================

PEPPER_SECRET_NAME = "user_hash_pepper"
ENCRYPTION_KEY_NAME = "data_encryption_key"

USER_HASH_PREFIX = "uh_"
CIPHER_PREFIX = "enc_v1:"

# Supported options: "user_name", "row_id", "email"
USER_ROW_IDENTIFIER = "user_name"
CASE_INSENSITIVE_USER_ID = True

# Central registry of tables and columns to encrypt.
# Add column names to "encrypted_columns" whenever you decide what to encrypt.
ENCRYPTION_POLICY = {
    "map_user_lookup": {
        "hash_user_column": "user",
        "bind_to_user": True,
        "encrypted_columns": [],
    },
    "mapitems_test": {
        "hash_user_column": "user",
        "bind_to_user": True,
        "encrypted_columns": [],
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
        "encrypted_columns": [],
    },
    "user_profile_have": {
        "hash_user_column": "user",
        "bind_to_user": True,
        "encrypted_columns": [],
    },
    "users": {
        "hash_user_column": None,
        "bind_to_user": False,
        "encrypted_columns": [
            # Do NOT add "email" or "user_name" here.
            # Example later: "first_name", "last_name", "mobile_phone",
        ],
    },
}


# ==============================================================================
# OBJECTIVE 1: USER ID HASHING (HMAC-SHA256)
# ==============================================================================

def _get_pepper_bytes():
  pepper = anvil.secrets.get_secret(PEPPER_SECRET_NAME)
  if not pepper:
    raise ValueError(f"App Secret '{PEPPER_SECRET_NAME}' is missing or empty.")
  return pepper.encode("utf-8")


def is_hashed_user_id(value):
  return isinstance(value, str) and value.startswith(USER_HASH_PREFIX)


def extract_raw_user_id(user_or_id):
  """Accepts an Anvil Users row or a string identifier and normalizes it."""
  if user_or_id is None:
    raise ValueError("user_or_id cannot be None.")

  if hasattr(user_or_id, "get_id") and callable(user_or_id.get_id):
    if USER_ROW_IDENTIFIER == "user_name":
      raw = user_or_id["user_name"]
      if not raw:
        raise ValueError("User row has no user_name.")
      raw = str(raw).strip()
      return raw.lower() if CASE_INSENSITIVE_USER_ID else raw
    if USER_ROW_IDENTIFIER == "email":
      email = user_or_id["email"]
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
  """
  if isinstance(user_or_id, str) and is_hashed_user_id(user_or_id):
    return user_or_id

  raw_id = extract_raw_user_id(user_or_id)
  digest = hmac.new(
      _get_pepper_bytes(),
      raw_id.encode("utf-8"),
      hashlib.sha256,
  ).hexdigest()
  return f"{USER_HASH_PREFIX}{digest}"


def get_current_user_hash(require_login=True):
  """Convenience helper for Server Modules to get the logged-in user's hash."""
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
    if value.name == "encrypted.bin" and value.content_type == "application/octet-stream":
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

  raw_ciphertext = token[len(CIPHER_PREFIX):]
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
  - Hashes the configured user column (using user_or_id or data[user_col]).
  - Encrypts all columns configured in ENCRYPTION_POLICY[table_name]['encrypted_columns'].
  Returns a new dict ready for table.add_row(**prepared) or row.update(**prepared).
  """
  t_name, policy = _get_policy(table_name)
  prepared = dict(data)

  user_col = policy.get("hash_user_column")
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
        col in prepared and prepared[col] is not None and not is_encrypted_value(prepared[col])
        for col in enc_cols
    )
    if has_values_to_encrypt and user_hash is None:
      raise ValueError(
          f"'{t_name}' requires user_or_id (or '{user_col}' in data) "
          "to bind encrypted columns."
      )
    bind_user = user_hash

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

  bind_user = None
  user_col = policy.get("hash_user_column")
  if policy.get("bind_to_user") and user_col:
    bind_user = user_or_id if user_or_id is not None else row[user_col]
    if bind_user is None and value is not None:
      raise ValueError(f"Cannot bind encrypted value: '{t_name}.{user_col}' is empty.")

  row[c_name] = encrypt_value(t_name, c_name, value, user_or_id=bind_user)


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
# MIGRATION HELPER (SAFE / IDEMPOTENT)
# ==============================================================================

def migrate_table(table_name, dry_run=True):
  """
  Safely converts existing rows in table_name:
  1. Hashes unhashed values in hash_user_column.
  2. Encrypts unencrypted values in encrypted_columns.
  Run with dry_run=True first to inspect counts before committing changes.
  """
  t_name, policy = _get_policy(table_name)
  table = get_table(t_name)

  user_col = policy.get("hash_user_column")
  enc_cols = policy.get("encrypted_columns", [])
  bind_to_user = policy.get("bind_to_user", False)

  stats = {
      "table": t_name,
      "dry_run": dry_run,
      "rows_scanned": 0,
      "rows_updated": 0,
      "users_hashed": 0,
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

    for col in enc_cols:
      val = row[col]
      if val is not None and not is_encrypted_value(val):
        updates[col] = encrypt_value(t_name, col, val, user_or_id=bind_user)
        stats["fields_encrypted"] += 1

    if updates:
      stats["rows_updated"] += 1
      if not dry_run:
        row.update(**updates)

  return stats
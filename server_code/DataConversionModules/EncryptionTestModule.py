import anvil.files
from anvil.files import data_files
from ..MapUserModule import require_admin_or_password
import json
import anvil.secrets
import anvil.server
import anvil.tables as tables
from anvil.tables import app_tables


KEY_NAME = "encryption_key"


@anvil.server.callable
@require_admin_or_password
def encrypt_and_save(user, unencrypted_value):
  if not user:
    raise ValueError("User cannot be empty.")
  if unencrypted_value is None or unencrypted_value == "":
    raise ValueError("Unencrypted value cannot be empty.")

  # Bind the user to the value inside an AES-GCM authenticated payload
  payload = json.dumps({
      "user": user,
      "value": unencrypted_value,
  })
  encrypted_value = anvil.secrets.encrypt_with_key(KEY_NAME, payload)

  # Create a new record in Encrypt_test
  row = app_tables.encrypt_test.add_row(
      user=user,
      value=unencrypted_value,
      encrypted_value=encrypted_value,
      decrypted_value=None,
  )

  return {
      "row_id": row.get_id(),
      "user": user,
      "unencrypted_value": unencrypted_value,
      "encrypted_value": encrypted_value,
  }


@anvil.server.callable
@require_admin_or_password
def decrypt_and_save(user, encrypted_value, row_id=None):
  if not user:
    raise ValueError("User cannot be empty.")
  if not encrypted_value:
    raise ValueError("Encrypted value cannot be empty.")

  # Decrypt the payload (raises SecretError if tampered with or invalid)
  try:
    decrypted_json = anvil.secrets.decrypt_with_key(KEY_NAME, encrypted_value)
  except anvil.secrets.SecretError:
    raise ValueError("Invalid or tampered encrypted value.")

  payload = json.loads(decrypted_json)

  # Enforce that the user matches the user bound to the encrypted value
  if payload.get("user") != user:
    raise ValueError("User mismatch: this encrypted value is bound to a different user.")

  decrypted_value = payload["value"]

  # Locate the record in Encrypt_test and store decrypted_value
  row = None
  if row_id:
    try:
      row = app_tables.encrypt_test.get_by_id(row_id)
    except Exception:
      row = None

  if row is None:
    # Fallback lookup if the user pasted an encrypted_value manually
    matches = list(
        app_tables.encrypt_test.search(user=user, encrypted_value=encrypted_value)
    )
    if matches:
      row = matches[-1]

  if row is None:
    raise ValueError("No matching record found in Encrypt_test.")

  row["decrypted_value"] = decrypted_value
  return decrypted_value
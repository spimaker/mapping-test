import anvil.files
from anvil.files import data_files
from datetime import date, datetime, timezone
import anvil
from . import crypto_service


def run_smoke_tests():
  # 1. User hashing consistency & idempotency
  h1 = crypto_service.hash_user_id("jarea")
  h2 = crypto_service.hash_user_id("Jarea")
  h3 = crypto_service.hash_user_id(h1)  # Should not double-hash
  assert h1.startswith("uh_")
  assert h1 == h2 == h3, "User hash consistency failed"

  # 2. Encrypt & decrypt across supported types
  samples = [
      ("mapitems_test", "address_1", "4536 Basalt Road"),
      ("user_profile", "birth_date", date(1990, 5, 14)),
      ("mapitems_test", "date_time", datetime(2026, 1, 15, 12, 30, tzinfo=timezone.utc)),
      ("mapitems_test", "latitude", 28.45812),
      ("user_profile", "qr_code", anvil.BlobMedia("text/plain", b"qr-bytes", name="qr.txt")),
  ]

  for table_name, col_name, original in samples:
    cipher = crypto_service.encrypt_value(table_name, col_name, original, user_or_id="jarea")
    restored = crypto_service.decrypt_value(table_name, col_name, cipher, user_or_id="jarea")
    if isinstance(original, anvil.Media):
      assert restored.get_bytes() == original.get_bytes()
      assert restored.name == original.name
    else:
      assert restored == original, f"Mismatch for {table_name}.{col_name}"

  # 3. Verify cross-column, cross-table, and cross-user binding block tampering
  cipher = crypto_service.encrypt_value("mapitems_test", "address_1", "Secret St", user_or_id="jarea")

  for bad_call in [
      lambda: crypto_service.decrypt_value("mapitems_test", "address_2", cipher, user_or_id="jarea"),
      lambda: crypto_service.decrypt_value("user_profile", "address_1", cipher, user_or_id="jarea"),
      lambda: crypto_service.decrypt_value("mapitems_test", "address_1", cipher, user_or_id="other_user"),
  ]:
    try:
      bad_call()
      raise AssertionError("Expected binding check to fail, but decryption succeeded!")
    except ValueError:
      pass

  print("All crypto_service smoke tests passed!")
  return True
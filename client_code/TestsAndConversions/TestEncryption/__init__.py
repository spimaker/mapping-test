from ._anvil_designer import TestEncryptionTemplate
from anvil import *
import anvil.server


class TestEncryption(TestEncryptionTemplate):
  def __init__(self, **properties):
    self.init_components(**properties)
    self.current_row_id = None

  def encrypt_button_click(self, **event_args):
    user = (self.user.text or "").strip()
    unencrypted_value = self.unencrypted_value.text or ""

    # Clear any remaining value in decrypted_value
    self.decrypted_value.text = ""

    try:
      result = anvil.server.call(
          "encrypt_and_save", user, unencrypted_value
      )
      self.current_row_id = result["row_id"]

      # Display user, unencrypted value, and encrypted_value on the layout
      self.user.text = result["user"]
      self.unencrypted_value.text = result["unencrypted_value"]
      self.encrypted_value.text = result["encrypted_value"]
    except Exception as e:
      alert(f"Encryption failed: {e}")

  def decrypt_button_click(self, **event_args):
    user = (self.user.text or "").strip()
    encrypted_value = (self.encrypted_value.text or "").strip()

    try:
      decrypted_value = anvil.server.call(
          "decrypt_and_save", user, encrypted_value, self.current_row_id
      )
      # Display the decrypted value on the layout
      self.decrypted_value.text = decrypted_value
    except Exception as e:
      self.decrypted_value.text = ""
      alert(f"Decryption failed: {e}")
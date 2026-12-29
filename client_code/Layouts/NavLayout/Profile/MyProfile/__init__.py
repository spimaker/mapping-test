from ._anvil_designer import MyProfileTemplate
from anvil import *
from anvil.designer import in_designer
import anvil.server
from Mapping_Test.PrivacyOptions import (
    DEFAULT_PRIVACY,
    PRIVACY_OPTIONS,
    VALID_PRIVACY_VALUES,
)

try:
  from ....Layouts.NavLayout import get_active_nav_layout
except Exception:
  get_active_nav_layout = None


class MyProfile(MyProfileTemplate):

  def __init__(self, **properties):
    super().__init__(**properties)
    self._pending_avatar = None

    self._privacy_dropdowns = {
        "avatar": self.avatar_privacy_dd,
        "email": self.email_privacy_dd,
        "first_name": self.first_name_privacy_dd,
        "last_name": self.last_name_privacy_dd,
        "mobile_phone": self.mobile_phone_privacy_dd,
        "pronouns": self.pronouns_privacy_dd,
        "birth_date": self.birth_date_privacy_dd,
        "header_statement": self.header_statement_privacy_dd,
        "nudity_means": self.nudity_means_privacy_dd,
    }

    for dd in self._privacy_dropdowns.values():
      dd.items = PRIVACY_OPTIONS
      dd.selected_value = DEFAULT_PRIVACY

    if not in_designer:
      self._load_profile()

  def _load_profile(self):
    try:
      data = anvil.server.call("get_my_profile")
    except Exception as e:
      self.save_status_label.text = f"Could not load profile: {e}"
      return

    if not data:
      self.save_status_label.text = "Please log in to edit your profile."
      return

    self.user_name_value_lbl.text = data.get("user_name") or ""
    self.email_value_lbl.text = data.get("email") or ""
    self.first_name_tb.text = data.get("first_name") or ""
    self.last_name_tb.text = data.get("last_name") or ""
    self.mobile_phone_tb.text = data.get("mobile_phone") or ""
    self.pronouns_tb.text = data.get("pronouns") or ""
    self.birth_date_dp.date = data.get("birth_date")
    self.header_statement_tb.text = data.get("header_statement") or ""
    self.nudity_means_ta.text = data.get("nudity_means") or ""

    if data.get("avatar") is not None:
      self.avatar_preview_img.source = data["avatar"]

    privacy = data.get("privacy_settings") or {}
    for field_key, dd in self._privacy_dropdowns.items():
      saved_val = privacy.get(field_key, DEFAULT_PRIVACY)
      dd.selected_value = (
          saved_val if saved_val in VALID_PRIVACY_VALUES else DEFAULT_PRIVACY
      )

  @handle("avatar_uploader", "change")
  def avatar_uploader_change(self, file, **event_args):
    if file is not None:
      self._pending_avatar = file
      self.avatar_preview_img.source = file

  @handle("save_profile_btn", "click")
  def save_profile_btn_click(self, **event_args):
    self.save_profile_btn.enabled = False
    self.save_status_label.text = "Saving..."
    try:
      profile_data = {
          "first_name": self.first_name_tb.text or "",
          "last_name": self.last_name_tb.text or "",
          "mobile_phone": self.mobile_phone_tb.text or "",
          "pronouns": self.pronouns_tb.text or "",
          "birth_date": self.birth_date_dp.date,
          "header_statement": self.header_statement_tb.text or "",
          "nudity_means": self.nudity_means_ta.text or "",
      }
      privacy_updates = {
          key: (dd.selected_value or DEFAULT_PRIVACY)
          for key, dd in self._privacy_dropdowns.items()
      }

      res = anvil.server.call(
          "save_my_profile",
          profile_data,
          privacy_updates=privacy_updates,
          avatar_media=self._pending_avatar,
      )
      if res and res.get("status") == "success":
        self._pending_avatar = None
        self.save_status_label.text = "Saved!"
        Notification("Profile saved!").show()

        nav = getattr(self, "layout", None)
        if nav is None and callable(get_active_nav_layout):
          nav = get_active_nav_layout()
        if nav is not None and hasattr(nav, "refresh_auth_links"):
          nav.refresh_auth_links()
      else:
        msg = (res or {}).get("message", "Could not save profile.")
        self.save_status_label.text = msg
        alert(msg, title="Save Failed")
    except Exception as e:
      self.save_status_label.text = f"Error: {e}"
      alert(f"Error saving profile: {e}", title="Error")
    finally:
      self.save_profile_btn.enabled = True
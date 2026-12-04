from anvil import alert, open_form
import anvil.server

LOGIN_FORM = "Layouts.NavLayout.Login_register"

PROTECTED_LAYOUTS = {
  "Layouts.NavLayout.Profile",
  "Layouts.NavLayout.Profile.HaveDone",
  "Layouts.NavLayout.Profile.QRCode",
  "Layouts.NavLayout.Logout",
}
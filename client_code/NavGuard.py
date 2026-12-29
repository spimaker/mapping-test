from anvil import alert, open_form
import anvil.server

LOGIN_FORM = "Layouts.NavLayout.Login_register"

PROTECTED_LAYOUTS = {
    "Layouts.NavLayout.Profile",
  "Layouts.NavLayout.Profile.MyProfile",
    "Layouts.NavLayout.Profile.HaveDone",
    "Layouts.NavLayout.Profile.QRCode",
    "Layouts.NavLayout.Logout",
}


def require_login(
    form_name=None,
    message="You must be logged in to access this page.",
):
  """Checks MapUserModule.is_user_logged_in() and shows Login Required alert if not."""
  if form_name is not None and form_name not in PROTECTED_LAYOUTS:
    return True

  if anvil.server.call("is_user_logged_in"):
    return True

  go_to_login = alert(
      message,
      title="Login Required",
      buttons=[("Log In / Register", True), ("Cancel", False)],
  )
  if go_to_login:
    open_form(LOGIN_FORM)
  return False


def open_layout(form_name, **properties):
  """Use instead of open_form() for protected layouts."""
  if require_login(form_name):
    open_form(form_name, **properties)
    return True
  return False
2
from ._anvil_designer import ConversionProcessesTemplate
from anvil import Notification, TextBox, alert
from anvil.designer import in_designer
import anvil
import anvil.server
import anvil.tables as tables
import anvil.tables.query as q
from anvil.tables import app_tables


class ConversionProcesses(ConversionProcessesTemplate):

  def __init__(self, **properties):
    # Set Form properties and Data Bindings
    self.init_components(**properties)
    self.use_test_table = True
    self._startup_prompt_shown = False
    self._active_batch_task_id = None
    self._last_batch_added_ids = None
    self.set_event_handler("show", self._on_form_show)

  def _on_form_show(self, **event_args):
    if in_designer or self._startup_prompt_shown:
      return
    self._startup_prompt_shown = True
    if self._ensure_admin_access():
      self._refresh_cron_status()
    else:
      if hasattr(self, "cron_status_label"):
        self.cron_status_label.text = "Locked — enter admin password to run protected processes."

  def _ensure_admin_access(self):
    """Allows action if logged in as admin or admin_password was unlocked this session."""
    if anvil.server.call("is_admin_authorized"):
      return True

    pw_box = TextBox(hide_text=True, placeholder="Enter admin password")
    ok = alert(
        content=pw_box,
        title="Admin Authorization Required",
        buttons=[("Unlock", True), ("Cancel", False)],
    )
    if not ok:
      return False

    res = anvil.server.call("unlock_admin_session", pw_box.text or "")
    if res.get("authorized"):
      Notification("Admin tools unlocked for this session.").show()
      return True

    alert(res.get("message", "Invalid admin password."), title="Access Denied")
    return False

  def admin_unlock_button_click(self, **event_args):
    if anvil.server.call("is_admin_authorized"):
      lock_it = alert(
          "Admin session is currently unlocked.",
          title="Admin Session Active",
          buttons=[("Lock Session", True), ("Keep Unlocked", False)],
      )
      if lock_it:
        anvil.server.call("clear_admin_authorized")
        if hasattr(self, "cron_status_label"):
          self.cron_status_label.text = "Admin session locked."
        Notification("Admin session locked.").show()
    else:
      if self._ensure_admin_access():
        self._refresh_cron_status()

  def _refresh_cron_status(self):
    if not anvil.server.call("is_admin_authorized"):
      return None
    status = anvil.server.call(
        "get_non_us_cron_status",
        batch_task_id=self._active_batch_task_id,
    )
    enabled_txt = "ENABLED (runs every 5 min)" if status["cron_enabled"] else "STOPPED / PAUSED"
    running_txt = " | Running now" if status["cron_lock_active"] else ""
    last_txt = f" | Last completed: {status['last_completed_at']}" if status["last_completed_at"] else ""
    if hasattr(self, "cron_status_label"):
      self.cron_status_label.text = f"Cron Status: {enabled_txt}{running_txt}{last_txt}"
    return status

  def stop_cron_button_click(self, **event_args):
    """Interrupts any running cron/batch task and pauses future 5-minute cron runs."""
    if not self._ensure_admin_access():
      return
    res = anvil.server.call("stop_non_us_cron", kill_batch_too=True)
    if hasattr(self, "cron_poll_timer"):
      self.cron_poll_timer.interval = 0
    self._refresh_cron_status()
    if hasattr(self, "cron_output_area"):
      self.cron_output_area.text = res["message"]
    Notification(res["message"], style="warning").show()

  def enable_cron_button_click(self, **event_args):
    if not self._ensure_admin_access():
      return
    res = anvil.server.call("enable_non_us_cron")
    self._refresh_cron_status()
    Notification(res["message"], style="success").show()

  def run_100_test_button_click(self, **event_args):
    """Runs the random non-US address process 100 times outside the cron."""
    if not self._ensure_admin_access():
      return
    self.run_100_test_button.enabled = False
    try:
      res = anvil.server.call("start_non_us_random_batch", count=100)
      self._active_batch_task_id = res["task_id"]
      self._last_batch_added_ids = None
      if hasattr(self, "cron_output_area"):
        self.cron_output_area.text = f"{res['message']}\nPolling progress..."
      if hasattr(self, "cron_poll_timer"):
        self.cron_poll_timer.interval = 3
    except Exception as e:
      self.run_100_test_button.enabled = True
      alert(f"Error starting 100x batch: {e}", title="Error")

  def cron_poll_timer_tick(self, **event_args):
    if not self._active_batch_task_id:
      self.cron_poll_timer.interval = 0
      return
    status = self._refresh_cron_status()
    batch = (status or {}).get("batch") or {}
    state = batch.get("state") or {}
    completed = state.get("completed", 0)
    target = state.get("target", 100)
    err_cnt = state.get("error_count", 0)
    elapsed = state.get("elapsed_sec", 0)

    if hasattr(self, "cron_output_area"):
      self.cron_output_area.text = (
          f"100x Batch Status: {state.get('status', 'running')}\n"
          f"Added: {completed}/{target} | Errors: {err_cnt} | Elapsed: {elapsed}s"
      )

    if not batch.get("is_running"):
      self.cron_poll_timer.interval = 0
      self.run_100_test_button.enabled = True
      self._last_batch_added_ids = state.get("added_ids") or None
      self._active_batch_task_id = None
      self.verify_100_button_click()

  def verify_100_button_click(self, **event_args):
    if not self._ensure_admin_access():
      return
    report = anvil.server.call(
        "verify_recent_non_us_map_items",
        added_ids=self._last_batch_added_ids,
        limit=100,
    )
    lines = [
        f"Checked: {report['total_checked']} records",
        f"Non-US country_code OK: {report['non_us_ok']}/{report['total_checked']}",
        f"User hashed (uh_...) OK: {report['user_hashed_ok']}/{report['total_checked']}",
        f"address_1 encrypted OK: {report['address_1_encrypted_ok']}/{report['total_checked']}",
        f"address_2 encrypted OK: {report['address_2_encrypted_ok']}/{report['total_checked']}",
        f"formatted_address encrypted OK: {report['formatted_address_encrypted_ok']}/{report['total_checked']}",
        f"Decryption verified OK: {report['decrypt_ok']}/{report['total_checked']}",
        f"Countries ({len(report['distinct_countries'])}): {', '.join(report['distinct_countries'])}",
        "",
        "--- Sample Records (Decrypted) ---",
    ]
    for p in report.get("previews", []):
      lines.append(str(p))
    if hasattr(self, "cron_output_area"):
      self.cron_output_area.text = "\n".join(lines)

  def sync_countries_button_click(self, **event_args):
    """Triggered when 'DataHub Countries' button is clicked."""
    if not self._ensure_admin_access():
      return
    try:
      print("Calling server function to populate DataHub countries...")
      result = anvil.server.call("populate_datahub_countries")
      alert(result, title="DataHub Countries")
    except Exception as e:
      alert(f"Error populating countries: {e}", title="Error")

  def button_1_click(self, **event_args):
    """Triggered when 'Harvest Postal Codes' button is clicked."""
    if not self._ensure_admin_access():
      return
    target_code = self.Country_Code.text.strip().upper() if self.Country_Code.text else ""
    state_code = self.State_Code.text.strip().upper() if self.State_Code.text else None

    if not target_code:
      alert("Please enter a valid Country Code in the input box.", title="Validation Error")
      return

    try:
      print(f"Launching background postal code harvest for Country: {target_code}, State: {state_code}")
      task = anvil.server.call("start_harvest_background", target_code=target_code, state_code=state_code)
      alert(f"Postal code harvest background task started successfully for {target_code}!", title="Background Task Launched")
    except Exception as e:
      alert(f"Error starting postal code harvest: {e}", title="Error")

  def Sql_query_button_click(self, **event_args):
    """Sends the Data Table name and SQL query to the server and displays the reply in SQL_Reply."""
    if not self._ensure_admin_access():
      return
    table_name = self.Data_Table.text
    query_text = self.SQL_Query_Entry.text

    if not table_name or not table_name.strip():
      self.SQL_Reply.text = "Error: Please enter a Data Table name."
      return

    if not query_text or not query_text.strip():
      self.SQL_Reply.text = "Error: Please enter a SQL query before executing."
      return

    try:
      self.SQL_Reply.text = f"Executing query on '{table_name.strip()}'..."
      response = anvil.server.call(
          "execute_raw_sql_query",
          table_name=table_name,
          sql_query=query_text,
      )
      self.SQL_Reply.text = str(response)
    except Exception as e:
      self.SQL_Reply.text = f"Client Error: {str(e)}"

  def Harvest_Address_click(self, **event_args):
    """Triggered when 'Harvest Address' button is clicked."""
    if not self._ensure_admin_access():
      return
    try:
      print("Launching individual postal code address harvest background task...")
      task = anvil.server.call("start_individual_harvest")
      alert("Address harvest background task started successfully!", title="Background Task Launched")
    except Exception as e:
      alert(f"Error starting address harvest: {e}", title="Error")

  def Copy_to_MapItem_Test2_click(self, **event_args):
    """Triggered when 'Copy to MapItem_Test2' button is clicked."""
    if not self._ensure_admin_access():
      return
    try:
      print("Launching entire table copy background task...")
      task = anvil.server.call("start_copy_entire_table")
      alert("Copy background task started successfully!", title="Background Task Launched")
    except Exception as e:
      alert(f"Error starting table copy: {e}", title="Error")

  def Build_summary_tables_click(self, **event_args):
    """Triggered when 'Build Summary Tables' button is clicked."""
    if not self._ensure_admin_access():
      return
    self.Build_summary_tables.enabled = False
    if hasattr(self, "status_label"):
      self.status_label.text = "Processing records and building the 5 summary tables..."

    try:
      result_message = anvil.server.call(
          "populate_all_map_summaries",
          use_test_table=self.use_test_table,
      )
      if hasattr(self, "status_label"):
        self.status_label.text = result_message
      anvil.alert(result_message, title="Migration Complete", large=False)
    except Exception as e:
      error_msg = f"Migration failed: {str(e)}"
      if hasattr(self, "status_label"):
        self.status_label.text = error_msg
      anvil.alert(error_msg, title="Error", large=False)
    finally:
      self.Build_summary_tables.enabled = True

  def Build_map_user_lookup_click(self, **event_args):
    """Triggered when the backfill button is clicked to launch the background task."""
    if not self._ensure_admin_access():
      return
    try:
      use_test = getattr(self, "use_test_table", True)
      result_message = anvil.server.call(
          "populate_map_user_lookup",
          use_test_table=use_test,
      )
      alert(content=result_message, title="Background Task Started", large=False)
    except Exception as e:
      alert(content=f"Error launching background task: {e}", title="Error", large=False)

  @anvil.handle("Get_local_data", "click")
  def get_local_data_click(self, **event_args):
    """This method is called when the button is clicked to start fresh harvesting."""
    if not self._ensure_admin_access():
      return
    task = anvil.server.call(
        "start_data_generation_task",
        start_country="MX",
        start_state_code="GUA",
        clear_tables=False,
    )

  def button_harvest_north_america_click(self, **event_args):
    """Triggered when the 'Harvest All US, CA, MX' button is clicked."""
    if not self._ensure_admin_access():
      return
    try:
      print("Launching full North American postal code harvest background task...")
      task = anvil.server.call("start_full_north_america_harvest")
      alert("Full US, CA, and MX postal code harvest started successfully in the background!", title="Background Task Launched")
    except Exception as e:
      alert(f"Error starting North American harvest: {e}", title="Error")

  def audit_north_america_button_click(self, **event_args):
    """Triggered when the audit/search button is clicked."""
    if not self._ensure_admin_access():
      return
    try:
      print("Launching North American DataHub background audit...")
      task = anvil.server.call("start_north_america_datahub_audit")
      alert("North American DataHub regional audit started successfully in the background!", title="Task Launched")
    except Exception as e:
      alert(f"Error starting audit: {e}", title="Error")

  def run_harvest_button_click(self, **event_args):
    """Launch the single-state (US - AL) test background task from a button click."""
    if not self._ensure_admin_access():
      return
    self.run_harvest_button.enabled = False
    try:
      task = anvil.server.call("start_first_state_test", "US", "AL")
      alert("Started background test harvest for US - AL. Watch the App Logs / Background Tasks for True: and False: output.")
    except Exception as e:
      alert(f"Error starting test harvest: {e}")
    finally:
      self.run_harvest_button.enabled = True

  @anvil.handle("import_geonames", "click")
  def import_geonames_click(self, **event_args):
    """This method is called when the button is clicked"""
    pass

  @anvil.handle("geonames_file_loader", "change")
  def geonames_file_loader_change(self, file, **event_args):
    """Run GeoNames TSV import when CA_Postal.txt is selected in geonames_file_loader."""
    if not file:
      alert("[CLIENT] No file selected. Please choose CA_Postal.txt in geonames_file_loader.")
      return
    if not self._ensure_admin_access():
      return

    if file.name != "CA_Postal.txt":
      print(f"[CLIENT] Warning: expected CA_Postal.txt, got {file.name!r}; proceeding anyway.")

    try:
      print("[CLIENT] Launching background import task for CA_Postal.txt...")
      res = anvil.server.call(
          "import_geonames_file",
          file,
          start_row=0,
          max_rows=None,
          max_seconds=240.0,
          log_every=10,
          use_background_task=True,
      )
      alert(f"Import response (CA_Postal.txt): {res}")
    except Exception as e:
      alert(f"Error importing CA_Postal.txt: {e}")

  def load_test_addresses_click(self, **event_args):
    """Launch full US Overpass address harvest from the beginning (skipping CA/MX)."""
    if not self._ensure_admin_access():
      return
    btn = event_args.get("sender")
    if btn:
      btn.enabled = False
    try:
      task = anvil.server.call(
          "start_geonames_harvest_test",
          limit_records=None,
          skip_first_us=22515,
          target_country="US",
      )
      task_id = task.get_id() if task and hasattr(task, "get_id") else None
      msg = (
          f"Started full US address harvest (Task: {task_id}). Check the server console for progress."
          if task_id
          else "Started full US address harvest in the background. Check the server console for progress."
      )
      anvil.Notification(msg, title="Harvest Started", style="success").show()
    except Exception as e:
      anvil.alert(f"Error starting address harvest: {e}", title="Harvest Error")
    finally:
      if btn:
        btn.enabled = True

  @anvil.handle("randomize_mapitem_dates", "click")
  def randomize_mapitem_dates_click(self, **event_args):
    """Triggered when the button is clicked to randomize MapItems_Test dates and rebuild the scorecard rollup."""
    if not self._ensure_admin_access():
      return
    try:
      result_message = anvil.server.call("start_randomize_mapitem_dates")
      alert(content=result_message, title="Background Task Started", large=False)
    except Exception as e:
      alert(content=f"Error launching background task: {e}", title="Error", large=False)

  def change_mapitem_user_click(self, **event_args):
    """Launches the background task (progress prints directly from server)"""
    if not self._ensure_admin_access():
      return
    self.change_mapitem_user.enabled = False
    self.task = anvil.server.call("start_update_mapitem_users")
    Notification("Background update started. Check console/logs for progress.").show()
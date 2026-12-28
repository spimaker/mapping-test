import anvil.files
from anvil.files import data_files
from ..MapUserModule import require_admin_or_password
import anvil.secrets
import time
import anvil.server
import anvil.tables as tables
from anvil.tables import app_tables
import pycountry
from country_state_city import Country, State


@anvil.server.callable
@require_admin_or_password
def start_copy_entire_table2():
    """Client callable to kick off the background task."""
    task = anvil.server.launch_background_task("copy_all_mapitems_task")
    return task

  
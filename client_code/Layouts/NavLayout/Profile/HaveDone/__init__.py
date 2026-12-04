from ._anvil_designer import HaveDoneTemplate
from anvil import *
import anvil.server
import anvil.users
import anvil.tables as tables
import anvil.tables.query as q
from anvil.tables import app_tables


class HaveDone(HaveDoneTemplate):
  def __init__(self, **properties):
    # Set Form properties and Data Bindings.
    super().__init__(**properties)

    # Any code you write here will run before the form opens.

  # --- When loading the profile ---
  saved_answers = profile.get('answers') or {}

  self.repeating_panel_1.items = [
    {"id": "q1", "question": "Available on weekends?", "answer": saved_answers.get("q1")},
    {"id": "q2", "question": "Willing to travel?", "answer": saved_answers.get("q2")},
    {"id": "q3", "question": "Open to evening calls?", "answer": saved_answers.get("q3")},
  ]

  # --- When the user clicks a "Save" button ---
  def save_button_click(self, **event_args):
    answers = {row['id']: row['answer'] for row in self.repeating_panel_1.items}
    anvil.server.call('save_profile_answers', answers)

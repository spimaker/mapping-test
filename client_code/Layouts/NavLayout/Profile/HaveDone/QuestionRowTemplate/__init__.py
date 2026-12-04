from ._anvil_designer import QuestionRowTemplateTemplate
from anvil import *
import anvil.server
import anvil.users
import anvil.tables as tables
import anvil.tables.query as q
from anvil.tables import app_tables


class QuestionRowTemplate(QuestionRowTemplateTemplate):
  def __init__(self, **properties):
    self.init_components(**properties)
    self.question_label.text = self.item['question']

    # Give this row a unique group_name so rows don't interfere with each other
    group = f"q_{self.item['id']}"
    saved = self.item.get('answer')

    for rb in (self.rb_yes, self.rb_no, self.rb_wont):
      rb.group_name = group
      rb.selected = (rb.value == saved)

  def option_clicked(self, **event_args):
    # Save the clicked button's value ("yes", "no", or "wont")
    self.item['answer'] = event_args['sender'].value

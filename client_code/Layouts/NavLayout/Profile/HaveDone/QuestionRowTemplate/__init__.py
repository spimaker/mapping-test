from ._anvil_designer import QuestionRowTemplateTemplate


class QuestionRowTemplate(QuestionRowTemplateTemplate):
  def __init__(self, **properties):
    self.init_components(**properties)

    self.question_label.text = self.item["text"]

    self.rb_yes.value = "yes"
    self.rb_no.value = "no"
    self.rb_wont.value = "wont"

    # Unique radio group per question row (for Classic RadioButtons)
    group = f"have_q_{self.item['question']}"
    saved = self.item.get("answer")

    for rb in (self.rb_yes, self.rb_no, self.rb_wont):
      rb.group_name = group
      rb.selected = (rb.value == saved)

  def option_clicked(self, **event_args):
    """Bind this to the 'clicked' event of rb_yes, rb_no, and rb_wont."""
    self.item["answer"] = event_args["sender"].value

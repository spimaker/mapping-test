import anvil.server
import anvil.tables
from anvil.tables import app_tables
import anvil.users
from datetime import datetime, timezone
import secrets


def _get_user_key():
  """Get the unique text identifier for the logged-in user."""
  user = anvil.users.get_user()
  if user is None:
    raise Exception("User must be logged in")
  # Swap 'user_name' for 'user_uuid' if you switch to UUIDs later
  return user["user_name"]


def _new_record_id(now, used_ids):
  """
  Generate a unique 15-digit numeric ID: YYMMDDHHMMSS + 3-digit code.
  Checks used_ids so multiple rows saved in the same second never collide.
  """
  prefix = now.strftime("%y%m%d%H%M%S")
  while True:
    suffix = secrets.randbelow(900) + 100  # 100..999
    rec_id = int(f"{prefix}{suffix}")
    if rec_id not in used_ids and app_tables.user_profile_have.get(id=rec_id) is None:
      used_ids.add(rec_id)
      return rec_id


@anvil.server.callable
def get_have_done_answers():
  """Return a plain dict of {question_number: answer} for the current user."""
  user_key = _get_user_key()
  rows = app_tables.user_profile_have.search(user=user_key)
  return {row["question"]: row["answer"] for row in rows}


@anvil.server.callable
@anvil.tables.in_transaction
def save_have_done_answers(answers):
  """
  Save or update rows in User_profile_have.
  Expects: [{"question": 1, "answer": "yes"}, ...]
  """
  user_key = _get_user_key()
  now = datetime.now(timezone.utc)
  used_ids = set()

  # Map existing rows for this user by question number
  existing = {
    row["question"]: row
    for row in app_tables.user_profile_have.search(user=user_key)
  }

  for item in answers:
    q_num = item["question"]
    ans = item.get("answer")

    if ans is None:
      continue

    if q_num in existing:
      existing[q_num]["answer"] = ans
    else:
      app_tables.user_profile_have.add_row(
        id=_new_record_id(now, used_ids),
        question=q_num,
        created_date=now,
        user=user_key,
        answer=ans,
      )
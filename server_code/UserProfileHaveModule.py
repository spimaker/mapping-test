import anvil.server
import anvil.tables
from anvil.tables import app_tables
from datetime import datetime, timezone
import secrets
from . import MapUserModule
from . import crypto_service


def _get_user_key():
  """Get the strict lowercase user_name for the logged-in user via MapUserModule."""
  user_name = MapUserModule.get_authenticated_user_name()
  if not user_name:
    raise Exception("User must be logged in")
  return user_name.strip().lower()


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
  user_hash = crypto_service.hash_user_id(user_key)

  rows = list(app_tables.user_profile_have.search(user=user_hash))
  if not rows:
    # Legacy fallback for rows not yet migrated
    rows = list(app_tables.user_profile_have.search(user=user_key))

  answers = {}
  for row in rows:
    decrypted = crypto_service.decrypt_row(
        "user_profile_have", row, user_or_id=user_hash, allow_plaintext_legacy=True
    )
    if decrypted.get("question") is not None:
          answers[str(int(decrypted["question"]))] = decrypted["answer"]
  return answers


@anvil.server.callable
@anvil.tables.in_transaction
def save_have_done_answers(answers):
  """
  Save or update rows in User_profile_have with hashed user ID and encrypted policy fields.
  Expects: [{"question": 1, "answer": "yes"}, ...]
  """
  user_key = _get_user_key()
  user_hash = crypto_service.hash_user_id(user_key)
  now = datetime.now(timezone.utc)
  used_ids = set()

  existing = {
      row["question"]: row
      for row in app_tables.user_profile_have.search(user=user_hash)
  }

  # Include legacy unmigrated rows so they update in place and migrate their user hash
  for row in app_tables.user_profile_have.search(user=user_key):
    existing.setdefault(row["question"], row)

  for item in answers:
    q_num = item["question"]
    ans = item.get("answer")

    if ans is None:
      continue

    if q_num in existing:
      prepared = crypto_service.prepare_row_for_save(
          "user_profile_have",
          {"user": user_hash, "answer": ans},
          user_or_id=user_hash,
      )
      existing[q_num].update(**prepared)
    else:
      prepared = crypto_service.prepare_row_for_save(
          "user_profile_have",
          {
              "id": _new_record_id(now, used_ids),
              "question": q_num,
              "created_date": now,
              "user": user_hash,
              "answer": ans,
          },
          user_or_id=user_hash,
      )
      app_tables.user_profile_have.add_row(**prepared)
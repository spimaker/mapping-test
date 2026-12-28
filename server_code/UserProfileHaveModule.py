from datetime import datetime, timezone
import secrets
import anvil.server
import anvil.tables
from anvil.tables import app_tables
from Mapping_Test.PrivacyOptions import DEFAULT_PRIVACY, VALID_PRIVACY_VALUES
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
    if (
        rec_id not in used_ids
        and app_tables.user_profile_have.get(id=rec_id) is None
    ):
      used_ids.add(rec_id)
      return rec_id


def _get_have_done_visibility(user_key):
  profile_row = MapUserModule._find_user_profile_row(user_key)
  if profile_row is None:
    return DEFAULT_PRIVACY
  try:
    settings = profile_row["privacy_settings"] or {}
  except Exception:
    settings = {}
  vis = (
      settings.get("have_done", DEFAULT_PRIVACY)
      if isinstance(settings, dict)
      else DEFAULT_PRIVACY
  )
  return vis if vis in VALID_PRIVACY_VALUES else DEFAULT_PRIVACY


def _save_have_done_visibility(user_key, visibility):
  vis = (visibility or DEFAULT_PRIVACY).strip().lower()
  if vis not in VALID_PRIVACY_VALUES:
    raise ValueError(f"Invalid privacy option: {visibility}")

  profile_row = MapUserModule._sync_user_profile(user_key)
  if profile_row is None:
    return
  existing_settings = profile_row["privacy_settings"]
  settings = (
      dict(existing_settings) if isinstance(existing_settings, dict) else {}
  )
  settings["have_done"] = vis
  profile_row.update(privacy_settings=settings)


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
        "user_profile_have",
        row,
        user_or_id=user_hash,
        allow_plaintext_legacy=True,
    )
    if decrypted.get("question") is not None:
      answers[str(int(decrypted["question"]))] = decrypted["answer"]
  return answers


@anvil.server.callable
def get_have_done_data():
  """Return both saved answers and the saved 'have_done' view permission."""
  user_key = _get_user_key()
  return {
      "answers": get_have_done_answers(),
      "visibility": _get_have_done_visibility(user_key),
  }


@anvil.server.callable
@anvil.tables.in_transaction
def save_have_done_answers(answers, visibility=None):
  """
  Save or update rows in User_profile_have and store the view permission
  in User_profile.privacy_settings['have_done'].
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

  if visibility is not None:
    _save_have_done_visibility(user_key, visibility)
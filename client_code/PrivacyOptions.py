PRIVACY_OPTIONS = [
    ("Private (Only Me)", "private"),
    ("Friends Only", "friend"),
    ("Local (Within 100 Miles)", "local"),
    ("Public (Everyone)", "public"),
]

VALID_PRIVACY_VALUES = {val for _, val in PRIVACY_OPTIONS}
DEFAULT_PRIVACY = "private"
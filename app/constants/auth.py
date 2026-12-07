"""Sign-in constants shared by the auth services and repositories."""

# First key of the two-key advisory lock that serialises code issuance for one phone and purpose
# (the second key is a hash of both). Two-key locks never collide with the single-key lock the
# jobs runner takes, because Postgres keeps the two key spaces apart.
OTP_ISSUE_LOCK_NAMESPACE = 7301

# First key of the two-key advisory lock that lets one first-admin setup run at a time.
SETUP_LOCK_NAMESPACE = 7303
SETUP_LOCK_KEY = 0

# Sourced by daily-town.sh and recordings-town.sh, after their town_data function: the run's town data lock.
#
# A run takes the lock for LOCK_LEASE_HOURS and renews it each LOCK_RENEW_SECONDS while it goes on (keep_lock). A job
# killed outright (its host terminated or out of memory, with no EXIT trap to let the lock go) leaves a lock that runs
# out within the lease, so the town's next runs aren't refused for the rest of the day. A push needs the lock to last
# 15 more minutes (the engine's town_data.MARGIN): renewed each 5 minutes, a half-hour lease has about 25 left, 20
# after a renewal that failed; and a push renews it first (renew_lock), as a run stopped by a SIGTERM does.
LOCK_LEASE_HOURS="${LOCK_LEASE_HOURS:-0.5}"
LOCK_RENEW_SECONDS="${LOCK_RENEW_SECONDS:-300}"
renewer=""

take_lock() {
  town_data lock --hours "$LOCK_LEASE_HOURS"
}

# Once, before a push: one that fails leaves the lock as it was (the push says whether it still holds it).
renew_lock() {
  take_lock >/dev/null 2>&1 || echo "::warning::The town data lock couldn't be renewed before the push." >&2
}

# In the background until stop_keeping_lock. A renewal that fails says so and the next tries again; one refused
# because another run took the lock over leaves it theirs (the engine's lock() never takes a lock that isn't past its
# time), and this run's push is refused then too (town_data.holds).
keep_lock() {
  (
    set +e  # A step that fails (a sleep that couldn't start) never ends the renewals.
    sleeper=""
    trap '[ -z "$sleeper" ] || kill "$sleeper" 2>/dev/null; exit 0' TERM
    while :; do
      sleep "$LOCK_RENEW_SECONDS" &
      sleeper=$!
      wait "$sleeper" || true
      sleeper=""
      if ! out=$(take_lock 2>&1); then
        echo "$out" >&2
        echo "::warning::The town data lock couldn't be renewed; tried again in $LOCK_RENEW_SECONDS seconds." >&2
      elif [[ "$out" == *"Took over"* ]]; then
        echo "$out" >&2  # Another run's, past its time, after this run's had run out.
      fi
    done
  ) &
  renewer=$!
}

# Stops the renewals and waits for one under way to end (bash runs the TERM trap once it does), so none renews the
# lock after it's let go.
stop_keeping_lock() {
  [ -n "$renewer" ] || return 0
  kill "$renewer" 2>/dev/null || true
  wait "$renewer" 2>/dev/null || true
  renewer=""
}

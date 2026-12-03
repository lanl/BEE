#!/bin/sh
# Actual integration test runner

. venv/bin/activate

# Stop the user's BEE instance if it is running so the integration tests
# do not interfere with it. Use a clean environment so we act on the
# user's default config/workdir, not the integration one. Running
# workflows will be paused. Restart afterwards with `beeflow core start`.
(
    unset BEE_CONFIG BEE_WORKDIR
    if beeflow core status >/dev/null 2>&1; then
        printf "User BEE instance is running; stopping it before the integration tests.\n"
        printf "Running workflows will be paused. Restart afterwards with 'beeflow core start'.\n"
        printf 'y\n' | beeflow core stop || true
    fi
)

. ./ci/env.sh

set +e

printf "#### RUNNING PROCESSES ####\n"
ps aux
printf "#### TEST JOB SUBMISSION ####\n"
salloc echo test

# BEE needs to be started here in order to access batch scheduler resources
case $BEE_WORKER in
Slurmrestd)
    # Slurmrestd will fail by default when running as `SlurmUser`
    SLURMRESTD_SECURITY=disable_user_check beeflow core start
    ;;
*)
    beeflow core start
    ;;
esac
sleep 4

# Start the actual integration tests
./ci/integration_test.py
# Save the exit code for later
EXIT_CODE=$?

# Output the status logs
beeflow core status

for log in $BEE_WORKDIR/logs/*.log; do
    printf "### $log ###\n"
    cat $log
    printf "################################################################################\n"
done

# Stop the integration BEE instance (leaves logs on disk)
printf 'y\n' | beeflow core stop || true

exit $EXIT_CODE

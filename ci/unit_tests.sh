#!/bin/sh

. venv/bin/activate
. ./ci/env.sh
if [ ! -f "$BEE_CONFIG" ] && [ -n "$BEE_WORKER" ]; then
    ./ci/bee_config.sh
fi

# Needed to run slurmrestd in CI
export SLURMRESTD_SECURITY=disable_user_check

pytest beeflow/tests/

#Get coverage report
pytest --cov=beeflow beeflow/tests/

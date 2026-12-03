# CI code

This directory contains all the scripts that are needed for configuring and
running BEE on a CI machine. `BEE_WORKER` must be set in the environment by the
workflow to `Slurmrestd`, `SlurmCommands`, or `Flux`. The scripts are as follows:

* `env.sh`: CI environment set up
* `batch_scheduler.sh`: Install and set up a batch scheduler
* `bee_install.sh`: Install BEE and python dependencies
* `bee_config.sh`: Generate the bee.conf
* `deps_install.sh`: Install external dependencies needed by BEE and batch schedulers
* `flux_install.sh`: Install flux and dependencies
* `inner_integration_test.sh`: Inner script for integration testing and running
   with specific batch scheduler
* `integration_test.py`: The actual integration test script; can be run locally
* `integration_test.sh`: Outer script for integration testing called from the
   github workflow
* `slurm_start.sh`: Start the Slurm batch scheduler
* `unit_tests.sh`: Run the unit tests

Note: The only script that you should be able to run locally without problems is
`integration_test.py`. The rest are designed for the CI environment and will
likely not work on a local machine.

## Integration tests

The integration tests are written as a Python script `integration_test.py`.
This test can be run locally:  
> Make sure charliecloud is installed or loaded `module load charliecloud`  
> The CI scripts use an isolated config and workdir under
> `$HOME/.beeflow_integration` so your real `bee.conf` and `~/.beeflow` are
> never modified  
> If your BEE instance is running, it will be stopped (running workflows are
> paused) so it does not interfere with the tests  
> Launch the script `./ci/integration_test.sh`  

```sh
./ci/integration_test.sh
```

`ci/env.sh` sets `BEE_CONFIG=$HOME/.beeflow_integration/bee.conf` and
`BEE_WORKDIR=$HOME/.beeflow_integration/workdir` and `bee_config.sh` generates
the integration `bee.conf` from scratch. Your real
`~/.config/beeflow/bee.conf` and `~/.beeflow` are left untouched.

Afterwards, restart your own BEE instance with `beeflow core start` and resume
any paused workflows. To clean up the integration state:

```sh
rm -rf $HOME/.beeflow_integration
```

# Environment set up
# Set up environment
export PYTHON=python3
export HOSTNAME=`$PYTHON -c 'import socket; print(socket.gethostname())'`
# Everything is in /tmp for right now
export SLURMCTLD_PID=/tmp/slurmctld.pid
export SLURMD_PID=/tmp/slurmd.pid
export SLURMD_SPOOL_DIR=/tmp/slurm_spool
export LOG_DIR=/tmp/slurm_log
export SLURM_STATE_SAVE_LOCATION=/tmp/slurm_state
mkdir -p $SLURMD_SPOOL_DIR $SLURM_STATE_SAVE_LOCATION $LOG_DIR
export SLURMCTLD_LOG=$LOG_DIR/slurmctld.log
export SLURMD_LOG=$LOG_DIR/slurmd.log
export SLURM_USER=`whoami`
export SLURMRESTD_SECURITY=disable_user_check
export SLURM_VERSION=24.11.7
export SLURM_TAG="slurm-24-11-7-1"
export MUNGE_SOCKET=/tmp/munge.sock
export MUNGE_LOG=/tmp/munge.log
export MUNGE_PID=/tmp/munge.pid
mkdir -p /tmp/munge
export MUNGE_KEY=/tmp/munge/munge.key
export NEO4J_CONTAINER=$HOME/img/neo4j.tar.gz
export REDIS_CONTAINER=$HOME/img/redis.tar.gz
export SLURM_CONF=~/slurm.conf
export CGROUP_CONF=~/cgroup.conf
# Flux variables
export FLUX_CORE_VERSION=0.51.0
export FLUX_SECURITY_VERSION=0.9.0
# Separate config dir and workdir so CI never overwrites the user's
# real bee.conf or bee_workdir
export BEE_INTEGRATION_DIR=$HOME/.beeflow_integration
export BEE_WORKDIR=$BEE_INTEGRATION_DIR/workdir
mkdir -p $BEE_WORKDIR
export BEE_CONFIG=$BEE_INTEGRATION_DIR/bee.conf
export OPENAPI_VERSION=v0.0.37
export CHARLIECLOUD_VERSION=0.44

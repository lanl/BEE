.. _command-line-interface:

Command Line Interface
**********************

BEE is controlled by one "**beeflow**" command with sub-commands to do various operations with the client or daemon.

BEE Daemon
============

To interact with the daemon process you'll need to use the ``beeflow core`` sub-command. The following are the options:

``beeflow core start``: Daemonize (if not in debug) and start all BEE components.

Options:
  -F, --foreground  run in the foreground  [default: False]
  -B, --backend  run on a back end node  [default: False]
  -R, --remote  allow remote interactions  [default: False]

``beeflow core status``: Check the status of beeflow and the components.

``beeflow core info``: Get information about beeflow, including .beeflow directory location, log location, and version number.

``beeflow core stop``: Stop running beeflow components. Active workflows will be paused. You may continue running paused workflows with the ``beeflow resume <wf_id>`` command. Once you start beeflow components after a stop, you should check the status of workflows, query any running workflows. If they were intializing when a ``beeflow core stop`` was issued, the workflow may be running with tasks stuck in the waiting state. If this occurs and you want the workflow to continue pause and resume the workflow (``beeflow pause <wf_id>``, ``beeflow resume <wf_id>``) or to start over cancel the workflow (``beeflow cancel <wf_id>``) and resubmit it. Please check that it has archived before resubmitting it.

``beeflow core --version``: Display the version number of BEE.

``beeflow core reset``: Stop the beeflow daemon and cleanup the bee_workdir directory to start from a fresh install.

Options:
   ``--archive``, ``-a``, Backup logs, workflows, and containers in bee_workdir directory before removal. [optional]

``beeflow core pull-deps``: Pull and build BEE dependency containers. A new bee configuration file will be automatically generated with the new dependency container locations.

Options:
   ``--outdir``, ``-o``,


Submission and workflow commands
================================

This section shows what commands you can use to submit and interact with your workflows. The following are the major options:

``beeflow submit``: Submit a new workflow. By default this will also start
jobs immediately (unless passed the ``--no-start`` option). The workflow path may be a
Python (.py) or YAML (.yaml/.yml) workflow specification, a workflow directory,
or a .tgz package (created
with ``beeflow package``). The workflow name, main workflow file, job input file, and
working directory are all derived automatically when not given. If the main workflow
or job input files are not contained immediately inside of a workflow directory, then
the WF_PATH directory will be copied into a temporary directory and the missing files
will then be copied into the copied WF_PATH directory before packaging and submission.

Arguments:
  - WORKFLOW, Path to a .py/.yaml/.yml specification, directory, or .tgz package [required]
  - ``--name``, -N, workflow name (default: derived from the path)
  - ``--workdir``, -w, working directory for workflow input and output files (default: ~/.beeflow/workflows/<name> if ~/.beeflow exists, otherwise ./bee-workflows/<name>; created if missing)
  - ``--main``, ``--main-cwl``, main workflow file (default: auto-detected)
  - ``--format``, installed workflow adapter name (default: inferred from the main file)
  - ``--job``, -j, job input file (default: auto-detected)
  - ``--no-start``, -n, don't start the workflow immediately

See :doc:`workflow_spec` for the Python/YAML authoring guide and field reference.
A single specification file is sufficient; ``--job`` is optional. Directory
discovery distinguishes YAML workflows by ``bee_version`` and excludes them
from job-input detection. Multiple Python/YAML workflow candidates require an
explicit ``--main`` selection.

Installed :doc:`workflow_formats` adapters also participate in discovery,
submission and archived reexecution. CWL support requires the optional ``cwl``
extra; direct ``.cwl`` submissions include neighboring workflow files.

``beeflow convert``: Export a native Python/YAML workflow without BEE services.

.. code-block:: sh

   beeflow convert workflow.yaml --output workflow.py
   beeflow convert workflow.py --output exported.yaml

``--output`` / ``-o`` is required and infers the writer from its suffix. ``--to``
overrides inference with a warning if the suffix disagrees. Existing outputs
require ``--overwrite``; the source itself cannot be replaced. Python input
executes trusted code, and external assets are not copied. See
:doc:`workflow_conversion` for capabilities, safety and compatibility limits.

``beeflow start``: Start a workflow in the ``No Start`` state.
(For workflows submitted or reexecuted with the --no-start flag.)

Arguments:
  - WF_ID  [required]

``beeflow package``: Package a workflow into a tarball.

Arguments:
  - WF_PATH,       Path to the workflow package directory  [required]
  - PACKAGE_DEST,  Path for where the packaged workflow should be saved [required]

``beeflow list``: List all workflows

``beeflow query``: Get the status of a workflow.

Arguments:
  - WF_ID  [optional]

``beeflow pause``: Pause a workflow(s) (Running tasks will finish)

Arguments:
  - WF_IDS  [required] Space separated list of workflow IDs to pause (can be just one).
  - -a, - -all to pause all running workflows

``beeflow resume``: Resume a paused workflow(s).

Arguments:
  - WF_IDS  [required] Space separated list of workflow IDs to resume (can be just one).
  - -a, - -all to resume all paused workflows

``beeflow cancel``: Cancel a workflow(s).

Arguments:
  - WF_IDS  [required] Space separated list of workflow IDs to cancel (can be just one).
  - -a, - -all to cancel all running or paused workflows

``beeflow retry``: Retry a failed workflow. This command resets all failed tasks
(FAILED, SUBMIT_FAIL, BUILD_FAIL, DEP_FAIL, TIMEOUT, CANCELLED) back to WAITING
state and restarts workflow execution from the failed tasks. The workflow must have
failed (status ``Archived/Failed`` or ``Archived/Partial-Fail``) to be retried. Tasks
that completed successfully before the failure are not re-run; their outputs are reused.
Checkpointed tasks get their original number of restart attempts (``num_tries``) back
and resume from their latest checkpoint file.

Arguments:
  - WF_ID  [required] The workflow ID to retry

Example::

    # Submit a workflow
    beeflow submit my-workflow /path/to/workflow workflow.cwl input.yml /path/to/workdir

    # If workflow fails
    beeflow query <wf_id>
    # Output: Status: Archived/Failed

    # Fix the underlying issue (e.g., missing input files, configuration, etc.)
    # Then retry the workflow
    beeflow retry <wf_id>

    # Monitor progress
    beeflow query <wf_id>
    # Output: Status: Running -> Archived (on success)

Note: Only failed workflows can be retried. If you need to re-run a
completed workflow with different inputs, use ``beeflow reexecute`` instead.

``beeflow remove``: Remove cancelled or archived workflow(s) and associated information.

Arguments:
  - WF_IDS  [required] Space separated list of workflow IDs to remove (can be just one).
  - -a, - -all to remove all workflows, will not remove running workflows

``beeflow reexecute``: Reexecute an archived workflow.

Arguments:
  - WF_NAME, The workflow name [required]
  - WF_ID  [required]
  - WORKDIR, working directory for workflow containing inputs + outputs [required]
  - ``--no-start``, don't start the workflow immediately, to start the workflow use ``beeflow start``.

``beeflow dag``: Export a directed acyclic graph (DAG) of a submitted workflow. This command can be run at any point of the workflow. To see the DAG of a workflow before it runs, submit the workflow with the ``--no-start`` flag and then use the dag command. The DAGs are exported to $OUTPUT_DIR/$WD_ID-dags by default. If the ``no-dag-dir`` flag is specified when the dag command is run, the DAG will be exported to $OUTPUT_DIR. The dag command makes multiple versions of the DAGs. The most recent version is $WF_ID.png and the others are $WD_ID_v1.png, $WF_ID_v2.png ... where v1 is the oldest. See :ref:`workflow-visualization` for more information.

Arguments:
  - WF_ID  [required]
  - OUTPUT_DIR, Directory for the output  [required]
    
Options:
  ``no-dag-dir``: Do not make a subdirectory within the output_dir for the DAGs.

Generating and Managing Configuration Files
===========================================

You can use the ``beeflow config`` sub-command to configure BEE for your workflows. The following are further options for this sub-command:

``beeflow config validate``: Validate an existing configuration file.

``beeflow config info``: Display some info about bee.conf's various options.

``beeflow config new``: Create a new config file.

``beeflow config show``: Show the contents of current bee.conf.

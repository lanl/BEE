#!/usr/bin/env python3
"""bee-client.

This script provides a client interface to the user to manage workflows.
Capablities include submitting, starting, listing, pausing and cancelling workflows.
"""

# Disable W0511: This allows us to have TODOs in the code
# Disable R1732: Significant code restructuring required to fix
# Disable C0302: This allows module to exceed maximum number of lines
# pylint:disable=W0511,R1732,C0302
import os
import sys
import logging
import base64
import bisect
import inspect
import pathlib
import shutil
import subprocess
import getpass
import tempfile
import textwrap
import time
import importlib.metadata
import importlib
from typing import List, Optional
import requests
import typer
import yaml

from tabulate import tabulate
from beeflow.common import config_driver
from beeflow.common.cli import NaturalOrderGroup
from beeflow.common.connection import Connection
from beeflow.common import paths
from beeflow.common.object_models import generate_workflow_id
from beeflow.common.parser.formats import WorkflowFormatError, get_registry
from beeflow.common.workflow_archive import WorkflowArchiveError, read_workflow_archive
from beeflow.common.workflow_conversion import convert_workflow
from beeflow.client import remote_client
from beeflow.wf_manager.models import (
    RetryWorkflowRequest,
    ListWorkflowsResponse,
    SubmitWorkflowRequest,
    ModifyWorkflowRequest,
    WorkflowStatusResponse,
)
from beeflow.wf_manager.resources import wf_utils
from beeflow.common.db import client_db
from beeflow.common.db import bdb

# Length of a shortened workflow ID
short_id_len = 6  # pylint: disable=C0103 # not a constant

# Maximum length of a workflow ID
MAX_ID_LEN = 32

# Global used to indicate whether this instance is interactive or not
_INTERACTIVE = False


logging.basicConfig(level=logging.WARNING)
logging.getLogger("neo4j").setLevel(logging.WARNING)
WORKFLOW_MANAGER = "bee_wfm/v1/jobs/"


class ClientError(Exception):
    """Client error class."""

    def __init__(self, *args):
        """Error constructor."""
        self.args = args


def warn(*pargs):
    """Print a red warning message."""
    typer.secho(" ".join(pargs), fg=typer.colors.RED, file=sys.stderr)


def db_path():
    """Return the client database path."""
    bee_workdir = config_driver.BeeConfig.get("DEFAULT", "bee_workdir")
    return os.path.join(bee_workdir, "client.db")

def archive_path():
    """Return the archive directory path."""
    archive_dir = config_driver.BeeConfig.get("DEFAULT","bee_archive_dir")
    return archive_dir


def setup_hostname(start_hn):
    """Set up front end name when beeflow core start is returned."""
    db = bdb.connect_db(client_db, db_path())
    db.info.set_hostname(start_hn)


def get_hostname():
    """Check if beeflow is running somewhere else."""
    db = bdb.connect_db(client_db, db_path())
    curr_hn = db.info.get_hostname()
    return curr_hn


def set_backend_status(new_status):
    """Set backend flag to true in database."""
    db = bdb.connect_db(client_db, db_path())
    db.info.set_backend_status(new_status)


def check_backend_status():
    """Check if backend flag has been set."""
    db = bdb.connect_db(client_db, db_path())
    status = db.info.get_backend_status()
    return status


def reset_client_db():
    """Reset client db when beeflow is stopped."""
    setup_hostname("")
    set_backend_status("")


def check_backend_jobs(start_hn, command=False):
    """Check if there is an instance of beeflow running on a backend node."""
    user_name = getpass.getuser()
    cmd = ["squeue", "-u", f"{user_name}", "-o", "%N", "-h"]
    resp = subprocess.run(cmd, text=True, check=True, stdout=subprocess.PIPE)

    # iterate through available nodes
    data = resp.stdout.splitlines()
    cur_alloc = False
    if get_hostname() in data:
        cur_alloc = True

    if cur_alloc:
        if command:
            warn(
                f'beeflow was started on "{get_hostname()}" and you are trying to '
                f'run a command on "{start_hn}".'
            )
            sys.exit(1)
        else:
            warn(
                f'beeflow was started on compute node "{get_hostname()}" '
                "and it is still running. "
            )
            sys.exit(1)
    else:  # beeflow was started on compute node but user no longer owns node
        if command:
            warn("beeflow has not been started!")
            sys.exit(1)
        else:
            warn(
                "beeflow was started on a compute node (no longer owned by user) and "
                "not stopped correctly. "
            )
            warn("Resetting client database.")
            reset_client_db()
            setup_hostname(start_hn)  # add to client db


def check_db_flags(start_hn):
    """Check that beeflow was stopped correctly during the last run."""
    if get_hostname() and get_hostname() != start_hn and check_backend_status() == "":
        warn(f'Error: beeflow is already running on "{get_hostname()}".')
        sys.exit(1)
    if (
        get_hostname()
        and get_hostname() != start_hn
        and check_backend_status() == "true"
    ):
        check_backend_jobs(start_hn)


def check_hostname(curr_hn):
    """Check current front end name matches the one beeflow was started on."""
    if get_hostname() and curr_hn != get_hostname() and check_backend_status() == "":
        warn(
            f'beeflow was started on "{get_hostname()}" and you are trying to '
            f'run a command on "{curr_hn}".'
        )
        sys.exit(1)
    elif (
        get_hostname()
        and curr_hn != get_hostname()
        and check_backend_status() == "true"
    ):
        check_backend_jobs(curr_hn, command=True)
    if get_hostname() == "" and check_backend_status() == "":
        warn("beeflow has not been started!")
        sys.exit(1)


def error_exit(msg, include_caller=True):
    """Print a message and exit or raise an error with that message."""
    if include_caller:
        caller_func = str.capitalize(inspect.stack()[1].function)
        msg = caller_func + ": " + msg
    if _INTERACTIVE:
        typer.secho(msg, fg=typer.colors.RED, file=sys.stderr)
        sys.exit(1)
    else:
        # Raise an error so that client libraries can handle it
        raise ClientError(msg) from None


def error_handler(resp):  # pylint: disable=R1710 # error handler doesn't need to return an expression
    """Handle a 500 error in a response."""
    if resp.status_code != 500:
        return resp
    data = resp.json()
    if "error" not in data:
        return resp
    error = data["error"]
    error_file = f"bee-error-{int(time.time())}.log"
    # Save the args and exception info to the file
    with open(error_file, "w", encoding="utf-8") as fp:
        fp.write(f'args: {" ".join(sys.argv)}\n')
        fp.write(error)
    msg = (
        "An error occurred with the WFM. Please save your workflow and the "
        f'error log "{error_file}". If possible, please report this to the '
        "BEE development team."
    )
    msg = textwrap.fill(msg)
    error_exit(msg, include_caller=False)


def _wfm_conn():
    """Return a connection to the WFM."""
    return Connection(paths.wfm_socket(), error_handler=error_handler)


def _url():
    #    """Returns URL to the workflow manager end point"""
    #    wfm_listen_port = wf_db.get_wfm_port()
    #    workflow_manager = 'bee_wfm/v1/jobs'
    #    return f'http://127.0.0.1:{wfm_listen_port}/{workflow_manager}/'
    """Return URL to the workflow manager end point."""
    return WORKFLOW_MANAGER


def _short_id(wf_id):
    return wf_id[:short_id_len]


def _resource(tag=""):
    return _url() + str(tag)


def get_wf_list(filter_ids=None):
    """Get the list of all workflows."""
    try:
        conn = _wfm_conn()
        resp = conn.get(_url(), timeout=60)
    except requests.exceptions.ConnectionError:
        if get_hostname() == "":
            warn("beeflow has not been started!")
            sys.exit(1)
        else:
            error_exit("Could not reach WF Manager.")

    if resp.status_code != requests.codes.okay:  # pylint: disable=no-member
        error_exit("WF Manager did not return workflow list")

    workflow_info_list = ListWorkflowsResponse.model_validate(resp.json()).workflow_info_list
    if filter_ids:
        workflow_info_list = [
            wf_info for wf_info in workflow_info_list if wf_info.wf_id in filter_ids
        ]
    return workflow_info_list


def check_short_id_collision():
    """Check short workflow IDs for colliions; increase short ID length if detected."""
    global short_id_len
    workflow_list = get_wf_list()
    if workflow_list:
        while short_id_len < MAX_ID_LEN:
            id_list = [_short_id(job.wf_id) for job in workflow_list]
            id_list_set = set(id_list)
            # Collision if set shorter than list
            if len(id_list_set) < len(id_list):
                short_id_len += 1
            else:
                break
        else:
            raise RuntimeError("collision detected between two full workflow IDs")
    else:
        print("There are currently no jobs.")


def match_short_id(wf_id: Optional[str]):
    """Match user-provided short workflow ID to full workflow IDs."""
    if wf_id is None:
        return None
    matched_ids = []
    workflow_list = get_wf_list()
    if workflow_list:
        for job in workflow_list:
            if job.wf_id.startswith(wf_id):
                matched_ids.append(job.wf_id)
        if len(matched_ids) > 1:
            logging.info(
                f"user-provided workflow ID {wf_id} matched multiple stored workflow IDs"
            )
            error_exit("provided workflow ID ambiguous")
        elif not matched_ids:
            logging.info(
                f"user-provided workflow ID {wf_id} did not match any"
                "stored workflow ID"
            )
            error_exit("No matching workflow ID found")
        else:
            logging.info(
                f"user-provided workflow ID {wf_id} matched stored"
                "workflow ID {matched_ids[0]}"
            )
            long_wf_id = matched_ids[0]
            return long_wf_id
    sys.exit("There are currently no workflows.")


def match_short_ids(wf_ids):
    """Match user-provided short workflow IDs to full workflow IDs."""
    workflow_list = get_wf_list()
    if not workflow_list:
        raise RuntimeError("There are currently no workflows.")
    full_ids = sorted(wf_info.wf_id for wf_info in workflow_list)
    wf_ids = list(set(wf_ids))

    results = []
    for short_id in wf_ids:
        # find first full_id >= short_id
        i = bisect.bisect_left(full_ids, short_id)
        matches = []
        # collect contiguous matches that share the prefix
        while i < len(full_ids) and full_ids[i].startswith(short_id):
            matches.append(full_ids[i])
            i += 1
        if len(matches) == 1:
            results.append(matches[0])
        elif len(matches) > 1:
            print(
                f"User provided workflow id {short_id} is ambiguous "
                "and matches multiple stored workflow IDs:"
            )
            for m in matches:
                print(f" - {m}")
        else:
            print(
                f"User provided workflow id {short_id} did not match any stored workflow ID."
            )
    return results


def get_wf_status(wf_id):
    """Get workflow status."""
    try:
        conn = _wfm_conn()
        resp = conn.get(_resource(wf_id), timeout=60)
    except requests.exceptions.ConnectionError:
        error_exit("Could not reach WF Manager.")

    if resp.status_code != requests.codes.okay:  # pylint: disable=no-member
        error_exit("Could not successfully query workflow manager")

    return resp.json()["wf_status"]

def modify_workflow_list(wf_ids, all_, action, valid_statuses):
    """Modify a list of workflows based on action and valid statuses."""
    if not action in ("pause", "resume", "cancel", "remove"):
        error_exit(f'Invalid action "{action}" provided to modify_workflow_list')

    if not all_ and not wf_ids:
        error_exit("Please provide at least one valid "
                    "workflow ID or use --all.")
    if all_ and wf_ids:
        error_exit(f'Please provide either workflow IDs to {action} or use --all, not both')
    if all_:
        workflow_list = get_wf_list()
        wf_ids = [
            wf_info.wf_id
            for wf_info in workflow_list
            if any(wf_info.wf_status.startswith(valid_status) for valid_status in valid_statuses)
        ]
        if not wf_ids:
            typer.secho(f'There are no workflows in {valid_statuses} to {action}',
                        fg=typer.colors.YELLOW)
            return

    # If remove, confirm with user first
    if action == "remove":
        workflow_info_list = get_wf_list(filter_ids=wf_ids)
        confirm = "All stored information for the selected workflows will be removed."
        typer.secho("Workflows to be removed:")
        typer.secho("Name\tID\tStatus", fg=typer.colors.GREEN)
        for wf_info in workflow_info_list:
            typer.echo(
                f"{wf_info.wf_name}\t{_short_id(wf_info.wf_id)}\t{wf_info.wf_status}"
            )
        confirm += "\nContinue to remove? yes(y)/no(n): " ""
        response = input(confirm)
        if response in ("n", "no"):
            print("Workflow(s) not removed.")
            return

        if response in ("y", "yes"):
            pass
        else:
            print("Invalid response. Workflow(s) not removed.")
            return

    try:
        conn = _wfm_conn()
    except requests.exceptions.ConnectionError:
        error_exit("Could not reach WF Manager.")
    for wf_id in wf_ids:
        wf_status = get_wf_status(wf_id)
        if any(wf_status.startswith(valid_status) for valid_status in valid_statuses):
            try:
                conn = _wfm_conn()
                if action in ("pause", "resume"):
                    resp = conn.patch(
                        _resource(wf_id),
                        json=ModifyWorkflowRequest(option=action).model_dump(),
                        timeout=10,
                    )
                else:
                    resp = conn.delete(
                        _resource(wf_id),
                        json=ModifyWorkflowRequest(option=action).model_dump(),
                        timeout=10,
                    )

            except requests.exceptions.ConnectionError:
                error_exit("Could not reach WF Manager.")
            if resp.status_code not in (requests.codes.accepted, requests.codes.okay): # pylint: disable=no-member
                print(f'WF Manager could not {action} workflow {_short_id(wf_id)}.')
            else:
                past_tense = {
                    "pause": "paused",
                    "resume": "resumed",
                    "cancel": "cancelled",
                    "remove": "removed",
                }
                typer.secho(f"Workflow {_short_id(wf_id)} {past_tense[action]}!",
                            fg=typer.colors.GREEN)
                logging.info(f"{action.capitalize()} workflow: {resp.text}")
        else:
            print(f"Workflow {_short_id(wf_id)} is {wf_status} cannot {action}.")


app = typer.Typer(no_args_is_help=True, add_completion=False, cls=NaturalOrderGroup)
app.add_typer(importlib.import_module("beeflow.client.core").app, name="core") # import if used
app.add_typer(remote_client.app, name="remote")
app.add_typer(config_driver.app, name="config")


def _is_parent(parent, path):
    """Return true if the path is a child of the other path."""
    parent = os.path.abspath(parent)
    path = os.path.abspath(path)
    return os.path.commonpath([parent]) == os.path.commonpath([parent, path])


def _dir_files(wf_dir, suffixes):
    """Return the sorted names of files in wf_dir with the given suffixes."""
    return sorted(
        path.name
        for path in pathlib.Path(wf_dir).iterdir()
        if path.is_file() and path.suffix in suffixes
    )


def _workflow_format(path, required=True, format_name=None):
    """Resolve installed formats and report discovery errors as client errors."""
    try:
        return get_registry().resolve(path, required=required, format_name=format_name)
    except WorkflowFormatError as error:
        return error_exit(str(error))


def _is_workflow_file(path):
    """Exclude any recognized workflow format from job-input candidates."""
    return _workflow_format(path, required=False) is not None


def _detect_main_cwl(wf_dir):
    """Auto-detect the main workflow file in a directory.

    Python and marked YAML specifications are preferred over CWL files.
    Multiple BEE specifications require an explicit --main-cwl selection.
    """
    try:
        return get_registry().discover(wf_dir)
    except WorkflowFormatError as error:
        return error_exit(str(error))


def _detect_job(wf_dir):
    """Auto-detect the job input file in a directory, if there is one."""
    candidates = [name for name in _dir_files(wf_dir, (".yml", ".yaml", ".json"))
                  if not _is_workflow_file(pathlib.Path(wf_dir) / name)]
    if len(candidates) > 1:
        error_exit(
            f"Multiple job input files found in {wf_dir}: "
            f"{', '.join(candidates)}; specify one with --job"
        )
    return candidates[0] if candidates else None


def _copy_spec_job(job, spec_dir, spec_name):
    """Copy an optional override file without overwriting the specification."""
    if job is None:
        return None
    path = pathlib.Path(job).expanduser().resolve()
    if not path.is_file():
        error_exit(f"Job input file {job} does not exist")
    if path.name == spec_name:
        error_exit("Workflow and job input files must have different filenames")
    shutil.copy2(path, spec_dir)
    return spec_dir / path.name


def _package_workflow(workflow, name, main_cwl, job, format_name=None):
    """Package the workflow and determine its main and job input files.

    Returns a tuple (package_path, orig_cwl_path, orig_yaml_path,
    tempdir_path), where orig_yaml_path is None when no job input file
    applies.
    """
    if (workflow.is_file() and workflow.suffix.lower() != ".tgz"
            and _workflow_format(workflow, format_name=format_name).bundle_directory):
        # CWL run files and similar format-specific neighbors must travel
        # with the main document; reuse the directory packaging path.
        return _package_workflow(workflow.parent, name, str(workflow), job, format_name)
    tempdir_path = pathlib.Path(tempfile.mkdtemp())
    orig_yaml_path = None

    if workflow.is_file() and workflow.suffix.lower() != ".tgz":
        # Package just the specification; the spec itself defines the
        # workflow inputs, so no job input file is needed
        spec_dir = tempdir_path / name
        spec_dir.mkdir()
        shutil.copy2(workflow, spec_dir / workflow.name)
        orig_cwl_path = spec_dir / workflow.name
        orig_yaml_path = _copy_spec_job(job, spec_dir, workflow.name)
        package_path = package(spec_dir, tempdir_path)
    elif workflow.is_dir():
        # Auto-detect the main workflow and job input files when not given
        if main_cwl is None:
            main_cwl = str(workflow / _detect_main_cwl(workflow))
        if job is None:
            detected = _detect_job(workflow)
            job = str(workflow / detected) if detected is not None else None

        orig_cwl_path = pathlib.Path(main_cwl).expanduser().resolve()
        if not orig_cwl_path.exists():
            error_exit(f"Main workflow file {main_cwl} does not exist")
        if job is not None:
            orig_yaml_path = pathlib.Path(job).expanduser().resolve()
            if not orig_yaml_path.exists():
                error_exit(f"Job input file {job} does not exist")

        # Package the directory, copying in any files that live outside of it
        tempdir_wf_path = tempdir_path / name
        shutil.copytree(workflow, tempdir_wf_path)
        if not _is_parent(workflow, orig_cwl_path):
            shutil.copy2(orig_cwl_path, tempdir_wf_path)
        if orig_yaml_path is not None and not _is_parent(workflow, orig_yaml_path):
            shutil.copy2(orig_yaml_path, tempdir_wf_path)
        package_path = package(tempdir_wf_path, tempdir_path)
    elif workflow.suffix == ".tgz":
        # Unpackage and auto-detect the main workflow and job input files
        package_path = workflow
        untar_path = tempdir_path / "unpacked"
        untar_path.mkdir()
        untar_wf_path = unpackage(package_path, untar_path)
        if main_cwl is None:
            main_cwl = _detect_main_cwl(untar_wf_path)
        orig_cwl_path = _packaged_file(untar_wf_path, main_cwl)
        if not orig_cwl_path.exists():
            error_exit(f"Main workflow file {main_cwl} does not exist")
        detected = _detect_job(untar_wf_path) if job is None else job
        if detected is not None:
            orig_yaml_path = _packaged_file(untar_wf_path, detected)
            if not orig_yaml_path.exists():
                error_exit(f"Job input file {detected} does not exist")
    else:
        error_exit(
            f'Unsupported workflow path "{workflow}"; expected a registered '
            "workflow file, a directory, or a .tgz package"
        )

    if orig_yaml_path is not None and _is_workflow_file(orig_yaml_path):
        error_exit("A BEE workflow document cannot be used as a job input file")
    return package_path, orig_cwl_path, orig_yaml_path, tempdir_path


def _packaged_file(root, filename):
    """Resolve a relative archive resource while retaining historical absolute filenames."""
    path = pathlib.Path(filename)
    if path.is_absolute():
        path = pathlib.Path(path.name)  # Historical callers pass original absolute paths.
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root.resolve()):
        error_exit(f"Workflow resource escapes its package: {filename}")
    return resolved


def _parse_workflow(name, workflow, orig_cwl_path, orig_yaml_path, workdir, format_name=None):
    """Parse the workflow and return the workflow and task objects."""
    adapter = _workflow_format(orig_cwl_path, format_name=format_name)
    workflow_id = generate_workflow_id()
    try:
        workflow_obj, tasks = adapter.parse_workflow(
            workflow_id,
            name,
            str(orig_cwl_path),
            job=str(orig_yaml_path) if orig_yaml_path is not None else None,
            workdir=workdir,
            wf_path=str(workflow),
        )
    except WorkflowFormatError as error:
        error_exit(str(error))  # Show user-friendly error, no traceback
    return workflow_obj, tasks


def _submission_relative_path(workflow, source, tempdir, name):
    """Keep resource paths relative to the packaged workflow root, not basenames."""
    if source is None:
        return ""
    source = source.resolve()
    roots = [tempdir / name]
    unpacked = tempdir / "unpacked"
    if unpacked.is_dir():
        roots.extend(path for path in unpacked.iterdir() if path.is_dir())
    roots.append(workflow if workflow.is_dir() else workflow.parent)
    for root in roots:
        root = root.resolve()
        if source.is_relative_to(root):
            return source.relative_to(root).as_posix()
    return source.name  # Explicit files outside the workflow are copied to its root.


def _check_workdir(workdir):
    """Exit with an error if the workdir is in /tmp or /var/tmp."""
    workdir = os.path.realpath(workdir)
    if os.path.commonpath([os.path.realpath("/tmp"), workdir]) == os.path.realpath(
        "/tmp"
    ):
        error_exit('Workflow working directory cannot be in "/tmp"')
    if os.path.commonpath([os.path.realpath("/var/tmp"), workdir]) == os.path.realpath(
        "/var/tmp"
    ):
        error_exit('Workflow working directory cannot be in "/var/tmp"')


@app.command("submit")
def _submit_cli(
    workflow: pathlib.Path = typer.Argument(
        ...,
        help="workflow: a registered specification file, directory, or .tgz package",
    ),
    name: Optional[str] = typer.Option(
        None, "--name", "-N", help="workflow name (default: derived from the path)"
    ),
    workdir: Optional[pathlib.Path] = typer.Option(
        None,
        "--workdir",
        "-w",
        help="working directory for workflow input and output files "
        "(default: ~/.beeflow/workflows/<name> if ~/.beeflow exists, "
        "otherwise ./bee-workflows/<name>; created if missing)",
    ),
    main_cwl: Optional[str] = typer.Option(
        None, "--main", "--main-cwl", help="main workflow file (default: auto-detected)"
    ),
    job: Optional[str] = typer.Option(
        None, "--job", "-j", help="job input file (default: auto-detected)"
    ),
    no_start: bool = typer.Option(
        False, "--no-start", "-n", help="do not start the workflow"
    ),
    format_name: Optional[str] = typer.Option(
        None, "--format", help="workflow adapter (default: inferred from the main file)"
    ),
):
    """Submit a workflow using a registered format adapter."""
    return submit(workflow, name, workdir, main_cwl, job, no_start, format_name)


def submit(workflow, name=None, workdir=None, main_cwl=None, job=None, no_start=False,
           format_name=None):
    """Submit a new workflow.

    The workflow path may be a file supported by an installed format adapter, a
    workflow directory, or a .tgz package (created with `beeflow package`).
    For BEE specifications nothing else is required: the name, working
    directory, and job inputs are derived from the specification as needed.
    """
    workflow = pathlib.Path(workflow).expanduser().resolve()
    if not workflow.exists():
        error_exit(f'Workflow path "{workflow}" cannot be found')

    # Derive the workflow name from the path unless one was given
    if name is None:
        name = workflow.stem if workflow.is_file() else workflow.name

    # Choose the working directory unless one was given, and create it
    if workdir is None:
        bee_workdir = pathlib.Path(os.path.expanduser("~/.beeflow"))
        if bee_workdir.is_dir():
            workdir = bee_workdir / "workflows" / name
        else:
            workdir = pathlib.Path.cwd() / "bee-workflows" / name
    workdir = os.path.abspath(os.path.expanduser(workdir))

    # Make sure the workdir is not in /tmp or /var/tmp
    _check_workdir(workdir)
    os.makedirs(workdir, exist_ok=True)

    package_path, orig_cwl_path, orig_yaml_path, tempdir_path = _package_workflow(
        workflow, name, main_cwl, job, format_name
    )
    workflow_obj, tasks = _parse_workflow(
        name, workflow, orig_cwl_path, orig_yaml_path, workdir, format_name
    )
    with open(package_path, "rb") as package_file:
        encoded_tarball = base64.b64encode(package_file.read()).decode("utf-8")
    spec_file = _submission_relative_path(workflow, orig_cwl_path, tempdir_path, name)
    job_file = _submission_relative_path(workflow, orig_yaml_path, tempdir_path, name)
    shutil.rmtree(tempdir_path, ignore_errors=True)

    payload = SubmitWorkflowRequest(
        wf_name=name,
        wf_filename=os.path.basename(package_path),
        wf_workdir=workdir,
        no_start=no_start,
        workflow=workflow_obj,
        tasks=tasks,
        encoded_tarball=encoded_tarball,
    )

    try:
        conn = _wfm_conn()
        resp = conn.post(_url(), json=payload.model_dump(by_alias=True, mode="json"), timeout=60)
    except requests.exceptions.ConnectionError:
        error_exit("Could not reach WF Manager.")

    if resp.status_code != requests.codes.created:  # pylint: disable=no-member
        if resp.status_code == 400:
            data = resp.json()
            error_exit(data["msg"])
        error_exit(f"Submit for {name} failed. Please check the WF Manager.")

    check_short_id_collision()
    if "wf_id" not in resp.json():
        error_exit("wf_id not in WFM response")
    wf_id = resp.json()["wf_id"]
    typer.secho(
        "Workflow submitted! Your workflow id is " f"{_short_id(wf_id)}.",
        fg=typer.colors.GREEN,
    )
    logging.info("Submit workflow: {resp.text}")

    # Store provided arguments in text file for future reference
    wf_dir = wf_utils.get_workflow_dir(wf_id)
    sub_wf_dir = wf_dir + "/submit_command_args.yaml"

    cmd = {
        "wf_name": name,
        "wf_path": str(workflow),
        "main_cwl": spec_file,
        "yaml": job_file,
        "format_name": workflow_obj.format_name,
        "workdir": workdir,
        "wf_id": wf_id,
    }
    cmd.update(spec_file=cmd["main_cwl"], job_file=cmd["yaml"])

    with open(sub_wf_dir, "w", encoding="utf-8") as command_file:
        yaml.dump(cmd, command_file)

    return wf_id


@app.command()
def start(wf_id: str = typer.Argument(..., callback=match_short_id)):
    """Start a workflow with a workflow ID."""
    long_wf_id = wf_id
    try:
        conn = _wfm_conn()
        resp = conn.post(_resource(long_wf_id), timeout=60)
    except requests.exceptions.ConnectionError:
        error_exit("Could not reach WF Manager.")

    if resp.status_code == 400:
        error_exit(
            "Could not start workflow. It may have already been started "
            "and ran to completion (or failure)."
        )
    elif resp.status_code != requests.codes.okay:  # pylint: disable=no-member
        error_exit(f"Starting {long_wf_id} failed." f" Returned {resp.status_code}")

    typer.echo(f"{resp.json()['msg']}")
    logging.info("Started  {resp.text}")


@app.command()
def package(
    wf_path: pathlib.Path = typer.Argument(
        ..., help="Path to the workflow package directory"
    ),
    package_dest: pathlib.Path = typer.Argument(
        ..., help="Path for where the packaged workflow should be saved"
    ),
):
    """Package a workflow into a tarball."""
    if not os.path.isdir(wf_path):
        error_exit(f"{wf_path} is not a valid directory.")

    # Get the filename
    wf_dir = wf_path.name
    tarball = wf_path.name + ".tgz"
    # Get the parent directory and resolve it in case the path is relative
    parent_dir = wf_path.resolve().parent
    # Just use tar with subprocess. Python's tar library is not performant.
    return_code = subprocess.run(
        ["tar", "-C", parent_dir, "-czf", tarball, wf_dir], check=True
    ).returncode
    package_path = package_dest.resolve() / tarball

    # Get the curent working directory
    cwd = pathlib.Path().absolute()
    if package_dest != cwd:
        # Move the tarball if the directory it's wanted in is not in the current working directory
        tarball_path = cwd / tarball
        shutil.move(tarball_path, package_path)

    if return_code != 0:
        error_exit("Package failed")
    else:
        print(f"Package {tarball} created successfully")

    return package_path


@app.command()
def remove(
    wf_ids: Optional[List[str]] = typer.Argument(
        None,
        metavar="WF_IDS...",
        callback=match_short_ids,
        help="Workflow ID(s) to remove",
    ),
    all_: bool = typer.Option(
        False,
        "--all",
        "-a",
        help="Remove all cancelled, paused or archived workflows",
    ),
):
    """Remove cancelled, paused, or archived workflow with a workflow ID."""
    modify_workflow_list(
        wf_ids,
        all_,
        action="remove",
        valid_statuses=["Cancelled", "Paused", "Archived"],
    )


def unpackage(package_path, dest_path):
    """Unpackage a workflow tarball for parsing."""
    package_str = str(package_path)
    package_path = package_path.resolve()

    if not package_str.endswith(".tgz"):
        # No cleanup, maybe we should rm dest_path?
        error_exit("Invalid package name, please use the beeflow package command")
    wf_dir = pathlib.Path(package_path).stem

    return_code = subprocess.run(
        ["tar", "-C", dest_path, "-xf", package_path], check=True
    ).returncode
    if return_code != 0:
        # No cleanup, maybe we should rm dest_path?
        error_exit("Unpackage failed")
    else:
        print(f"Package {package_str} unpackaged successfully")
    return pathlib.Path(dest_path / wf_dir)


@app.command("list")
def list_workflows():
    """List all workflows."""
    workflow_list = get_wf_list()
    if workflow_list:
        headers = [typer.style(h, fg=typer.colors.GREEN) for h in ["Name", "ID", "Status"]]
        data = []
        for wf_info in workflow_list:
            data.append([wf_info.wf_name, _short_id(wf_info.wf_id), wf_info.wf_status])
        table = tabulate(data, headers=headers, tablefmt="plain", disable_numparse=True)
        typer.echo(table)
    else:
        typer.echo("There are currently no workflows.")


@app.command()
def query(wf_id: Optional[str] = typer.Argument(None, callback=match_short_id)):
    """Get the status of a workflow."""
    # wf_id is a tuple with the short version and long version
    if wf_id is None:
        workflow_list = get_wf_list()
        if not workflow_list:
            typer.echo("There are currently no workflows avaliable.")
            return None, None
        long_wf_id = workflow_list[-1].wf_id
    else:
        long_wf_id = wf_id
    try:
        conn = _wfm_conn()
        resp = conn.get(_resource(long_wf_id), timeout=60)
    except requests.exceptions.ConnectionError:
        error_exit("Could not reach WF Manager.")

    if resp.status_code != requests.codes.okay:  # pylint: disable=no-member
        error_exit("Could not successfully query workflow manager")

    status = WorkflowStatusResponse.model_validate(resp.json())

    tasks_status = status.tasks_status
    wf_status = status.wf_status
    if wf_id is None:
        last_workflow = workflow_list[-1]
        typer.echo(f'{last_workflow.wf_name} {_short_id(last_workflow.wf_id)}  {wf_status}')
    else:
        typer.echo(wf_status)

    scheduler = config_driver.BeeConfig.get('DEFAULT','workload_scheduler').lower()
    if scheduler == 'slurm':
        if config_driver.BeeConfig.get('slurm','use_commands'):
            section = 'slurm command attributes'
        else:
            section = 'slurm attributes'
    elif scheduler == 'flux':
        section = 'flux attributes'
    else:
        # Simple and LSF do not define scheduler-specific query attributes.
        section = None

    attrs = config_driver.BeeConfig.get(section, 'attributes') if section else []
    logging.info(attrs)
    if isinstance(attrs,str):
        attrs = [attr.strip() for attr in attrs.split(',') if attr.strip()]

    attr_data=[]
    visible_attrs = []
    for _task_id, task_name, task_state,metadata in tasks_status:
        if wf_status == 'No Start':
            typer.echo(f'{task_name}')
            continue

        task_attrs = ['pid','runtime'] if metadata.get('scheduler') else attrs
        for attr in task_attrs:
            if metadata.get(attr) is not None and attr not in visible_attrs:
                visible_attrs.append(attr)

        output_fields=[task_name,task_state]
        for attr in visible_attrs:
            value = metadata.get(attr) if attr in task_attrs else None
            output_fields.append("" if value is None else str(value))
        attr_data.append(output_fields)
    headers = ['task_name','task_state'] + visible_attrs
    if attr_data:
        typer.echo(tabulate(attr_data,headers=headers,tablefmt="fancy grid"))
    logging.info('Query workflow:  {resp.text}')
    return wf_status, tasks_status


@app.command()
def pause(
    wf_ids: Optional[List[str]] = typer.Argument(
        None,
        metavar="WF_IDS...",
        callback=match_short_ids,
        help="Workflow ID(s) to resume",
    ),
    all_: bool = typer.Option(
        False,
        "--all",
        "-a",
        help="Resume all paused workflows",
    ),
):
    """Pause specified workflows (Running tasks will finish)."""
    modify_workflow_list(
        wf_ids,
        all_,
        action="pause",
        valid_statuses=["Running", "Initializing"],
    )


@app.command()
def resume(
    wf_ids: Optional[List[str]] = typer.Argument(
        None,
        metavar="WF_IDS...",
        callback=match_short_ids,
        help="Workflow ID(s) to resume",
    ),
    all_: bool = typer.Option(
        False,
        "--all",
        "-a",
        help="Resume all paused workflows",
    ),
):
    """Resume specified paused workflows"""
    modify_workflow_list(
        wf_ids,
        all_,
        action="resume",
        valid_statuses=["Paused"],
    )


@app.command()
def cancel(
    wf_ids: Optional[List[str]] = typer.Argument(
        None,
        metavar="WF_IDS...",
        callback=match_short_ids,
        help="Workflow ID(s) to cancel",
    ),
    all_: bool = typer.Option(
        False,
        "--all",
        "-a",
        help="Cancel all running or paused workflows",
    ),
):
    """Cancel a paused or running workflow."""
    modify_workflow_list(
        wf_ids,
        all_,
        action="cancel",
        valid_statuses=["Running", "Paused", "No Start"],
    )


@app.command()
def retry(wf_id: str = typer.Argument(..., callback=match_short_id)):
    """Retry a failed workflow."""
    try:
        retry_workflow(wf_id)
    except ClientError as error:
        error_exit(str(error))
    typer.secho(f"Workflow {_short_id(wf_id)} retried!", fg=typer.colors.GREEN)


def retry_workflow(wf_id):
    """Retry a failed workflow.

    Programmatic interface to the retry command, also used by the integration tests.

    :param wf_id: the workflow ID
    :type wf_id: str
    :returns: the workflow ID
    :rtype: str
    :raises ClientError: if retry fails
    """
    try:
        conn = _wfm_conn()
        resp = conn.patch(
            _url(), json=RetryWorkflowRequest(wf_id=wf_id).model_dump(), timeout=60
        )
    except requests.exceptions.ConnectionError as error:
        raise ClientError("Could not reach WF Manager.") from error
    if resp.status_code != requests.codes.okay:  # pylint: disable=no-member
        raise ClientError(f"WF Manager could not retry workflow: {resp.text}")
    logging.info(f"Retry workflow: {resp.text}")
    return wf_id


@app.command()
def reexecute(
    wf_name: str = typer.Argument(..., help="The workflow name"),
    wf_id: str = typer.Argument(..., help="The workflow id", callback=match_short_id),
    workdir: pathlib.Path = typer.Argument(
        ..., help="working directory for workflow containing input + output files"
    ),
    no_start: bool = typer.Option(False, "--no-start", "-n", help="do not start workflow"),
):
    """Reexecute an archived workflow."""
    archive_dir = archive_path()
    wf_path = os.path.join(archive_dir, f"{wf_id}.tgz")

    if not os.path.exists(wf_path):
        error_exit(f"Workflow tarball {wf_path} cannot be found")

    # Make sure the workdir is an absolute path and exists
    workdir = os.path.expanduser(workdir)
    workdir = os.path.abspath(workdir)
    if not os.path.exists(workdir):
        error_exit(f'Workflow working directory "{workdir}" doesn\'t exist')
    with tempfile.TemporaryDirectory() as resource_dir:
        try:
            metadata = read_workflow_archive(wf_path, resource_dir)
        except WorkflowArchiveError as error:
            return error_exit(str(error))
        return submit(
            pathlib.Path(resource_dir), name=wf_name, workdir=pathlib.Path(workdir),
            main_cwl=metadata["spec_file"], job=metadata["job_file"], no_start=no_start,
            format_name=metadata["format_name"],
        )


@app.command()
def dag(
    wf_id: str = typer.Argument(..., callback=match_short_id),
    output_dir: pathlib.Path = typer.Argument(
        ..., help="Path to the where the dag output will be"
    ),
    no_dag_dir: bool = typer.Option(
        False,
        "--no-dag-dir",
        help="do not make a subdirectory within ouput_dir for the dags",
    ),
):
    """Export a DAG of the workflow to a GraphML file."""
    output_dir = output_dir.resolve()
    # Make sure output_dir is an absolute path and exists
    output_dir = os.path.expanduser(output_dir)
    output_dir = os.path.abspath(output_dir)
    if not os.path.exists(output_dir):
        error_exit(f'Path for dag directory "{output_dir}" doesn\'t exist')

    # output_dir must be a string
    output_dir = str(output_dir)
    # Check if the workflow is archived
    wf_status = get_wf_status(wf_id)
    if wf_status == "Archived":
        bee_workdir = wf_utils.get_bee_workdir()
        mount_dir = os.path.join(bee_workdir, "gdb_mount")
        graphmls_dir = mount_dir + "/graphmls"
        typer.secho(
            "Workflow has been archived. All new DAGs will look the same as the one "
            "in the archive directory.",
            fg=typer.colors.MAGENTA,
        )
        dot_avail = wf_utils.export_dag(wf_id, output_dir, graphmls_dir, no_dag_dir)
    else:
        wf_dir = wf_utils.get_workflow_dir(wf_id)
        graphmls_dir = wf_dir + "/graphmls"
        os.makedirs(graphmls_dir, exist_ok=True)
        dot_avail = wf_utils.export_dag(
            wf_id, output_dir, graphmls_dir, no_dag_dir, wf_dir
        )
    if dot_avail:
        typer.secho(
            f"DAG for workflow {_short_id(wf_id)} has been exported successfully.",
            fg=typer.colors.GREEN,
        )
    else:
        typer.secho(
            f"GraphML for workflow {_short_id(wf_id)} has been exported successfully."
            "(Graphviz not found, so no rendered DAG was produced.)",
            fg=typer.colors.GREEN,
        )


@app.command("convert")
def convert_command(
    workflow: pathlib.Path = typer.Argument(..., help="trusted Python or BEE YAML workflow file"),
    output: pathlib.Path = typer.Option(..., "--output", "-o", help="destination workflow file"),
    to: Optional[str] = typer.Option(None, "--to", help="override output format inference"),
    overwrite: bool = typer.Option(False, "--overwrite", help="replace an existing output file"),
):
    """Export a workflow without BEE services; Python input executes trusted code."""
    try:
        destination = convert_workflow(
            workflow, output, to=to, overwrite=overwrite, on_warning=warn
        )
    except WorkflowFormatError as error:
        return error_exit(str(error))
    typer.secho(f"Workflow exported to {destination}", fg=typer.colors.GREEN)
    return destination


@app.callback(invoke_without_command=True)
def version_callback(version: bool = False):
    """Beeflow."""
    # Print out the current version of the app, and then exit
    # Note above docstring gets used in the help menu
    if version:
        version = importlib.metadata.version("hpc-beeflow")
        print(version)


def main():
    """Execute bee_client."""
    global _INTERACTIVE
    _INTERACTIVE = True
    app()


if __name__ == "__main__":
    app()

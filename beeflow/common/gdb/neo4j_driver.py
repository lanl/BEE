# pylint: disable=W0221

"""Neo4j interface module.

Connection requires a valid URI, Username, and Password.
The current defaults are defined below, but should later be
either standardized or read from a config file.
"""

# Disable E1129: External module is missing proper resource context manager methods.
# pylint:disable=E1129

import json
import time
from beeflow.wf_manager.models import WorkflowInfo

from beeflow.common.gdb.gdb_driver import GraphDatabaseDriver
from beeflow.common.gdb import neo4j_cypher as tx
from beeflow.common.object_models import (
    Workflow,
    Task,
    Requirement,
    Hint,
    InputParameter,
    OutputParameter,
    StepInput,
    StepOutput,
)
from beeflow.common import log as bee_logging

log = bee_logging.setup(__name__)

# Default Neo4j authentication
# We may want to instead get these from a config at some point
DEFAULT_HOSTNAME = "localhost"
DEFAULT_BOLT_PORT = "7687"
DEFAULT_USER = "neo4j"
DEFAULT_PASSWORD = "password"
MAX_WAIT_SECS = 60
RETRY_DELAY_SECS = 5
NEO4J_DEPRECATED_MSG = (
    "Neo4j support is deprecated. Please use sqlite3 backend "
    "by setting 'type = sqlite3' in the [graphdb] section of bee.conf"
)


class Neo4jNotRunning(Exception):
    """Exception thrown when connection attempted while Neo4j is not running."""


class Neo4jDriver(GraphDatabaseDriver):
    """The driver for a Neo4j Database.

    Implements GraphDatabaseDriver.
    Wraps the neo4j package proprietary driver.
    This class is a SINGLETON and will always return the same instance of Neo4jDriver
    """

    def __new__(cls):
        """Create or get the instance of Neo4j database driver."""
        if not hasattr(cls, "instance"):
            cls.instance = super(Neo4jDriver, cls).__new__(cls)  # pylint: disable=E1120
        return cls.instance

    def connect(self, user=DEFAULT_USER, password=DEFAULT_PASSWORD, **kwargs):
        """Connect driver to the neo4j database.

        :param uri: the URI of the Neo4j database
        :type uri: str
        :param user: the username for the database user account
        :type user: str
        :param password: the password for the database user account
        :type password: str
        """
        db_hostname = kwargs.get("db_hostname", DEFAULT_HOSTNAME)
        bolt_port = kwargs.get("bolt_port", DEFAULT_BOLT_PORT)
        password = kwargs.get("db_pass", DEFAULT_PASSWORD)
        uri = f"bolt://{db_hostname}:{bolt_port}"

        start_time = time.monotonic()


        from neo4j.exceptions import ServiceUnavailable # pylint: disable=C0415 # Costly import
        from neo4j import GraphDatabase as Neo4jDatabase # pylint: disable=C0415 # Costly import

        self._driver = Neo4jDatabase.driver(uri, auth=(user, password)) # pylint: disable=W0201
        while True:
            try:
                self._driver.verify_connectivity()
                return
            except ServiceUnavailable as sue:
                elapsed = time.monotonic() - start_time
                if elapsed >= MAX_WAIT_SECS:
                    log.error("Neo4j database is unavailable")
                    raise Neo4jNotRunning("Neo4j database is unavailable") from sue
            log.info(f"Waiting {RETRY_DELAY_SECS} seconds for Neo4j to become ready...")
            time.sleep(RETRY_DELAY_SECS)

    def create_bee_node(self):
        """Create the "BEE" node for all workflows to connect to."""
        with self._driver.session() as session:
            session.write_transaction(tx.create_bee_node)

    def initialize_workflow(self, workflow):
        """Begin construction of a workflow stored in Neo4j.

        Creates the Workflow, Requirement, and Hint nodes in the Neo4j database.

        :param workflow: the workflow description
        :type workflow: Workflow
        """
        with self._driver.session() as session:
            session.write_transaction(tx.create_workflow_node, workflow)
            session.write_transaction(tx.create_workflow_requirement_nodes, workflow)
            session.write_transaction(tx.create_workflow_hint_nodes, workflow)
            session.write_transaction(tx.create_workflow_input_nodes, workflow)
            session.write_transaction(tx.create_workflow_output_nodes, workflow)

    def execute_workflow(self, workflow_id):
        """Begin execution of a workflow stored in the Neo4j database.

        :param workflow_id: the workflow id
        :type workflow_id: str
        """
        self._write_transaction(tx.set_init_task_inputs, wf_id=workflow_id)
        self._write_transaction(tx.set_runnable_tasks_to_ready, wf_id=workflow_id)
        self._write_transaction(
            tx.set_workflow_state, state="Running", wf_id=workflow_id
        )

    def pause_workflow(self, workflow_id):
        """Pause execution of a running workflow in Neo4j.

        Sets tasks with state 'RUNNING' to 'PAUSED'.

        :param workflow_id: the workflow id
        :type workflow_id: str

        """
        with self._driver.session() as session:
            session.write_transaction(
                tx.set_workflow_state, state="PAUSED", wf_id=workflow_id
            )

    def resume_workflow(self, workflow_id):
        """Resume execution of a paused workflow in Neo4j.

        Sets workflow state to 'RUNNING'

        :param workflow_id: the workflow id
        :type workflow_id: str
        """
        with self._driver.session() as session:
            session.write_transaction(
                tx.set_workflow_state, state="Running", wf_id=workflow_id
            )

    def load_task(self, task):
        """Load a task into a workflow stored in the Neo4j database.

        Dependencies are automatically deduced and generated by Neo4j upon loading
        each task by matching task inputs and outputs.

        Task hint nodes and metadata nodes are created for querying convenience.

        :param task: a workflow task
        :type task: Task
        """
        with self._driver.session() as session:
            session.write_transaction(tx.create_task, task=task)
            session.write_transaction(tx.create_task_hint_nodes, task=task)
            session.write_transaction(tx.create_task_requirement_nodes, task=task)
            session.write_transaction(tx.create_task_input_nodes, task=task)
            session.write_transaction(tx.create_task_output_nodes, task=task)
            session.write_transaction(
                tx.create_task_metadata_node, task=task
            )
            session.write_transaction(tx.add_dependencies, task=task)

    def initialize_ready_tasks(self, workflow_id):
        """Set runnable tasks to state 'READY'.

        Runnable tasks are tasks with all input dependencies fulfilled.

        :param workflow_id: the workflow id
        :type workflow_id: str
        """
        self._write_transaction(tx.set_runnable_tasks_to_ready, wf_id=workflow_id)

    def restart_task(self, old_task, new_task):
        """Restart a failed task.

        Create a Task node for new_task with 'RESTARTED_FROM' relationship to the
        Task node of old_task.

        :param old_task: the failed task
        :type old_task: Task
        :param new_task: the new (restarted) task
        :type new_task: Task
        """
        with self._driver.session() as session:
            session.write_transaction(tx.create_task, task=new_task)
            session.write_transaction(tx.create_task_hint_nodes, task=new_task)
            session.write_transaction(tx.create_task_requirement_nodes, task=new_task)
            session.write_transaction(tx.create_task_input_nodes, task=new_task)
            session.write_transaction(tx.create_task_output_nodes, task=new_task)
            session.write_transaction(
                tx.create_task_metadata_node, task=new_task
            )
            session.write_transaction(tx.set_task_state, task_id=new_task.id, state="WAITING")
            session.write_transaction(
                tx.add_dependencies,
                task=new_task,
                old_task=old_task,
                restarted_task=True,
            )

    def reset_failed_tasks(self, workflow_id):
        """Reset failed tasks (Neo4j backend is deprecated).

        :param workflow_id: the workflow ID
        :type workflow_id: str
        :raises NotImplementedError: Neo4j support is deprecated
        """
        raise NotImplementedError(NEO4J_DEPRECATED_MSG)

    def set_task_hints(self, task_id, hints):
        """Set the hints of a task (Neo4j backend is deprecated).

        :param task_id: the ID of the task
        :type task_id: str
        :param hints: the new task hints
        :type hints: list of Hint
        :raises NotImplementedError: Neo4j support is deprecated
        """
        raise NotImplementedError(NEO4J_DEPRECATED_MSG)

    def finalize_task(self, task):
        """Set task state to 'COMPLETED' and set inputs from source.

        :param task: the task to finalize
        :type task: Task
        """
        self._write_transaction(tx.set_task_state, task_id=task.id, state="COMPLETED")
        self._write_transaction(tx.copy_task_outputs, task=task)

    def get_task_by_id(self, task_id):
        """Return a reconstructed task from the Neo4j database.

        :param task_id: a task's ID
        :type task_id: str
        :rtype: Task
        """
        task_record = self._read_transaction(tx.get_task_by_id, task_id=task_id)
        tuples = self._get_task_data_tuples([task_record])
        return _reconstruct_task(
            tuples[0][0], tuples[0][1], tuples[0][2], tuples[0][3], tuples[0][4], tuples[0][5]
        )

    def get_all_workflow_info(self):
        """Return all workflow information from the Neo4j database.
        :rtype: list of WorkflowInfo
        """
        workflow_records = self._read_transaction(tx.get_all_workflows)
        info = []
        for record in workflow_records:
            info.append(
                WorkflowInfo(
                    wf_id=record["id"],
                    wf_name=record["name"],
                    wf_status=record["state"],
                )
            )
        return info

    def get_all_workflows(self):
        """Return all workflows from the Neo4j database.
        :rtype: list of Workflow
        """
        workflow_records = self._read_transaction(tx.get_all_workflows)
        wf_requirements, wf_hints, wf_inputs, wf_outputs = [], [], [], []
        for record in workflow_records:
            wf_id = record["id"]
            requirements, hints = self.get_workflow_requirements_and_hints(wf_id)
            inputs, outputs = self.get_workflow_inputs_and_outputs(wf_id)
            wf_requirements.append(requirements)
            wf_hints.append(hints)
            wf_inputs.append(inputs)
            wf_outputs.append(outputs)
        return [
            _reconstruct_workflow(
                record, wf_hints[i], wf_requirements[i], wf_inputs[i], wf_outputs[i]
            )
            for i, record in enumerate(workflow_records)
        ]

    def get_workflow_description(self, workflow_id):
        """Return a reconstructed Workflow object from the Neo4j database.

        :param workflow_id: the workflow id
        :type workflow_id: str
        :rtype: Workflow
        """
        workflow_record = self._read_transaction(
            tx.get_workflow_by_id, wf_id=workflow_id
        )
        requirements, hints = self.get_workflow_requirements_and_hints(workflow_id)
        inputs, outputs = self.get_workflow_inputs_and_outputs(workflow_id)
        return _reconstruct_workflow(
            workflow_record, hints, requirements, inputs, outputs
        )

    def get_workflow_state(self, workflow_id):
        """Return the current workflow state from the Neo4j database.

        :param workflow_id: the workflow id
        :type workflow_id: str
        :rtype: str
        """
        return self._read_transaction(tx.get_workflow_state, wf_id=workflow_id)

    def set_workflow_state(self, workflow_id, state):
        """Set the state of the workflow in the Neo4j database.

        :param workflow_id: the workflow id
        :type workflow_id: str
        :param state: the new state of the workflow
        :type state: str
        """
        self._write_transaction(tx.set_workflow_state, state=state, wf_id=workflow_id)

    def get_workflow_tasks(self, workflow_id):
        """Return all workflow task records for a workflow from the Neo4j database.

        :param workflow_id: the workflow id
        :type workflow_id: str
        :rtype: list of Task
        """
        task_records = self._read_transaction(tx.get_workflow_tasks, wf_id=workflow_id)
        tuples = self._get_task_data_tuples(task_records)
        return [
            _reconstruct_task(tup[0], tup[1], tup[2], tup[3], tup[4], tup[5]) for tup in tuples
        ]

    def get_workflow_requirements_and_hints(self, workflow_id):
        """Return all workflow requirements and hints from the Neo4j database.

        Returns a tuple of (requirements, hints).

        :param workflow_id: the workflow id
        :type workflow_id: str
        :rtype: (list of Requirement, list of Hint)
        """
        with self._driver.session() as session:
            requirements = _reconstruct_requirements(
                session.read_transaction(
                    tx.get_workflow_requirements, wf_id=workflow_id
                )
            )
            hints = _reconstruct_hints(
                session.read_transaction(tx.get_workflow_hints, wf_id=workflow_id)
            )
        return requirements, hints

    def get_workflow_inputs_and_outputs(self, workflow_id):
        """Return all workflow inputs and outputs for a workflow from the Neo4j database.

        Returns a tuple of (inputs, outputs).

        :param workflow_id: the workflow id
        :type workflow_id: str
        :rtype: (list of InputParameter, list of OutputParameter)
        """
        with self._driver.session() as session:
            inputs = _reconstruct_workflow_inputs(
                session.read_transaction(tx.get_workflow_inputs, wf_id=workflow_id)
            )
            outputs = _reconstruct_workflow_outputs(
                session.read_transaction(tx.get_workflow_outputs, wf_id=workflow_id)
            )

        return inputs, outputs

    def get_ready_tasks(self, workflow_id):
        """Return tasks with state 'READY' from the graph database from a particular workflow.

        :param workflow_id: the workflow id
        :type workflow_id: str
        :rtype: list of Task
        """
        task_records = self._read_transaction(tx.get_ready_tasks, wf_id=workflow_id)
        tuples = self._get_task_data_tuples(task_records)
        return [
            _reconstruct_task(tup[0], tup[1], tup[2], tup[3], tup[4], tup[5]) for tup in tuples
        ]

    def get_dependent_tasks(self, task_id):
        """Return the dependent tasks of a specified workflow task.

        :param task_id: the ID of the task whose dependents to retrieve
        :type task_id: str
        :rtype: list of Task
        """
        task_records = self._read_transaction(tx.get_dependent_tasks, task_id=task_id)
        tuples = self._get_task_data_tuples(task_records)
        return [
            _reconstruct_task(tup[0], tup[1], tup[2], tup[3], tup[4], tup[5]) for tup in tuples
        ]

    def get_task_state(self, task_id):
        """Return the state of a task in the Neo4j workflow.

        :param task_id: the ID of the task whose state to retrieve
        :type task_id: str
        :rtype: str
        """
        return self._read_transaction(tx.get_task_state, task_id=task_id)

    def set_task_state(self, task_id, state):
        """Set the state of a task in the Neo4j workflow.

        :param task_id: the ID of the task whose state to change
        :type task_id: str
        :param state: the new state
        :type state: str
        """
        self._write_transaction(tx.set_task_state, task_id=task_id, state=state)

    def get_task_metadata(self, task_id):
        """Return the metadata of a task in the Neo4j workflow.

        :param task_id: the ID of the task whose metadata to retrieve
        :type task_id: str
        :rtype: dict
        """
        metadata_record = self._read_transaction(tx.get_task_metadata, task_id=task_id)
        return _reconstruct_metadata(metadata_record)

    def set_task_metadata(self, task_id, metadata):
        """Set the metadata of a task in the Neo4j workflow.

        :param task_id: the ID of the task whose metadata to set
        :type task_id: str
        :param metadata: the job description metadata
        :type metadata: dict
        """
        self._write_transaction(tx.set_task_metadata, task_id=task_id, metadata=metadata)

    def get_task_input(self, task_id, input_id):
        """Get a task input object.

        :param task_id: the ID of the task whose input to retrieve
        :type task_id: str
        :param input_id: the ID of the input
        :type input_id: str
        :rtype: StepInput
        """
        input_record = self._read_transaction(
            tx.get_task_input, task_id=task_id, input_id=input_id
        )
        return _reconstruct_task_input(input_record)

    def set_task_input(self, task_id, input_id, value):
        """Set the value of a task input.

        :param task_id: the ID of the task whose input to set
        :type task_id: str
        :param input_id: the ID of the input
        :type input_id: str
        :param value: str or int or float
        """
        self._write_transaction(
            tx.set_task_input, task_id=task_id, input_id=input_id, value=value
        )

    def get_task_output(self, task_id, output_id):
        """Get a task output object.

        :param task_id: the ID of the task whose output to retrieve
        :type task_id: str
        :param output_id: the ID of the output
        :type output_id: str
        :rtype: StepOutput
        """
        output_record = self._read_transaction(
            tx.get_task_output, task_id=task_id, output_id=output_id
        )
        return _reconstruct_task_output(output_record)

    def set_task_output(self, task_id, output_id, value):
        """Set the value of a task output.

        :param task_id: the ID of the task whose output to set
        :type task_id: str
        :param output_id: the ID of the output
        :type output_id: str
        :param value: the output value to set
        :type value: str or int or float
        """
        self._write_transaction(
            tx.set_task_output, task_id=task_id, output_id=output_id, value=value
        )

    def set_task_input_type(self, task_id, input_id, type_):
        """Set the type of a task input.

        :param task_id: the ID of the task whose input type to set
        :type task_id: str
        :param input_id: the ID of the input
        :type input_id: str
        :param type_: the input type to set
        :param type_: str
        """
        self._write_transaction(
            tx.set_task_input_type, task_id=task_id, input_id=input_id, type_=type_
        )

    def set_task_output_glob(self, task_id, output_id, glob):
        """Set the glob of a task output.

        :param task_id: the ID of the task whose output to set
        :type task_id: str
        :param output_id: the ID of the output
        :type output_id: str
        :param glob: the output glob to set
        :type glob: str
        """
        self._write_transaction(
            tx.set_task_output_glob, task_id=task_id, output_id=output_id, glob=glob
        )

    def workflow_completed(self, workflow_id):
        """Determine if a workflow in the Neo4j database has completed.

        A workflow has completed if each of its final tasks has finished or failed.
        :param workflow_id: the workflow id
        :type workflow_id: str
        :rtype: bool
        """
        return self._read_transaction(tx.final_tasks_completed, wf_id=workflow_id)

    def get_workflow_final_state(self, workflow_id):
        """Get the final state of the workflow. This should only be called if the
        workflow has completed.

        Possible options:

        None: All tasks succeeded
        'Failed': All tasks failed
        'Partial-Fail': Some tasks failed

        :param workflow_id: the workflow id
        :type workflow_id: str
        :rtype: Optional[str]
        """
        final_state = None
        if self._read_transaction(tx.final_tasks_succeeded, wf_id=workflow_id):
            # all tasks succeeded
            final_state = None
        elif self._read_transaction(tx.final_tasks_failed, wf_id=workflow_id):
            # all tasks failed
            final_state = "Failed"
        elif self.workflow_completed(workflow_id):
            # some tasks failed
            final_state = "Partial-Fail"
        else:
            # workflow still running
            raise ValueError(f"Workflow with id {workflow_id} has not finished.")
        return final_state

    def cancelled_workflow_completed(self, workflow_id):
        """Determine if a cancelled workflow has completed.

        A cancelled workflow has completed if each of its final tasks are not
        'PENDING', 'RUNNING' 'COMPLETING'.
        :param workflow_id: the workflow id
        :type workflow_id: str
        :rtype: bool
        """
        return self._read_transaction(
            tx.cancelled_final_tasks_completed, wf_id=workflow_id
        )

    def remove_workflow(self, workflow_id):
        """Remove a workflow from the Neo4j database.

        :param workflow_id: the workflow id
        :type workflow_id: str
        """
        self._write_transaction(tx.remove_workflow, wf_id=workflow_id)

    def close(self):
        """Close the connection to the Neo4j database."""
        self._driver.close()

    def _get_task_data_tuples(self, task_records):
        """Get a list of (task_record, hints, requirements, inputs, outputs) tuples.

        :param task_records: the database records of the tasks
        :type task_records: BoltStatementResult
        :rtype: list of (BoltStatementResult, list of Hint, list of Requirement)
        """
        with self._driver.session() as session:
            trecords = list(task_records)
            hint_records = [
                session.read_transaction(tx.get_task_hints, task_id=rec["id"])
                for rec in trecords
            ]
            req_records = [
                session.read_transaction(tx.get_task_requirements, task_id=rec["id"])
                for rec in trecords
            ]
            input_records = [
                session.read_transaction(tx.get_task_inputs, task_id=rec["id"])
                for rec in trecords
            ]
            output_records = [
                session.read_transaction(tx.get_task_outputs, task_id=rec["id"])
                for rec in trecords
            ]
            metadata_records = [
                session.read_transaction(tx.get_task_metadata, task_id=rec["id"])
                for rec in trecords
            ]

        hints = [_reconstruct_hints(hint_record) for hint_record in hint_records]
        reqs = [_reconstruct_requirements(req_record) for req_record in req_records]
        inputs = [
            _reconstruct_task_inputs(input_record) for input_record in input_records
        ]
        outputs = [
            _reconstruct_task_outputs(output_record) for output_record in output_records
        ]
        metadata = [
            _reconstruct_metadata(metadata_record)
            for metadata_record in metadata_records
        ]

        return list(zip(trecords, hints, reqs, inputs, outputs, metadata))

    def _read_transaction(self, tx_fun, **kwargs):
        """Run a Neo4j read transaction.

        :param tx_fun: the transaction function to run
        :type tx_fun: function
        :param kwargs: optional parameters for the transaction function
        """
        # Wrapper for neo4j.Session.read_transaction
        with self._driver.session() as session:
            result = session.read_transaction(tx_fun, **kwargs)
        return result

    def _write_transaction(self, tx_fun, **kwargs):
        """Run a Neo4j write transaction.

        :param tx_fun: the transaction function to run
        :type tx_fun: function
        :param kwargs: optional parameters for the transaction function
        """
        # Wrapper for neo4j.Session.write_transaction
        with self._driver.session() as session:
            session.write_transaction(tx_fun, **kwargs)

    def export_graphml(self, workflow_id):
        """Export a BEE workflow as a graphml."""
        with self._driver.session() as session:
            session.write_transaction(tx.export_graphml, wf_id=workflow_id)


def _reconstruct_requirements(req_records):
    """Reconstruct requirements by their records retrieved from Neo4j.

    :param req_records: the database record of the requirements
    :type req_records: BoltStatementResult
    :rtype: list of Requirement
    """
    return [
        Requirement(
            class_=rec["class"], params={k: v for k, v in rec.items() if k != "class"}
        )
        for rec in req_records
    ]


def _reconstruct_hints(hint_records):
    """Reconstruct hints by their records retrieved from Neo4j.

    :param hint_records: the database record of the hints
    :type hint_records: BoltStatementResult
    :rtype: list of Hint
    """
    return [
        Hint(class_=rec["class"], params={k: v for k, v in rec.items() if k != "class"})
        for rec in hint_records
    ]


def _reconstruct_workflow_inputs(input_records):
    """Reconstruct workflow inputs by their records retrieved from Neo4j.

    :param input_records: the database record of the inputs
    :type input_records: BoltStatementResult
    :rtype: list of InputParameter
    """
    return [
        InputParameter(id=rec["id"], type=rec["type"], value=rec["value"])
        for rec in input_records
    ]


def _reconstruct_workflow_outputs(output_records):
    """Reconstruct workflow outputs by their records retrieved from Neo4j.

    :param output_records: the database record of the outputs
    :type output_records: BoltStatementResult
    :rtype: list of OutputParameter
    """
    return [
        OutputParameter(
            id=rec["id"], type=rec["type"], value=rec["value"], source=rec["source"]
        )
        for rec in output_records
    ]


def _reconstruct_task_inputs(input_records):
    """Reconstruct task inputs by their records retrieved from Neo4j.

    :param input_records: the database record of the inputs
    :type input_records: BoltStatementResult
    :rtype: list of StepInput
    """
    return [_reconstruct_task_input(rec) for rec in input_records]


def _reconstruct_task_input(rec):
    """Reconstruct a task input by its record retrieved from Neo4j.

    :param rec: the database record of the input
    :type rec: BoltStatementResult
    :rtype: StepInput
    """
    return StepInput(
        id=rec["id"],
        type=rec["type"],
        value=rec["value"],
        default=rec["default"],
        source=rec["source"],
        prefix=rec["prefix"],
        position=rec["position"],
        value_from=rec["value_from"],
    )


def _reconstruct_task_outputs(output_records):
    """Reconstruct task outputs by their records retrieved from Neo4j.

    :param output_records: the database record of the outputs
    :type output_records: BoltStatementResult
    :rtype: list of StepOutput
    """
    return [_reconstruct_task_output(rec) for rec in output_records]


def _reconstruct_task_output(rec):
    """Reconstruct a task output by its record retrieved from Neo4j.

    :param rec: the database record of the output
    :type rec: BoltStatementResult
    :rtype: StepOutput
    """
    return StepOutput(
        id=rec["id"], type=rec["type"], value=rec["value"], glob=rec["glob"]
    )


def _reconstruct_workflow(workflow_record, hints, requirements, inputs, outputs):
    """Reconstruct a Workflow object by its record retrieved from Neo4j.

    :param workflow_record: the database record of the workflow
    :type workflow_record: BoltStatementResult
    :param hints: the workflow hints
    :type hints: list of Hint
    :param requirements: the workflow requirements
    :type requirements: list of Requirement
    :param inputs: the workflow inputs
    :type inputs: list of InputParameter
    :param outputs: the workflow outputs
    :type outputs: list of OutputParameter
    :rtype: Workflow
    """
    return Workflow(
        name=workflow_record["name"],
        hints=hints,
        state=workflow_record["state"],
        workdir=workflow_record["workdir"],
        spec_file=workflow_record.get("spec_file", workflow_record.get("main_cwl")),
        wf_path=workflow_record["wf_path"],
        job_file=workflow_record.get("job_file", workflow_record.get("yaml")),
        format_name=workflow_record.get("format_name"),
        requirements=requirements,
        inputs=inputs,
        outputs=outputs,
        id=workflow_record["id"],
    )


def _reconstruct_task(task_record, hints, requirements, inputs, outputs, metadata):
    """Reconstruct a Task object by its record retrieved from Neo4j.

    :param task_record: the database record of the task
    :type task_record: BoltStatementResult
    :param hints: the task hints
    :type hints: list of Hint
    :param requirements: the task requirements
    :type requirements: list of Requirement
    :param inputs: the task inputs
    :type inputs: list of StepInput
    :param outputs: the task outputs
    :type outputs: list of StepOutput
    :rtype: Task
    """
    return Task(
        name=task_record["name"],
        base_command=(json.loads(task_record["base_command_json"])
                      if task_record.get("base_command_json") else task_record["base_command"]),
        hints=hints,
        requirements=requirements,
        inputs=inputs,
        outputs=outputs,
        metadata=metadata,
        stdout=task_record["stdout"],
        stderr=task_record["stderr"],
        workflow_id=task_record["workflow_id"],
        id=task_record["id"],
        state=task_record["state"],
        workdir=task_record["workdir"],
        depends_on=task_record["depends_on"] if "depends_on" in task_record else [],
    )


def _reconstruct_metadata(metadata_record):
    """Reconstruct a dict containing the job description metadata retrieved from Neo4j.

    :param metadata_record: the database record of the metadata
    :type metadata_record: BoltStatementResult
    :param keys: the metadata keys to retrieve from the record
    :type keys: iterable of str
    :rtype: dict
    """
    return dict(metadata_record.items())

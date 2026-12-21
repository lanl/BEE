"""Loss-checked, data-only authoring representation for workflow conversion.

Version 1 deliberately shares the native YAML schema, not the execution/database
models. References and dependencies use names rather than live Python objects;
relative paths, params versus inputs, and explicit edges remain distinguishable.
"""

# Exact type checks intentionally reject custom literal/container subclasses.
# pylint: disable=unidiomatic-typecheck

from copy import deepcopy
from dataclasses import fields
from importlib import import_module
import math
import os

from beeflow.common import workflow_api as api
from beeflow.common.parser.yaml_workflow import workflow_from_document


class WorkflowDefinitionError(ValueError):
    """Invalid or unrepresentable authoring semantics; conversion must not proceed."""


def _plain(value, context):
    """Copy portable literal data only; never stringify arbitrary Python objects."""
    if value is None or type(value) in (str, int, bool):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if type(value) is list:
        return [_plain(item, f"{context}[{index}]") for index, item in enumerate(value)]
    if type(value) is dict:
        if any(type(key) is not str for key in value):
            raise WorkflowDefinitionError(f"{context}: mapping keys must be strings")
        return {key: _plain(item, f"{context}.{key}") for key, item in value.items()}
    raise WorkflowDefinitionError(f"{context}: unsupported value {type(value).__name__}")


def _check_object(value, expected, allowed, context):
    """Reject custom classes/attributes rather than silently dropping extensions."""
    if type(value) is not expected:
        raise WorkflowDefinitionError(f"{context}: expected native {expected.__name__}")
    unknown = vars(value).keys() - set(allowed)
    if unknown:
        raise WorkflowDefinitionError(f"{context}: unsupported fields {sorted(unknown)}")


def _record(value, expected, context):
    """Snapshot resource/container records, omitting optional unset values."""
    names = [field.name for field in fields(expected)]
    _check_object(value, expected, names, context)
    return {name: _plain(getattr(value, name), f"{context}.{name}")
            for name in names if getattr(value, name) is not None}


def _values(values, context):
    """Keep literal strings distinct from explicit task-output references."""
    if type(values) is not dict:
        raise WorkflowDefinitionError(f"{context}: expected a mapping")
    result = {}
    for name, value in values.items():
        if isinstance(value, api.OutputRef):
            _check_object(value, api.OutputRef, {"task_name", "output_name"}, context)
            value = {"from": value.id}
        elif type(value) not in (str, int, float, bool):
            raise WorkflowDefinitionError(f"{context}.{name}: expected a scalar or OutputRef")
        result[name] = value
    return _plain(result, context)


def _task_document(task, by_name):
    """Snapshot a native task without reducing it to runtime hints or commands."""
    names = [field.name for field in fields(api.Task)]
    context = f"task {task.name}"
    _check_object(task, api.Task, names, context)
    result = {}
    for name in names:
        value = getattr(task, name)
        if name == "name":
            continue
        field_context = f"{context}.{name}"
        if value is None:
            if name in ("commands", "params", "inputs", "outputs"):
                raise WorkflowDefinitionError(f"{field_context}: must not be None")
            continue
        if name == "commands":
            if isinstance(value, str):
                value = [value]
            elif type(value) in (list, tuple):
                value = list(value)
            else:
                raise WorkflowDefinitionError(
                    f"{field_context}: expected a string or command list"
                )
        elif name in ("params", "inputs"):
            value = _values(value, field_context)
        elif name == "depends_on":
            if type(value) not in (list, tuple):
                raise WorkflowDefinitionError(f"{field_context}: expected a dependency list")
            dependencies = []
            for dependency in value:
                if (type(dependency) is not api.Task
                        or by_name.get(dependency.name) is not dependency):
                    raise WorkflowDefinitionError(
                        f"{field_context}: dependency is not in workflow"
                    )
                dependencies.append(dependency.name)
            value = dependencies
        elif name == "resources":
            value = _record(value, api.Resources, field_context)
        elif name == "container" and not isinstance(value, str):
            value = _record(value, api.Container, field_context)
        elif name == "workdir" and isinstance(value, os.PathLike):
            value = os.fspath(value)
        result[name] = _plain(value, field_context)
    return result


class WorkflowDefinition:
    """Validated version-1 authoring snapshot with defensive document copies.

    No task IDs, resolved filesystem paths, job overrides or runtime state are
    stored here. Normalization makes commands lists and includes name/description;
    it does not flatten output references or merge params and inputs.
    """

    def __init__(self, document):
        document = _plain(document, "workflow")
        parser = import_module("beeflow.common.parser.parser")
        try:
            workflow = workflow_from_document(document)
            parser.BeeParser.validate_spec(workflow)
        except (api.WorkflowAPIError, parser.BeeParseError) as error:
            raise WorkflowDefinitionError(str(error)) from None
        by_name = {task.name: task for task in workflow.tasks}
        self._document = {
            "bee_version": 1, "name": workflow.name, "description": workflow.description,
            "tasks": {task.name: _task_document(task, by_name) for task in workflow.tasks},
        }

    @classmethod
    def from_workflow(cls, workflow):
        """Snapshot native Python API objects; reject legacy/custom authoring models."""
        _check_object(workflow, api.Workflow, {"name", "description", "tasks"}, "workflow")
        if type(workflow.tasks) not in (list, tuple) or any(
            type(task) is not api.Task for task in workflow.tasks
        ):
            raise WorkflowDefinitionError("workflow.tasks: expected a list of native Task objects")
        if any(not isinstance(task.name, str) or not task.name.strip() or "/" in task.name
               for task in workflow.tasks):
            raise WorkflowDefinitionError(
                "workflow task names must be non-empty names without '/'"
            )
        by_name = {task.name: task for task in workflow.tasks}
        if len(by_name) != len(workflow.tasks):
            raise WorkflowDefinitionError("workflow task names must be unique")
        return cls({
            "bee_version": 1, "name": workflow.name, "description": workflow.description,
            "tasks": {task.name: _task_document(task, by_name) for task in workflow.tasks},
        })

    def to_document(self):
        """Return a detached, safe-literal document for serializers/extensions."""
        return deepcopy(self._document)

    def to_workflow(self):
        """Reconstruct native authoring objects, including forward references."""
        return workflow_from_document(self.to_document())

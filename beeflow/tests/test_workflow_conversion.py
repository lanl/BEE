"""Loss-checked authoring snapshots, native export, and offline conversion CLI."""

from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from beeflow.client import bee_client
from beeflow.common import workflow_api as api
from beeflow.common.parser import BeeParser
from beeflow.common.parser.formats import (
    FormatRegistry, WorkflowFormat, WorkflowFormatError, get_registry,
)
from beeflow.common.workflow_conversion import convert_workflow, write_python, write_yaml
from beeflow.common.workflow_definition import WorkflowDefinition, WorkflowDefinitionError


@pytest.fixture
def authoring_workflow():
    """All native fields, awkward names, forward references and distinct dependency kinds."""
    workflow = api.Workflow("workflow ' λ", description="A multiline\ndescription with \\ escapes")
    # Declare the consumer before the producer to exercise two-pass Python output.
    consumer = workflow.add_task(
        name="consumer ' λ", commands=["echo {literal} {file}", "printf '%s' {size}"],
        params={"literal": "producer/file", "size": 2.5, "flag": 1},
        outputs={"result": "nested/result*.txt"}, workdir=Path("relative/work"),
        stdout="out.txt", stderr="err.txt", pre_script="pre.sh", post_script="post.sh",
        resources=api.Resources(nodes=2, ntasks=4, tasks_per_node=2, walltime="00:10:00"),
        scheduler_options={"partition": "debug", "exclusive": True, "unused": None},
        container=api.Container("debian:12", {"/host data": "/data"}, required=True),
    )
    producer = workflow.add_task(name="producer", commands="echo {number}", params={"number": 7},
                                 outputs={"file": "input.txt"}, container="local.sqfs")
    gate = workflow.add_task(name="gate", commands=("true", "echo ready"))
    consumer.inputs["file"] = producer.output("file")
    consumer.params["parameter_ref"] = producer.output("file")
    consumer.depends_on = [producer, gate]
    return workflow


def test_definition_preserves_authoring_semantics(authoring_workflow):
    definition = WorkflowDefinition.from_workflow(authoring_workflow)
    document = definition.to_document()
    task = document["tasks"]["consumer ' λ"]
    assert document["bee_version"] == 1
    assert document["description"] == authoring_workflow.description
    assert task["workdir"] == "relative/work"
    assert task["params"]["literal"] == "producer/file"  # Not a reference.
    assert task["params"]["parameter_ref"] == {"from": "producer/file"}
    assert task["inputs"]["file"] == {"from": "producer/file"}
    assert task["depends_on"] == ["producer", "gate"]
    assert task["container"]["required"] is True
    assert document["tasks"]["producer"]["commands"] == ["echo {number}"]
    assert document["tasks"]["gate"]["commands"] == ["true", "echo ready"]
    restored = definition.to_workflow()
    assert restored.tasks[0].depends_on == [restored.tasks[1], restored.tasks[2]]
    assert WorkflowDefinition.from_workflow(restored).to_document() == document
    # Neither construction nor subsequent document edits may change the snapshot or input.
    document["tasks"].clear()
    assert len(definition.to_document()["tasks"]) == 3
    definition.to_workflow().tasks.clear()
    assert len(definition.to_workflow().tasks) == 3
    assert isinstance(authoring_workflow.tasks[0].workdir, Path)
    assert isinstance(authoring_workflow.tasks[2].commands, tuple)


@pytest.mark.parametrize("writer, suffix", [(write_python, ".py"), (write_yaml, ".yaml")])
def test_native_roundtrip_and_execution_parity(tmp_path, authoring_workflow, writer, suffix):
    definition = WorkflowDefinition.from_workflow(authoring_workflow)
    text = writer(definition)
    assert text == writer(definition)  # Deterministic output.
    path = tmp_path / f"workflow{suffix}"
    path.write_text(text, encoding="utf-8")
    loaded = get_registry().resolve(path).read_workflow_definition(path)
    assert loaded.to_document() == definition.to_document()
    # Execution parity includes script content and all translated hints/requirements.
    for name in ("pre.sh", "post.sh"):
        (tmp_path / name).write_text("#!/bin/bash\necho script\n", encoding="utf-8")
    original = tmp_path / "original.py"
    original.write_text(write_python(definition), encoding="utf-8")
    expected_workflow, expected_tasks = BeeParser().parse_workflow(
        "wf", "same", original, workdir=str(tmp_path),
    )
    actual_workflow, actual_tasks = BeeParser().parse_workflow(
        "wf", "same", path, workdir=str(tmp_path),
    )
    assert actual_workflow.model_dump(exclude={"spec_file", "format_name"}) == (
        expected_workflow.model_dump(exclude={"spec_file", "format_name"})
    )
    assert [task.model_dump(exclude={"id"}) for task in actual_tasks] == [
        task.model_dump(exclude={"id"}) for task in expected_tasks
    ]


@pytest.mark.parametrize("source_suffix, target_suffix", [
    (".yaml", ".py"), (".yml", ".yaml"), (".py", ".yml"), (".py", ".PY"),
])
def test_convert_infers_writer_without_existing_output(tmp_path, source_suffix, target_suffix):
    source = tmp_path / f"source{source_suffix}"
    target = tmp_path / f"target{target_suffix}"
    definition = WorkflowDefinition({
        "bee_version": 1, "name": "test", "tasks": {"run": {"commands": "echo"}},
    })
    source.write_text(write_python(definition) if source_suffix == ".py" else write_yaml(definition))
    result = convert_workflow(source, target)
    assert result == target
    expected = get_registry().resolve(source).read_workflow_definition(source)
    actual = get_registry().resolve(target).read_workflow_definition(target)
    assert actual.to_document() == expected.to_document()


def _simple_source(tmp_path):
    path = tmp_path / "source.yaml"
    path.write_text("bee_version: 1\ntasks: {run: {commands: echo}}\n", encoding="utf-8")
    return path


def test_output_override_and_warning(tmp_path):
    source = _simple_source(tmp_path)
    target = tmp_path / "output.unusual"
    with pytest.warns(UserWarning, match="does not match --to python"):
        convert_workflow(source, target, to="python")
    compile(target.read_text(), str(target), "exec")
    assert "workflow.add_task" in target.read_text()


def test_overwrite_guards_and_atomic_output(tmp_path):
    source = _simple_source(tmp_path)
    target = tmp_path / "output.py"
    target.write_text("user's draft")
    with pytest.raises(WorkflowFormatError, match="Output exists"):
        convert_workflow(source, target)
    assert target.read_text() == "user's draft"
    convert_workflow(source, target, overwrite=True)
    assert "workflow.add_task" in target.read_text()
    for path in (source, tmp_path / "hardlink.yaml", tmp_path / "symlink.yaml"):
        if path.name == "hardlink.yaml":
            path.hardlink_to(source)
        elif path.name == "symlink.yaml":
            path.symlink_to(source)
        with pytest.raises(WorkflowFormatError, match="source workflow|symlink"):
            convert_workflow(source, path, overwrite=True)
    assert source.read_text().startswith("bee_version: 1")
    assert sorted(path.name for path in tmp_path.iterdir() if path.is_file()) == [
        "hardlink.yaml", "output.py", "source.yaml", "symlink.yaml",
    ]


@pytest.mark.parametrize("output, to, message", [
    ("out.unknown", None, "No workflow writer recognizes"),
    ("out.py", "missing", "Unknown workflow format"),
    ("out.cwl", "cwl", "does not support export"),
    ("absent/out.py", None, "Cannot write converted workflow"),
])
def test_conversion_output_errors(tmp_path, output, to, message):
    source = _simple_source(tmp_path)
    before = set(tmp_path.iterdir())
    with pytest.raises(WorkflowFormatError, match=message):
        convert_workflow(source, tmp_path / output, to=to)
    assert set(tmp_path.iterdir()) == before


def test_no_lossy_cwl_or_legacy_fallback(tmp_path):
    source = tmp_path / "workflow.cwl"
    source.write_text("cwlVersion: v1.0\nclass: Workflow\n", encoding="utf-8")
    with pytest.raises(WorkflowFormatError, match="cwl does not support authoring conversion"):
        convert_workflow(source, tmp_path / "out.yaml")
    assert not (tmp_path / "out.yaml").exists()


def test_invalid_source_does_not_overwrite_target(tmp_path):
    source = _simple_source(tmp_path)
    source.write_text("bee_version: 1\ntasks: {run: {commands: 'echo {missing}'}}")
    target = tmp_path / "output.py"
    target.write_text("draft")
    before = set(tmp_path.iterdir())
    with pytest.raises(WorkflowFormatError, match="no matching param or input"):
        convert_workflow(source, target, overwrite=True)
    assert target.read_text() == "draft"
    assert set(tmp_path.iterdir()) == before
    with pytest.raises(WorkflowFormatError, match="not a file"):
        convert_workflow(tmp_path, target, overwrite=True)


@pytest.mark.parametrize("field, value, message", [
    ("params", {"bad": object()}, "params.bad: expected a scalar"),
    ("inputs", {"bad": {"from": "task/out"}}, "inputs.bad: expected a scalar"),
    ("params", {"bad": float("nan")}, "unsupported value float"),
    ("params", {"bad": float("inf")}, "unsupported value float"),
    ("outputs", {"bad": b"bytes"}, "unsupported value bytes"),
    ("params", {1: "bad"}, "keys must be strings"),
    ("params", [], "expected a mapping"),
    ("inputs", None, "must not be None"),
    ("commands", iter(["echo"]), "expected a string or command list"),
    ("depends_on", "other", "expected a dependency list"),
    ("resources", {"nodes": 2}, "expected native Resources"),
    ("scheduler_options", {"nested": []}, "must be a scalar"),
])
def test_unrepresentable_native_values(field, value, message):
    workflow = api.Workflow("bad")
    task = workflow.add_task(name="run", commands="echo")
    setattr(task, field, value)
    with pytest.raises(WorkflowDefinitionError, match=message):
        WorkflowDefinition.from_workflow(workflow)


@pytest.mark.parametrize("where", ["workflow", "task", "container", "resources", "reference"])
def test_unknown_semantics_are_not_silently_dropped(where):
    workflow = api.Workflow("bad")
    task = workflow.add_task(name="run", commands="echo", outputs={"file": "file.txt"},
                             container=api.Container("image"), resources=api.Resources(nodes=1))
    reference = task.output("file")
    task.inputs["input"] = reference
    objects = {"workflow": workflow, "task": task, "container": task.container,
               "resources": task.resources, "reference": reference}
    objects[where].checkpoint = "not represented"
    with pytest.raises(WorkflowDefinitionError, match="unsupported fields.*checkpoint"):
        WorkflowDefinition.from_workflow(workflow)


def test_invalid_graphs_and_foreign_dependencies():
    workflow = api.Workflow("invalid")
    first = workflow.add_task(name="first", commands="true")
    second = workflow.add_task(name="second", commands="true", depends_on=[first])
    first.depends_on = [second]
    with pytest.raises(WorkflowDefinitionError, match="dependency cycle"):
        WorkflowDefinition.from_workflow(workflow)
    first.depends_on = []
    second.depends_on = [api.Task(name="first", commands="true")]
    with pytest.raises(WorkflowDefinitionError, match="dependency is not in workflow"):
        WorkflowDefinition.from_workflow(workflow)
    workflow.tasks.append(first)
    with pytest.raises(WorkflowDefinitionError, match="names must be unique"):
        WorkflowDefinition.from_workflow(workflow)
    workflow.tasks = [object()]
    with pytest.raises(WorkflowDefinitionError, match="list of native Task"):
        WorkflowDefinition.from_workflow(workflow)
    workflow.tasks = [api.Task(name="bad/name", commands="true")]
    with pytest.raises(WorkflowDefinitionError, match="without '/'"):
        WorkflowDefinition.from_workflow(workflow)
    with pytest.raises(WorkflowDefinitionError, match="expected native Workflow"):
        WorkflowDefinition.from_workflow(object())


def test_version_and_document_validation():
    with pytest.raises(WorkflowDefinitionError, match="requires bee_version: 1"):
        WorkflowDefinition({"bee_version": 2, "tasks": {}})
    with pytest.raises(WorkflowDefinitionError, match="unknown fields"):
        WorkflowDefinition({"bee_version": 1, "tasks": {}, "checkpoint": True})


def test_python_export_quotes_source_fragments(tmp_path):
    sentinel = tmp_path / "must-not-exist"
    fragment = f"'); __import__('pathlib').Path({str(sentinel)!r}).touch(); #"
    workflow = api.Workflow(fragment, description=fragment)
    workflow.add_task(name="x'); __import__('os').getpid(); #", commands=fragment,
                      params={"literal": fragment})
    definition = WorkflowDefinition.from_workflow(workflow)
    path = tmp_path / "quoted.py"
    path.write_text(write_python(definition), encoding="utf-8")
    restored = get_registry().resolve(path).read_workflow_definition(path)
    assert restored.to_document() == definition.to_document()
    assert not sentinel.exists()


def test_boolean_authoring_values_preserved_without_coercion():
    workflow = api.Workflow("values")
    workflow.add_task(name="run", commands="echo", params={"flag": True})
    assert WorkflowDefinition.from_workflow(workflow).to_document()["tasks"]["run"][
        "params"
    ]["flag"] is True


def test_exclusive_write_race_leaves_competing_output_intact(tmp_path, mocker):
    from beeflow.common import workflow_conversion
    source = _simple_source(tmp_path)
    target = tmp_path / "output.py"
    original_link = workflow_conversion.os.link

    def competing_write(temporary, destination):
        destination.write_text("another writer's output")
        original_link(temporary, destination)

    mocker.patch.object(workflow_conversion.os, "link", side_effect=competing_write)
    before = set(tmp_path.iterdir())
    with pytest.raises(WorkflowFormatError, match="Cannot write converted workflow"):
        convert_workflow(source, target)
    assert target.read_text() == "another writer's output"
    assert set(tmp_path.iterdir()) == before | {target}


def test_installed_conversion_hooks_and_failed_writer(tmp_path, mocker):
    from beeflow.common.parser import formats
    definition = WorkflowDefinition({"bee_version": 1, "tasks": {"run": {"commands": "echo"}}})
    source = tmp_path / "workflow.toy"
    source.write_text("custom authoring format", encoding="utf-8")
    read = mocker.Mock(return_value=definition)
    point = mocker.Mock()
    point.name = "toy"
    adapter = WorkflowFormat("toy", (".toy",), lambda: None, read_definition=read,
                             write_definition=lambda value: "custom export\n")
    point.load.return_value = adapter
    mocker.patch.object(formats, "entry_points", return_value=[point])
    converted = tmp_path / "output.yaml"
    convert_workflow(source, converted)
    assert yaml.safe_load(converted.read_text())["tasks"]["run"]["commands"] == ["echo"]
    read.assert_called_once_with(source)
    destination = tmp_path / "output.toy"
    convert_workflow(converted, destination)
    assert destination.read_text() == "custom export\n"

    def unsupported(value):
        raise ValueError("task run: checkpoint cannot be represented")

    point.load.return_value = replace(adapter, write_definition=unsupported)
    with pytest.raises(WorkflowFormatError, match="checkpoint cannot be represented"):
        convert_workflow(converted, destination, overwrite=True)
    assert destination.read_text() == "custom export\n"


def test_writer_selection_does_not_probe_output(tmp_path, mocker):
    registry = FormatRegistry()
    probe = mocker.Mock(side_effect=AssertionError("must not read destination"))
    adapter = WorkflowFormat("one", (".toy",), lambda: None, probe=probe,
                             write_definition=write_yaml)
    registry.register(adapter)
    assert registry.resolve_writer(tmp_path / "new.toy") is adapter
    registry.register(replace(adapter, name="two"))
    with pytest.raises(WorkflowFormatError, match="Ambiguous workflow writers"):
        registry.resolve_writer(tmp_path / "new.toy")
    assert registry.resolve_writer(tmp_path / "new.toy", "one") is adapter
    probe.assert_not_called()


@pytest.mark.parametrize("hook", ["read_definition", "write_definition"])
def test_invalid_conversion_hooks(hook):
    with pytest.raises(WorkflowFormatError, match="must be callable"):
        FormatRegistry().register(WorkflowFormat("bad", (".bad",), lambda: None, **{hook: 42}))


def test_conversion_adapter_boundaries(tmp_path):
    definition = WorkflowDefinition({"bee_version": 1, "tasks": {"run": {"commands": "echo"}}})
    adapter = WorkflowFormat("custom", (".toy",), lambda: None,
                             read_definition=lambda path: definition, write_definition=write_yaml)
    assert adapter.read_workflow_definition(tmp_path / "file.toy").to_document() == (
        definition.to_document()
    )
    assert yaml.safe_load(adapter.render_workflow_definition(definition))["bee_version"] == 1
    with pytest.raises(WorkflowFormatError, match="expected a WorkflowDefinition"):
        replace(adapter, read_definition=lambda path: object()).read_workflow_definition("path")
    with pytest.raises(WorkflowFormatError, match="expected a WorkflowDefinition"):
        adapter.render_workflow_definition(object())
    with pytest.raises(WorkflowFormatError, match="non-empty workflow text"):
        replace(adapter, write_definition=lambda value: "").render_workflow_definition(definition)
    with pytest.raises(WorkflowFormatError, match="does not support export"):
        replace(adapter, write_definition=None).render_workflow_definition(definition)


def test_conversion_cli_offline_and_warning(tmp_path, mocker):
    mocker.patch.object(bee_client, "_wfm_conn", side_effect=AssertionError("must stay offline"))
    source = _simple_source(tmp_path)
    target = tmp_path / "workflow.txt"
    result = CliRunner().invoke(bee_client.app, [
        "convert", str(source), "--output", str(target), "--to", "python",
    ])
    assert result.exit_code == 0, result.output
    assert "does not match --to python" in result.output
    assert "Workflow exported" in result.output
    assert "workflow.add_task" in target.read_text()
    result = CliRunner().invoke(bee_client.app, [
        "convert", str(source), "--output", str(target), "--to", "python",
    ])
    assert result.exit_code != 0
    assert "use --overwrite" in str(result.exception)

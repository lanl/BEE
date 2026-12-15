"""Native authoring readers/writers and guarded, offline workflow conversion."""

import os
from pathlib import Path
import tempfile
import warnings

import yaml

from beeflow.common.workflow_definition import WorkflowDefinition


def read_native(path):
    """Load native Python/YAML without lowering to execution models or reading scripts."""
    from beeflow.common.parser import BeeParser  # pylint: disable=import-outside-toplevel
    workflow, _ = BeeParser.load_spec(path)
    return WorkflowDefinition.from_workflow(workflow)


def write_yaml(definition):
    """Serialize safe YAML data, never Python YAML tags."""
    return yaml.safe_dump(definition.to_document(), sort_keys=False, allow_unicode=True)


def _python_values(values):
    """Render literals and explicit references, preserving their mapping order."""
    entries = []
    for name, value in values.items():
        if isinstance(value, dict):
            task, output = value["from"].split("/")
            expression = f"tasks[{task!r}].output({output!r})"
        else:
            expression = repr(value)
        entries.append(f"{name!r}: {expression}")
    return "{" + ", ".join(entries) + "}"


def write_python(definition):
    """Emit native API code; create tasks before wiring forward references.

    Only validated plain literals enter repr; names never become identifiers or
    executable fragments. Python source structure/comments are not preserved.
    """
    document = definition.to_document()
    imports = ["Workflow"]
    if any("resources" in options for options in document["tasks"].values()):
        imports.append("Resources")
    if any(isinstance(options.get("container"), dict)
           for options in document["tasks"].values()):
        imports.append("Container")
    lines = [
        '"""Generated BEE workflow; external assets are not embedded."""',
        f"from beeflow.common.workflow_api import {', '.join(sorted(imports))}", "",
        f"workflow = Workflow({document['name']!r}, description={document['description']!r})",
        "tasks = {}", "",
    ]
    for name, options in document["tasks"].items():
        lines.append(f"tasks[{name!r}] = workflow.add_task(")
        lines.append(f"    name={name!r},")
        for key, value in options.items():
            if key in ("inputs", "params", "depends_on"):
                continue
            expression = repr(value)
            if key == "resources":
                expression = f"Resources(**{expression})"
            elif key == "container" and isinstance(value, dict):
                expression = f"Container(**{expression})"
            lines.append(f"    {key}={expression},")
        lines.extend([")", ""])
    for name, options in document["tasks"].items():
        for key in ("params", "inputs"):
            if key in options:
                lines.append(f"tasks[{name!r}].{key} = {_python_values(options[key])}")
        if "depends_on" in options:
            dependencies = ", ".join(f"tasks[{dep!r}]" for dep in options["depends_on"])
            lines.append(f"tasks[{name!r}].depends_on = [{dependencies}]")
    return "\n".join(lines) + "\n"


def _write_output(path, text, overwrite):
    """Publish complete output atomically; exclusive linking guards overwrite races."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text)
        if overwrite:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def convert_workflow(source, output, to=None, overwrite=False, on_warning=None):
    """Convert an authoring file without BEE services, job overrides or asset copying.

    Python input executes trusted workflow-building code, just as submission does.
    All validation/rendering precedes file creation. Relative asset strings are
    retained verbatim; callers must make those assets accessible at execution.
    """
    from beeflow.common.parser.formats import (  # pylint: disable=import-outside-toplevel
        WorkflowFormatError, get_registry,
    )
    source = Path(source).expanduser().resolve()
    output = Path(output).expanduser().absolute()
    try:
        if not source.is_file():
            raise WorkflowFormatError(f"Workflow source is not a file: {source}")
        if output.is_symlink():
            raise WorkflowFormatError(f"Refusing to replace output symlink: {output}")
        if source == output.resolve() or (output.exists() and output.samefile(source)):
            raise WorkflowFormatError("Conversion output must not replace the source workflow")
        if output.exists() and not overwrite:
            raise WorkflowFormatError(f"Output exists: {output}; use --overwrite to replace it")
        registry = get_registry()
        target = registry.resolve_writer(output, format_name=to)
        if to is not None and output.suffix.lower() not in target.extensions:
            message = f"Output suffix {output.suffix!r} does not match --to {to}; using {to}"
            if on_warning is not None:
                on_warning(message)
            else:
                warnings.warn(message, UserWarning, stacklevel=2)
        definition = registry.resolve(source).read_workflow_definition(source)
        text = target.render_workflow_definition(definition)
        _write_output(output, text, overwrite)
        return output
    except OSError as error:
        raise WorkflowFormatError(f"Cannot write converted workflow: {error}") from error

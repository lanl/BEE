Converting native workflows
===========================

``beeflow convert`` exports native Python and versioned BEE YAML workflows
without starting BEE services or submitting jobs:

.. code-block:: sh

   beeflow convert workflow.yaml --output workflow.py
   beeflow convert workflow.py --output exported.yaml
   beeflow convert workflow.yaml --output exported.yml

Python and YAML describe the same native workflow features. Conversion writes
one standalone **definition file**, not a workflow archive or an execution-state
snapshot. No additional dependencies beyond the core installation are required.

Output selection and protection
--------------------------------

* ``--output`` / ``-o`` is required. Its suffix selects an installed writer:
  ``.py`` for Python, ``.yaml`` / ``.yml`` for BEE YAML, case-insensitively.
* ``--to NAME`` explicitly selects a writer. If the suffix disagrees, conversion
  warns and uses the requested format. Rename such files appropriately before
  relying on automatic input-format discovery.
* Unknown suffixes without ``--to`` and ambiguous writer claims are errors.
* Existing output files require ``--overwrite``. Even with that flag, conversion
  refuses to replace the input file, a hard link to it, or an output symlink.
* Validation and rendering finish before writing begins. Output is published
  atomically; a failed conversion does not truncate an existing destination.
  The output directory must already exist.

.. code-block:: sh

   # Explicit selection overrides the suffix, with a warning:
   beeflow convert workflow.py --output exported.txt --to yaml
   # Replace a previous export, never the source:
   beeflow convert workflow.py --output exported.yaml --overwrite

Preserved semantics
-------------------

Conversion uses ``beeflow.common.workflow_definition.WorkflowDefinition``, a
version-1 data-only authoring representation. It deliberately does **not** use
the execution/database models: those may already contain resolved paths,
generated IDs, runtime state, flattened commands and translated hints.

The representation preserves:

* Workflow name, description and task order.
* Ordered commands and literal parameter values, keeping ``params`` and
  ``inputs`` separate even when names overlap.
* Explicit ``{from: task/output}`` references, including forward references.
  A literal string such as ``producer/file`` remains a literal, not a reference.
* Explicit ``depends_on`` edges separately from data-flow dependencies.
* Output names/globs, task workdirs, stdout and stderr.
* Resource settings, scheduler options, container images, bind mounts and
  required-container flags.
* Pre/post script paths without reading or embedding script content.

Commands are normalized to lists; unset fields and empty/default settings are
canonicalized. Python path objects used for task workdirs become path strings.
Reconstructing or inspecting a definition returns detached objects/documents;
mutating them does not change the stored snapshot.

The YAML structure is shared with the strict version-1 YAML loader. Duplicate
keys, unknown YAML fields, invalid references and dependency cycles are rejected.
Python-specific objects, non-finite floating-point values, custom authoring
subclasses and unrecognized attributes are rejected rather than stringified or
silently omitted. Conversion preserves supported authoring data; it does not
promise that every preserved scheduler setting or resource is valid on every
execution host.

Validation here checks authoring structure, references and cycles, not script
availability or the entire runtime configuration. In particular, the existing
runtime parser's boolean param/input typing remains a parity-audit item;
conversion preserves such literals rather than coercing them to strings.

Generated Python uses the native API directly. Tasks are created before
references and dependencies are assigned, so forward references do not require
reordering tasks. Names and commands are emitted as quoted literals, never used
as Python identifiers or executable source fragments.

Limits and trust boundary
-------------------------

.. warning::

   Reading a Python workflow executes its workflow-building code, just as
   submission does. Only convert trusted Python files. YAML conversion uses the
   safe native YAML loader. Installed format adapters are trusted Python code.

* Python source comments, formatting, functions and control flow are not
  reconstructed. The export describes the workflow those functions built.
* Job override files are not applied or embedded. The original declared values
  are retained; job overrides remain a submission-time concern.
* External scripts, images, input files and other assets are **not copied**.
  Relative path strings are preserved verbatim, not rebased to the output
  directory. Keep the corresponding resource layout accessible when relocating
  an exported definition; conversion is not a self-contained asset bundle.
* Only single workflow definition files are accepted here, not directories,
  submission packages, archived runs or database records.
* CWL and legacy Python CWL-generation workflows remain supported for submission,
  but this slice does not convert them. Their reader has no loss-checked authoring
  importer yet, and CWL export is not implemented. Conversion fails explicitly
  instead of using potentially lossy execution-model reconstruction.
* Checkpoint/build/workload features absent from the native authoring schema are
  not silently added or dropped. Their parity audit and supported CWL conversion
  remain subsequent phase-4 work.

Programmatic conversion and adapters
------------------------------------

.. code-block:: python

   from beeflow.common.workflow_conversion import convert_workflow
   from beeflow.common.workflow_definition import WorkflowDefinition

   definition = WorkflowDefinition.from_workflow(workflow)  # native API Workflow
   document = definition.to_document()  # detached versioned plain data
   restored_workflow = definition.to_workflow()
   convert_workflow("workflow.yaml", "workflow.py")

``WorkflowFormat`` adds two optional hooks without changing the existing
execution ``parse`` contract:

* ``read_definition(path) -> WorkflowDefinition`` imports authoring semantics.
  It must reject unsupported source features rather than approximating them.
* ``write_definition(definition) -> str`` renders the destination definition.
  It must reject unsupported target features before returning any output text.

Hooks default to ``None``: execution-reading support does not imply conversion
or export support. ``FormatRegistry.resolve_writer(path, format_name=None)``
selects only writers by suffix and never probes destination file contents.
Registry wrappers validate representation/return types and add format context
to failures. Extension authors remain responsible for faithful translation;
model validation cannot prove an arbitrary writer is lossless.

See :doc:`workflow_formats` for entry-point registration and
:doc:`workflow_spec` for native authoring fields.

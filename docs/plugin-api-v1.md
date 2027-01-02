# Plugin API v1 guide

> **Draft and unreleased.** The lifecycle and shared Project Model are implemented, but the examples are illustrative
> and provisional details may change before release. Open design questions are recorded in the
> [API v1 design notes](design/plugin-api-v1.md).

This page is a design guide for review. The [draft API reference](reference/plugin-api-v1.md) is generated from the
public Python docstrings when the documentation is built; it is not maintained as a separate hand-written reference.

## Overview

The plugin API gives parsers, generators, and flows access to a shared Project Model:

- A **parser** populates the project from a project specification.
- A **generator** reads project inputs and normally adds its own outputs, deciding their types and properties without
  changing existing files or their properties. A generator handles the IP staging workaround, which can relocate an
  existing reference to a copy.
- A **flow** reads project information to perform a simulation, implementation, or other workflow.

These are recommended responsibilities, not enforced permissions. Any plugin may add, modify, and query the model
through the public operations; a parser or flow can generate files and add them too. The core creates the project and
maintains its structural consistency; plugins do not need to access its graph implementation. Plugin model mutations,
including project attribute changes, must occur inside `project.edit()`; the core rejects mutations outside it.
Read-only queries do not require an edit block.

The examples use the versioned import path:

```python
from simplhdl.api.v1 import FileReference, Project
```

The exact plugin hook signatures and registration mechanism are still under review. The examples below show model
operations rather than complete installable plugins.

## Register a plugin

An independently distributed plugin registers its Parser, Generator, or Flow under the `simplhdl.plugins` entry-point
group in its `pyproject.toml`:

```toml
[project.entry-points."simplhdl.plugins"]
my_parser = "my_package.parser:MyParser"
my_generator = "my_package.generator:MyGenerator"
my_flow = "my_package.flow:MyFlow"
```

Each entry points to a plugin class that imports the v1 interface from `simplhdl.api.v1`. A package can register one or
more plugins and declares its compatible SimplHDL versions in its own package metadata.

## Project lifecycle

The core creates a run context with a diagnostic reporter before loading plugins. It then creates a project and passes
it to the selected parser. After parsing, the core prepares and validates the model, runs generators according to
priority, and then runs the selected flow. Equal-priority generators run sequentially in registered-name order by
default. `--parallel-generators` opts into concurrent peers, bounded by `--generator-workers` (a positive number,
defaulting to the detected CPU count or one). Peers must not depend on one another's outputs; all peers finish before
the next priority group starts. Reads observe completed edits, not partial edits.

The core validates after parsing and, by default, after all generators before the flow. The provisional
`--validate-after-each-generator` debugging option instead validates after each generator, including a no-op generator;
it serializes generators even when parallel execution was requested.
In both modes, the core prepares edits for later priorities. Validation uses one stable model state, waiting for an
active edit or using a consistent snapshot as needed. Structural errors stop progression; warnings do not, unless
promoted by configuration.

Each plugin must finish or join its own background work that accesses the Project Model before its hook returns.
Plugins may use threads or processes without managing model locks. The core manages its own Generator workers; it does
not promise to discover arbitrary plugin-created work that starts after a hook returns.

A file expected from a generator does not have to exist when the initial project is parsed. Its availability is checked
when it is needed.

Generators receive a description of the target flow. It includes the purposes prepared for the current run, such as
simulation, implementation, or both, and extensible tool identifiers. A flow preparing a project for both purposes can
report both even if only one is immediately executed. A generator normally uses the categories and consults tool
identifiers only when a format genuinely depends on a specific tool, rather than hardcoding flow names. Category values
and the exact generator hook remain under review. A generator uses the flow description and its own knowledge of
supported tools to decide whether and how to generate files and how to report unsupported tools. A flow need not know
about individual IP generators or declare their native file types. The core cannot predict or resolve every
vendor-specific dependency; if a generator misses an incompatibility, the downstream flow or tool may fail.

The core calls each enabled generator's `run()` hook according to priority; sequential execution is the default, and
generators with the same priority may run in parallel when configured. A generator inspects the current model and target
flow and returns without making changes if it has no work. The core does not skip generators based on declared input
file types or infer tool compatibility for them. Equal-priority generators must not rely on seeing each other's outputs
during a run; dependent generators need an earlier priority or a user-configured order. All generators at one priority
finish before the next priority begins, and the core serializes plugin mutations of the shared model so only one plugin
changes it at a time. Concurrent read visibility is consistent: other plugins' model reads do not observe half-finished
edits. The core can block reads or provide consistent snapshots without exposing read locks to plugins. Separate reads
may see different completed edits. The editing plugin can query its own changes inside the block; queries that require a
valid dependency order may fail if the graph is temporarily invalid. The model-editing interface remains under review.

An unhandled exception escaping a plugin hook is a fatal event: the run stops and the traceback is retained. The core
provides a `project.edit()` context manager for grouped, exclusive model edits. The core prepares the model when an
outermost edit exits; full validation occurs at the lifecycle boundaries described above. An
exception escaping the edit block fails the run even if a plugin catches it afterward. The core prevents further model
edits, safely stops or awaits other workers, and retains the traceback. The failed run's model is discarded; rollback is
not required, and files already written are not automatically rolled back. A generator may use multiple outermost edit
blocks. Nested blocks share the outer edit and prepare only when it exits. An exception escaping an inner block also
fails the run, even if caught afterward. Effective errors and fatal diagnostics prevent further edits and abandon the
run, safely stopping or awaiting parallel workers. Diagnostics demoted to warnings follow the configured continuation
rules. Provisionally, the outer `EditSession.result` reports preparation diagnostics only; it is not the full model
validation result. Full validation diagnostics are available through the run context at lifecycle boundaries.

During migration, the temporary legacy adapter coordinates defines, parameters, generics, plusargs, project name and
part, design top levels, hooks, targets, the build directory, and public Design, Fileset, and File operations with v1
edits. It copies mutable inputs, guards supported nested built-in containers, and reports values it cannot safely isolate.
Individual legacy operations are coordinated, but a legacy hook is not an implicit grouped edit: concurrent v1 reads
may see its completed operations before the hook returns. Joined plugin workers can use the shared model without a
plugin-managed lock; a conflicting legacy write during an active v1 edit is reported as an error.
File provenance and Target references belonging to a different Project Model cannot be shared when they cannot be
coordinated. The legacy `File.set_path_relative_to()` setting is process-global: it is coordinated with the current
legacy Project, not isolated between independently active Projects. Avoid changing it while another Project is active.
The adapter does not promise permanent unversioned compatibility or protect private implementation state and unrelated
legacy-facing attributes from concurrent mutation.

```python
with project.edit() as edit:
    ...  # Update the model.

if edit.result is not None and not edit.result.can_continue:
    ...  # Stop this plugin's further work.
```

A generator author declares a numeric priority without naming other generators; higher values run earlier and the base
default is 50. Users can override priorities and choose sequential or parallel execution, with sequential execution as
the default. The core does not infer a complete generator dependency graph from input and output types; users are
responsible for ordering generators whose outputs feed others. In parallel mode, users can limit the number of
concurrent generators within a priority group; this does not limit processes started by an individual tool. Without a
configured limit, the detected available CPU count is the upper bound, with at least one worker. An explicit limit must
be a positive integer; zero and negative values are invalid rather than special meanings. Configuration syntax remains
under review. In sequential mode, equal-priority generators are ordered deterministically by registered name; this order
does not establish a dependency. Core configuration maps generator names to numeric priority overrides; unlisted
generators retain their declared defaults. For example:

```toml
[generator.priority]
jinja2 = 100
quartus_generator = 50
vivado_generator = 50
```

This syntax is implemented provisionally and may change before release. Equal configured priorities can run in parallel
when enabled.

The core provides each generator with its own default directory under the flow build directory and also makes the shared
flow directory available. The current provisional layout uses `<registered-generator-name>/` beneath the flow build
directory. Generators can access earlier outputs through the Project Model; the directories are not a filesystem
sandbox. Generators produce new files in their dedicated directories and do not modify original source files. Handling
invalid or conflicting directory names remains under review. The draft `Generator.run()` receives the generator-specific
directory directly and accesses the shared flow directory through `flow.build_dir`.

The current Vivado flow supports implementation, and Xsim is a separate simulation flow. A future Vivado project flow
could prepare both simulation and implementation for the GUI and report both categories. This API draft does not
implement that extension or decide who prepares native IP simulation models.

## Define a flow

The core creates a flow's CLI subcommand from its registered name. An optional `add_arguments()` classmethod adds
flow-specific arguments using the supplied standard `argparse` parser.

The draft `describe()` hook reports the purposes and tools for generators before they run. For an actual Flow
invocation, the provisional optional `preflight()` hook runs after `describe()` and before any Generator is constructed.
Inspection uses `describe()` but does not invoke `preflight()`, even when it requests generation. The same flow instance
then receives `run()` after generation, with the description and current Project Model:

```python
from simplhdl.api.v1 import Flow, FlowInfo


class MyFlow(Flow):
    @classmethod
    def add_arguments(cls, parser) -> None:
        parser.add_argument("--step", choices=("project", "build"), default="build")

    def describe(self, context, config, project, build_dir):
        return FlowInfo(categories={"implementation"}, tools={"example.tool"}, build_dir=build_dir)

    def preflight(self, context, config, project, info) -> None:
        # Check execution-specific destinations before generators run.
        ...

    def run(self, context, config, project, info) -> None:
        step = context.cli.args.step
        # Use step, the project, and info.build_dir to carry out the flow.
        ...
```

The parsed `argparse.Namespace`, including parser defaults, is available through `context.cli.args`. When combining
settings from the CLI, environment, and configuration, use `context.cli.explicit()` so a parser default is not mistaken
for a user-supplied CLI value. Category and tool identifiers, exact signatures, and how non-CLI runs supply a namespace
remain under review.

## Configuration

SimplHDL configuration is TOML. The core loads it and provides each plugin with its own section. User file-type mappings
and SimplHDL diagnostic severity overrides belong to core configuration because they apply across plugins. Plugin
sections contain plugin-specific behavior. For example:

```toml
[core.file_types]
".foo" = "acme.custom"

[core.diagnostics]
"vivado.*" = "error"
"vivado.ip.notice" = "info"

[peakrdl.regblock]
cpuif = "apb3"
```

The example above is a design sketch, not current core configuration syntax. During implementation, the provisional
plugin-section syntax below is read from the file named by `SIMPLHDL_CONFIG` (quote registered names containing dots):

```toml
[plugins.parser."example.parser"]
mode = "strict"

[plugins.generator.example]
enabled = true

[plugins.flow.example]
workers = 0
```

These names and syntax remain subject to review before release. The file is loaded once per run on first use by a v1
plugin; invalid or unreadable files and non-table plugin sections fail the run. Each hook receives a detached section;
existing legacy sections and priority settings remain separate during migration. Plugins register diagnostic defaults
with the core; the core applies user overrides. Each plugin hook receives its plugin's section explicitly alongside the run
context. A missing section is an empty mapping; the plugin interprets and validates its own options. Precedence with
command-line and environment settings is, from highest to lowest: an explicit command-line option, environment variable,
TOML configuration, then plugin default. A command-line parser's default is not an explicit option and must not silently
override TOML. Migration from current sections is still under review.

Each plugin decides how to validate its own options. The recommended behavior for an unknown key is a warning naming the
key. An invalid explicit command-line value is an error and does not automatically fall back. For an invalid environment
or TOML value, the recommended behavior is a warning and a fallback to the next lower-priority source. The plugin
default is used only when fallback is allowed and no higher-priority source provides a valid value. If a required option
has no valid value from any source, a fatal diagnostic is recommended; an optional option may remain unset. For a
deprecated but still supported setting, the recommendation is to use it with a warning; removed or invalid settings can
fall back. The plugin maintainer decides the deprecation policy.

The core provides an optional configuration helper that resolves one option at a time. Plugins supply candidate values,
validation rules, and defaults; the helper applies the agreed precedence and fallback behavior. Plugins can instead
handle configuration themselves. The helper distinguishes a missing candidate from an explicit falsey value, such as
zero, `False`, or an empty string, which can be used when the plugin accepts it. The helper's detailed interface remains
under review. Plugins can optionally provide conversion before validation for CLI, environment, and TOML candidates;
conversion failures follow the same source-specific rules as invalid values. A plugin default is already in its final
type and is validated without conversion. Plugins signal expected invalid input using `InvalidOptionValue`; other
converter or validator exceptions surface as plugin failures rather than triggering a silent fallback. Wrap standard
converter exceptions such as `ValueError` when they represent expected invalid input:

```python
from simplhdl.api.v1 import InvalidOptionValue


def convert_count(value: str) -> int:
    try:
        return int(value)
    except ValueError as exc:
        raise InvalidOptionValue("expected an integer") from exc
```

The helper returns an `OptionResolution` containing the selected value, its source, whether a value was set, and whether
execution can continue. Diagnostics are reported through the core reporter. The presence flag distinguishes an unset
option from an explicitly supplied value, including `None` when the plugin accepts it. Plugins access the helper through
`context.options.resolve`. Use the public `UNSET` marker for a source that did not supply the option:

```python
from simplhdl.api.v1 import UNSET, OptionSourceLabels

labels = OptionSourceLabels(
    cli="--seed",
    env="SIMPLHDL_QUESTASIM_SEED",
    toml=("questasim", "seed"),
)

result = context.options.resolve(
    "seed",
    cli=context.cli.explicit("seed"),
    env=env_candidate,
    toml=config.get("seed", UNSET),
    default=1,
    labels=labels,
    validate=validate_seed,
)
```

The example assumes `env_candidate` is `UNSET` when not supplied. `context.cli.explicit("seed")` returns the supplied
CLI value or `UNSET` when absent; a command-line parser's implicit default is not an explicit candidate. The name is the
argument-parser destination, so aliases for that destination refer to the same option. Asking for an unknown destination
is a plugin error rather than returning `UNSET`. Detailed callable types and helper diagnostic identifiers remain under
review. Repeated options return the argument parser's final parsed value, respecting its action, such as append or
count.

The core tracks which CLI options were explicitly supplied, so each plugin does not need to implement its own tracking.
CLI parse errors, such as unknown options or missing arguments, go through the core diagnostic reporter while retaining
usage text and a nonzero exit status. A help request is normal output, not a diagnostic. Flow plugins declare
command-line arguments using Python `argparse` objects supplied by the core rather than a new option-definition system.
API v1 does not support parser- or generator-specific CLI options.

Plugins can supply optional source labels so diagnostics identify the exact CLI option, environment variable, or TOML
key. `OptionSourceLabels` groups those labels, preserving TOML key segments separately. Without a label, the helper
reports the option name and source category.

Plugins can also opt in to an unknown-key check without declaring a full schema:

```python
result = context.options.check_unknown_keys(
    regblock_config,
    known_keys={"cpuif", "type_style"},
    section_path=("peakrdl", "regblock"),
)
if not result.can_continue:
    # The reporter has already presented the diagnostics.
    ...
```

Unknown keys produce `simplhdl.unknown_config_key` warnings by default; user severity configuration still applies. The
identifier remains provisional. The helper checks only the supplied section; plugins call it separately for nested
sections. An optional `section_path` identifies the full TOML key in diagnostics. Keeping path segments separate also
permits TOML keys that contain dots.

Resolution stops at the first valid candidate. Lower-priority values, including the plugin default, are not validated
unless fallback reaches them; plugin tests should exercise defaults directly.

If the helper evaluates a plugin-supplied default and its validator rejects that default, it raises a plugin error
rather than treating the failure as invalid user configuration or silently leaving the option unset.
`InvalidPluginDefaultError` identifies the option and chains the original `InvalidOptionValue`, preserving the traceback
to the calling plugin code. It does not require the registered plugin identifier.

## Build a project model

A project contains reusable **filesets**. A fileset groups file references and may depend on other filesets. A file
reference represents a use of a filesystem file or directory, including its type, library, and other properties. A
directory reference can be a search path for Verilog include files or memory files; its type tells plugins how to use
it.

The Project Model exposes Verilog-style `defines`, Verilog/SystemVerilog `parameters`, VHDL `generics`, and simulation
`plusargs` as project properties for flows, generators, and other plugins. They are managed mappings: reads do not
require an edit block, but changes do. Supported value representations remain under review.

```python
with project.edit():
    project.defines["DEBUG"] = "1"
    project.parameters["WIDTH"] = "32"
    project.generics["DATA_WIDTH"] = "32"
    project.plusargs["UVM_TESTNAME"] = "tb_test"
```

A project target describes a named flow invocation, essentially what the user would enter on the command line. A parser
can provide targets to the Project Model, and the runner invokes the selected flow with its normal parsed arguments.
Target support is optional for each parser and its project format; projects without targets can invoke flows directly.
Generators and flows do not need a separate target argument. The target interface and default-target selection remain
under review.

The parser receives the project created by the core. Each parser resolves declared paths according to its specification
format before supplying absolute paths to the model. The SimplHDL parser resolves paths relative to the specification
file that declares them; other parsers may use different rules. In this example, `project_dir` is the absolute directory
containing the declaration.

A parser hook populates the project directly and returns no root fileset. The core prepares and validates the populated
model. It can select a parser automatically by probing recognition hooks in priority order. If no specification is
supplied, each parser can discover one using its own rules. Successful recognition identifies the discovered
specification, and the core passes that same result to the parse hook instead of requiring a second discovery. The draft
`Parser.recognize()` returns an absolute specification `Path` for a match or `None` for no match; `Parser.parse()`
receives that same path. `None` means an ordinary mismatch; unexpected recognition failures are reported rather than
silently treated as no match. Recognition should be read-only and lightweight by convention, avoiding generated files
and builds; this is not enforced as a sandbox. Registration, priority configuration, and detailed error handling remain
under review. If discovery finds multiple equally valid specifications, the parser reports an ambiguity error rather
than selecting one arbitrarily. A parser may use a documented rule that unambiguously prefers a candidate. The core
probes all parsers at the highest matching priority; if more than one matches at that priority, it reports an ambiguity
instead of selecting by registration order. If no parser at a higher priority matches, the core continues to lower
priorities; priority expresses preference rather than forcing a parser. The core assigns equal default priority to
third-party parsers above an equal lower priority for bundled parsers, including the built-in SimplHDL parser. Plugins
do not declare their own default priority; users can change priorities in core configuration using an ordered list of
parser names. Listed parsers are probed in that order before unlisted parsers, which retain their core-assigned default
groups. A listed parser that is not installed produces a warning by default; selection continues with the remaining
parsers. For example:

```toml
[parser]
priority = ["custom_parser", "simplhdl_parser"]
```

This syntax is implemented provisionally and may change before release. `SIMPLHDL_PARSER` also supplies an override.

```python
from pathlib import Path

from simplhdl.api.v1 import Project


def populate_project(project: Project, project_dir: Path) -> None:
    with project.edit():
        project.name = "example"
        project.part = "xc7z020"
        project.top_levels = ["top"]

        common = project.add_fileset("common", library="work")
        common.add_file(project_dir / "rtl/types.vhd")
        common.add_file(project_dir / "rtl/common.vhd")

        design = project.add_fileset("design", library="work")
        design.depends_on(common)
        design.add_file(project_dir / "rtl/top.vhd")
        design.add_file(project_dir / "rtl/other.vhd", library="other_lib")
```

An individual file reference can override its fileset's default library. The Project Model also represents project
configuration such as defines, parameters, generics, plusargs, and targets. Their detailed interfaces remain provisional.

The project-wide default library and named hook commands can be set and read through the shared model:

```python
with project.edit():
    project.default_library = "work"
    project.add_hook("pre", "python3 scripts/prepare.py")
    project.set_hook("post", ["python3 scripts/report.py"])

default_library = project.default_library
pre_commands = project.hooks.get("pre", ())
```

Setting an unknown default library creates it with the usual defaults; `project.set_library()` can specify its metadata.
`add_hook()` appends a command, while `set_hook()` replaces the commands for a name. The `hooks` query is a detached,
read-only snapshot. Flows decide which named hooks they support and when to run them.

### Shared filesets and duplicate files

Multiple filesets can depend on the same fileset. Traversal visits that shared fileset once; reaching it through more
than one dependency path does not produce a duplicate warning.

Fileset names can reflect a source specification path, but separate filesets can have the same name. Reuse means linking
the same fileset, not merging separate filesets solely because their names match. The core provides a way to find or
reuse a fileset using an optional parser-supplied source identifier, such as a resolved specification path. The
identifier can include relevant context: the same specification used in two different libraries can produce two distinct
filesets. Generated filesets need not have an identifier. Reusing one identifier for incompatible fileset configurations
is an error; the diagnostic identifies both declarations. A parser uses distinct identifiers for genuinely different
contexts. Detailed compatibility rules remain under review.

Use the proposed `get_or_create_fileset()` operation to link a shared fileset to each parent while populating it only
once:

```python
with project.edit():
    fileset, created = project.get_or_create_fileset(
        source_id=(spec_path, library),
        name=str(spec_path),
        library=library,
    )
    parent.depends_on(fileset)
    if created:
        populate(fileset)  # Uses the current edit block.
```

Separate declarations of the same physical path with the same relevant properties produce a warning and normally result
in one active use. References with different meaningful properties remain distinct. For example, the same VHDL source
used in two libraries represents two uses. A tool-specific flow may need to stage a copy if its tool cannot accept the
same path in both libraries.

Declaring an equivalent file in multiple filesets is a structural issue that can cause ordering confusion. Reuse a
shared fileset instead. The diagnostic is a warning by default and can be promoted to an error by user configuration.
Repeating an equivalent declaration within one fileset also produces a warning.

For a selected usage, declarations that differ only in applicability but have identical effective compilation properties
normally result in one active use and a duplicate warning. Both declarations remain inspectable. For example, a
simulation-only declaration and a simulation-and-implementation declaration of the same file in the same library are
compiled once for simulation; only the second declaration applies to implementation.

References to the same physical path and library with conflicting effective compilation properties remain distinct and
produce a warning. The flow decides whether its tool can handle them; the core does not silently merge them or reject
them solely because their settings differ.

Validation reports duplicate and conflicting declarations with overlapping usages even when they do not apply to the
selected flow. Queries do not repeat these warnings. Declarations with disjoint usages do not produce a duplicate
warning solely because they name the same file.

Plugins identify which of their properties affect compilation. The core uses that information to compare references
without treating descriptive metadata as a compilation difference. For duplicate comparison, the core resolves symbolic
links when possible, while retaining the parser-supplied paths for diagnostics and tool invocation. Missing generated
files must not be required to exist for this comparison. The property declaration mechanism and remaining
path-normalization rules are still under review. De-duplication must retain enough declaration information to explain a
warning.

## Select files

Use the model's file queries rather than accessing its internal graph. A flow can select active files in compile order:

```python
from simplhdl.api.v1 import Project


def simulation_vhdl_files(project: Project):
    return project.files(
        view="active",
        usage="simulation",
        file_type="vhdlfile",
        order="compile",
    )
```

The proposed query supports filtering by file type, library, simulation or implementation usage, source versus generated
status, and declared versus active view. Plugins can also query filesets, dependencies, and project configuration. The
complete query signatures and behavior for plugin-defined properties remain under review.

A type filter includes the requested type and its specializations, including indirect specializations. For example, a
query for an HDL type can return Verilog, SystemVerilog, and VHDL references.

A flow can select multiple usages as one ordered union:

```python
files = project.files(usage={"simulation", "implementation"}, order="compile")
```

A reference applicable to both selected usages appears once. Distinct references, such as the same VHDL source in
different libraries, remain distinct.

### Compile order

Today, the file order supplied by the user is sequential compile order and must be respected. An explicit user order can
override a conflicting dependency; the core reports a warning. A cycle in fileset dependencies is a validation error.

If duplicate declarations imply contradictory file orders that cannot both be satisfied after de-duplication, validation
reports an error. An explicit user order can resolve the conflict, with a warning that a declared order was overridden.

A future VHDL/Verilog analyzer may infer dependencies between individual files. A flow may use those constraints for
parallel compilation if it supports it. The analyzer and the interaction between inferred dependencies, declared order,
and overrides are not specified by this draft.

## Record generated files

A generator adds outputs alongside its inputs, which remain active for other Generators and Flows. Provenance can
associate multiple inputs with multiple outputs. Each Flow selects the files it supports; for example, a simulator can
select generated HDL without compiling the template or IP specification that produced it.

Any plugin adding a generated output specifies a registered `file_type` or explicitly uses `None` for an unknown type;
user extension mappings do not automatically override or validate that declaration. A plugin may explicitly consult the
mapping when appropriate: Jinja2 can use the rendered filename because the user controls both the template and mapping.
The draft exposes `context.file_types.detect(path)` for this purpose. Declaring an unregistered output type identifier
is a plugin error; the core does not automatically fall back to an extension mapping. The plugin, not the core, decides
how to respond to an unknown detection result.

Staging the same file at a different path is distinct from adding a transformed output. A generator can copy
a Quartus Qsys or Vivado IP file to its output directory and call `project.relocate_file()` to change its active path.
This model operation does not copy, move, or delete files on disk. It changes the path only, retaining existing
properties and ordering relationships. A plugin can change supported file properties separately. User-declared file
ordering remains unchanged; a Generator may place its own output relative to an input. The original declared path
remains inspectable in the source view; later generators and flows see the new active path. Relocation
affects only the specified reference, not other distinct references to the same physical path. A previously obtained
active reference shows the new path after the edit completes; a path value read before relocation remains unchanged.
File-reference properties are read-only to callers; changes use explicit model operations inside an edit block.
`project.update_file(reference, ...)` updates supplied ordinary properties, such as library or usage, and leaves omitted
properties unchanged. Relocation uses a separate operation. Supported property names, value types,
and other clearing semantics remain under review. Supplying `library=None` removes the file's library override so it
uses the fileset default; omitting `library` leaves it unchanged. A supplied usage collection replaces the existing
usages rather than merging with them; omitting `usage` leaves it unchanged. A file in the Project Model must have a
non-empty usage.

Additional type-defined properties, including inherited defaults, are readable through the read-only
`FileReference.properties` mapping. Change values with `project.update_file()` inside an edit block; omitted keys remain
unchanged. Plugins may also provide typed helpers without making them necessary for generic access:

```python
scope = constraint.properties["scope"]

with project.edit():
    project.update_file(constraint, properties={"scope": "my_block"})
```

`project.files()` returns a collection whose membership is a snapshot at query time, while its active references remain
live and can reflect later completed edits. Query again to see changes to the selection, including added or removed
files and references that no longer match the filters.

Passing a reference made inactive by a legacy operation to `relocate_file()` is a plugin error: the operation raises an
exception and the run stops. Relocation itself does not make the reference inactive. The same rule applies to any
operation requiring an active reference; historical references remain usable where explicitly supported, such as
provenance. The run fails even if the plugin catches the exception inside an edit block; the core prevents further model
edits and safely stops or awaits other workers. An inactive reference retains its last path and properties for
inspection; it does not redirect to a replacement.

`FileReference.is_active` reports whether a reference is currently active. To prevent another plugin from changing it
between a check and an active-reference mutation, perform both inside the same edit block. A source-view reference keeps
its declared path and properties; while it reports active, it can also identify that active use for model edits.

The tool can write beside or update the copy without touching the original source, which can be used again on a later
run. A staging generator must run at a higher priority than generators that need the new path; equal-priority peers
cannot depend on seeing each other's changes. Model-collision and validation behavior remains under review.

The generator handles format-specific staging and path adjustments for related files, such as relative references from
an IP file. If it cannot stage safely without risking changes to source files, it reports an error instead of
proceeding. If different inputs would collide at the same staging path, it reports an error rather than overwriting one
with the other. On a later run, it can reuse its own staged path for the same input and refreshes the copy when it
differs from the source, including when a tool changed the copy. If it cannot identify an existing staging path as
belonging to the same input, it reports an error rather than overwriting it. The core does not interpret vendor formats
to perform this work. When a copy is refreshed, the vendor-specific generator or flow decides whether existing
tool-generated outputs need invalidation or regeneration; the core does not automatically delete them.

```python
from pathlib import Path
from shutil import copy2

from simplhdl.api.v1 import FileReference, Project


def stage_ip(project: Project, ip: FileReference, staged_path: Path) -> None:
    # The caller prepares the destination directory and checks staging ownership and collisions.
    copy2(ip.path, staged_path)
    with project.edit():
        project.relocate_file(ip, path=staged_path)
```

Input provenance is useful for inspection by clients such as MCP. It is separate from compile ordering and does not by
itself define rebuild rules or line-level source mapping. Where supported, a generator may additionally emit source-line
directives in generated HDL; tool support and MCP presentation are separate concerns.

Provenance can be partial or unknown, for example when an external tool discovers inputs internally. A generator can
report what it knows and mark the information incomplete so MCP does not present it as exhaustive. `inputs=None` means
unknown provenance; a supplied input list is partial by default and can be marked complete with `inputs_complete=True`.

The generator is responsible for discovering and reporting the provenance it knows; the core does not inspect every
format or independently verify that the list is exhaustive. The current draft accepts Project Model file references as
inputs, including source-view and inactive historical references. A source-view input retains its declared path, while
an active-view input reflects its own path. How to represent contributing files that are not model file references remains
open; a generator can report partial provenance without registering additional active files.

Recording an output's provenance does not automatically consume its inputs. An input remains available to other
generators and may remain a source for the flow, including when the input was itself generated. A generator may produce
final artifacts, such as documentation, without registering them in the Project Model.

How a generator communicates a non-model output is the plugin's decision; it may report a path in a message. API v1 does
not require a separate core artifact registry. A free-form message does not by itself provide a structured output
inventory to MCP.

This example records a rendered template alongside its still-active input:

```python
from pathlib import Path

from simplhdl.api.v1 import FileReference, Project


def record_rendered_template(project: Project, template: FileReference, output: Path, output_type: str) -> None:
    with project.edit():
        project.add_generated_file(
            path=output,
            inputs=[template],
            fileset=template.fileset,
            file_type=output_type,
            insert_after=template,
        )
```

For transformed outputs and relocated files, the generator decides their properties and ordering relationships,
including whether to use those of an input. The detailed operations for expressing those choices remain under review. A
generated file's source relationships must remain available for inspection. A generator must be able to specify the
compile order or dependencies between its outputs, rather than relying on filenames or incidental exporter order. Use
`after` to name files that must be compiled first; they need not be immediately adjacent. This is separate from
`inputs`, which records provenance:

```python
with project.edit():
    package_file = project.add_generated_file(
        path=package_path,
        inputs=[rdl_source],
        fileset=rdl_source.fileset,
        file_type="vhdlfile",
    )
    module = project.add_generated_file(
        path=module_path,
        inputs=[rdl_source],
        fileset=rdl_source.fileset,
        file_type="vhdlfile",
        after=[package_file],
    )
```

If an `after` predecessor is absent from the final compile plan and unavailable to the flow, the flow reports an error
before execution rather than silently ignoring the constraint or automatically adding the file. Exploratory file queries
may omit predecessors without failing. How precompiled dependencies are represented is still under review.

The core provides `project.validate_compile_plan(files)` for a flow's final selection. It returns a `ValidationResult`
with diagnostics and a `can_continue` flag. Its diagnostics describe this plan; `can_continue` is also false if the run
has already failed. Normal validation outcomes are not raised as exceptions; misuse and unexpected failures may raise
exceptions. The flow remains responsible for tool-specific checks.

```python
result = project.validate_compile_plan(files)
if not result.can_continue:
    # Stop before executing the flow; diagnostics have been reported by the core.
    ...
```

## Register and detect file types

Each file type, including the unknown type, has a non-empty default usage. A parser decides how to interpret an empty
usage in the user's specification; files added to the Project Model must have a non-empty usage. The effective unknown
type is represented by `None` on a file reference. A type without a parent defaults to simulation and implementation. A
specialization inherits its parent's default usage unless it specifies a different one.

Plugins can define specialized file types outside the core. The core owns registration and discovery, including the
effective extension-to-type mapping. A type can identify more general parent types, allowing plugins to check whether a
type is the same as or a specialization of another, including through intermediate types. For example, a flow can
recognize specialized constraint types without hard-coding every concrete name. Specializations inherit their parents'
properties and defaults and can override those defaults. The property-declaration mechanism and resolution of conflicts
from multiple parents remain under review. This example shows a proposed registration operation:

```python
from simplhdl.api.v1 import FileType, FileTypeRegistry


def register_file_types(registry: FileTypeRegistry) -> None:
    registry.register(FileType("example.xci"), extensions=(".xci",))
```

Users can configure the effective mappings instead of accepting every default. An explicit user mapping can resolve
competing plugin defaults before mappings are activated. Each effective extension maps to one canonical type; unresolved
conflicts are errors, not a silent choice between plugins. Different-length suffixes can coexist: discovery uses the
longest match, such as `.qsys.zip` before `.zip`.

A user mapping to a type that no installed plugin has registered produces a warning by default rather than an immediate
configuration error. The type may belong to a plugin that is not installed. A file relying on that mapping remains
unknown; the core does not silently substitute another plugin's type, and the flow decides whether it can proceed.

A parser may explicitly declare a file's type. That type takes precedence over the extension mapping, which is used only
when no type is declared. An explicit type can identify a file whose extension is otherwise unknown. If no type is
identified, the model retains the file as unknown; a flow decides whether it can use it or must report an issue. If an
explicitly declared type is not registered, the core warns by default and retains the file as unknown; it does not fall
back to the extension mapping, even when that extension maps to a known type. `FileReference.declared_file_type` retains
the explicit type identifier for inspection, while `file_type` is `None` when the effective type is unknown. When no
type was explicitly declared, `declared_file_type` is `None`.

The configuration syntax, plugin registration hook, and representation of plugin-defined properties are still under
review. Content-based detection is not required for the initial API.

## Diagnostics and validation

Core validation checks general model rules, including fileset dependency cycles. Plugins check requirements specific to
their tools. Diagnostics are available as structured information and can also be presented in CLI or MCP output.

Each diagnostic has a stable identifier, severity, message, and relevant model locations. Users can configure specific
diagnostics to be promoted or demoted. The severity levels are `info`, `warning`, `error`, and `fatal`. Errors and fatal
diagnostics stop execution before the next stage. An error may be demoted when the operation can safely continue; a
fatal diagnostic cannot be demoted. Promoting a warning to an error prevents continuation. A plugin can specify the
severity of an individual occurrence before user configuration is applied. An error can be demoted only if its emitter
marks that occurrence as safe to demote; otherwise it remains an error and the core explains why the request could not
be applied. Fatal diagnostics cannot be demoted regardless of the marker. The configuration syntax remains under review.
Validation collects other problems it can safely detect before returning, stopping immediately only when continuing the
check is unsafe or impossible.

Plugins can issue diagnostics through the same message system as the core. Identifiers are stable and namespaced, for
example `vivado.unsupported_library`, so users can configure plugin diagnostics without collisions. Core and plugin
diagnostics are registered before emission with their default severities. The core detects duplicate identifiers,
applies user severity configuration, and makes registered diagnostics discoverable. Emitting an unregistered identifier
is a plugin error; the core does not silently register it or invent a severity. Related plugins may share a namespace,
but each complete identifier is registered only once; multiple plugins may emit that registered diagnostic. Namespace
allocation remains under review. Plugins emit diagnostics through a core-provided reporter, which applies user severity
configuration and collects structured messages for presentation. The CLI displays each diagnostic as it is reported and
does not print it again when the validation result is returned; the same diagnostics remain available for MCP and other
structured consumers. Ordinary debug and progress logging can continue to use Python logging. The reporter belongs to a
run context, not the Project Model, so it can report plugin-loading and registration problems before a project exists.
The context is run-scoped, not a global singleton; the core passes it explicitly to each run-scoped plugin hook,
including registration hooks. Registration hooks access the core-managed file-type and diagnostic registries through
that context. MCP extension registration is a separate server-startup hook and does not receive a per-run context;
individual requests that execute flows use their own run context. Exact hook signatures remain under review. Vendor
tools' own message identifiers are separate from SimplHDL's diagnostic registry.

User severity configuration can target an entire namespace, such as `vivado.*`, or an individual identifier. Within
each configuration source, an individual identifier takes precedence over a namespace; for nested namespaces, the most
specific match takes precedence over broader namespaces. Fatal and error-demotion rules still apply.

The global SimplHDL configuration file selected by `SIMPLHDL_CONFIG` may define severity overrides:

```toml
[diagnostics.severity]
"simplhdl.duplicate_reference" = "error"
"vivado.*" = "warning"
```

The CLI option `--diagnostic-severity IDENTIFIER=SEVERITY` applies a one-run override. CLI settings take precedence over
matching TOML settings, even when the TOML setting is more specific. Within each source, an exact identifier takes
precedence over a namespace, and the most specific namespace takes precedence over broader namespaces. The MCP server
applies the same global configuration to its independent startup scope, and its own explicit overrides take precedence
over matching TOML settings. Plugins document the diagnostic identifiers they define.

The core registers these diagnostics; plugin-specific documentation should list additional identifiers and defaults:

| Identifier                             | Default | Purpose                                                     |
| -------------------------------------- | ------- | ----------------------------------------------------------- |
| `simplhdl.plugin_registration`         | fatal   | A plugin could not be registered safely.                    |
| `simplhdl.plugin_error`                | fatal   | A plugin operation failed.                                  |
| `simplhdl.model_validation`            | error   | The Project Model or compile plan is invalid.               |
| `simplhdl.order_override`              | warning | An explicit file order overrides a dependency.              |
| `simplhdl.duplicate_reference`         | warning | Equivalent file references are declared more than once.     |
| `simplhdl.unmatched_severity_override` | warning | A configured identifier or namespace matches no diagnostic. |
| `simplhdl.invalid_cli_option`          | error   | An explicit CLI option is invalid.                          |
| `simplhdl.invalid_config_option`       | warning | A configuration or environment value is invalid.            |
| `simplhdl.unknown_config_key`          | warning | A plugin configuration section contains an unknown key.     |
| `simplhdl.missing_required_option`     | fatal   | A required option has no valid value.                       |
| `simplhdl.invalid_plugin_config`       | fatal   | SimplHDL configuration cannot be loaded safely.             |
| `simplhdl.file_type_mapping_conflict`  | error   | File-type extension mappings conflict.                      |
| `simplhdl.unavailable_file_type`       | warning | An explicitly declared file type is unavailable.            |

A configuration override for an unregistered identifier or an unmatched namespace pattern produces a warning by default.
Like other warnings, it can be promoted by user configuration. This differs from a plugin emitting an unregistered
identifier, which is a plugin error.

```python
def register_diagnostics(registry) -> None:
    registry.register("vivado.unsupported_library", default_severity="fatal")
    registry.register("vivado.recoverable_rule", default_severity="error")
```

```python
context.diagnostics.emit(
    "vivado.unsupported_library",
    message="The selected tool cannot use this library.",
    locations=[DiagnosticLocation(model_object=file_reference)],
)
```

For an error that the plugin can safely continue after demotion, it marks that occurrence explicitly:

```python
context.diagnostics.emit(
    "vivado.recoverable_rule",
    message="A recoverable rule was violated.",
    allow_error_demotion=True,
)
```

Parsers can supply optional source locations for model declarations and dependencies. A location identifies the source
document and can include a line and column. For example:

```python
from simplhdl.api.v1 import SourceLocation

with project.edit():
    fileset.add_file(
        path,
        source_location=SourceLocation(spec_path, line=12, column=5),
    )
```

If the parser cannot provide a line or column, it may omit them. Diagnostics should still identify relevant files or
filesets; duplicate warnings can include both available declaration locations. Each `DiagnosticLocation` can contain
both a model object and its source location, and either may be unavailable. A diagnostic can have multiple locations or
none.

## API compatibility

The plugin API is versioned independently from SimplHDL releases. A release can support multiple plugin API versions,
with each supported version adapting to the same underlying Project Model. Plugins using different versions can
participate in one run when their operations are compatible.

Compatible additions remain within an API version; breaking changes require a new version. SimplHDL 2.x will support API
v1. A compatibility adapter must report behavior it cannot preserve rather than silently change it. API v1 is the new
contract described here; it does not automatically provide an adapter for the current 0.14 interface. See
[ADR 0001](adr/0001-version-plugin-interfaces.md).

Core plugins across API versions share the existing `simplhdl.plugins` entry-point group rather than using a separate
group for each version. A plugin selects its API version through versioned imports and declares compatible SimplHDL
package versions in its packaging metadata. Supported version adapters present a common internal interface, so a
separate plugin API-version field or version-specific core branch is not required. Package constraints help during
installation but do not replace the compatibility adapters. The separate `simplhdl.mcp` extension group is not changed
by this decision.

For example, after a hypothetical 1.0 release, a plugin supporting SimplHDL 1.x and 2.x could declare:

```toml
[project]
name = "my-simplhdl-plugin"
version = "1.0.0"
dependencies = ["simplhdl>=1.0,<3.0"]
```

The API becomes a supported compatibility contract when it is implemented, tested, and released. Until then, this
reference and its examples are proposals for review.

## Reusable project inspection

The provisional `Inspector` works with the public shared Project Model and an optional selection of active references.
A Flow can call it from its normal `run` hook, including an `--info` path, without accessing core objects or graphs:

```python
from simplhdl.api.v1.inspection import Inspector


def inspect_simulation(context, config, project, info):
    inspector = Inspector(project, files=project.files(usage="simulation"))
    inspector.print_info(info.build_dir)  # Print project metadata, views, and graphs.
```

`Inspector.ordering()` returns selected dependent/predecessor pairs with equivalent declarations accounted for; it is an
exploratory view, not a substitute for validating a final compile plan. Selections have snapshot membership, while active
references remain live. Rendering shared Filesets visits each once, and plotting builds local graphs without mutating the
Project Model. `print_info()` may also be called without an output directory to omit graph files. It does not execute a
Flow or Generator; a Flow's normal lifecycle decides when to call it. The `info` command shows all source declarations
alongside selected active files when generation runs, the views differ, or their detached properties cannot be compared
safely; an inspected v1 Flow supplies its normal description but is not executed. Without `--generate`, inspection does
not construct or run Generators. For legacy Flow-specific selection, static Generator input-type hints can retain
relevant source inputs; missing hints produce a warning and a conservative view. These hints never determine whether a
Generator executes.

Before writing graph images, the inspector checks the source and active views for matching paths, symlink targets, and
existing hard-link aliases. It rejects a collision without modifying the referenced input. A safe symlinked output root
or an output nested beneath a directory reference remains usable. This check is not a filesystem sandbox and does not
protect unrelated outputs or concurrent filesystem changes.

For the provisional legacy-Flow inspection bridge, a Generator may also provide a side-effect-free static or class
method `inspection_applies(flow)` receiving a public `FlowInfo`. Returning `False` declares that the Generator
has no inputs for that Flow. Returning `True` declares that its static `supported_file_types` or registered
`inspection_input_type`, together with the Flow purposes and the Generator's usage restrictions, cover all possible
inputs. The registered input hint may be one type name or a tuple of names, including their specializations. A type hint
alone does not establish a safe v1 Generator selection. An unavailable, invalid, or instance-only hint cannot safely
narrow the selection: the inspector includes possible inputs conservatively, warns that the selection may be incomplete,
and the legacy MCP view reports `selection_declared: false`. Hint syntax remains provisional and hints are never
execution filters.

A v1 Flow description reports purposes and tools, not its complete file selection. A Flow may provisionally provide a
side-effect-free static or class method `inspection_files(context, config, project, info)` returning all active File
References it may consume. The core unions this selection with Generator input hints without using either to decide
whether Generators execute. Without a usable Flow selector, CLI and MCP retain all active files and report the selection
as incomplete rather than inferring a restriction from Flow purposes. MCP captures this selection in the project working
context; its membership is a snapshot, and current paths are read from the shared model.

`project.libraries` provides read-only `LibraryInfo` values with each library's `name`, `path`, and `external` flag.
Flows can inspect external-library paths without accessing core objects. This query does not define whether precompiled
dependencies satisfy compile-plan constraints; that remains a separate open design question.

## Release preparation (not a release)

- Review the remaining provisional interfaces before promising compatibility: `Flow.preflight()` and root-specification
  access, library metadata and inspection hints, output ownership, Target default selection, generated-IP dependency
  semantics, and configuration and directory syntax. The selected root specification is not a complete list of inputs.
- Audit the generated reference and examples against the final public docstrings and repeat the public contract,
  fake-tool, MCP and SDK-absent resilience tests, supported Python checks, and strict documentation build on the release
  candidate. Real vendor-tool interoperability requires separate verification.
- Resolve the type-check environment and stub issues and rerun the repository type checks before release, or document a
  deliberate release decision about the remaining blockage. In the environment used for this readiness review, full
  checks encountered a NumPy stub internal error in mypy 1.4.1 and missing imports or stubs. Focused checks with imports
  skipped and `no-redef` suppressed passed, but are not a clean full type check. These failures are not asserted for
  every platform or environment.
- Document the migration and packaging constraints for third-party plugins, review remaining temporary legacy bridges,
  and announce that API v1 is supported through SimplHDL 2.x over one shared Project Model. The unversioned 0.14
  interface has no permanent compatibility promise.
- Decide the release version and release notes, update draft labels only when releasing, then follow the project's
  normal release and publication process. This checklist does not authorize or perform any of those actions.

Bundled encryption execution and complete Flow inspection include selected HDL references for both simulation and
implementation. Source/output preflight checks known paths but cannot guarantee safety against concurrent filesystem
changes and are not a sandbox or central artifact registry. Vivado MCP log reads require the specific `log_file`
returned by `run_flow`, are scoped to the current server session's 32 most recent records, and need POSIX descriptor
support; overlapping Vivado runs need separate output roots. Expired, restarted, or replaced log paths cannot be
verified, and a reused vendor log is not attributed to a run.

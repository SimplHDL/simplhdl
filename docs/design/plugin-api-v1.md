# Plugin API v1 — draft for review

!!! warning "Design draft"
    This document describes a proposed interface, not the current SimplHDL API. Its names, signatures, and unresolved
    details may change during review. It does not establish a compatibility guarantee until API v1 is implemented,
    tested, and released. For the current plugin interface, see [Plugins](../plugins.md).

## Purpose and scope

The core owns a generic **Project Model** shared by parser, generator, and flow plugins. The core creates the project;
the parser populates it; generators typically derive outputs and update it; flows typically consume it. These roles
are guidelines, not restrictions on what a plugin can do.

Parsers interpret project specifications. Generators normally add their own outputs and decide those outputs' types and
properties, without changing existing files or their properties. A generator handles the IP staging workaround, which
can relocate an existing active reference to a copy. Flows consume the model for tool-specific work. The core coordinates
plugins and maintains the model's consistency without taking over plugin-specific decisions.

A parser hook populates the core-created project directly and returns no root fileset. The core prepares and validates
the populated model. The core can select a parser automatically by probing recognition hooks in priority order. If no
specification is supplied, each parser can discover one using its own rules. Successful recognition identifies the
discovered specification, and the core passes that same result to the parse hook instead of requiring a second
discovery. The draft `Parser.recognize()` returns an absolute specification `Path` for a match or `None` for no match;
`Parser.parse()` receives that same path. `None` means an ordinary mismatch; unexpected recognition failures are
reported rather than silently treated as no match. Registration, priority configuration, and detailed error handling
remain under review. Recognition should be read-only and lightweight by convention, avoiding generated files and
builds; this is not enforced as a sandbox. If discovery finds multiple equally valid specifications, the parser reports
an ambiguity error rather than selecting one arbitrarily. A parser may use a documented rule that unambiguously prefers
a candidate. The core probes all parsers at the highest matching priority; if more than one matches at that priority,
it reports an ambiguity instead of selecting by registration order. If no parser at a higher priority matches, it
continues to lower priorities; priority expresses preference rather than forcing a parser. The core assigns equal default
priority to third-party parsers above an equal lower priority for bundled parsers, including the built-in SimplHDL
parser. Plugins do not declare their own default priority; users can change priorities in core configuration using an
ordered list of parser names. Listed parsers are probed in that order before unlisted parsers, which retain their
core-assigned default groups. A listed parser that is not installed produces a warning by default; selection continues
with the remaining parsers.

The incomplete bundled FuseSoC parser should not be registered for normal plugin discovery until it is implemented.
It can still be imported directly for development and tests.

Generators receive a description of the target flow. The description includes the purposes prepared for the current
run, such as simulation, implementation, or both, and extensible tool identifiers. A flow preparing a project for both
purposes can report both even if only one is immediately executed. Generators normally use the categories and consult
tool identifiers when a format genuinely depends on a specific tool; they need not hardcode flow names. Category values
and the exact generator hook remain under review. A generator uses the flow description and its own knowledge of
supported tools to decide whether and how to generate files and how to report unsupported tools. A flow need not know
about individual IP generators or declare their native file types. The core cannot predict or resolve every
vendor-specific dependency; if a generator misses an incompatibility, the downstream flow or tool may fail.

The core calls each enabled generator's `run()` hook according to priority; sequential execution is the default, and
generators with the same priority may run in parallel when configured. A generator inspects the current model and target
flow and returns without making changes if it has no work. The core does not skip generators based on declared input
file types or infer tool compatibility for them.
Equal-priority generators must not rely on seeing each other's outputs during a run; dependent generators need an
earlier priority or a user-configured order. All generators at one priority finish before the next priority begins, and
the core serializes plugin mutations of the shared model so only one plugin changes it at a time. Other plugins' model
reads do not observe half-finished edits; the core can block reads or provide consistent snapshots without exposing read
locks to plugins. Separate reads may see different completed edits. The editing plugin can query its own changes inside
the block; queries that require a valid dependency order may fail if the graph is temporarily invalid. The model-editing
interface remains under review.

An unhandled exception escaping a plugin hook is a fatal event: the run stops and the traceback is retained. The
core provides a `project.edit()` context manager for grouped, exclusive model edits. In the default mode, the core
prepares and validates the model when the block exits; the faster mode defers full validation until after all generators.
An exception escaping the edit block fails the run even if a plugin catches it afterward. The core prevents further
model edits, safely stops or awaits other workers, and retains the traceback. The failed run's model is discarded;
rollback is not required, and files already written are not automatically rolled back. A generator may use multiple
outermost edit blocks; each is prepared and validated at exit in the default mode. A no-op generator may omit edits, and
the core still validates at completion in the default mode. Nested blocks in the same plugin execution share the lock
and count as the same edit; validation runs when the outermost block exits. An exception escaping an inner block also
fails the run, even if caught afterward. If validation on edit exit reports an effective error or fatal diagnostic, the
core similarly stops accepting further edits and abandons the run, safely stopping or awaiting parallel workers.
Diagnostics demoted to warnings follow the configured continuation rules. The edit context yields an `EditSession`;
after the outermost exit its `result` exposes the `ValidationResult`, or `None` when full validation is deferred. Normal
validation outcomes do not raise exceptions.
The run is marked failed regardless of whether the plugin inspects the result.

A generator author declares a numeric priority without naming other generators; higher values run earlier and the base
default is 50. Users can override priorities and choose sequential or parallel execution, with sequential execution as
the default. The core does not infer a complete generator dependency graph from input and output types; users are
responsible for ordering generators whose outputs feed others. In parallel mode, users can limit the number of
concurrent generators within a priority group; this does not limit processes started by an individual tool. Without a
configured limit, the detected available CPU count is the upper bound, with at least one worker. An explicit limit must
be a positive integer; zero and negative values are invalid rather than special meanings. Configuration syntax remains
under review. In sequential mode, equal-priority generators are ordered deterministically by registered name; this
order does not establish a dependency. Core configuration maps generator names to numeric priority overrides;
unlisted generators retain their declared defaults. Equal configured priorities can run in parallel when enabled.

The core provides each generator with its own default directory under the flow build directory and also makes the
shared flow directory available. The proposed layout uses `generators/<registered-generator-name>/` beneath the flow
build directory. Generators can access earlier outputs through the Project Model; the directories are not a filesystem
sandbox. Generators produce new files in their dedicated directories and do not modify original source files. Handling
invalid or conflicting directory names remains under review.
The draft `Generator.run()` receives the generator-specific directory directly and accesses the shared flow directory
through `flow.build_dir`.

The current Vivado flow supports implementation, and Xsim is a separate simulation flow. A future Vivado project
flow could prepare both simulation and implementation for the GUI and report both categories. This design does not
implement that extension or decide which component prepares native IP simulation models.

The first design focuses on one project and one design at a time. It should not add complexity solely for simultaneous
projects, or unnecessarily rule them out. This draft specifies the model-facing interface; it does not yet finalize
plugin discovery, CLI argument handling, or every plugin hook signature.

The examples below illustrate proposed usage and are not executable against the current release.

## Configuration ownership

SimplHDL configuration is TOML. The core loads it and provides each plugin with its own section. User file-type mappings
and SimplHDL diagnostic severity overrides are core configuration because they apply across plugins. Plugin-specific
behavior, such as a PeakRDL CPU-interface setting, belongs in the relevant plugin section. Plugins still register file
types and diagnostic defaults with the core; the core applies user overrides. Each plugin hook receives its plugin's
section explicitly alongside the run context. A missing section is an empty mapping; the plugin interprets and validates
its own options. When a setting is available from multiple sources, precedence is an explicit command-line option,
environment variable, TOML configuration, then plugin default. A command-line parser's default is not an explicit
option. An invalid explicit command-line value is an error and does not automatically fall back. Each plugin decides
how to validate its options; warning about unknown keys is recommended. For invalid environment or TOML values,
warning and trying the next lower-priority source is recommended. When fallback is allowed, the plugin default is used
only when no higher-priority source provides a valid value. If a required option has no valid value from any source, a
fatal diagnostic is recommended; an optional option may remain unset. Migration from current sections remains under
review. For a deprecated but still supported setting, the recommendation is to use it with a warning; removed or
invalid settings can fall back. The plugin maintainer decides the deprecation policy.

The core provides an optional configuration helper that resolves one option at a time. Plugins supply candidate
values, validation rules, and defaults; the helper applies the agreed precedence and fallback behavior. Plugins can
instead handle configuration themselves. The helper distinguishes a missing candidate from an explicit falsey value,
such as zero, `False`, or an empty string, which can be used when the plugin accepts it. The helper's detailed interface
remains under review. Plugins can optionally provide conversion before validation for CLI, environment, and TOML
candidates; conversion failures follow the same source-specific rules as invalid values. A plugin default is already in
its final type and is validated without conversion. Plugins signal expected invalid input using
`InvalidOptionValue`; other converter or validator exceptions surface as plugin failures rather than triggering a silent
fallback. Standard converter exceptions such as `ValueError` must be wrapped to mark them as expected invalid input.
Plugins can optionally call `context.options.check_unknown_keys()` with a configuration section and their known keys;
the helper reports unknown keys without requiring a full schema. It checks only the supplied section; plugins call it
separately for nested sections. A plugin can supply a section path so diagnostics identify the full TOML key; the path
uses separate key segments, including when a TOML key contains a dot.
The helper returns a structured `OptionResolution` with the selected value, its source, whether a value was set, and
whether execution can continue. Diagnostics are reported through the core reporter. Plugins access the helper through
`context.options.resolve`. A public `UNSET` marker represents an absent candidate so `None`, zero, `False`, and empty
strings remain present values when a plugin accepts them. Detailed callable types and helper diagnostic identifiers
remain under review.

The core provides `context.cli.explicit(name)` so plugins can distinguish explicitly supplied CLI options from
argument-parser defaults. It returns the supplied value or `UNSET`, allowing the helper to receive the CLI candidate
without each plugin implementing its own tracking. Asking for an unknown option name is a plugin error rather than
returning `UNSET`. The name is the argument-parser destination; aliases for that destination refer to the same option.
Repeated options return the argument parser's final value, respecting its action, such as append or count.

CLI parse errors, such as unknown options or missing arguments, go through the core diagnostic reporter while retaining
usage text and a nonzero exit status. A help request is normal output, not a diagnostic. Flow plugins declare command-line
arguments using Python `argparse` objects supplied by the core rather than a new option-definition system. API v1 does
not support parser- or generator-specific CLI options.

Plugins can supply optional source labels so option diagnostics identify the exact CLI option, environment variable,
or TOML key. `OptionSourceLabels` groups those labels, preserving TOML key segments separately. Without a label, the
helper reports the option name and source category.

Resolution stops at the first valid candidate. Lower-priority values, including the plugin default, are not validated
unless fallback reaches them; plugin tests should exercise defaults directly.

If the helper evaluates a plugin-supplied default and its validator rejects that default, it raises a
plugin error rather than treating the failure as invalid user configuration or silently leaving the option unset.
`InvalidPluginDefaultError` identifies the option and chains the original `InvalidOptionValue`, preserving the
traceback to the calling plugin code. It does not require the registered plugin identifier.

## Versioning and stability

The plugin API version is independent of the SimplHDL release version. A proposed public import location is
`simplhdl.api.v1`. Supported API versions adapt to the same underlying Project Model, so plugins using different versions
can participate in one run. NetworkX, graph layout, caches, and adapter internals are not part of the public interface.

Compatible additions can remain in an API version; breaking changes require a new version. Each SimplHDL release will
document its supported API versions. API v1 is this new contract, not the 0.14 interface; there is no automatic promise
of a 0.14 compatibility adapter. SimplHDL 2.x will support API v1. Behavior an adapter cannot faithfully preserve must
be reported, not silently changed. See [ADR 0001](../adr/0001-version-plugin-interfaces.md).

Core plugins across API versions share the existing `simplhdl.plugins` entry-point group rather than using a separate
group for each version. A plugin selects its API version through versioned imports and declares compatible SimplHDL
package versions in its packaging metadata. Supported version adapters present a common internal interface, so a
separate plugin API-version field or version-specific core branch is not required. Package constraints help during
installation but do not replace the compatibility adapters. The separate `simplhdl.mcp` extension group is not changed
by this decision.

Before API v1 is released, the exact public imports and signatures remain open for review. Once released, documented
behavior—including ordering, diagnostics, type detection, and mutation semantics—is part of the compatibility contract,
not just method signatures.

## Documentation source

The API reference will be generated from the public Python API's docstrings as part of the documentation build. Public
docstrings should describe the behavior, parameters, results, errors, and compatibility requirements needed by plugin
authors. Hand-written guides may provide workflows and examples, but should not become a competing source of truth for
the API reference. This document and the accompanying user-facing draft are design material, not the generated reference.

## Lifecycle

1. The core creates a run context with a diagnostic reporter and loads plugins.
2. The core creates a project and selects a parser.
3. The parser populates the project, including its design, filesets, files, and configuration.
4. The core prepares and validates the model.
5. The selected flow describes its categories and tools for the run.
6. Generators run according to priority; generators with the same priority may run in parallel. Visibility between
   concurrent generators remains under review.
7. The core prepares the model and validates it according to the selected validation mode.
8. The flow consumes the prepared model and performs its tool-specific work.

For API v1, the core creates the flow subcommand from its registered name and passes its `argparse.ArgumentParser` to
the optional `Flow.add_arguments()` hook. This keeps standard `argparse` declarations while avoiding repetition of the
registered name. The current API instead calls `parse_args(subparsers)` and lets the flow create its own subcommand;
existing hooks must be adapted. Subcommand registration options such as aliases remain under review.

The draft `Flow.describe()` returns a `FlowInfo` with the purposes, tool identifiers, and core-supplied flow build
directory. The core supplies that description to generators and to `Flow.run()` afterward. It uses the same flow
instance for both hooks. The parsed `argparse.Namespace` is available through `context.cli.args`, including parser
defaults. For settings also supplied by environment or configuration, `context.cli.explicit()` distinguishes a
user-supplied option from an argument-parser default. The exact hook signatures and how non-CLI runs supply a namespace
remain under review.

By default, the core validates after parsing. For a generator with an edit block, validation at edit exit counts as its
validation and is not repeated on return; a generator without an edit block is validated at completion. A faster mode
validates after parsing and once after all generators, before the flow. Preparing the model for later priorities is not
disabled by the faster mode. Validation uses one stable model state, waiting for an active edit or using a consistent
snapshot as needed. Validation errors and fatal diagnostics stop progression; warnings do not, unless configuration
promotes them to errors. Fatal diagnostics cannot be demoted. Separate model-change detection is not required for the
initial API.

Validation of model structure does not require every expected generated file to exist during initial parsing. File
availability is checked when the file is needed. A flow can stage tool-specific copies in its build area if a tool
requires them; this need not change the source Project Model.

## Model and mutation

The proposed interface exposes a `Project`, its design, reusable `Fileset` objects, and `FileReference` objects. A
fileset groups file references and may depend on other filesets. A file reference is a use of a filesystem file or
directory in a design, with properties such as file type, library, usage, and generation status. A directory can
represent a search path for Verilog include files or memory files; its type tells plugins how to use it rather than
making it an HDL file to compile. Project configuration includes
metadata such as the project name, target part, top levels, defines, parameters, generics, plusargs, and targets.
Defines and parameters support Verilog and SystemVerilog, generics support VHDL, and plusargs supply simulation runtime
arguments. Any plugin may read them through `project.defines`, `project.parameters`, `project.generics`, and
`project.plusargs`. These are managed mappings: reads do not require an edit block, but changes do. The supported value
representations remain under review.

A target describes a named flow invocation, essentially what the user would enter on the command line, and can supply
flow arguments that differ from their defaults. A parser can add targets to the Project Model; the runner uses a selected
target to invoke the flow with its normal parsed arguments. Target support is optional for a parser and its project
format; projects without targets can still invoke flows directly. Generators and flows do not need a separate target
argument. The public target representation and default-target selection remain under review.

Plugins use public model operations for structural changes instead of editing graph internals. Any plugin may add,
modify, and query the model through these operations; there is no enforced parser/generator/flow permission split. A
parser or flow can generate files and add them to the model. Query results must not require callers to
modify internal mutable collections to keep the model consistent. Plugin mutations, including project attribute changes,
must occur inside `project.edit()`; the core rejects mutations outside it. Read-only queries do not require an edit block.
File-reference properties are read-only to callers; changes use explicit model operations inside an edit block.
`project.update_file(reference, ...)` updates supplied ordinary properties, such as library or usage; omitted properties
remain unchanged. Relocation and ordering changes use separate operations. Supported property names, value types, and
other clearing semantics remain under review. Supplying `library=None` removes the file's library override, returning
to the fileset default; omitting `library` leaves it unchanged. A supplied usage collection replaces the existing usages
rather than merging with them; omitting `usage` leaves it unchanged. A file in the Project Model must have a non-empty
usage.
Additional type-defined properties, including inherited defaults, are readable through the read-only
`FileReference.properties` mapping and updated with `project.update_file(reference, properties={...})`. Omitted keys
remain unchanged. Plugins may offer typed helpers, but generic access does not require specialized reference classes.
Passing a reference that is no longer active to any operation requiring an active reference is a plugin error: the
operation raises an exception and the run fails even if the plugin catches it inside an edit block. The core prevents
further model edits and safely stops or awaits other workers. Historical references remain usable where explicitly
supported, such as provenance.

### Parser example

The parser receives the core-created project. A fileset can provide a default library, and an individual file reference
can override it. Each parser resolves declared paths according to its specification format before supplying absolute
paths to the model. The SimplHDL parser resolves paths relative to the specification file that declares them; other
parsers may use different rules. In this example, `project_dir` is the absolute directory containing the declaration.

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

`add_file()` returns a file reference so that plugins can refer to it in model operations. Mutations required by
generators include adding outputs, replacing active inputs, and updating file or fileset relationships and properties.
The exact operation set and the behavior of failed multi-step mutations are open for review.

## Identity and reuse

Two filesets may depend on the same fileset. Traversal tracks visited filesets: the shared fileset is visited once and
does not by itself cause a duplicate warning.

Fileset names can reflect a source specification path, but separate filesets can have the same name. Reuse means
linking the same fileset, not merging separate filesets solely because their names match. The core provides a way to
find or reuse a fileset using an optional parser-supplied source identifier, such as a resolved specification path.
The identifier can include relevant context: the same specification used in two different libraries can produce two
distinct filesets. Generated filesets need not have an identifier. `project.get_or_create_fileset()` returns the fileset
and whether it was created, so the parser can link it to each parent while populating it only once. Reusing one
identifier for incompatible fileset configurations is an error; the diagnostic identifies both declarations. A parser
uses distinct identifiers for genuinely different contexts. Detailed compatibility rules remain under review.

Separate declarations of the same physical path with the same relevant properties produce a warning and normally result
in one active use. References with different meaningful properties remain distinct. In particular, a VHDL file used in
two libraries represents two uses, even if a particular tool requires a physical copy to support them.

Declaring an equivalent file in multiple filesets is a structural issue that can cause ordering confusion. Reusing a
shared fileset is the preferred structure. The diagnostic is a warning by default and can be promoted to an error by
user configuration. Repeating an equivalent declaration within one fileset also produces a warning.

For a selected usage, declarations that differ only in applicability but have identical effective compilation
properties normally result in one active use and a duplicate warning. Both declarations remain inspectable. For
example, a simulation-only declaration and a simulation-and-implementation declaration of the same file in the same
library are compiled once for simulation; only the second declaration applies to implementation.

References to the same physical path and library with conflicting effective compilation properties remain distinct
and produce a warning. The flow decides whether its tool can handle them; the core does not silently merge them or
reject them solely because their settings differ.

Validation reports duplicate and conflicting declarations with overlapping usages even when they do not apply to the
selected flow. Queries do not repeat these warnings. Declarations with disjoint usages do not produce a duplicate
warning solely because they name the same file.

Plugins identify which of their properties affect compilation. The core uses that information when comparing file
references, without treating descriptive metadata as a compilation difference. For duplicate comparison, the core
resolves symbolic links when possible, while retaining the parser-supplied paths for diagnostics and tool invocation.
Missing generated files must not be required to exist for this comparison. The property declaration mechanism and
remaining path-normalization rules need review. A deduplicated active use must not erase the information needed to
identify the declarations that caused a warning.

## File types and detection

Each file type, including the unknown type, has a non-empty default usage. A parser decides how to interpret an empty
usage in the user's specification; files added to the Project Model must have a non-empty usage. The effective unknown
type is represented by `None` on a file reference. A type without a parent defaults to simulation and implementation.
A specialization inherits its parent's default usage unless it specifies a different one.

Plugins may define specialized file types outside the core. The core owns type registration, the effective mapping from
file extensions to types, and type discovery. Types can identify more general parent types; plugins can check whether a
type is the same as or a specialization of another, including through intermediate types. This lets a flow recognize a
specialized constraint type without hard-coding every concrete type name. Specializations inherit their parents'
properties and defaults and can override those defaults. The property-declaration mechanism and resolution of conflicts
from multiple parents remain under review. The following registration shape is illustrative:

```python
from collections.abc import Mapping

from simplhdl.api.v1 import FileType, RunContext


def register_file_types(context: RunContext, config: Mapping[str, object]) -> None:
    context.file_types.register(FileType("vivado.xci"), extensions=(".xci",))
```

Users may configure the effective extension mappings, including changing defaults. An explicit user mapping can resolve
competing plugin defaults before mappings are activated. For a given effective extension there is one canonical type:
unresolved conflicts are errors, never a silent first-wins choice. Different suffixes may coexist; discovery uses the
longest match, such as `.qsys.zip` before `.zip`.

A user mapping to a type that no installed plugin has registered produces a warning by default rather than an immediate
configuration error. The type may belong to a plugin that is not installed. A file relying on that mapping remains
unknown; the core does not silently substitute another plugin's type, and the flow decides whether it can proceed.

A parser may explicitly declare a file type. The explicit type takes precedence over the extension mapping, which is
used only when no type is declared. An explicitly declared type can identify a file with an otherwise unknown extension.
If neither an explicit type nor a mapping identifies the file, the model retains it as unknown; a flow decides whether
it can use it or needs to report an issue. A caller's declared output type is authoritative even when its extension maps
to a different type; the core does not automatically override or validate that declaration against the mapping. Any
plugin adding a generated output specifies a registered type or explicitly marks the type unknown. It may consult the
effective mapping when appropriate: Jinja2 can use the rendered filename because the user controls both the template
and mapping. The draft exposes `context.file_types.detect(path)` for this purpose. Content-based type detection is not
required for the first version. Declaring an unregistered output type identifier is a plugin error; the core does not
automatically fall back to an extension mapping. The plugin, not the core, decides how to respond to an unknown result.

If the specification explicitly names a type that no installed plugin has registered, the core warns by default and
retains the file as unknown. It does not fall back to the extension mapping, even if the extension maps to a known type;
the flow decides whether it can proceed with the unknown file. `FileReference.declared_file_type` retains an explicit
type identifier for inspection, including an unregistered one, while `file_type` reports the effective registered type
or `None` when unknown. When no type was explicitly declared, `declared_file_type` is `None`.

The configuration syntax, how a user disables or remaps a plugin's default claim before conflict checking, and how
plugins define specialized properties are open for review. They must not leave two effective mappings for one extension;
individual file declarations and generator outputs can use explicit types that differ from that mapping.

## Generated files and provenance

The model retains both originally declared inputs and the active files used by flows. A generator can add outputs
alongside an input or replace an input in the active view. In either case, provenance records the inputs that produced
the output, including multiple inputs and multiple outputs. Replacement changes only the Project Model; it does not
modify or delete the original input file on disk, which remains inspectable. Later generators and flows see the
replacement rather than the original in default active-file queries.

Staging the same file at a different path is distinct from replacing it with a transformed output. A generator can copy
a Quartus Qsys or Vivado IP file to its output directory and call `project.relocate_file()` to change its active path.
The model operation does not copy, move, or delete physical files. It changes the path only, retaining existing
properties and ordering relationships. The generator can choose to change them using separate model-edit operations in
the same edit block; those operations remain under review. The original declared path remains
inspectable in the source view; later generators and flows see the new active path. The tool can write beside or update
the copy without touching the original source, which can be used again on a later run. A staging generator must have a
higher priority than any generator that depends on seeing the new path; equal-priority peers cannot depend on seeing
each other's changes. Relocation affects only the specified reference, not other distinct references to the same
physical path. A previously obtained active reference shows the new path after the edit completes; a path value read
before relocation remains unchanged. Model-collision and validation behavior remains under review.

Passing a reference that is no longer active, for example because it was replaced or removed, to `relocate_file()` is a
plugin error: the operation raises an exception and the run stops. Relocation itself does not make the reference inactive.
An inactive reference retains its last path and properties for inspection; it does not redirect to a replacement.
`FileReference.is_active` reports whether a reference is currently active. A plugin that checks the property before an
active-reference mutation must perform the check and mutation inside the same edit block to prevent an intervening edit.

`project.files()` returns a collection whose membership is a snapshot at query time, while its active references remain
live and can reflect later completed edits. Callers query again to see changes to the selection, including added or
removed files and references that no longer match the filters.

The generator handles format-specific staging and path adjustments for related files, such as relative references from
an IP file. If it cannot stage safely without risking changes to source files, it reports an error instead of
proceeding. If different inputs would collide at the same staging path, the generator reports an error rather than
overwriting one with the other. On a later run, it can reuse its own staged path for the same input and refreshes the
copy when it differs from the source, including when a tool changed the copy. If it cannot identify an existing staging
path as belonging to the same input, it reports an error rather than overwriting it. The core does not interpret vendor
formats to perform this work. When a copy is refreshed, the vendor-specific generator or flow decides whether existing
tool-generated outputs need invalidation or regeneration; the core does not automatically delete them.

Input provenance is valuable for inspection by clients such as MCP. It is separate from compile ordering and does not
by itself define rebuild rules or line-level source mapping. Where supported, a generator may additionally emit source-
line directives in generated HDL; tool support and MCP presentation are separate concerns.

Provenance can be partial or unknown, for example when an external tool discovers inputs internally. A generator can
report what it knows and mark the information incomplete so MCP does not present it as exhaustive. `inputs=None` means
unknown provenance; a supplied input list is partial by default and can be marked complete with
`inputs_complete=True`.

The generator is responsible for discovering and reporting the provenance it knows; the core does not inspect every
format or independently verify that the list is exhaustive. The current draft accepts Project Model file references as
inputs. How to represent contributing files that are not model file references remains open; a generator can report
partial provenance without registering additional active files.

Recording an output's provenance does not automatically consume its inputs. An input remains available to other
generators and may remain a source for the flow, including when the input was itself generated. A generator may produce
final artifacts, such as documentation, without registering them in the Project Model.

How a generator communicates a non-model output is the plugin's decision; it may report a path in a message. API v1
does not require a separate core artifact registry. A free-form message does not by itself provide a structured output
inventory to MCP.

Existing SimplHDL plugins can extend MCP with tools and resources; see [MCP extensions](../plugins.md#mcp-extensions).
Parser plugins can also provide a project-format guide. The extension hook runs when the MCP server starts, while a flow
may execute in a separate process; an extension that exposes run outputs must locate them itself. API v1 keeps MCP
integration optional and plugin-defined, without requiring the MCP SDK in the core. Existing extension mechanisms can
be reused where practical. The plugin's server-startup hook receives the MCP server and its TOML section from the
server's startup configuration. A request using another project or configuration uses its own run-specific
configuration. API v1 calls this optional classmethod or staticmethod `register_mcp`; it can register tools and
resources. An unhandled exception in the plugin hook fails MCP server startup by default, with the traceback retained.
Expected startup diagnostics use a server-scoped reporter and registered identifiers, separate from per-run reporters.
The reporter is passed explicitly to the hook alongside the server and startup configuration. A plugin defines each
diagnostic identifier and default severity once; the core registers those definitions separately in server and run
scopes, which retain independent configuration. A scope-neutral `register_diagnostics(registry)` hook supplies the
definitions to either registry without requiring an MCP server or per-run context. Compatibility with existing hook
signatures remains under review.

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
            replaces=template,
        )
```

For transformed outputs and relocated files, the generator decides their properties and ordering relationships,
including whether to use those of an input. The detailed operations for expressing those choices remain under review.
Generators specify compile-order constraints using `after` when adding an output, rather than relying on filenames or
incidental exporter order. The listed files must be compiled first but need not be immediately adjacent; `after` is
separate from the `inputs` provenance.

If an `after` predecessor is absent from the final compile plan and unavailable to the flow, the flow reports an error
before execution rather than silently ignoring the constraint or automatically adding the file. Exploratory file
queries may omit predecessors without failing. How precompiled dependencies are represented is still under review.

The core provides `project.validate_compile_plan(files)` for a flow's final selection. It returns a `ValidationResult`
containing diagnostics and `can_continue`; normal validation outcomes are not raised as exceptions. The flow remains
responsible for tool-specific checks. Misuse and unexpected failures may raise exceptions.

## Queries and ordering

The core provides common queries for filesets, file references, dependencies, and project configuration. File queries
support, at minimum, type, library, simulation or implementation usage, declared versus active view, generated status,
and compile order. A query can select multiple usages as an ordered union: a reference applicable to more than one
selected usage appears once, while distinct references remain distinct. Specialized types and properties must remain
usable by the plugins that define them. A type filter includes the requested type and its specializations, including
indirect specializations. For example, querying an HDL type can return Verilog, SystemVerilog, and VHDL references.

```python
from simplhdl.api.v1 import Project


def simulation_vhdl_files(project: Project):
    return project.files(view="active", usage="simulation", file_type="vhdl", order="compile")
```

Today's user-specified file list is sequential compile order and must be respected. An explicit user order can override
a conflicting dependency, with a warning. A cycle in fileset dependencies is a validation error, with the filesets
involved identified in the diagnostic.

If duplicate declarations imply contradictory file orders that cannot both be satisfied after de-duplication, validation
reports an error. An explicit user order can resolve that conflict, with a warning that a declared order was overridden.

A future VHDL/Verilog analyzer may infer individual-file dependencies. The model should be able to expose ordering
constraints without exposing NetworkX; a flow decides whether it supports sequential or parallel compilation. This
future analyzer and its diagnostic policy are not required for API v1's first implementation. How inferred dependencies
interact with declared sequential order and explicit overrides must be settled before enabling parallel scheduling.

## Diagnostics

Core validation checks general model rules; plugins check requirements specific to their tools. Diagnostics are
available as structured information as well as being presentable in CLI and MCP output. A diagnostic has a stable
identifier, severity, message, and relevant model locations. User configuration can promote or demote specific
diagnostics by identifier.

Plugins can issue diagnostics through the same message system as the core. Identifiers are stable and namespaced, for
example `vivado.unsupported_library`, so users can configure plugin diagnostics without collisions. Core and plugin
diagnostics are registered before emission with their default severities. The core detects duplicate identifiers,
applies user severity configuration, and makes registered diagnostics discoverable. Emitting an unregistered identifier
is a plugin error; the core does not silently register it or invent a severity. Related plugins may share a namespace,
but each complete identifier is registered only once; multiple plugins may emit that registered diagnostic. Namespace
allocation remains under review. Plugins emit diagnostics through a core-provided reporter, which applies user severity
configuration and collects structured messages for presentation. The CLI displays each diagnostic as it is reported
and does not print it again when the validation result is returned; the same diagnostics remain available for MCP and
other structured consumers. Ordinary debug and progress logging can continue to use Python logging. The reporter belongs
to a run context, not the Project Model, so it can report plugin-loading and registration problems before a project
exists. The context is run-scoped, not a global singleton; the core passes it explicitly to each run-scoped plugin
hook, including registration hooks. Registration hooks access the core-managed file-type and diagnostic registries
through that context. MCP extension registration is a separate server-startup hook and does not receive a per-run
context; individual requests that execute flows use their own run context. Exact hook signatures remain under review.
Vendor tools' own message identifiers are separate from SimplHDL's diagnostic registry.

User severity configuration can target an entire namespace, such as `vivado.*`, or an individual identifier. An
individual identifier's setting takes precedence over a namespace setting. For nested namespaces, the most specific
matching namespace takes precedence over broader namespaces. Fatal and error-demotion rules still apply.

A configuration override for an unregistered identifier or an unmatched namespace pattern produces a warning by default.
Like other warnings, it can be promoted by user configuration. This differs from a plugin emitting an unregistered
identifier, which is a plugin error.

Parsers can provide an optional source document, line, and column when declaring model objects or dependencies. The
core uses available locations in diagnostics, including both declarations for duplicates. Parsers that cannot provide
line or column information can omit it; diagnostics should still identify relevant files or filesets. Each diagnostic
location can contain both a model object and its source location, and either may be unavailable. A diagnostic can have
multiple locations or none.

Diagnostics have four severity levels: `info`, `warning`, `error`, and `fatal`. Effective `error` and `fatal` severities
stop execution before the next stage. An error may be demoted when the operation can safely continue; a fatal
diagnostic cannot be demoted. Promoting a warning to an error prevents continuation. A plugin can specify the severity
of an individual occurrence before user configuration is applied. An error is eligible for demotion only when its
emitter explicitly marks that occurrence as safe to demote; otherwise it stays an error and the core explains why the
request could not be applied. Fatal diagnostics cannot be demoted regardless of the marker. The configuration format
remains open for review. Validation collects other problems it can safely detect before returning, stopping immediately
only when continuing the check is unsafe or impossible.

## Contract tests and review scenarios

Tests should exercise the public API rather than graph internals. Before implementation, agree on the test seams. At a
minimum, review the interface against these scenarios:

1. A parser creates a dependency hierarchy with one shared fileset; its files are visited once without duplicate
   warnings.
2. Separate duplicate file declarations warn, while the same VHDL source in two libraries remains two uses.
3. A generator replaces a template and another adds outputs; source and active views retain multiple-input provenance.
4. Sequential generators see earlier changes in both validation modes; concurrent visibility and barriers are reviewed
   separately.
5. Unknown files survive parsing; conflicting file-type registrations are diagnosed, and explicit types take precedence
   over extension mappings.
6. User extension mappings affect detection without producing multiple effective mappings for an extension.
7. Declared compile order is preserved; cycles fail validation and explicit conflicting overrides warn.
8. Diagnostics can be promoted or demoted without allowing an impossible operation to proceed.
9. When a later API version exists, plugins using both versions observe the same project changes without silently
   losing behavior.
10. Plugin-defined compilation properties affect reference comparison; descriptive metadata does not.
11. Validation reports duplicates with overlapping usages even if they do not apply to the selected flow; file queries
    do not repeat the warnings.
12. Declarations of the same file with disjoint usages do not produce a duplicate warning solely due to the shared path.
13. Contradictory declared orders after de-duplication fail validation unless an explicit override resolves them; the
    override produces a warning.
14. Repeating an equivalent file declaration within one fileset produces a warning.
15. Symbolic-link aliases are compared by resolved identity when possible without rewriting the supplied paths.
16. Separate filesets with the same name remain distinct; shared dependencies refer to the same fileset.
17. A parser can find a fileset using its source identifier and link it to multiple parents; the shared fileset is
    visited once.
18. The same specification can produce distinct filesets when its source identifiers include different library contexts.
19. Reusing one source identifier for incompatible fileset configurations produces an error identifying both
    declarations.
20. A generator can specify that one output must be compiled before another without treating that constraint as
    provenance or requiring adjacency.
21. A flow reports an error before execution if an `after` predecessor is absent from its compile plan and unavailable;
    exploratory file queries may still omit the predecessor.
22. Flows can use the core's compile-plan check to diagnose shared ordering rules without duplicating them; its
    structured result indicates whether execution can continue.
23. Parser-supplied source locations appear in diagnostics; missing line or column information does not prevent
    model construction.
24. A diagnostic location can carry both a model object and its source location; a diagnostic can have multiple
    locations or none.
25. Plugin diagnostics use stable, namespaced identifiers and the same severity configuration as core diagnostics.
26. Core and plugin diagnostic identifiers and default severities are registered before emission; duplicates are
    detected and registered diagnostics are discoverable.
27. Emitting an unregistered diagnostic identifier produces a plugin error rather than silently assigning a severity.
28. Related plugins can share a namespace, and multiple plugins can emit one registered identifier; registering the
    same complete identifier twice is rejected.
29. The core-provided reporter applies user severity configuration and collects plugin diagnostics for presentation.
30. Errors stop execution but can be demoted when continuation is possible; fatal diagnostics cannot be demoted.
31. Validation collects other safely detectable problems before returning and stops immediately when continuing the
    check is unsafe or impossible.
32. Only error occurrences explicitly marked safe to demote can be demoted; fatal diagnostics cannot be demoted.
33. An individual diagnostic severity override takes precedence over its namespace override, subject to fatal and
    error-demotion rules.
34. The most specific matching namespace severity override takes precedence over broader namespaces.
35. An override for an unregistered identifier or unmatched namespace pattern produces a warning by default.
36. The CLI displays a diagnostic once when reported while retaining it in structured validation results.
37. The run-scoped reporter is available before project creation and is not a global singleton.
38. The core passes the run context explicitly to plugin hooks, including registration hooks.
39. Registration hooks access core-managed file-type and diagnostic registries through the run context.
40. A user mapping can resolve competing plugin defaults before activation; unresolved extension conflicts are errors.
41. A user mapping to an unregistered type produces a warning by default rather than an immediate configuration error.
42. A file matching an unavailable configured type remains unknown rather than silently using a different type.
43. The core applies file-type and diagnostic overrides from its TOML configuration and provides each plugin with its
    own configuration section.
44. Each plugin hook receives its plugin's configuration section explicitly; a missing section is an empty mapping.
45. Explicit command-line options take precedence over environment variables, TOML configuration, and plugin defaults;
    command-line parser defaults do not silently override TOML values.
46. Plugins can diagnose unknown configuration keys and invalid values using their own severity choices.
47. An invalid explicit command-line value is an error with no automatic fallback; invalid environment or TOML values
    are recommended to warn and try the next lower-priority source.
48. A plugin following the recommendation reports a fatal diagnostic if a required option has no valid value; an
    optional option may remain unset.
49. A plugin following the recommendation uses a deprecated but supported setting with a warning; removed or invalid
    settings can fall back.
50. The optional configuration helper resolves one option at a time and applies precedence and source-specific
    invalid-value behavior using plugin-supplied candidates, validation, and defaults.
51. Explicit falsey candidates are treated as present and used when valid, rather than triggering fallback.
52. A plugin-supplied converter runs before validation for CLI, environment, and TOML candidates; conversion failures
    follow source-specific invalid-value rules. A plugin default is validated without conversion.
53. Unexpected converter or validator exceptions surface as plugin failures rather than triggering fallback.
54. The configuration helper catches `InvalidOptionValue` for expected invalid input; unwrapped converter exceptions
    surface as plugin failures.
55. An option resolution reports its value, source, presence, and whether execution can continue; diagnostics use the
    core reporter.
56. Plugins access the optional configuration helper through the run context.
57. `UNSET` marks an absent candidate independently of its value, including an explicit `None`.
58. A plugin-supplied default rejected by its validator raises `InvalidPluginDefaultError`, identifying
    the option and chaining the original `InvalidOptionValue` with its traceback.
59. Resolution stops at the first valid candidate and does not validate unused lower-priority values or defaults.
60. Plugins can opt in to an unknown-key check by supplying a configuration section and known keys, without declaring
    a full schema.
61. The unknown-key check examines only the supplied section; plugins call it separately for nested sections.
62. An unknown-key check can use a supplied sequence of TOML section keys to identify the full path in diagnostics.
63. An option resolver can use plugin-supplied source labels in diagnostics, falling back to the option name and source
    category when a label is unavailable.
64. `OptionSourceLabels` groups optional source labels and preserves TOML key segments separately.
65. Plugins can distinguish explicitly supplied CLI options from argument-parser defaults using core-provided tracking.
66. `context.cli.explicit(name)` returns the supplied value or `UNSET`, preserving explicit falsey values.
67. Asking `context.cli.explicit()` for an unknown option name reports a plugin error instead of returning `UNSET`.
68. CLI option lookup uses the argument-parser destination name, with aliases referring to the same option.
69. Repeated CLI options return the argument parser's final parsed value, respecting its action.
70. CLI parse errors use the core diagnostic reporter while retaining usage text and a nonzero exit status; help remains
    normal output.
71. Flow plugins declare CLI arguments using core-supplied Python `argparse` objects.
72. API v1 does not support parser- or generator-specific CLI options.
73. A parser populates the core-created project directly and returns no root fileset; the core prepares and validates
    the resulting model.
74. The core can automatically select a parser by probing recognition hooks in priority order.
75. If no specification is supplied, each parser can discover one using its own rules.
76. A successful recognition identifies the discovered specification, and the core passes the same result to the parse
    hook without requiring a second discovery.
77. Recognition returns an absolute specification path for a match and `None` for no match.
78. Unexpected recognition failures are reported rather than silently treated as ordinary mismatches.
79. Bundled parser recognition avoids generated files and builds, following the read-only convention.
80. Discovery reports an ambiguity error for multiple equally valid specifications instead of choosing arbitrarily.
81. Multiple parser matches at the highest matching priority produce an ambiguity error rather than using registration
    order.
82. If no parser at a higher priority matches, selection continues to lower priorities.
83. The core assigns equal default priority to third-party parsers above an equal lower priority for bundled parsers;
    plugins do not declare default priorities, and users can override them in core configuration.
84. The incomplete bundled FuseSoC parser is not registered for normal plugin discovery until it is implemented.
85. A user-configured ordered list probes named parsers first, in order; unlisted parsers retain their default groups.
86. A priority list naming a parser that is not installed produces a warning by default and selection continues.
87. Generators receive a flow description with one or more current-run categories and plugin-extensible tool identifiers.
88. A combined-usage query returns an ordered union, including a reference applicable to multiple usages only once.
89. A generator uses flow categories and its own supported-tool knowledge to decide whether and how to generate files
    and report unsupported tools; flows need not know about individual IP generators, and the core cannot predict every
    vendor-specific dependency.
90. The core invokes each enabled generator according to priority; equal-priority generators may run in parallel, and a
    generator with no work returns without making changes.
91. By default, edit-exit validation counts for the generator; a generator without an edit block is validated at
    completion. The faster mode validates after all generators and before the flow.
92. Generators receive distinct default directories under the flow build directory and can access the shared directory.
93. The generator hook receives its own output directory and accesses the shared flow directory through `FlowInfo`.
94. Generator authors can indicate a default early or late order without naming other generators; users can configure
    the final order.
95. Equal-priority generators do not rely on seeing each other's outputs during a run; dependent generators use an
    earlier priority or a user-configured order.
96. All generators at one priority finish before any generator at the next priority begins.
97. The core serializes plugin mutations of the shared Project Model.
98. An unhandled plugin exception stops the run and retains its traceback.
99. An exception escaping an edit block fails the run even if caught afterward; no subsequent generator or flow can
    commit model changes, and the traceback is retained.
100. Model reads by other plugins do not observe half-finished edits; separate reads may see different completed edits.
101. A generator may use multiple outermost edit blocks; a no-op generator may omit edits and is still validated at
     completion in the default mode.
102. Plugin model mutations outside `project.edit()` are rejected; read-only queries need no edit block.
103. Nested edit blocks in the same plugin execution share the lock, count as one edit, and validate on outermost exit.
104. An exception escaping an inner edit block fails the run even if it is caught afterward.
105. A plugin can query its own changes inside an edit block; a query requiring valid dependency order can fail if the
     graph is temporarily invalid.
106. An effective error or fatal diagnostic on edit exit prevents further model edits and abandons the run; parallel
     workers are safely stopped or awaited.
107. After an edit, its session exposes the validation result, or `None` when full validation is deferred; the core
     marks the run failed regardless of whether the plugin inspects the result.
108. Edit-exit validation is not repeated when the generator returns; a generator without an edit block is validated
     at completion in the default mode.
109. Validation uses one stable model state, including when a no-op generator finishes during another generator's edit.
110. Generators produce new files in their own output directories without modifying original source files; replacing an
     active model reference does not modify or delete its input file.
111. Generators can report partial or unknown input provenance, and incomplete information is identified as such.
112. Provenance distinguishes unknown inputs, a partial input list, and a complete input list.
113. Generators choose what provenance they can report; the core does not independently discover all format-specific
     inputs or require extra active files solely for provenance.
114. Recording provenance does not automatically consume an input; it remains available to other generators, including
     when the input was itself generated.
115. A generator can produce a final artifact without registering it in the Project Model or replacing its input.
116. A generator decides how to communicate non-model outputs; API v1 does not require a core artifact registry.
117. MCP integration remains optional and plugin-defined without requiring the MCP SDK in the core.
118. MCP extension registration is server-scoped and does not receive a per-run context; requests that execute flows
     use their own run context.
119. The plugin's MCP startup hook receives its startup TOML section; requests using another configuration use their
     own run-specific configuration.
120. API v1 plugins may define an optional server-startup `register_mcp` classmethod or staticmethod for MCP tools and
     resources.
121. An unhandled exception in a plugin's `register_mcp` hook fails MCP server startup by default and retains the
     traceback.
122. Expected MCP startup diagnostics use a server-scoped reporter and registered identifiers, separate from per-run
     reporters.
123. The MCP startup hook receives its server-scoped diagnostic reporter explicitly.
124. A plugin defines each diagnostic once; server and run scopes register the same definitions separately and retain
     independent configuration.
125. A scope-neutral `register_diagnostics(registry)` hook supplies plugin definitions in server and run scopes.
126. Core plugins across API versions share the `simplhdl.plugins` entry-point group.
127. Plugins select the API through versioned imports and declare compatible SimplHDL package versions without a
     separate API-version field; supported version adapters present a common internal interface.
128. Generator authors declare numeric priorities, with higher values first and a base default of 50; users can override
     them.
129. Users can configure sequential or parallel execution; parallel execution is limited to equal-priority generators.
130. Generator execution is sequential by default; parallel execution is opt-in.
131. Users can limit concurrent generators within a priority group; the limit does not govern individual tool processes.
132. Without a configured parallel limit, the detected available CPU count is the upper bound, with at least one worker.
133. An explicit parallel-generator limit must be a positive integer; zero and negative values are invalid.
134. Sequential execution orders equal-priority generators deterministically by registered name without establishing a
     dependency.
135. Core configuration can override generator priorities by registered name; unlisted generators keep their defaults.
136. Later generators and flows see an explicit replacement rather than its original in default active-file queries;
     the original remains inspectable.
137. An IP staging generator can copy a source to its output directory and relocate the active path in the model,
     letting the tool write beside or update the copy without modifying the original. Dependent generators require a
     lower priority.
138. Relocation changes the active path in the model; the generator decides the resulting properties and ordering
     relationships. The original declared path remains inspectable; physical copying is the generator's responsibility.
139. Relocating one reference does not relocate other distinct references to the same physical path.
140. The staging generator handles format-specific related files and path adjustments; if it cannot stage safely
     without risking source changes, it reports an error rather than proceeding.
141. The staging generator reports an error when different inputs would collide at the same staging path, rather than
     overwriting one with the other.
142. On a later run, the generator can reuse its own staged path for the same input and refreshes the copy when it
     differs from the source, including when a tool changed the copy.
143. The vendor-specific generator or flow handles existing tool-generated outputs when a staged copy is refreshed;
     the core does not automatically delete them.
144. If the generator cannot identify an existing staging path as belonging to the same input, it reports an error
     rather than overwriting it.
145. A previously obtained active reference shows its new path after relocation completes; an already-read path value
     remains unchanged, and the original declared path remains available in the source view.
146. `project.files()` results have snapshot membership; their active references remain live, and a new query is needed
     to see changes to the selection.
147. Relocating a reference that is no longer active is a plugin error: the operation raises an exception and the run
     stops. A relocated reference remains active.
148. The same inactive-reference error applies to every operation requiring an active reference; historical references
     remain usable where explicitly supported, such as provenance.
149. An inactive-reference plugin error fails the run even if caught inside an edit block; the core prevents further
     model edits and safely stops or awaits other workers.
150. A replaced or removed reference retains its last path and properties for inspection and does not redirect to a
     replacement.
151. `FileReference.is_active` reports current active status; a check and subsequent active-reference mutation can be
     kept atomic by placing both in the same edit block.
152. A generator's declared output type is authoritative; extension mappings do not automatically override or validate
     it. A generator may explicitly consult the mapping when appropriate, as Jinja2 can for user-supplied templates.
153. Any plugin adding a generated output specifies a registered type or explicitly marks it unknown.
154. An explicit type in a project specification takes precedence over the extension mapping; the mapping is used only
     when no type is declared.
155. An unregistered explicit project-specification type produces a warning by default and leaves the file unknown;
     the core does not fall back to an extension mapping.
156. A plugin declaring an unregistered output type identifier is a plugin error; the core does not fall back to an
     extension mapping. A plugin can explicitly mark an output type unknown instead.
157. A reference retains its explicitly declared type identifier for inspection, even when unregistered; its effective
     `file_type` is `None` when unknown.
158. For transformed outputs, the generator decides usage, library, and ordering relationships, including whether to
     use those of an input. The interface for specifying those choices remains under review.
159. Relocation retains existing properties and ordering relationships by default; the generator can choose to change
     them. The interface for specifying changes remains under review.
160. `relocate_file()` changes the path only; a generator can change properties and ordering through separate model-edit
     operations in the same edit block. Those operations can also be used for generated files.
161. File-reference properties are read-only to callers; changes use explicit model operations inside an edit block.
162. `project.update_file()` changes supplied ordinary properties on an active reference and leaves omitted properties
     unchanged; path and ordering use separate operations.
163. `project.update_file(reference, library=None)` removes the file's library override, returning to the fileset
     default; omitting `library` leaves it unchanged.
164. A supplied `usage` collection replaces the reference's existing usages rather than merging with them; omitting it
     leaves them unchanged.
165. Each file type, including the unknown type, has a non-empty default usage, and files in the Project Model must have
     a non-empty usage. Parsers decide how to interpret empty usage in their source formats.
166. A file type without a parent defaults to simulation and implementation; a specialization inherits its parent's
     default usage unless it specifies a different one.
167. A file reference can identify a filesystem file or directory; its type tells plugins how to use the path.
168. File types can identify more general parent types, and plugins can test whether a type is the same as or a
     specialization of another, including indirect specializations.
169. A file query filtered by type includes that type and its specializations, including indirect specializations.
170. Specialized file types inherit parent properties and their defaults and can override those defaults.
171. Type-defined file-reference properties are readable through a generic read-only mapping and updated through the
     model inside an edit block; plugins may also provide typed helpers.
172. The core creates a flow subcommand from the registered name; a flow can add standard `argparse` arguments to its
     parser without creating the subcommand itself.
173. Parsed CLI values, including parser defaults, are available through `context.cli.args`; `context.cli.explicit()`
     identifies user-supplied values when applying configuration precedence.
174. Plugins can read project defines, parameters, generics, and plusargs through managed mappings and change them
     inside `project.edit()`.
175. A target records a named flow invocation; a parser can supply it to the model, and the runner uses it to invoke
     the flow with normal parsed arguments rather than passing separate target information to generators or flows.
176. Target support is optional for a parser and its project format; projects without targets can invoke flows directly.

## Open review decisions

- Confirm the public import layout, plugin hook signatures, operation names, and whether the project exposes its single
  design directly or through a separate design object.
- Review the draft `Flow` hook signatures, subcommand registration options, and CLI-value access for non-CLI runs.
- Define the model interface for targets and how the default target is selected.
- Define flow category values, tool-identifier registration, and generator configuration syntax.
- Finalize the model-editing operations; concurrency and validation timing are already agreed above.
- Define the fileset source-identifier compatibility rules and declaration locations.
- Define compilation-property declarations, declaration locations, and path normalization.
- Specify file-type registration and configuration precedence, including plugin-defined properties.
- Define how existing configuration migrates.
- Refine the optional configuration helper's callable types and diagnostic identifiers.
- Finalize generator directory naming and name validation, and the operations for expressing generator-chosen output
  properties and ordering. Define how precompiled dependencies are represented.
- Consider representing provenance for contributing files outside the Project Model when a concrete generator needs it.
- Define how API v1 plugins integrate with existing optional MCP extension hooks.
- Define diagnostic namespace allocation, exact plugin hook signatures, and severity configuration.
- Decide how a future file-dependency analyzer interacts with declared order before enabling parallel scheduling.

## Current implementation evidence

These observations inform review; they do not automatically make current implementation details part of API v1.

- `src/simplhdl/simplhdl.py` creates one design, and bundled code generally uses `Project.defaultDesign`. A single
  explicit design interface is a plausible starting point, but whether to expose it separately remains a design choice.
- `src/simplhdl/plugin/flow.py` defines `simulation` and `implementation` categories plus a `default` category, and a
  closed `FlowTools` flag. The first two provide names to consider for API v1; the meaning of `default` and extensible
  tool identifiers still need review.
- `src/simplhdl_vivado/vivadoflow.py` demonstrates the missing flow interface: its `parse_args(subparsers)` classmethod
  creates an `argparse` subcommand and declares options. The core passes the parsed namespace into the flow instance;
  the flow identifies its category and tools before generators run and later consumes the project to execute its
  tool-specific workflow. API v1 instead passes an already-created parser to `add_arguments()`.
- The current SimplHDL parser resolves targets through the CLI parser and records the specification's directory as the
  working directory. `simpl run` selects the first defined target by default; API v1 target representation and default
  selection remain under review.
- `src/simplhdl/plugin/generator.py` and `src/simplhdl/plugin/parser.py` already support generator priorities in
  `[generator] priority = { ... }` and the `SIMPLHDL_GENERATORS` environment variable. This is a concrete migration
  option, not a decision to change the draft configuration syntax or environment behavior.
- `src/simplhdl/project/fileset.py` provides replacement and insertion operations. Jinja2 uses replacement, while
  PeakRDL adds outputs alongside SystemRDL inputs and declares their types. These are useful implementation and test
  examples for the agreed generator-controlled model; current implicit property copying is not an API v1 requirement.
- `src/simplhdl_jinja2/jinja2.py` renders a generic template and currently asks `FileFactory` to determine the output
  type from its filename. Under the v1 draft, Jinja2 can explicitly consult the effective user mapping before declaring
  the output type. The generator decides how to respond when the result is unknown.
- `src/simplhdl_quartus/spd.py` checks hashes of source inputs when deciding whether to refresh staged IP files. Source
  hashes alone do not detect a tool-modified staged copy, so implementing the agreed refresh behavior needs an additional
  check and a regression test.
- `src/simplhdl/project/attributes.py` represents an external library with a path and an `external` flag;
  `src/simplhdl/plugin/simulationflow.py` checks external library paths and separates them from ordinary libraries.
  This informs precompiled-library representation but does not decide how such a library satisfies a file dependency.
- `src/simplhdl_mcp/context.py` supports both a plugin `register_mcp_tools(mcp)` hook and the `simplhdl.mcp` entry-point
  group. Its hook and error handling differ from the draft API v1 `register_mcp` contract, so integration or migration
  still needs an explicit decision.
- `src/simplhdl/project/files.py` falls back to extension detection when an explicit type is unregistered. API v1
  deliberately differs: the file remains unknown, with a warning and no extension fallback.

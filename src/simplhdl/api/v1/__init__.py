"""Draft plugin API v1.

The lifecycle and shared Project Model are implemented, but this API is unreleased and its provisional details may
change. The core supplies concrete Project, Fileset, FileReference, and EditSession instances; their public classes
describe the interface and are not intended for direct construction. Plugin authors implement the required Parser,
Generator, and Flow hooks.
Plugins select an API version through their imports and declare compatible SimplHDL
package versions in their own packaging metadata. Supported version adapters present a common internal interface; a
separate plugin API-version field is not required.
"""

from __future__ import annotations

from argparse import ArgumentParser, Namespace
from collections.abc import Callable, Collection, Hashable, Mapping, MutableMapping, Sequence, Set
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Generic, TypeVar, cast

from ._values import detached, property_entries

__all__ = [
    "UNSET",
    "CliArguments",
    "Diagnostic",
    "DiagnosticFailure",
    "DiagnosticLocation",
    "DiagnosticRegistry",
    "DiagnosticReporter",
    "EditSession",
    "FileProperty",
    "FileReference",
    "FileType",
    "FileTypeRegistry",
    "Fileset",
    "Flow",
    "FlowInfo",
    "Generator",
    "InvalidOptionValue",
    "InvalidPluginDefaultError",
    "LibraryInfo",
    "OptionResolution",
    "OptionResolver",
    "OptionSourceLabels",
    "Parser",
    "Project",
    "RunContext",
    "SourceLocation",
    "ValidationResult",
]

_OptionValue = TypeVar("_OptionValue")

UNSET = object()
"""Marker for an option candidate that was not supplied."""


class DiagnosticFailure(Exception):
    """Execution stopped after a diagnostic was already reported."""


class CliArguments:
    """Core-provided access to parsed and explicitly supplied command-line options.

    Instances are available through the run context. Options are identified by their argument-parser destination
    name; aliases for the same destination refer to the same option. CLI parse errors are reported through the core
    diagnostic reporter, while retaining usage text and a nonzero exit status. A help request is normal output, not a
    diagnostic. Flow plugins declare command-line arguments using Python argparse objects supplied by the core;
    parser- and generator-specific CLI options are not supported in API v1. Exact hook signatures are still under
    review.
    """

    def __init__(self, args: Namespace) -> None:
        self._args = args

    @property
    def args(self) -> Namespace:
        """Parsed CLI namespace, including argument-parser defaults.

        For options also supplied by environment or configuration, use explicit() when applying source precedence:
        an argument-parser default is not an explicitly supplied CLI value. How non-CLI runs provide this namespace
        remains under review.
        """
        return self._args

    def explicit(self, name: str) -> object:
        """Return a CLI option's explicitly supplied value, or UNSET when it was not supplied.

        Explicit values such as zero, False, an empty string, and None remain values; an argument-parser default is not
        an explicitly supplied value. Repeated options return the argument parser's final parsed value, respecting its
        action, such as append or count. An optional positional argument is explicit only when it consumes an argument.
        Asking for an unknown destination name is a plugin error, not an absent candidate.

        Args:
            name: Argument-parser destination name identifying the CLI option.

        Returns:
            The explicitly supplied value, or UNSET when the option was not supplied.
        """
        destinations = getattr(self._args, "_simplhdl_destinations", vars(self._args).keys())
        if name not in destinations:
            raise ValueError(f"Unknown CLI destination: {name}")
        if name not in getattr(self._args, "_simplhdl_explicit", ()):
            return UNSET
        return getattr(self._args, name)


class OptionResolution(Generic[_OptionValue]):
    """The result of resolving one configuration option.

    Diagnostics are reported through the core reporter. An optional option may be unset without preventing continuation;
    an invalid explicit command-line value prevents continuation without falling back. The is_set flag distinguishes an
    absent option from an explicitly supplied value, including None when accepted by the plugin.

    Attributes:
        value: Selected value, or None when no value is set.
        source: Source of the selected value: CLI, environment, TOML, or default; None when unset.
        is_set: Whether a value was selected.
        can_continue: Whether this resolution permits execution to continue.
        diagnostics: Diagnostics emitted while resolving this option, after severity configuration.
    """

    value: _OptionValue | None
    source: str | None
    is_set: bool
    can_continue: bool

    def __init__(
        self, value: _OptionValue | None, source: str | None, *, is_set: bool, diagnostics: Sequence[Diagnostic] = ()
    ) -> None:
        self.value = value
        self.source = source
        self.is_set = is_set
        self.diagnostics = tuple(diagnostics)
        self.can_continue = not any(item.severity in ("error", "fatal") for item in self.diagnostics)


class InvalidOptionValue(ValueError):
    """Signal expected invalid input from a configuration converter or validator.

    The optional configuration helper catches this exception for user-supplied candidates and applies the
    source-specific invalid-value policy. If a plugin-supplied default is evaluated and rejected, the helper raises a
    plugin error instead of silently falling back. Other exceptions, including an unwrapped ValueError from a
    converter, also surface as plugin failures rather than triggering fallback.
    """

    def __init__(self, reason: str) -> None:
        """Describe why an option value is invalid.

        Args:
            reason: Explanation suitable for a diagnostic.
        """
        super().__init__(reason)


class InvalidPluginDefaultError(RuntimeError):
    """A plugin-supplied default failed validation.

    The helper raises this plugin error when it evaluates and rejects a default, chaining the original
    InvalidOptionValue as its cause. The chained traceback identifies the calling plugin code; a registered plugin
    identifier is not required in the exception.

    Attributes:
        option: Name of the option with the invalid default.
    """

    option: str

    def __init__(self, option: str) -> None:
        """Identify the option with an invalid plugin default.

        Args:
            option: Name of the option with the invalid default.
        """
        self.option = option
        super().__init__(f"Invalid plugin default for '{option}'")


class OptionSourceLabels:
    """Optional source labels for configuration diagnostics.

    TOML paths use separate key segments so that keys containing dots remain unambiguous. A missing label causes the
    helper to report the option name and source category instead.

    Attributes:
        cli: Command-line option label, if available.
        env: Environment-variable name, if available.
        toml: TOML key path as separate segments, if available.
    """

    cli: str | None
    env: str | None
    toml: Sequence[str] | None

    def __init__(
        self,
        *,
        cli: str | None = None,
        env: str | None = None,
        toml: Sequence[str] | None = None,
    ) -> None:
        """Describe source labels for an option.

        Args:
            cli: Command-line option label, if available.
            env: Environment-variable name, if available.
            toml: TOML key path as separate segments, if available.
        """
        self.cli = cli
        self.env = env
        self.toml = tuple(toml) if toml is not None else None


class OptionResolver:
    """Optional core helper for resolving one plugin option at a time.

    Instances are provided through the run context. The helper applies source precedence, source-specific invalid
    value handling, and diagnostic configuration. Its interface remains provisional until API v1 is released.
    """

    def __init__(self, reporter: DiagnosticReporter) -> None:
        self.reporter = reporter

    def resolve(
        self,
        name: str,
        *,
        cli: object = UNSET,
        env: object = UNSET,
        toml: object = UNSET,
        default: object = UNSET,
        labels: OptionSourceLabels | None = None,
        convert: Callable[[object], _OptionValue] | None = None,
        validate: Callable[[_OptionValue], None] | None = None,
        required: bool = False,
    ) -> OptionResolution[_OptionValue]:
        """Resolve an option from plugin-supplied candidates.

        Candidates are considered in order: explicit CLI, environment, TOML, then default. Use UNSET for a source
        that did not supply the option; falsey values and None remain present candidates. A converter runs before the
        validator for CLI, environment, and TOML candidates when supplied. The plugin default is already in its final
        type and is validated without conversion. Signal expected invalid input by raising InvalidOptionValue; other
        exceptions are reported as plugin failures and re-raised with their tracebacks. The run cannot continue even if
        a plugin catches one. Resolution stops at the first valid candidate; unused lower-priority values and defaults
        are not validated.

        An invalid explicit CLI value is an error and does not fall back. Invalid environment or TOML values produce
        a warning and cause the next lower-priority source to be tried. If no valid candidate remains, a required
        option produces a fatal diagnostic; an optional option may remain unset. Diagnostics go through the run's
        reporter. If the plugin-supplied default is evaluated and rejected, the helper raises InvalidPluginDefaultError
        rather than silently falling back or leaving the option unset. The diagnostic identifiers and detailed callable
        types remain under review. Plugins can provide optional source labels so diagnostics identify the exact CLI
        option, environment variable, or TOML key. Without a label, the helper reports the option name and source
        category.

        Args:
            name: Option name used to identify the setting in diagnostics.
            cli: Explicit CLI candidate, or UNSET if the option was not supplied on the command line.
            env: Environment candidate, or UNSET if absent.
            toml: Plugin TOML candidate, or UNSET if absent.
            default: Already-converted plugin default, or UNSET if there is no default.
            labels: Optional labels identifying the CLI option, environment variable, or TOML key.
            convert: Optional plugin-supplied conversion function.
            validate: Optional plugin-supplied validator; raise InvalidOptionValue for invalid input.
            required: Whether the absence of a valid value is fatal.

        Returns:
            The selected value and source, presence flag, and whether execution can continue.

        Raises:
            InvalidPluginDefaultError: If an evaluated plugin default fails validation.
        """
        diagnostics: list[Diagnostic] = []
        for source, candidate in (("cli", cli), ("env", env), ("toml", toml), ("default", default)):
            if candidate is UNSET:
                continue
            try:
                value = (
                    convert(candidate) if convert is not None and source != "default" else cast(_OptionValue, candidate)
                )
                if validate is not None:
                    validate(value)
            except InvalidOptionValue as exc:
                if source == "default":
                    error = InvalidPluginDefaultError(name)
                    self.reporter.emit("simplhdl.plugin_error", message=str(error), cause=error)
                    raise error from exc
                label: object = getattr(labels, source, None) if labels is not None else None
                if source == "toml" and label is not None:
                    label = ".".join(repr(part) for part in cast(Sequence[str], label))
                identifier = "simplhdl.invalid_cli_option" if source == "cli" else "simplhdl.invalid_config_option"
                diagnostic = self.reporter.emit(
                    identifier, message=f"Invalid {source} value for {label or name}: {exc}"
                )
                diagnostics.append(diagnostic)
                if diagnostic.severity in ("error", "fatal"):
                    return OptionResolution(None, None, is_set=False, diagnostics=diagnostics)
                continue
            except DiagnosticFailure:
                raise
            except Exception as exc:
                self.reporter.emit("simplhdl.plugin_error", message=f"Unexpected plugin failure: {exc}", cause=exc)
                raise
            return OptionResolution(value, source, is_set=True, diagnostics=diagnostics)
        if required:
            diagnostics.append(
                self.reporter.emit("simplhdl.missing_required_option", message=f"Missing option '{name}'")
            )
        return OptionResolution(None, None, is_set=False, diagnostics=diagnostics)

    def check_unknown_keys(
        self,
        config: Mapping[str, object],
        *,
        known_keys: Collection[str],
        section_path: Sequence[str] = (),
    ) -> ValidationResult:
        """Check a plugin configuration section for unrecognized keys.

        Plugins opt in by calling this operation and supplying their supported keys. Unknown keys produce diagnostics
        that are warnings by default; configured severity overrides still apply. The result contains this check's
        diagnostics and indicates whether execution can continue, including earlier failures in this scope. It checks
        only the supplied section; a plugin calls it separately for nested sections.
        A section path can identify the table in diagnostics; keeping path segments separate permits TOML keys that
        contain dots. Diagnostic identifiers are still under review.

        Args:
            config: Plugin configuration section to check.
            known_keys: Keys recognized by the plugin in this section.
            section_path: TOML section keys used to identify unknown options in diagnostics.

        Returns:
            Diagnostics and whether the plugin can continue after the check.
        """
        diagnostics = []
        for key in config:
            if key not in known_keys:
                path = ".".join(repr(part) for part in (*section_path, key))
                diagnostics.append(
                    self.reporter.emit("simplhdl.unknown_config_key", message=f"Unknown configuration key {path}")
                )
        return ValidationResult(diagnostics, can_continue=not self.reporter.failed)


class SourceLocation:
    """An optional location of a declaration in a source document.

    Parsers can provide a source document path and, when available, a line and column. The model remains usable when
    a parser or its specification format cannot provide line or column information.

    Attributes:
        path: Path of the source document containing the declaration.
        line: Line number, if available.
        column: Column number, if available.
    """

    path: Path
    line: int | None
    column: int | None

    def __init__(self, path: str | Path, *, line: int | None = None, column: int | None = None) -> None:
        """Describe a declaration location.

        Args:
            path: Path of the source document.
            line: Line number, if available.
            column: Column number, if available.
        """
        self.path = Path(path)
        self.line = line
        self.column = column


class Diagnostic:
    """A structured message produced by core or plugin validation.

    Users can configure severities by stable, namespaced identifier. A diagnostic can have multiple locations or none.
    Plugin-specific requirements use the same configurable message system as core diagnostics. Diagnostics are
    registered with the core before emission. An error can be demoted only when its emitter marks that occurrence as
    safe to demote. Namespace allocation is still under review.

    Attributes:
        identifier: Stable identifier for configuring this diagnostic.
        severity: Effective severity: info, warning, error, or fatal.
        message: Human-readable explanation.
        locations: Relevant model objects and source locations, when available.
        severity_note: Explanation when a requested demotion was refused, if applicable.
        cause: Original exception for a plugin failure, including its traceback, when available. Provisional.
    """

    identifier: str
    severity: str
    message: str
    locations: Sequence[DiagnosticLocation]

    def __init__(
        self,
        identifier: str,
        severity: str,
        message: str,
        locations: Sequence[DiagnosticLocation] = (),
        *,
        severity_note: str | None = None,
        cause: BaseException | None = None,
    ) -> None:
        self.identifier = identifier
        self.severity = severity
        self.message = message
        self.locations = tuple(locations)
        self.severity_note = severity_note
        self.cause = cause


class DiagnosticLocation:
    """A model object and its optional source location associated with a diagnostic.

    Either the model object or source location may be unavailable. A duplicate warning can include one location for
    each declaration, preserving model context even when a parser cannot provide a source line or column.

    Attributes:
        model_object: Relevant model object, such as a file reference or fileset, if available.
        source_location: Location of the declaration in a source document, if available.
    """

    model_object: object | None
    source_location: SourceLocation | None

    def __init__(
        self,
        *,
        model_object: object | None = None,
        source_location: SourceLocation | None = None,
    ) -> None:
        """Describe a location associated with a diagnostic.

        Args:
            model_object: Relevant model object, such as a file reference or fileset, if available.
            source_location: Location of the declaration, if available.
        """
        self.model_object = model_object
        self.source_location = source_location


class DiagnosticReporter:
    """Core-provided reporter for structured plugin diagnostics.

    The reporter applies user severity configuration and collects diagnostics for presentation through the active
    interface, such as the CLI or MCP. The CLI displays each diagnostic as it is reported, without printing it again
    when the validation result is returned. The same diagnostics remain available in structured results. Ordinary
    progress and debug logging can continue to use Python logging. The reporter belongs to a run context that exists
    before the project. Diagnostic registration receives a registry, independent of any particular run or server.
    Severity configuration can target a namespace, such as vivado.*, or a complete identifier. Explicit overrides take
    precedence over matching TOML settings; within each source, an exact identifier takes precedence over a namespace,
    and the most specific namespace takes precedence over broader namespaces. Fatal and error-demotion rules still apply.
    """

    def __init__(
        self,
        registry: DiagnosticRegistry,
        *,
        sink: Callable[[Diagnostic], None] | None = None,
        severity_overrides: Mapping[str, str] | None = None,
    ) -> None:
        self.registry = registry
        self.sink = sink
        self._diagnostics: list[Diagnostic] = []
        self._failed = False
        self._config_overrides: dict[str, str] = {}
        self._overrides: dict[str, str] = {}
        self.configure(severity_overrides or {})

    @staticmethod
    def _validate_overrides(overrides: Mapping[str, str]) -> None:
        for pattern, severity in overrides.items():
            if not pattern or severity not in ("info", "warning", "error", "fatal"):
                raise ValueError(f"Invalid diagnostic severity setting: {pattern}={severity}")

    def _configure_config(self, overrides: Mapping[str, str]) -> None:
        self._validate_overrides(overrides)
        self._config_overrides.update(overrides)

    def configure(self, overrides: Mapping[str, str]) -> None:
        """Add provisional identifier or dotted namespace wildcard severity overrides."""
        self._validate_overrides(overrides)
        self._overrides.update(overrides)

    def validate_overrides(self) -> ValidationResult:
        """Report unmatched overrides after all diagnostic definitions have been registered.

        Call once after registration and configuration are complete for this scope. The
        returned result contains only diagnostics produced by this check, but its continuation
        status also reflects any earlier effective error or fatal diagnostic in the scope.
        """
        diagnostics = []
        for pattern in dict.fromkeys((*self._config_overrides, *self._overrides)):
            if not self.registry.matches(pattern):
                diagnostics.append(
                    self.emit(
                        "simplhdl.unmatched_severity_override",
                        message=f"No registered diagnostic matches severity override '{pattern}'",
                    )
                )
        return ValidationResult(diagnostics, can_continue=not self.failed)

    @property
    def diagnostics(self) -> Sequence[Diagnostic]:
        """Diagnostics emitted in this scope, in reporting order."""
        return tuple(self._diagnostics)

    @property
    def failed(self) -> bool:
        """Whether an effective error or fatal diagnostic has been emitted."""
        return self._failed

    def emit(
        self,
        identifier: str,
        *,
        message: str,
        locations: Sequence[DiagnosticLocation] = (),
        severity: str | None = None,
        allow_error_demotion: bool = False,
        cause: BaseException | None = None,
    ) -> Diagnostic:
        """Report a registered diagnostic.

        Emitting an unregistered identifier is a plugin error. The core applies configured severity overrides and
        collects the resulting structured diagnostic. Fatal diagnostics cannot be demoted. Errors may be demoted
        only when the emitter marks the occurrence as safe to demote. If a requested demotion cannot be applied, the
        error remains an error and the core explains why. This control does not restrict demotion of warnings.

        Args:
            identifier: Registered, stable diagnostic identifier.
            message: Human-readable explanation for this occurrence.
            locations: Relevant model objects or source locations, if available.
            severity: Severity for this occurrence before user configuration, or None for the registered default.
            allow_error_demotion: Mark an error occurrence as safe to demote when continuation is possible.
            cause: Original exception for a failure, if available. This field is provisional.

        Returns:
            The structured diagnostic after applying severity configuration.
        """
        try:
            default = self.registry.default_severity(identifier)
        except ValueError as exc:
            if identifier == "simplhdl.plugin_error":
                raise
            self.emit("simplhdl.plugin_error", message=str(exc))
            raise DiagnosticFailure from exc
        levels = ("info", "warning", "error", "fatal")
        base = severity or default
        if base not in levels:
            raise ValueError(f"Invalid diagnostic severity: {base}")
        if default == "fatal":
            base = "fatal"
        setting = None
        for overrides in (self._overrides, self._config_overrides):
            matches = [
                pattern for pattern in overrides if pattern.endswith(".*") and identifier.startswith(pattern[:-1])
            ]
            setting = overrides.get(identifier)
            if setting is None and matches:
                setting = overrides[max(matches, key=len)]
            if setting is not None:
                break
        effective = setting or base
        note = None
        if levels.index(effective) < levels.index(base) and (
            base == "fatal" or (base == "error" and not allow_error_demotion)
        ):
            note = f"cannot demote {base} diagnostic"
            effective = base
        diagnostic = Diagnostic(identifier, effective, message, locations, severity_note=note, cause=cause)
        self._diagnostics.append(diagnostic)
        if effective in ("error", "fatal"):
            self._failed = True
        if self.sink:
            self.sink(diagnostic)
        return diagnostic


class DiagnosticRegistry:
    """Core-managed registration of stable diagnostic identifiers.

    Core and plugin diagnostics are registered before emission with their default severities. The core detects
    duplicate identifiers, applies user severity configuration, and makes registered diagnostics discoverable.
    A plugin defines each identifier and default severity once; the core registers those definitions separately in
    the server and run scopes, which retain independent configuration. Plugins provide a scope-neutral
    register_diagnostics(registry) hook; it receives the target registry directly and does not require an MCP server
    or a per-run context.
    User severity overrides are core configuration because they can apply across plugins.
    Emitting an unregistered identifier is a plugin error; the core does not silently register it or invent a
    severity. Unmatched overrides warn when checked after registration. Related plugins may share a namespace,
    but each complete identifier is registered only once; multiple plugins may emit that registered diagnostic.
    Namespace allocation is still under review.
    """

    def __init__(self) -> None:
        self._definitions: dict[str, str] = {
            "simplhdl.plugin_registration": "fatal",
            "simplhdl.plugin_error": "fatal",
            "simplhdl.model_validation": "error",
            "simplhdl.order_override": "warning",
            "simplhdl.duplicate_reference": "warning",
            "simplhdl.unmatched_severity_override": "warning",
            "simplhdl.invalid_cli_option": "error",
            "simplhdl.invalid_config_option": "warning",
            "simplhdl.unknown_config_key": "warning",
            "simplhdl.missing_required_option": "fatal",
            "simplhdl.invalid_plugin_config": "fatal",
            "simplhdl.file_type_mapping_conflict": "error",
            "simplhdl.unavailable_file_type": "warning",
        }

    def register(self, identifier: str, *, default_severity: str) -> None:
        """Register a diagnostic identifier and its default severity.

        Args:
            identifier: Stable, namespaced identifier, such as vivado.unsupported_library.
            default_severity: Default severity: info, warning, error, or fatal.
        """
        if not identifier or identifier in self._definitions:
            raise ValueError(f"Duplicate or invalid diagnostic identifier: {identifier}")
        if default_severity not in ("info", "warning", "error", "fatal"):
            raise ValueError(f"Invalid diagnostic severity: {default_severity}")
        self._definitions[identifier] = default_severity

    def default_severity(self, identifier: str) -> str:
        """Return the default for a registered identifier; unknown identifiers are errors."""
        try:
            return self._definitions[identifier]
        except KeyError as exc:
            raise ValueError(f"Unregistered diagnostic identifier: {identifier}") from exc

    def matches(self, pattern: str) -> bool:
        """Whether an identifier or dotted namespace wildcard matches a registered definition."""
        if pattern.endswith(".*"):
            return any(identifier.startswith(pattern[:-1]) for identifier in self._definitions)
        return pattern in self._definitions


class RunContext:
    """State shared for one SimplHDL run, independent of the Project Model.

    The core creates the run context before loading plugins, so diagnostics can be reported before a project exists.
    It is run-scoped rather than a global singleton. The core passes it explicitly to run-scoped execution hooks.
    Diagnostic registration receives the registry directly. MCP extension registration is a separate server-startup
    hook and does not receive a per-run context. The core passes each plugin's TOML section to its run-scoped hooks.
    The provisional syntax uses [plugins.<role>.<registered-name>], with role parser, generator, or flow; quote names
    containing dots. SIMPLHDL_CONFIG selects the file. It is loaded on first use by a v1 plugin, once per run; each
    hook receives a detached section. A missing section is an empty mapping; the plugin interprets and validates its own
    options. When a setting is available from multiple sources, precedence is an explicit command-line option,
    environment variable, TOML configuration, then plugin default. A command-line parser's default is not an explicit
    option. An invalid explicit command-line value is an error and does not automatically fall back. Each plugin decides
    how to validate its options; warning about unknown keys is recommended. For invalid environment or TOML values,
    warning and trying the next lower-priority source is recommended. If a required option has no valid value from any
    source, a fatal diagnostic is recommended; an optional option may remain unset. Using a deprecated but supported
    setting with a warning is recommended, while removed or invalid settings can fall back. The plugin maintainer
    decides the deprecation policy. The core provides an optional helper that resolves one option at a time using
    plugin-supplied candidate values, validation, and defaults. It distinguishes missing candidates from explicit
    falsey values such as zero, False, or an empty string, which can be used when the plugin accepts them. Its
    plugin-supplied converter is optional; conversion failures follow the same source-specific rules as invalid values.
    Plugins signal expected invalid input with InvalidOptionValue; other converter or validator exceptions surface as
    plugin failures instead of triggering a silent fallback. Plugins access the helper through context.options.resolve;
    the core provides a way to distinguish explicitly supplied CLI options from argument-parser defaults. Detailed
    callable types, helper diagnostic identifiers, and exact hook signatures are still under review.

    Attributes:
        cli: Access to parsed and explicitly supplied command-line option values.
        diagnostics: Core-provided reporter for structured diagnostics in this run.
        diagnostic_registry: Core-managed diagnostic registry for plugin registration.
        file_types: Core-managed file-type registry for plugin registration and discovery.
        options: Optional helper for resolving plugin configuration options.
        specification_path: Provisional selected root project specification, or None before Parser selection. It does
            not list files subsequently read by the Parser.
    """

    cli: CliArguments
    diagnostics: DiagnosticReporter
    diagnostic_registry: DiagnosticRegistry
    file_types: FileTypeRegistry
    options: OptionResolver
    specification_path: Path | None

    def __init__(
        self,
        args: Namespace | None = None,
        *,
        sink: Callable[[Diagnostic], None] | None = None,
        severity_overrides: Mapping[str, str] | None = None,
    ) -> None:
        self.cli = CliArguments(args or Namespace())
        self.diagnostic_registry = DiagnosticRegistry()
        self.diagnostics = DiagnosticReporter(
            self.diagnostic_registry, sink=sink, severity_overrides=severity_overrides
        )
        self.file_types = FileTypeRegistry(self.diagnostics)
        self.options = OptionResolver(self.diagnostics)
        self.specification_path = None
        self._plugin_config: dict[str, dict[str, dict[str, object]]] | None = None

    def check_diagnostics(self) -> None:
        """Stop execution if any effective error or fatal diagnostic has been emitted."""
        if self.diagnostics.failed:
            raise DiagnosticFailure
        self.file_types._check_mapping_conflicts()


class ValidationResult:
    """Structured diagnostics and whether validation permits execution to continue.

    Effective error and fatal severities prevent execution from continuing to the next stage. A fatal diagnostic cannot
    be demoted; an error may be demoted when the emitter marks that occurrence as safe to demote. Validation collects
    other diagnostics it can safely detect before returning; checking stops immediately when continuing would be unsafe
    or impossible.

    Attributes:
        diagnostics: Diagnostics produced by validation.
        can_continue: Whether execution can continue after validation.

    Args:
        diagnostics: Diagnostics produced by this validation.
        can_continue: Whether earlier failures permit continuation, independently of these diagnostics.
    """

    diagnostics: Sequence[Diagnostic]
    can_continue: bool

    def __init__(self, diagnostics: Sequence[Diagnostic] = (), *, can_continue: bool = True) -> None:
        self.diagnostics = tuple(diagnostics)
        self.can_continue = can_continue and not any(item.severity in ("error", "fatal") for item in self.diagnostics)


class EditSession:
    """The result of a grouped Project Model edit.

    Provisionally, the result records preparation diagnostics after an outermost edit. It is not a full Project Model
    validation result. It is None before outermost exit, for a nested session, or when preparation did not run. A failed
    preparation marks the run failed whether or not a plugin inspects the result. Full validation diagnostics are
    reported through the run context at the configured lifecycle boundaries.

    Attributes:
        result: Provisional preparation result, or None when preparation has not run for this session.
    """

    result: ValidationResult | None

    def __init__(self) -> None:
        raise NotImplementedError("Draft plugin API v1 is not implemented")


class FileReference:
    """A use of a filesystem file or directory in a design.

    Directory references can represent search paths, such as directories for Verilog includes or memory files. The
    reference's type tells consuming plugins how to use it; a directory is not itself an HDL file to compile. Two
    references may use the same path with different properties, such as different VHDL libraries.
    A reference made inactive by a legacy operation retains its last path and properties for inspection; it does not
    redirect to another reference. Operations requiring an active reference reject it. Properties are read-only to
    callers; changes use explicit model operations inside project.edit(). Instances are provided by the project model;
    direct construction is not implemented.

    Provisionally, active-view wrappers for the same model reference compare equal and have the same hash across
    queries; distinct declarations remain distinct. Source-view snapshots are separate from active-view references.

    Attributes:
        path: Absolute path for this reference in its selected view, used for diagnostics and tool invocation.
        fileset: Fileset containing this reference.
        library: Effective HDL library, if applicable.
        usage: Non-empty effective usages for this reference.
        file_type: Registered type identifier, or None when unknown.
        declared_file_type: Explicitly declared type identifier, if any, including an unregistered identifier.
        properties: Read-only effective type-defined properties, including inherited defaults.
        generated: Whether this reference represents a generated file.
        inputs: Known source references for a generated file, or None when provenance is unknown.
        inputs_complete: Whether the known input list is complete.
        is_active: Whether this reference is currently active in the Project Model.
    """

    def __init__(self) -> None:
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def path(self) -> Path:
        """Absolute path for this reference in its selected view."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def fileset(self) -> Fileset:
        """Fileset containing this reference."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def library(self) -> str | None:
        """Effective HDL library, if applicable."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def usage(self) -> Collection[str]:
        """Non-empty effective usages for this reference."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def file_type(self) -> str | None:
        """Effective registered type identifier, or None when unknown."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def declared_file_type(self) -> str | None:
        """Explicitly declared type identifier, if any, including an unregistered identifier."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def properties(self) -> Mapping[str, object]:
        """Read-only effective type-defined properties, including inherited defaults.

        Change values through the project's update_file operation inside an edit block; plugins must not mutate the
        model through returned values. Plugins may provide typed helpers, but the mapping remains generally accessible.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def generated(self) -> bool:
        """Whether this reference represents a generated file."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def inputs(self) -> Sequence[FileReference] | None:
        """Known source references for a generated file, or None when provenance is unknown."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def inputs_complete(self) -> bool:
        """Whether the known input list is complete."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def dependencies(self) -> Sequence[FileReference]:
        """Direct active ordering predecessors; inactive references cannot be queried.

        This is a snapshot of model edges, not a filtered or validated compile plan. Some predecessors may be absent
        from a particular file selection, including selections that collapse equivalent references.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def is_active(self) -> bool:
        """Whether this reference is currently active in the Project Model.

        Check inside the same project edit block as an active-reference mutation to prevent another plugin from
        changing the reference between the check and the operation.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")


class Fileset:
    """A reusable group of file references that may depend on other filesets.

    Names can reflect a source specification path, but are not required to be unique. Reuse means referring to the
    same fileset, not merging separate filesets solely because their names match. A shared fileset is visited once
    during traversal, even when multiple filesets depend on it. A dependency cycle is a validation error. Separately
    declaring the same file with equivalent properties in one or more filesets is a structural issue; validation warns
    by default, and users may promote that warning to an error. Reuse a shared fileset instead of repeating declarations
    across filesets. Instances are created by the project model. The core provides lookup for reuse by an optional
    parser-supplied source identifier. That identifier can include context such as the effective library, allowing one
    specification to produce distinct filesets in different contexts. Reusing one identifier for incompatible fileset
    configurations is an error; the core must not silently reuse one of them. The detailed compatibility rules are
    still under review.

    Attributes:
        name: Fileset name.
        library: Default HDL library for references in this fileset, if specified.
    """

    name: str
    library: str | None

    def __init__(self) -> None:
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def dependencies(self) -> Sequence[Fileset]:
        """Direct Fileset dependencies as a snapshot, without exposing model graphs."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def depends_on(self, other: Fileset, *, source_location: SourceLocation | None = None) -> None:
        """Add a dependency on another fileset.

        Plugin mutations must occur inside the project's edit context.

        Args:
            other: Fileset that this fileset depends on.
            source_location: Location of the dependency declaration, if available.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def add_file(
        self,
        path: str | Path,
        *,
        library: str | None = None,
        file_type: str | None = None,
        detect_type: bool = True,
        usage: Sequence[str] | None = None,
        source_location: SourceLocation | None = None,
        order: float | None = None,
        before: Sequence[FileReference] = (),
    ) -> FileReference:
        """Add a file reference to this fileset.

        Any plugin may use this operation. Plugin mutations must occur inside the project's edit context.

        The user-specified file order is sequential compile order. A reference may override the fileset's default
        library. For project-specification declarations, an explicit type takes precedence over the extension mapping.
        The mapping is used only when no type is declared; files identified by neither are retained as unknown.
        If an explicitly declared type is not registered, the core warns by default and retains the file as unknown,
        without falling back to an extension mapping. The declared type identifier remains available on the reference
        for inspection even though its effective file type is unknown.
        Extension mappings do not automatically override or validate types declared by generators for their outputs;
        a generator may explicitly use the mapping when it suits its inputs.
        Each file type, including the unknown type, has a default usage, and a file added to the model must have a
        non-empty usage. A parser decides how to interpret an empty usage in the user's specification.

        Args:
            path: Absolute file or directory path. A parser resolves declarations according to its specification format.
            library: HDL library override, or None to use the fileset default.
            file_type: Explicit type identifier from the project specification, if supplied.
            detect_type: Detect from the suffix if no type is supplied; False explicitly chooses unknown. Provisional.
            usage: Intended usages, such as simulation or implementation; file types provide defaults.
            source_location: Location of the file declaration, if available.
            order: Optional numeric compile-order override; lower values compile first. Conflicts with dependencies
                produce a warning. This interface is provisional.
            before: References that must compile after this declaration. The signature is provisional.

        Returns:
            The reference created for this declaration.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")


class FileProperty:
    """Provisional property definition, with a detached default and compilation relevance.

    Defaults use the same provisional built-in value types and detached-on-write/read policy as project settings.
    The declaration syntax is not an approved or released contract.
    """

    def __init__(self, default: object, *, affects_compilation: bool = False) -> None:
        self._default = detached(default)
        self.affects_compilation = bool(affects_compilation)

    @property
    def default(self) -> object:
        """Return a detached copy of the default value."""
        return detached(self._default)


class FileType:
    """A file type identified by a registered name.

    Specialized types can be defined outside the core, while registration and detection are managed by the core.
    Each file type, including the unknown type, has a non-empty default usage. A specialization inherits its parent's
    default usage unless it specifies another; a type with no parent defaults to simulation and implementation. An
    unknown effective type is represented by None on a file reference. A type may identify more general parent types so
    plugins can recognize specializations without naming every concrete type. Specializations inherit parent properties
    and their defaults and can override those defaults. Plugins identify which properties affect compilation so the core
    can compare file references without treating descriptive metadata as a compilation difference. The declaration
    mechanism and resolution of conflicts from multiple parents remain under review.

    Attributes:
        name: Registered type identifier.
        parents: More general registered type identifiers.
        default_usage: Default usages for files of this type.
        properties: Property definitions declared directly on this type, or effective definitions when returned by get.
    """

    name: str
    parents: tuple[str, ...]
    default_usage: Collection[str] | None

    def __init__(
        self,
        name: str,
        *,
        parents: Collection[str] = (),
        default_usage: Collection[str] | None = None,
        properties: Mapping[str, FileProperty] | None = None,
    ) -> None:
        """Define a draft file type.

        Args:
            name: Type identifier to register.
            parents: More general type identifiers, if any.
            default_usage: One usage string, a non-empty collection, or None to inherit or use the base default.
            properties: Optional mapping of property names to provisional definitions.
        """
        self.name = str.__str__(name)
        self.parents = tuple(str.__str__(parent) for parent in parents)
        if isinstance(default_usage, str):
            default_usage = (default_usage,)
        self.default_usage = None if default_usage is None else frozenset(str.__str__(item) for item in default_usage)
        if self.default_usage is not None and not self.default_usage:
            raise ValueError("File type usage must not be empty")
        self.properties = MappingProxyType(
            {
                key: FileProperty(value.default, affects_compilation=value.affects_compilation)
                for key, value in property_entries(properties or {}).items()
            }
        )


class FileTypeRegistry:
    """Core-managed registration and discovery of file types.

    Types are registered in a run's core-managed registry, with core type identifiers based on their existing class
    names in lowercase, such as ``hdlfile`` and ``systemverilogfile``. Register parent types before specializations.
    The provisional multiple-parent rule takes the first parent's usage and the first definition of a property, unless
    the child overrides it. Parent order is the supplied iteration order. Registration copies definitions and default
    values, and get returns detached effective definitions. This is not a released contract.

    User configuration can alter default extension mappings and resolve competing default claims before mappings are
    activated. Plugins can use the provisional class hook ``register_file_types(registry)`` to register types before
    parsing. The provisional core TOML table ``[file_types.extensions]`` maps quoted suffixes to type identifiers.
    Each effective extension maps to one canonical type; unresolved conflicts are errors. Different-length
    suffixes can coexist, with the longest match used for discovery. The configuration format and plugin registration
    hook are still under review. A user mapping to an unregistered type produces a warning by default. Files relying on
    that mapping remain unknown when the type is unavailable; the core does not silently substitute another plugin's
    type. User mappings are core configuration because the effective mapping is shared across plugins.
    """

    def __init__(self, diagnostics: DiagnosticReporter | None = None) -> None:
        from ...project import files as core_files

        self._diagnostics = diagnostics
        self._types: dict[str, FileType] = {}
        self._core_classes: dict[str, type] = {}
        self._extension_defaults: dict[str, set[str]] = {}
        self._extension_overrides: dict[str, str] = {}
        classes = [
            cls
            for cls in vars(core_files).values()
            if isinstance(cls, type) and issubclass(cls, core_files.File) and cls is not core_files.UnknownFile
        ]
        for cls in classes:
            name = cls.__name__.lower()
            parents = tuple(base.__name__.lower() for base in cls.__bases__ if base in classes)
            usage = cls.__dict__.get("_default_usedin")
            properties = {}
            if "_default_encrypt" in cls.__dict__:
                properties["encrypt"] = FileProperty(cls.__dict__["_default_encrypt"])
            if "_default_scope" in cls.__dict__:
                properties["scope"] = FileProperty(cls.__dict__["_default_scope"], affects_compilation=True)
            self.register(FileType(name, parents=parents, default_usage=usage, properties=properties))
            self._core_classes[name] = cls
        for suffix, cls in core_files.FileFactory._registered_extensions.items():
            self._extension_defaults.setdefault(suffix.lower(), set()).add(cls.__name__.lower())

    def register(self, file_type: FileType, *, extensions: Sequence[str] = ()) -> None:
        """Register a file type and optional default suffix claims.

        Args:
            file_type: Type to register.
            extensions: Filename suffixes this type claims by default. This syntax is provisional.
        """
        name = str.__str__(file_type.name)
        parents = tuple(str.__str__(parent) for parent in file_type.parents)
        if not name or name in self._types:
            raise ValueError(f"Duplicate or invalid file type: {name}")
        if any(parent not in self._types for parent in parents):
            raise ValueError(f"Unregistered parent of file type: {name}")
        self._types[name] = FileType(
            name,
            parents=parents,
            default_usage=file_type.default_usage,
            properties=file_type.properties,
        )
        for suffix in extensions:
            suffix = str.__str__(suffix).lower()
            if not suffix:
                raise ValueError("File type suffix must not be empty")
            self._extension_defaults.setdefault(suffix, set()).add(name)

    def _configure_extensions(self, mappings: Mapping[str, str]) -> None:
        overrides = {}
        for suffix, name in mappings.items():
            if not isinstance(suffix, str) or not suffix or not isinstance(name, str) or not name:
                raise ValueError("File type mappings require non-empty suffix and type strings")
            normalized = suffix.lower()
            if normalized in overrides:
                raise ValueError(f"Duplicate file type mapping for {suffix!r}")
            overrides[normalized] = name
        self._extension_overrides = overrides

    def _check_mapping_conflicts(self) -> None:
        for suffix, claims in sorted(self._extension_defaults.items()):
            if len(claims) > 1 and suffix not in self._extension_overrides:
                message = f"Conflicting file type mappings for {suffix!r}: {', '.join(sorted(claims))}"
                if self._diagnostics is None:
                    raise ValueError(message)
                self._diagnostics.emit("simplhdl.file_type_mapping_conflict", message=message)
                raise DiagnosticFailure

    def get(self, name: str) -> FileType:
        """Return an effective, detached type definition; first declared parent wins conflicts.

        This provisional conflict policy and the property declaration syntax are subject to review.
        """
        name = str.__str__(name)
        definition = self._types[name]
        properties: dict[str, FileProperty] = {}
        for parent in reversed(definition.parents):
            properties.update(self.get(parent).properties)
        properties.update(definition.properties)
        return FileType(name, parents=definition.parents, default_usage=self.default_usage(name), properties=properties)

    def default_usage(self, name: str | None) -> frozenset[str]:
        """Return the non-empty effective usage for a type or unknown."""
        if name is None:
            return frozenset(("simulation", "implementation"))
        definition = self._types[str.__str__(name)]
        if definition.default_usage is not None:
            return frozenset(definition.default_usage)
        if definition.parents:
            return self.default_usage(definition.parents[0])
        return self.default_usage(None)

    def defaults(self, name: str | None) -> dict[str, object]:
        """Return detached effective property defaults for a type or unknown."""
        return {} if name is None else {key: value.default for key, value in self.get(name).properties.items()}

    def _core_class(self, name: str):
        if name in self._core_classes:
            return self._core_classes[name]
        for parent in self._types[name].parents:
            result = self._core_class(parent)
            if result is not None:
                return result
        return None

    def detect(self, path: str | Path) -> str | None:
        """Find a registered type using the effective user-configured extension mapping.

        The longest matching suffix is used. Return None if no mapping identifies a registered type. A plugin may call
        this explicitly when extension-based detection suits its inputs, such as a user-supplied template. This does
        not automatically override or validate a generator's declared output type. The generator decides how to respond
        to the result, including when it is unknown.

        Args:
            path: Filename or path to classify.

        Returns:
            Registered type identifier, or None when unknown.
        """
        self._check_mapping_conflicts()
        filename = Path(path).name.lower()
        matches = [
            suffix
            for suffix in self._extension_defaults.keys() | self._extension_overrides.keys()
            if filename.endswith(suffix)
        ]
        if not matches:
            return None
        suffix = max(matches, key=len)
        name = self._extension_overrides.get(suffix)
        if name is None:
            name = next(iter(self._extension_defaults[suffix]))
        if name not in self._types:
            if self._diagnostics is not None:
                self._diagnostics.emit(
                    "simplhdl.unavailable_file_type",
                    message=f"File type mapping for {suffix!r} names unavailable type {name!r}",
                )
            return None
        return name

    def is_kind_of(self, file_type: str, parent: str) -> bool:
        """Check whether a registered type is the specified type or a specialization of it.

        Indirect specializations also match. Behavior for unregistered identifiers remains under review.

        Args:
            file_type: Registered type identifier to check.
            parent: Registered type identifier to match.

        Returns:
            Whether the type is the specified type or a specialization of it.
        """
        file_type, parent = str.__str__(file_type), str.__str__(parent)
        if file_type not in self._types or parent not in self._types:
            return False
        return file_type == parent or any(self.is_kind_of(item, parent) for item in self._types[file_type].parents)


class FlowInfo:
    """Description of the target flow provided to generators.

    Categories describe the purposes prepared for this run, such as simulation, implementation, or both. A flow that
    prepares a project for both purposes can report both even when only one is immediately executed. Tool identifiers
    distinguish tools when generated inputs genuinely depend on them. Tool identifiers are extensible by plugins rather
    than fixed in a core enum. A generator uses the flow description and its own knowledge of supported tools to decide
    whether and how to generate files and how to report unsupported tools. The core calls each enabled generator's run
    hook according to priority; sequential execution is the default, and generators at the same priority may run in
    parallel when configured. A generator with no work returns without making changes. The core does not skip generators
    based on declared input file types. A flow need not know about individual IP generators. The core cannot predict or
    resolve every vendor-specific dependency. If a generator
    does not identify an incompatibility, the downstream flow or tool may fail. The core provides each generator with
    its own default directory under the flow build directory and makes the shared flow directory available. Other
    generated files remain accessible through the Project Model; this is not a filesystem sandbox. All generators at
    one priority finish before the next priority begins, and the core serializes plugin mutations of the shared model.
    Other plugins' model reads do not observe a half-finished edit; separate reads may see different completed edits.
    Validation uses one stable model state. Category values and the exact generator hook signature remain under review.

    Attributes:
        categories: Purposes prepared for the current run.
        tools: Identifiers for the tools used by the flow.
        build_dir: Shared build directory for the target flow.
    """

    categories: Set[str]
    tools: Set[str]
    build_dir: Path

    def __init__(
        self,
        *,
        categories: Set[str],
        build_dir: Path,
        tools: Set[str] = frozenset(),
    ) -> None:
        """Describe a flow for this run.

        Args:
            categories: Purposes prepared for the run, such as simulation or implementation.
            build_dir: Shared build directory supplied by the core.
            tools: Identifiers for the tools used by the flow.
        """
        self.categories = frozenset(categories)
        self.tools = frozenset(tools)
        self.build_dir = build_dir


@dataclass(frozen=True)
class LibraryInfo:
    """Provisional immutable snapshot of an existing shared-model library.

    A declared path is resolved as in the existing model; a library without one
    uses its name as a relative path. This does not declare precompiled dependencies.
    """

    name: str
    path: Path
    external: bool


class Project:
    """The Project Model shared by parsers, generators, and flows.

    The core creates the project and passes it to plugins. Plugin roles are guidelines rather than enforced
    permissions; structural changes use public model operations. Plugin mutations, including changes to project
    attributes, must occur inside project.edit(); mutations outside an edit block are rejected. Read-only queries do
    not require an edit block. The core can select a parser automatically using
    recognition hooks in priority order. If no specification is supplied, each parser can discover one using its own
    rules. A successful recognition identifies the discovered specification, and the core passes that same result to
    the parser rather than requiring it to discover the specification again. A parser populates the core-created
    project directly and returns no root fileset. The core prepares and validates the model after parsing. By default,
    full validation runs after all generators, before the flow. The provisional CLI option
    --validate-after-each-generator enables full validation after every generator for debugging. Edits are prepared on
    outermost exit in both modes. Generators at the same priority
    may run in parallel. The core serializes plugin mutations of the shared model, prevents other plugins' reads from
    observing half-finished edits, and validates against one stable model state. The core provides a reusable check for
    a flow's final compile plan and returns structured diagnostics. Flows remain responsible for tool-specific checks.
    Passing a reference that is no longer active to an operation requiring an active reference is a plugin error: the
    operation raises an exception and the run fails even if the plugin catches it inside an edit block. The core prevents
    further model edits and safely stops or awaits other workers. Historical references remain usable where explicitly
    supported, such as provenance. Instances are created by the core.

    Each plugin must finish or join its own background work that accesses the Project Model before its hook returns.
    Plugins may use threads or processes; this responsibility does not require plugin-managed model locks. The core
    manages its own Generator workers and does not promise to discover arbitrary plugin-created work after a hook returns.

    Parsers interpret project specifications and populate the model. Generators normally add their own outputs and
    decide those outputs' types and properties, without changing existing files or their properties. A generator handles
    the IP staging workaround, which can relocate an existing active reference to a copy. Flows consume the model for
    tool-specific work; the core coordinates plugins and maintains the model's consistency.

    The project name is exposed as text; an incompatible legacy value is rejected rather than exposing a mutable alias.
    The part and top_levels attributes use the shared model's device part and default design top levels. Assignments
    require an edit. Part must be text or None, including when read from a legacy-populated model; string subclasses
    are interpreted by their underlying text and exposed as ordinary strings. Top levels accept a single text value or
    a sequence, but reject bytes, bytearray, and memoryview rather than interpreting their bytes as top-level values.
    Top levels are detached on assignment and read, so changes to a retrieved collection must be reassigned inside an
    edit. Top-level strings, including string subclasses, are exposed as ordinary strings. Other values use the same
    provisional safe detachment rules as settings; unsupported values are rejected rather than exposing a mutable
    alias. Their exact value representations remain provisional. Legacy access is coordinated, but does not require
    a v1 edit context.

    The settings mappings are live views of the shared model. Mapping updates and deletions require an edit, regardless
    of plugin role. Values are detached on assignment and on every read, including reads inside an edit. To change a
    mutable value, edit a detached copy and reassign it inside an edit; in-place changes to a retrieved value alone do
    not update the model. The same applies to values returned by mapping methods such as get and setdefault.
    Setting names are strings; string subclasses are interpreted by their underlying text and exposed as ordinary
    strings. Legacy names whose equality or hashing cannot be safely preserved are rejected rather than silently merged.

    Supported value types and exact operations remain provisional. For now, detached values can contain built-in
    None, bool, int, float, complex, str, bytes, bytearray, range, list, tuple, dict, set, frozenset, and standard
    pathlib path values, including nested and cyclic containers. Other types are rejected on v1 reads and writes because
    arbitrary copying cannot safely guarantee isolation. The temporary legacy adapter coordinates these settings,
    project name and part, design top levels, hooks, and public Design and Fileset operations with v1 edits. It copies
    mutable inputs and rejects values it cannot safely isolate. This is not a permanent compatibility guarantee. Other
    legacy-facing model attributes are not covered and must not be assumed safe for concurrent legacy mutation.

    Attributes:
        name: Project name.
        part: Target device part, if specified.
        top_levels: Design top levels.
        default_library: Default HDL library name, if specified.
        defines: Verilog-style preprocessor defines by name.
        parameters: Verilog and SystemVerilog parameters by name.
        generics: VHDL generics by name.
        plusargs: Simulation runtime plusargs by name.
    """

    name: str
    part: str | None
    top_levels: Sequence[str]
    default_library: str | None

    def __init__(self) -> None:
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def defines(self) -> MutableMapping[str, object]:
        """Managed Verilog-style preprocessor defines; changes require project.edit()."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def libraries(self) -> Sequence[LibraryInfo]:
        """Snapshot of default-design libraries, including legacy declarations.

        Returned records and membership are detached from subsequent model edits.
        The representation and its name remain provisional.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def default_library(self) -> str | None:
        """Name of the default design's HDL library, or None if none is set.

        Assign a nonempty library name inside an edit. A library that does not already exist is created with
        name-based path and non-external defaults. This accessor and its name remain provisional.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @default_library.setter
    def default_library(self, name: str) -> None:
        """Select the default design's HDL library inside an edit."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def hooks(self) -> Mapping[str, Sequence[str]]:
        """Return a detached snapshot of named project hook commands.

        Hook mutation uses set_hook or add_hook inside an edit. The long-term hook interface is provisional.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def set_hook(self, name: str, commands: Sequence[str]) -> None:
        """Replace the ordered commands for a named project hook inside an edit."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def add_hook(self, name: str, command: str) -> None:
        """Append a command to a named project hook inside an edit."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def parameters(self) -> MutableMapping[str, object]:
        """Managed Verilog and SystemVerilog parameters; changes require project.edit()."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def generics(self) -> MutableMapping[str, object]:
        """Managed VHDL generics; changes require project.edit()."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    @property
    def plusargs(self) -> MutableMapping[str, object]:
        """Managed simulation runtime plusargs; changes require project.edit()."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def set_library(
        self, name: str, *, path: str | Path | None | object = UNSET, external: bool | object = UNSET
    ) -> None:
        """Add or update library metadata inside an edit, regardless of plugin role.

        Omitted fields keep their current values; new libraries default to an implicit name-based path and non-external
        status. An explicit None path restores the name-based path. The path is interpreted as in the shared model,
        which resolves a declared path when read. Equivalent current default-design library uses are updated together;
        conflicting current same-name metadata is rejected before modification. Library identity and metadata on
        historical references remain provisional. This operation does not declare precompiled dependencies or affect
        compile-plan validation.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def add_target(self, name: str, *, flow: str, args: Sequence[str] = (), cwd: str | Path) -> None:
        """Declare a named Flow invocation inside an edit.

        ``args`` contains Flow-subcommand tokens, parsed like command-line arguments when explicitly selected with
        ``simpl run -t NAME``. Tokens count as explicit invocation arguments, not parser defaults. ``cwd`` must be
        absolute and is the working directory during Flow description, generation, and execution. The invocation
        inherits the outer command's global options. Additional Flow tokens following ``run -t NAME --`` are parsed
        after the Target tokens, so ordinary argparse action behavior applies (for example, later store options win).
        The representation and default-Target policy are provisional. When legacy implicit selection would choose a
        v1 Target, the runner currently requires explicit selection instead, before running any Generator or Flow.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def target_names(self) -> Sequence[str]:
        """Return the declared Target names in declaration order."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def edit(self) -> AbstractContextManager[EditSession]:
        """Group model edits under exclusive access.

        Plugins must use this context for model mutations; the core rejects plugin mutations outside an edit block.
        Read-only queries do not require one. This is a model-safety rule, not a restriction on plugin roles.

        The core prepares the model when the outermost block exits. Full model validation runs after parsing and, by
        default, after all generators. An optional debugging mode validates after each generator, including no-op
        generators. A generator may use multiple outermost edit blocks. Validation uses one stable model state, waiting
        for an active edit or using a consistent snapshot as needed. Nested edit blocks share the outer edit and prepare
        only when it exits. Provisionally, the outer edit session's result describes preparation only, not full model
        validation. Full validation diagnostics are reported through the run context at the lifecycle boundary.

        Other plugins' model reads do not observe a half-finished edit. The core can block reads or provide consistent
        snapshots; plugins do not manage read locks themselves. Separate reads may see different completed edits.
        The editing plugin can query its own changes inside the block. Queries that require a valid dependency order
        may fail if the graph is temporarily invalid.

        An exception escaping any edit block, including a nested block, fails the run even if a plugin catches it later.
        The core prevents further model edits, safely stops or awaits other workers, and retains the traceback. The
        failed run's model is discarded; rollback is not required, and files already written are not automatically
        rolled back. If preparation or full validation reports an effective error or fatal diagnostic, the core similarly
        stops accepting further edits and abandons the run, safely stopping or awaiting parallel workers. Diagnostics
        demoted to warnings follow the configured continuation rules.

        Returns:
            A context manager yielding an edit session for grouped, exclusive model edits.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def filesets(self) -> Sequence[Fileset]:
        """Return each project Fileset once, in hierarchy order, including empty Filesets."""
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def ordering(self, files: Sequence[FileReference]) -> Sequence[tuple[FileReference, FileReference]]:
        """Return selected (dependent, predecessor) ordering pairs, accounting for equivalent declarations.

        This exploratory projection omits unselected references; it does not replace final compile-plan validation.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def add_fileset(
        self,
        name: str,
        *,
        library: str | None = None,
        source_location: SourceLocation | None = None,
    ) -> Fileset:
        """Add a fileset to the project.

        A new fileset is not merged with another solely because their names match. Plugin mutations must occur inside
        the project's edit context.

        Args:
            name: Fileset name.
            library: Default HDL library for files in the fileset, if specified.
            source_location: Location of the fileset declaration, if available.

        Returns:
            The fileset created for the project.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def get_or_create_fileset(
        self,
        *,
        source_id: Hashable,
        name: str,
        library: str | None = None,
        source_location: SourceLocation | None = None,
    ) -> tuple[Fileset, bool]:
        """Find or create a fileset using a parser-supplied source identifier.

        The identifier is scoped to the project and may include context such as a specification path and library.
        When a compatible fileset already exists, return it without populating it again. Reusing an identifier for
        incompatible configurations is an error, and the diagnostic identifies both declarations. Provisionally,
        explicit default libraries must match; display names do not affect compatibility. The detailed compatibility
        rules are still under review.

        A parser must link the returned fileset to each parent, whether newly created or reused. It should populate the
        fileset only when created is True. Use add_fileset for a new fileset that has no source identifier. Plugin
        mutations must occur inside the project's edit context.

        Args:
            source_id: Hashable parser-supplied identifier for the source and its relevant context.
            name: Display name for the fileset.
            library: Default HDL library for files in the fileset, if specified.
            source_location: Location of the fileset declaration, if available.

        Returns:
            A pair containing the fileset and True if it was created, or False if an existing fileset was reused.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def validate_compile_plan(self, files: Sequence[FileReference]) -> ValidationResult:
        """Check shared ordering rules for a flow's final file selection.

        A missing after predecessor that is unavailable to the flow is reported before execution; exploratory file
        queries may omit predecessors without failing. The flow remains responsible for tool-specific checks. How
        precompiled dependencies are represented is still under review.

        Normal validation outcomes are returned as structured diagnostics rather than raised as exceptions. The
        result indicates whether execution can continue after applying diagnostic configuration. Exceptions are
        reserved for misuse or unexpected failures. Validation collects other problems it can safely detect before
        returning and stops checking immediately when continuing would be unsafe or impossible.

        Args:
            files: Final file references selected by the flow for compilation.

        Returns:
            Diagnostics and whether the flow can continue.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def files(
        self,
        *,
        view: str = "active",
        usage: str | Collection[str] | None = None,
        file_type: str | None = None,
        library: str | None = None,
        generated: bool | None = None,
        order: str = "compile",
    ) -> Sequence[FileReference]:
        """Select file references from the project.

        Separate duplicate declarations with equivalent properties normally result in one active use. References
        with different meaningful properties can remain distinct. The exact equivalence rules are still under review.

        The current provisional implementation compares resolved path where possible, effective type, library,
        generated status, and properties marked as affecting compilation. Descriptive properties do not distinguish
        uses. An unavailable declared type remains distinct from other unavailable or unspecified types. For each
        usage, the current implementation selects a representative for equivalent declarations,
        preferring one applicable to more usages and breaking ties by declaration order. Queries for multiple usages
        return the ordered union of those individually selected live references. A shared compilation plan retains
        declaration constraints and is validated independently of the selected usages. The selected representative
        supplies the path and descriptive properties, while declaration contexts are retained in the model.
        These comparison and representative-selection rules are not a released compatibility contract.

        When a usage is selected, two declarations that differ only in applicability but have identical effective
        compilation properties are normally used once. Both declarations remain inspectable. References to the same
        path and library with conflicting effective compilation properties remain distinct; the flow decides whether
        its tool can handle them.

        Validation reports duplicate and conflicting declarations with overlapping usages, even when they do not apply
        to the selected flow. Declarations with disjoint usages do not produce a duplicate warning solely because
        they name the same file. File queries do not repeat those warnings. Contradictory declared orders that cannot
        be satisfied after de-duplication are validation errors unless an explicit user override resolves them; an
        override produces a warning.

        For duplicate comparison, symbolic links are resolved when possible without rewriting the supplied path used
        for diagnostics or tool invocation. Missing generated files must not be required to exist for this comparison.
        A query can select multiple usages as an ordered union: a reference applicable to more than one selected usage
        appears once, while distinct references remain distinct. A file-type filter includes the requested type and
        its specializations, including indirect specializations. For example, an HDL type can include Verilog,
        SystemVerilog, and VHDL references.

        The result's membership is a snapshot of the selection at query time. Its active references remain live, so a
        reference can reflect later completed edits, such as relocation. Query again to see changes to the selection,
        including added or removed files or references that no longer match the filters. A source-view reference retains
        its declared path and properties; while it reports active, it can also identify that active use for model edits.

        Args:
            view: Select the active files or the originally declared inputs.
            usage: Select one or more usages, such as simulation or implementation, if specified.
            file_type: Select a registered type and its specializations, if specified.
            library: Select an HDL library, if specified.
            generated: Select generated or non-generated files, if specified.
            order: Requested traversal order; compile order respects the user's sequential file order.

        Returns:
            The selected file references. Complete ordering semantics are still under review.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def update_file(
        self,
        reference: FileReference,
        *,
        properties: Mapping[str, object] | None = None,
        **fields: object,
    ) -> None:
        """Update supplied ordinary properties of an active file reference.

        Omitted fields and type-defined property keys remain unchanged. Supply type-defined values through properties;
        their effective values are readable through FileReference.properties. For example, a plugin may supply library
        or usage as fields. Setting library to
        None removes the file's override so it uses the fileset default; omitting library leaves it unchanged. A supplied
        usage collection replaces the existing usages rather than being merged. File references must have a non-empty
        usage. Supported property names, value types, and other clearing semantics remain under review. Path relocation
        and ordering changes use separate operations.
        Plugin mutations must occur inside the project's edit context. Passing an inactive reference is a plugin error
        and fails the run, even if the exception is caught inside the edit block.

        Args:
            reference: Active file reference to update.
            properties: Type-defined property values to update; omitted keys remain unchanged.
            **fields: Ordinary fields to update; omitted fields remain unchanged.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def relocate_file(self, reference: FileReference, *, path: str | Path) -> None:
        """Change the active path of a file reference.

        This operation changes the Project Model only; it does not copy, move, or delete files on disk. A generator
        staging an IP file first copies it to its output directory, then relocates the active reference to that copy.
        This operation changes the path only; existing properties and ordering relationships are retained. The generator
        can choose to change them using separate model-edit operations in the same edit block. Those operations remain
        under review. The originally declared path remains inspectable in the source view. Later generators and flows see
        the new path in default active-file queries. A previously obtained active reference shows the new path after the
        edit completes; a path value read before relocation remains unchanged. Only the specified reference is relocated;
        other distinct references to the same physical path are unchanged. A dependent generator must run at a lower
        priority; equal-priority peers
        cannot depend on seeing each other's changes. Plugin mutations must occur inside the project's edit context.

        Passing a reference that is no longer active, for example because of a legacy operation, is a plugin
        error: the operation raises an exception and the run fails even if the plugin catches it inside the edit block.
        A reference remains active when it is relocated.

        Relocation is distinct from adding a generated output alongside an input. Detailed
        model-collision and validation behavior remains under review. The generator is responsible for any format-specific
        staging or path adjustments needed for related files. If it cannot stage safely without risking changes to
        source files, it reports an error rather than proceeding; the core does not interpret vendor formats. If
        different inputs would collide at the same staging path, the generator reports an error rather than overwriting
        one with the other. On a later run, the generator can reuse its own staged path for the same input and refreshes
        the copy when it differs from the source. If an existing staging path cannot be identified as belonging to the
        same input, the generator reports an error instead of overwriting it. When a copy is refreshed, the vendor-specific
        generator or flow decides how to handle existing tool-generated outputs; the core does not automatically delete
        them.

        Args:
            reference: Active file reference to relocate.
            path: New active physical path for the reference.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def add_generated_file(
        self,
        path: str | Path,
        *,
        inputs: Sequence[FileReference] | None = None,
        inputs_complete: bool = False,
        fileset: Fileset,
        file_type: str | None,
        after: Sequence[FileReference] = (),
        insert_after: FileReference | None = None,
        insert_before: FileReference | None = None,
        source_location: SourceLocation | None = None,
        library: str | None = None,
        usage: Sequence[str] | str | None = None,
        properties: Mapping[str, object] | None = None,
        order: float | None = None,
    ) -> FileReference:
        """Record a generated file and its input references.

        Any plugin may use this operation; generated describes the file, not the role of the caller.
        A generated output is added alongside its inputs, which remain active for other Generators and Flows. A
        generator whose output must be seen by another must run at a higher priority; equal-priority peers cannot
        depend on seeing each other's changes. Use relocate_file instead when staging the same file at another path.
        The caller supplies the output's registered file type or explicitly uses None for an unknown type. User extension
        mappings do not automatically override or validate that declaration. A plugin may explicitly consult the mapping
        when appropriate, as Jinja2 can for user-supplied templates. Declaring an unregistered type identifier is a
        plugin error; the core does not automatically fall back to an extension mapping.
        For a transformed output, the generator decides its usage, library, and ordering relationships, including
        whether to use those of an input. How the generator specifies these choices remains under review.
        Multiple inputs can contribute to one output, and one input can contribute to multiple outputs. The after
        argument specifies compile-order constraints separately from provenance: each listed file must be compiled
        first, but need not be immediately adjacent. The provisional insert_after and insert_before arguments place an
        output after or before an active reference in the same Fileset's declared sequence, without adding a final-plan
        requirement on the input. For insert_after, the output inherits the anchor's numeric order unless an order is
        specified. These placement arguments cannot be combined with each other. Provenance supports
        inspection by clients such as MCP; it does
        not by itself provide line-level source mapping or define rebuild rules. A generator may include source-line
        directives where supported. The generator decides what input information it can report; the core does not
        discover every format-specific dependency or independently verify completeness. Inputs set to None mean
        unknown provenance; a supplied input list is partial by default and can be marked complete. The draft input
        list accepts model file references, including source-view and inactive historical references. A source-view input
        retains its declared path; an active-view input reflects its own path. Representation of other contributing files
        and detailed operations for choosing output properties and ordering relationships remain under review. Recording
        provenance does not automatically consume or replace an input: it remains available to other generators and may
        remain a source for the flow,
        including when that input was itself generated. A generator may produce final artifacts without registering them
        in the Project Model. Plugin mutations must occur inside the project's edit context.

        If an after predecessor is absent from the final compile plan and unavailable to the flow, the flow reports
        an error before execution rather than silently ignoring the constraint or automatically adding the file.
        Exploratory file queries may omit predecessors without failing. How precompiled dependencies are represented
        is still under review.

        Args:
            path: Physical path of the generated file or directory.
            inputs: Known contributing file references, or None when provenance is unknown.
            inputs_complete: Whether the supplied input list is complete; defaults to False.
            fileset: Fileset receiving the output.
            file_type: Caller-declared registered output type, or None to explicitly mark it unknown.
            after: File references that must be compiled before this output.
            insert_after: Active reference in the destination Fileset after which to insert the output, if any.
            insert_before: Place the output immediately before this reference in the same Fileset's declared order.
                This placement does not add a final-plan predecessor requirement. Provisional.
            source_location: Location of the output declaration, if available.
            library: Optional library override; None uses the Fileset default.
            usage: Output usages; None selects the type default.
            properties: Type-defined property overrides for the output.
            order: Optional numeric compile-order override.

        Returns:
            A reference to the generated file.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")


class Parser:
    """Draft interface for a project-specification parser plugin.

    The core probes parsers in priority order. It probes all parsers at the highest matching priority and reports an
    ambiguity if more than one matches at that priority, rather than choosing by registration order. A successful
    recognition returns the absolute specification path, which the core passes to the same parser's parse hook. If no
    parser at a higher priority matches, lower-priority parsers are probed. Priority expresses preference, not a
    requirement to use the first parser. If no path was explicitly requested, each parser can discover a specification
    using its own rules. The core assigns equal default priority to third-party parsers above an equal lower priority
    for bundled parsers, including the built-in SimplHDL parser. Plugins do not declare their own default priority;
    users can change priorities in core configuration using an ordered list of parser names. Listed parsers are probed
    in that order before unlisted parsers, which retain their core-assigned default groups. A listed parser that is not
    installed produces a warning by default; selection continues with the remaining parsers. Parser-specific CLI
    options are not supported in API v1.

    A parser may optionally define a classmethod or staticmethod register_mcp hook receiving the MCP server, its
    startup configuration section, and a server-scoped diagnostic reporter. This server-startup hook does not receive a
    per-run context. Diagnostic definitions are supplied through the scope-neutral register_diagnostics(registry) hook.
    An unhandled exception in the MCP hook fails server startup by default, with the traceback retained.

    API versions share the simplhdl.plugins entry-point group. A plugin selects its API version through its imports and
    declares compatible SimplHDL package versions in its packaging metadata; no separate API-version field is required.
    This class is provisional. Priority configuration syntax and error handling are still under review.
    """

    def recognize(
        self,
        context: RunContext,
        config: Mapping[str, object],
        requested: Path | None,
    ) -> Path | None:
        """Recognize or discover a specification for this parser.

        If requested is None, the parser can discover a specification using its own rules. The core passes a
        successful result unchanged to parse, so the parser need not repeat discovery. None means this parser has no
        match; unexpected failures must be reported rather than silently treated as a mismatch. Recognition should
        be read-only and lightweight by convention, avoiding generated files and builds; this is not enforced as a
        sandbox. If discovery finds multiple equally valid specifications, report an ambiguity error rather than
        selecting one arbitrarily. A parser may use a documented rule that unambiguously prefers a candidate.

        Args:
            context: Run-scoped context provided by the core.
            config: This plugin's TOML section, or an empty mapping when absent.
            requested: Explicit specification path, or None when no path was supplied.

        Returns:
            The absolute path of a recognized specification, or None when this parser has no match.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def parse(
        self,
        context: RunContext,
        config: Mapping[str, object],
        project: Project,
        spec_path: Path,
    ) -> None:
        """Populate the core-created project from the recognized specification.

        The parser updates the project through its public model operations and returns no root fileset. The core
        prepares and validates the model after parsing. Supporting targets is optional and depends on the parser's
        project format; a project without targets can still invoke flows directly. Parsers can add named
        invocations using project.add_target inside an edit.

        Args:
            context: Run-scoped context provided by the core.
            config: This plugin's TOML section, or an empty mapping when absent.
            project: Project created by the core to populate.
            spec_path: Absolute path returned by this parser's recognize hook.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")


class Generator:
    """Draft interface for a project generator plugin.

    The core calls each enabled generator according to priority; sequential execution is the default, and generators at
    the same priority may run in parallel when configured. A generator inspects the current model and target flow, then
    decides whether it has work; no separate applicability
    hook or input-type declaration is required. Equal-priority generators must not rely on seeing each other's outputs
    during a run; dependent generators need an earlier priority or a user-configured order. All generators at one
    priority finish before the next priority begins. The core serializes plugin mutations of the shared model;
    other plugins' model reads do not observe half-finished edits, but separate reads may see different completed edits.
    A generator may use multiple outermost edit blocks; nested blocks in the same plugin execution count as the same
    edit, and a generator with no edits may omit them. Generator-specific CLI options are not supported in API v1.
    A generator must finish or join its own background work accessing the Project Model before its hook returns; the
    core manages its own Generator workers.

    During provisional legacy-Flow inspection, a Generator may offer a side-effect-free static or class method
    ``inspection_applies(flow_info)``. False declares no possible inputs for that Flow; True declares that the static
    ``supported_file_types`` or registered ``inspection_input_type``, together with Flow purposes and usage restrictions,
    cover all possible inputs. The registered hint can be one type name or a tuple of names, including specializations.
    A type-only or unusable hint falls back to a conservative, incomplete inspection selection. Hints are never consulted
    to decide whether to construct or run a Generator.

    A generator author declares a numeric priority without naming other generators; higher values run earlier, and the
    default is 50. Users can configure priorities and choose sequential or parallel execution; sequential execution is
    the default. In parallel mode, users can set a maximum number of concurrent generators within a priority group;
    this does not limit processes started by an individual tool. Without a configured limit, the detected available CPU
    count is the upper bound, with at least one worker. An explicit limit must be a positive integer; zero and negative
    values are invalid rather than special meanings. In sequential mode, equal-priority generators are ordered
    deterministically by registered name; this order does not establish a dependency. Core configuration can map
    generator names to priority overrides; unlisted generators keep their declared defaults. API versions share
    the simplhdl.plugins entry-point group. A plugin selects its API version through its imports and declares compatible
    SimplHDL package versions in its packaging metadata; no separate API-version field is required. Error handling is
    still under review.

    Generators produce new files in their dedicated output directories and do not modify original source files. A
    generator may produce a final artifact without registering it in the Project Model; its inputs do not have to be
    replaced. How the generator communicates such an output is its decision; a message is one option, and no separate
    core artifact registry is required. MCP extensions are optional and plugin-defined; the standard installation
    includes the MCP SDK without requiring the core to import it. A generator may optionally define a classmethod or
    staticmethod register_mcp server-startup hook receiving the server, the plugin's startup TOML section, and a
    server-scoped diagnostic reporter. A request using another project or configuration uses its own run-specific
    configuration. An unhandled exception in the hook fails
    MCP server startup by default, with the traceback retained. Diagnostic definitions are supplied through the
    scope-neutral register_diagnostics(registry) hook. Existing extension mechanisms can be reused where practical;
    their integration with API v1 remains under review. The output directories are a contract, not a filesystem sandbox.

    An unhandled exception escaping a plugin hook is a fatal event: the run stops and the traceback is retained. Already
    admitted core workers are awaited, further mutations are rejected, and partial changes are not rolled back. The
    per-generator debugging validation mode serializes generators even when parallel execution is requested.

    This class is provisional.

    Attributes:
        priority: Default numeric priority; higher values run earlier, with 50 as the base default.
    """

    priority: int = 50

    def run(
        self,
        context: RunContext,
        config: Mapping[str, object],
        project: Project,
        flow: FlowInfo,
        generator_dir: Path,
    ) -> None:
        """Inspect the project and generate files when needed.

        A generator with no work returns without making changes. The core provides a generator-specific directory and
        a shared flow build directory through flow.build_dir. These directories are not a filesystem sandbox. The core
        prepares the model for later priorities and validates according to the selected validation mode.

        Args:
            context: Run-scoped context provided by the core.
            config: This plugin's TOML section, or an empty mapping when absent.
            project: Shared model; reads observe completed edits, not partial edits.
            flow: Description of the target flow.
            generator_dir: Generator-specific default output directory.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")


class Flow:
    """Draft interface for a flow plugin.

    The core creates the flow's CLI subcommand from its registered name and supplies its argparse parser to the
    optional add_arguments hook. The flow describes its categories and tools, optionally preflights an actual execution
    before any Generator is constructed, then carries out its workflow after generation. The same flow instance receives
    describe, preflight, and run. Inspection uses describe but does not execute preflight, even when generation is
    requested. Like other plugins, a flow may query or edit the Project Model; edits use project.edit(). Parsed arguments
    are available through context.cli.args; context.cli.explicit() distinguishes user-supplied values from argument-parser
    defaults when resolving settings.

    For provisional inspection, a Flow may offer a side-effect-free static or class method
    ``inspection_files(context, config, project, info)`` returning all active references the Flow may consume. The
    core invokes it after any requested generation, passes only the public run context, configuration, model, and Flow
    description, and unions the result with Generator input hints. Missing or unusable selectors produce a conservative,
    incomplete view. Inspection selectors never determine whether Generators execute.

    API v1 uses add_arguments(parser), whereas the current API uses parse_args(subparsers) to create the subcommand.
    A flow may optionally define a classmethod or staticmethod ``register_mcp(server, config, diagnostics)`` at server
    startup, with its own plugin configuration section and a server-scoped diagnostic reporter. Definitions come from
    the scope-neutral ``register_diagnostics(registry)`` hook. MCP extensions are optional, and unexpected hook
    exceptions fail server startup with the cause retained. Existing extension integration remains provisional.
    Registration options such as subcommand aliases and the exact hook signatures remain under review. This class is
    provisional. Subclasses implement the required describe and run hooks.
    """

    @classmethod
    def add_arguments(cls, parser: ArgumentParser) -> None:
        """Optionally declare flow-specific arguments on the parser created by the core.

        The base hook adds no arguments. Use standard argparse operations; the core owns creation of
        the subcommand and its registered name.

        Args:
            parser: Argument parser for this flow's subcommand.
        """
        pass

    def describe(
        self,
        context: RunContext,
        config: Mapping[str, object],
        project: Project,
        build_dir: Path,
    ) -> FlowInfo:
        """Describe the flow for generators before they run.

        Report the purposes prepared for this run and the tools used. Use the build directory supplied by the core in
        the returned FlowInfo. The same description is supplied to generators and to this flow's run hook.

        Args:
            context: Run-scoped context provided by the core.
            config: This plugin's TOML section, or an empty mapping when absent.
            project: Current project model.
            build_dir: Shared build directory for this flow, supplied by the core.

        Returns:
            The description of the flow for this run.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

    def preflight(
        self,
        context: RunContext,
        config: Mapping[str, object],
        project: Project,
        info: FlowInfo,
    ) -> None:
        """Optionally check a Flow execution before the core constructs any Generator.

        This hook is provisional. The core calls it after describe and before generation for an actual Flow invocation.
        It does not call this hook for inspection, including inspection that requests generation. A failure prevents
        Generator and Flow execution. This is a plugin-defined check, not a filesystem sandbox or a concurrency
        guarantee. Model edits, if needed, follow the normal project.edit() rules; plugin-managed workers must finish
        before the hook returns.

        Args:
            context: Run-scoped context provided by the core.
            config: This plugin's TOML section, or an empty mapping when absent.
            project: Current project model.
            info: The flow description supplied to generators.
        """
        pass

    def run(
        self,
        context: RunContext,
        config: Mapping[str, object],
        project: Project,
        info: FlowInfo,
    ) -> None:
        """Carry out the flow's workflow after generators have run.

        Args:
            context: Run-scoped context provided by the core.
            config: This plugin's TOML section, or an empty mapping when absent.
            project: Current project model.
            info: The flow description supplied to generators.
        """
        raise NotImplementedError("Draft plugin API v1 is not implemented")

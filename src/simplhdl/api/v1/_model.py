"""Temporary v1 view of the existing Project Model, limited to the lifecycle slice.

Unsupported operations fail explicitly; this is not a second model or a legacy API guarantee.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from . import DiagnosticLocation, EditSession, FileReference, Fileset, Project, ValidationResult
from ...project.files import File, FileFactory, UnknownFile
from ...project.fileset import Fileset as CoreFileset
from ...project.project import ProjectCycleError, ProjectError


class _EditSession(EditSession):
    def __init__(self):
        self._result = None

    @property
    def result(self):
        return self._result


class _Reference(FileReference):
    def __init__(self, project, file):
        self._project = project
        self._file = file

    @property
    def path(self):
        return self._file.path

    @property
    def generated(self):
        return self._file.generated

    @property
    def fileset(self):
        return _Fileset(self._project, self._file.parent)

    @property
    def file_type(self):
        if not isinstance(self._file, UnknownFile):
            raise NotImplementedError("v1 file type translation is not implemented")
        return None


class _Fileset(Fileset):
    def __init__(self, project, fileset):
        self._project = project
        self._fileset = fileset
        self.name = fileset.name

    def depends_on(self, other, *, source_location=None):
        self._project._require_edit()
        if source_location is not None:
            raise NotImplementedError("v1 fileset dependency locations are not implemented")
        if not isinstance(other, _Fileset) or other._project is not self._project:
            raise ProjectError("Fileset does not belong to this project")
        self._fileset.add_fileset(other._fileset)

    def add_file(self, path, *, library=None, file_type=None, usage=None, source_location=None):
        self._project._require_edit()
        if any(value is not None for value in (library, file_type, usage, source_location)):
            raise NotImplementedError("v1 file properties are not implemented")
        path = self._project._new_path(path)
        file = FileFactory.create(path)
        self._fileset.add_file(file)
        return _Reference(self._project, file)


class ProjectView(Project):
    """Adapt v1 operations to the core-created model used by legacy plugins."""

    def __init__(self, core, context):
        self._core = core
        self._context = context
        self._editing = False
        self._failed = False
        self.validated_edits = 0

    @property
    def name(self):
        return self._core.name

    def _require_edit(self):
        if self._failed or not self._editing:
            raise ProjectError("v1 model mutations require a healthy project edit")

    def _new_path(self, path):
        path = Path(path)
        if not path.is_absolute():
            raise ProjectError("v1 file paths must be absolute")
        if path.resolve() in File._cache:
            raise ProjectError(f"Cannot faithfully represent another file reference to '{path}' yet")
        return path

    @contextmanager
    def edit(self):
        if self._failed or self._editing:
            raise ProjectError("Nested or failed v1 project edits are not supported yet")
        self._editing = True
        try:
            session = _EditSession()
            yield session
            session._result = self.validate()
            self.validated_edits += 1
            if not session.result.can_continue:
                self._failed = True
        except BaseException:
            self._failed = True
            raise
        finally:
            self._editing = False

    def validate(self):
        start = len(self._context.diagnostics.diagnostics)
        try:
            # Detect cycles before preparation performs a topological traversal.
            self._core.validate()
            self._core.elaborate()
            self._core.validate()
        except ProjectError as exc:
            locations = []
            if isinstance(exc, ProjectCycleError):
                for obj in exc.objects:
                    if isinstance(obj, CoreFileset):
                        locations.append(DiagnosticLocation(model_object=_Fileset(self, obj)))
                    elif isinstance(obj, File):
                        locations.append(DiagnosticLocation(model_object=_Reference(self, obj)))
            self._context.diagnostics.emit("simplhdl.model_validation", message=str(exc), locations=locations)
        return ValidationResult(self._context.diagnostics.diagnostics[start:])

    def check_healthy(self):
        if self._failed:
            self._context.check_diagnostics()
            raise ProjectError("A v1 project edit failed; the run cannot continue")

    def add_fileset(self, name, *, library=None, source_location=None):
        self._require_edit()
        if library is not None or source_location is not None:
            raise NotImplementedError("v1 fileset properties are not implemented")
        if name in CoreFileset._cache:
            raise ProjectError(f"Cannot faithfully represent another fileset named '{name}' yet")
        fileset = CoreFileset(name)
        self._core.defaultDesign.add_fileset(fileset)
        return _Fileset(self, fileset)

    def files(self, *, view="active", usage=None, file_type=None, library=None, generated=None, order="compile"):
        if view != "active" or usage is not None or file_type is not None or library is not None or order != "compile":
            raise NotImplementedError("This v1 file query is not implemented")
        return [
            _Reference(self, file)
            for file in self._core.defaultDesign.files()
            if generated is None or file.generated == generated
        ]

    def add_generated_file(
        self,
        path,
        *,
        inputs=None,
        inputs_complete=False,
        fileset,
        file_type,
        replaces=None,
        after=(),
        source_location=None,
    ):
        self._require_edit()
        if (
            file_type is not None
            or inputs is not None
            or inputs_complete
            or replaces is not None
            or after
            or source_location
        ):
            raise NotImplementedError(
                "v1 generated file types, provenance, replacement and ordering are not implemented"
            )
        if not isinstance(fileset, _Fileset) or fileset._project is not self:
            raise ProjectError("Fileset does not belong to this project")
        file = UnknownFile(self._new_path(path), generated=True)
        fileset._fileset.add_file(file)
        return _Reference(self, file)

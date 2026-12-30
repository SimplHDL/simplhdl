from __future__ import annotations

import logging
import os
import shutil
import json
import tempfile
import zipfile
from argparse import Namespace
from pathlib import Path

from simplhdl import Project
from simplhdl.api.v1 import Flow, FlowInfo
from simplhdl.plugin import FlowTools, ImplementationFlow
from simplhdl.plugin import FlowError
from simplhdl.project.files import (
    ConstraintFile,
    File,
    HdlSearchPath,
    QuartusIpFile,
    QuartusQipFile,
    QuartusQsfFile,
    QuartusQsysFile,
    SystemVerilogFile,
    UsedIn,
    VerilogFile,
    VerilogIncludeFile,
    VhdlFile,
)
from simplhdl_encrypt.encrypt.encryptflow import encrypt

from ..quartusflow import LegacyQuartusFlow as QuartusFlow
from ..quartusflow import (
    _check_export_log_guard,
    _invoke_quartus,
    _note_export_record,
    auxiliary_flow_log,
    prepare_quartus_project,
)
from ..resources.templates import quartus as templates
from ..staging import owned_input_and_tool_paths
from .ownership import verified_export_log

logger = logging.getLogger(__name__)


class LegacyQuartusExportFlow(ImplementationFlow):
    @classmethod
    def parse_args(self, subparsers) -> None:
        parser = subparsers.add_parser("quartus-export", help="Export Quartus project")
        parser.add_argument("--encrypt", action="store_true", help="Encrypt HDL source files")
        parser.add_argument(
            "-o",
            "--output",
            action="store",
            metavar="FILE",
            dest="archivefile",
            type=Path,
            help="Output zip file",
        )
        parser.add_argument(
            "-s",
            "--structure",
            action="store",
            choices=["flat", "hierarchy"],
            default="hierarchy",
            help="Output zip file",
        )

    def __init__(self, name, args: Namespace, project: Project, builddir: Path):
        super().__init__(name, args, project, builddir)
        self.vendors = ["mentor", "synopsys"]
        self.templates = templates
        self.tools.add(FlowTools.QUARTUS)
        self.rootdir = self.directory_root()

    def _attach_v1_project_view(self, project_view):
        self._quartus_project_view = project_view

    def directory_root(self):
        files = []
        for file in [f for f in self.project.defaultDesign.files(usedin=UsedIn.IMPLEMENTATION)]:
            resolved = file.path.resolve()
            if isinstance(file, QuartusQsfFile):
                continue
            elif isinstance(file, (ConstraintFile, QuartusQipFile)):
                pass
            elif isinstance(file, (HdlSearchPath, QuartusIpFile, QuartusQsysFile)):
                continue
            # Ignore files generated inside builddir when determining source root
            if not resolved.is_relative_to(self.builddir.resolve()):
                files.append(resolved)
        return Path(os.path.commonpath(files))

    def copy_files(self):
        seen = {}
        files = [f for f in self.project.defaultDesign.files(usedin=UsedIn.IMPLEMENTATION)]
        for file in files:
            fileid = str(file.path.resolve())
            resolved_path = file.path.resolve()

            # Determine destination based on structure or relative path existence
            if self.args.structure == "flat":
                dest = self.builddir.joinpath("src", file.path.name)
            elif resolved_path.is_relative_to(self.rootdir):
                dest = self.builddir.joinpath("src", resolved_path.relative_to(self.rootdir))
            else:
                # Fallback for builddir/generated files outside rootdir
                dest = self.builddir.joinpath("src", file.path.name)

            if fileid in seen:
                file._path = seen.get(fileid)._path
                continue
            elif isinstance(file, QuartusQsfFile):
                continue
            elif isinstance(file, (ConstraintFile, QuartusQipFile)):
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(file.path, dest)
            elif isinstance(file, (HdlSearchPath, QuartusIpFile, QuartusQsysFile)):
                dest = file.path
            elif isinstance(file, (VerilogFile, VerilogIncludeFile, SystemVerilogFile, VhdlFile)):
                dest.parent.mkdir(parents=True, exist_ok=True)
                if self.args.encrypt and file.encrypt:
                    encrypt(
                        file.path,
                        dest,
                        language=get_language(file),
                        vendors=self.vendors,
                    )
                else:
                    shutil.copyfile(file.path, dest)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(file.path, dest)
            # Convert to relative path
            file._path = dest
            seen[fileid] = file

    def create_project(self) -> None:
        args = Namespace(step="project", archive=False, gui=False)
        quartus = QuartusFlow("quartus", args, self.project, self.builddir)
        try:
            if hasattr(self, "_quartus_project_view"):
                quartus._attach_v1_project_view(self._quartus_project_view)
            quartus.run()
        finally:
            quartus._close_log()
        try:
            shutil.rmtree(self.builddir.joinpath("dni"))
            shutil.rmtree(self.builddir.joinpath("qdb"))
            os.remove(self.builddir.joinpath("project.tcl"))
        except FileNotFoundError:
            pass

    def archive_project(self) -> None:
        if self.args.archivefile:
            tmp = self.builddir.parent.joinpath(self.args.archivefile.name)
            output = self.args.archivefile
        else:
            tmp = self.builddir.parent.joinpath(f"{self.project.name}.zip")
            output = self.builddir.joinpath(tmp.name)
        archive(self.builddir, tmp)
        if tmp == output:
            return
        elif not output.parent.exists():
            raise FileNotFoundError(f"Output directory {output.parent.resolve()} does not exist")
        elif output.exists():
            os.remove(output)
        shutil.move(tmp, output)

    def run(self) -> None:
        self.copy_files()
        # NOTE: Set path relative to builddir for all files
        File.set_path_relative_to(self.builddir)
        self.create_project()
        self.archive_project()

    def is_tool_setup(self) -> None:
        exit: bool = False
        if shutil.which("quartus_sh") is None:
            logger.error("quartus_sh: not found in PATH")
            exit = True
        if shutil.which("quartus") is None:
            logger.error("quartus: not found in PATH")
            exit = True
        if exit:
            raise FileNotFoundError("Quartus is not setup correctly")


def get_language(file: File) -> str:
    fileMap = {
        SystemVerilogFile: "systemverilog",
        VerilogFile: "verilog",
        VerilogIncludeFile: "systemverilog",
        VhdlFile: "vhdl",
    }
    return fileMap[type(file)]


def archive(directory: Path, destination: Path) -> Path:
    """
    Recursively zip all contents of the given folder into a zip file.
    The zip archive will contain a top-level folder with the same name
    as the zip file (excluding the extension).

    Parameters:
        directory (Path): The folder whose contents will be zipped.
        destination (Path): The path to the resulting zip file.
                           Its stem will be used as the top-level folder name.

    Returns:
        Path: The path to the created zip archive.
    """
    top_folder = destination.stem  # top folder inside the archive
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as zipf:
        # Walk through all files in the directory
        for file in directory.rglob("*"):
            if file.is_file():
                # Place each file under the top_folder
                arcname = Path(top_folder) / file.relative_to(directory)
                zipf.write(file, arcname=arcname)
    return destination


def _snapshot_flow_files(builddir: Path):
    result = {}
    for path in builddir.rglob("*"):
        if path.is_file() or path.is_symlink():
            stat = path.lstat()
            result[str(path.relative_to(builddir))] = (
                stat.st_mode,
                stat.st_dev,
                stat.st_ino,
                stat.st_size,
                stat.st_mtime_ns,
                stat.st_ctime_ns,
            )
    return result


def _destination_state(path: Path):
    try:
        stat = path.lstat()
    except FileNotFoundError:
        return None
    return (stat.st_mode, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


class QuartusExportFlow(LegacyQuartusExportFlow, Flow):
    def __init__(self, *legacy_args):
        # Temporary construction support for legacy inspection.
        if legacy_args:
            ImplementationFlow.__init__(self, *legacy_args)
            self.templates = templates
            self.tools.add(FlowTools.QUARTUS)

    @classmethod
    def add_arguments(cls, parser):
        parser.add_argument("--encrypt", action="store_true", help="Encrypt HDL source files")
        parser.add_argument("-o", "--output", dest="archivefile", type=Path, metavar="FILE", help="Output zip file")
        parser.add_argument("-s", "--structure", choices=["flat", "hierarchy"], default="hierarchy")

    def describe(self, context, config, project, build_dir):
        self._before_generators = _snapshot_flow_files(build_dir.resolve())
        output = context.cli.args.archivefile or build_dir / f"{project.name}.zip"
        self._archive_before_generators = _destination_state(output)
        return FlowInfo(categories={"implementation"}, tools={"quartus"}, build_dir=build_dir)

    @staticmethod
    def _flow_log_guard(project, builddir):
        return auxiliary_flow_log(project, builddir, "quartus-export")

    def run(self, context, config, project, info):
        self._run(context, project, info)

    def _run(self, context, project, info):
        args = context.cli.args
        builddir = info.build_dir.resolve()
        registry = context.file_types

        def kind(reference, name):
            return reference.file_type is not None and registry.is_kind_of(reference.file_type, name)

        files = project.files(usage="implementation")
        protected = {reference.path.resolve() for reference in project.files(view="source")}
        protected.update(reference.path.resolve() for reference in project.files())
        ip_files = [file for file in files if kind(file, "quartusipfile") or kind(file, "quartusqsysfile")]
        declared_sources = {reference.path.resolve() for reference in project.files(view="source")}

        def staging_paths():
            return {path.resolve() for path in owned_input_and_tool_paths(ip_files, declared_sources)}

        protected.update(staging_paths())
        marker = builddir / ".simplhdl-quartus-export.json"
        if marker.is_symlink() or marker.resolve() in protected:
            raise FlowError(f"Unsafe export ownership record: {marker}")
        if marker.exists():
            if not verified_export_log(builddir, declared_sources):
                raise FlowError(f"Unknown ownership of {marker}")
            try:
                if not marker.is_file() or marker.stat().st_nlink != 1:
                    raise ValueError("unsafe record")
                record = json.loads(marker.read_text())
                if record.get("plugin") != "simplhdl.quartus-export" or not isinstance(record.get("files"), dict):
                    raise ValueError("invalid record")
                for key in ("vendor_outputs", "generator_outputs"):
                    names = record.get(key, [])
                    if not isinstance(names, list) or any(
                        not isinstance(name, str)
                        or not Path(name).parts
                        or Path(name).is_absolute()
                        or ".." in Path(name).parts
                        for name in names
                    ):
                        raise ValueError("invalid recorded outputs")
                identities = record.get("observed_output_ids", [])
                if not isinstance(identities, list) or any(
                    not isinstance(identity, list)
                    or len(identity) != 2
                    or any(type(value) is not int for value in identity)
                    for identity in identities
                ):
                    raise ValueError("invalid output identities")
            except (OSError, ValueError, AttributeError) as exc:
                raise FlowError(f"Unknown ownership of {marker}") from exc
        else:
            record = {"plugin": "simplhdl.quartus-export", "files": {}}

        def stamp(path):
            stat = path.stat()
            return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]

        def check_destination(path):
            if path.resolve() in protected or path.is_symlink():
                raise FlowError(f"Unsafe export destination: {path}")
            for parent in path.parents:
                if parent == builddir:
                    break
                if parent.is_symlink():
                    raise FlowError(f"Unsafe export destination: {path}")
            if path.exists():
                if not path.is_file() or path.stat().st_nlink != 1 or record["files"].get(str(path)) != stamp(path):
                    raise FlowError(f"Unknown ownership of {path}")

        def marker_identity():
            if marker.is_symlink() or marker.resolve() in protected:
                raise FlowError(f"Unsafe export ownership record: {marker}")
            if not marker.exists():
                return None
            if not marker.is_file() or marker.stat().st_nlink != 1:
                raise FlowError(f"Unsafe export ownership record: {marker}")
            info = marker.stat()
            return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

        marker_state = marker_identity()

        def save():
            nonlocal marker_state
            _check_export_log_guard(builddir)
            if marker_identity() != marker_state:
                raise FlowError(f"Unknown ownership of {marker}")
            marker.write_text(json.dumps(record))
            marker_state = marker_identity()
            _note_export_record(builddir, marker)

        output = args.archivefile if args.archivefile else builddir / f"{project.name}.zip"
        if output.resolve() == marker.resolve():
            raise FlowError(f"Export archive collides with another output: {output}")
        before_generators = (
            self._archive_before_generators
            if args.archivefile
            else self._before_generators.get(str(output.relative_to(builddir)))
        )

        def remember_selected_output(before):
            if _destination_state(output) == before or output.is_symlink() or not output.is_file():
                return False
            stat = output.stat()
            identity = [stat.st_dev, stat.st_ino]
            identities = record.setdefault("observed_output_ids", [])
            if identity not in identities:
                identities.append(identity)
                return True
            return False

        def is_observed_output():
            if output.is_symlink() or not output.is_file():
                return False
            stat = output.stat()
            return [stat.st_dev, stat.st_ino] in record.get("observed_output_ids", [])

        current = _snapshot_flow_files(builddir)
        changed = {name for name, state in current.items() if self._before_generators.get(name) != state}
        changed -= {"simplhdl.log", ".simplhdl-quartus-export-log.json"}
        record["generator_outputs"] = sorted(set(record.get("generator_outputs", ())) | changed)
        selected_changed = remember_selected_output(before_generators)
        if changed or selected_changed:
            save()

        def produced_paths():
            names = (*record.get("vendor_outputs", ()), *record.get("generator_outputs", ()))
            return {(builddir / name).resolve() for name in names}

        def snapshot():
            return _snapshot_flow_files(builddir)

        def remember_vendor_outputs(before):
            after = snapshot()
            changed = {name for name, state in after.items() if before.get(name) != state}
            record["vendor_outputs"] = sorted(set(record.get("vendor_outputs", ())) | changed)

        excluded = ("quartusqsffile", "hdlsearchpath", "quartusipfile", "quartusqsysfile")
        roots = [
            file.path.resolve().parent
            for file in files
            if not any(kind(file, name) for name in excluded) and not file.path.resolve().is_relative_to(builddir)
        ]
        root = Path(os.path.commonpath(roots)) if roots else None
        destinations = {}
        paths = {}
        for file in files:
            source = file.path.resolve()
            if any(kind(file, name) for name in excluded):
                paths[id(file)] = source.relative_to(builddir) if source.is_relative_to(builddir) else source
                continue
            relative = (
                source.relative_to(root)
                if args.structure == "hierarchy" and root and source.is_relative_to(root)
                else Path(source.name)
            )
            destination = builddir / "src" / relative
            if destination in destinations and destinations[destination] != source:
                raise FlowError(f"Export destination collision: {destination}")
            destinations[destination] = source
            paths[id(file)] = destination.relative_to(builddir)

        for destination, source in destinations.items():
            check_destination(destination)
        outputs = [builddir / "project.tcl", builddir / "run.tcl", builddir / "quartus.log"]
        if not output.parent.exists():
            raise FileNotFoundError(f"Output directory {output.parent.resolve()} does not exist")
        if (
            output.resolve() in protected
            or output.resolve() in produced_paths()
            or is_observed_output()
            or _destination_state(output) != before_generators
            or output.is_symlink()
            or (output.exists() and output.stat().st_nlink != 1)
        ):
            raise FlowError(f"Unsafe export archive: {output}")
        initial_output = _destination_state(output)
        reserved = [marker, builddir / "simplhdl.log", builddir / ".simplhdl-quartus-export-log.json"]
        if output.resolve() in {path.resolve() for path in [*reserved, *outputs, *destinations]}:
            raise FlowError(f"Export archive collides with another output: {output}")
        for path in outputs:
            check_destination(path)
        if not args.archivefile:
            check_destination(output)
        for destination, source in destinations.items():
            destination.parent.mkdir(parents=True, exist_ok=True)
            reference = next(file for file in files if file.path.resolve() == source)
            language = next(
                (
                    value
                    for name, value in (
                        ("systemverilogfile", "systemverilog"),
                        ("verilogincludefile", "systemverilog"),
                        ("verilogfile", "verilog"),
                        ("vhdlfile", "vhdl"),
                    )
                    if kind(reference, name)
                ),
                None,
            )
            if args.encrypt and language and reference.properties.get("encrypt", True):
                encrypt(source, destination, language=language, vendors=["mentor", "synopsys"])
            else:
                shutil.copyfile(source, destination)
            record["files"][str(destination)] = stamp(destination)
            save()

        # Query membership is stable, but each query creates new reference wrappers.
        path_map = {(file.path.resolve(), file.file_type, file.library): paths[id(file)] for file in files}
        before = snapshot()
        try:
            prepared = prepare_quartus_project(
                context,
                project,
                builddir,
                path_for=lambda file: path_map[(file.path.resolve(), file.file_type, file.library)],
            )
        finally:
            remember_vendor_outputs(before)
            remember_selected_output(initial_output)
            for path in outputs[:2]:
                if path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1:
                    record["files"][str(path)] = stamp(path)
            if record["files"] or record.get("vendor_outputs") or record.get("observed_output_ids"):
                save()
        if not prepared:
            return
        for path in outputs[:2]:
            if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
                raise FlowError(f"Unsafe export output: {path}")
        before = snapshot()
        try:
            _invoke_quartus(
                ["quartus_sh", "-t", "run.tcl", "project", "-project", project.name],
                project_view=project,
                cwd=builddir,
                output=True,
                log=builddir / "quartus.log",
            )
        finally:
            remember_vendor_outputs(before)
            remember_selected_output(initial_output)
            save()
        if outputs[2].exists():
            record["files"][str(outputs[2])] = stamp(outputs[2])
            save()
        vendor_project_files = {builddir / f"{project.name}.qsf", builddir / f"{project.name}.qpf"}

        def check_archive_destination():
            current_protected = protected | staging_paths() | produced_paths() | vendor_project_files
            if (
                output.resolve() in current_protected
                or is_observed_output()
                or output.is_symlink()
                or (output.exists() and (not output.is_file() or output.stat().st_nlink != 1))
                or _destination_state(output) != initial_output
            ):
                raise FlowError(f"Export archive collides with a current input or output: {output}")

        check_archive_destination()
        with tempfile.NamedTemporaryFile(
            prefix=".simplhdl-export-", suffix=".zip", dir=builddir.parent, delete=False
        ) as temp:
            temporary = Path(temp.name)
        try:
            # Keep the archive's top-level folder equal to the requested output stem.
            with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as zipf:
                for file in builddir.rglob("*"):
                    if file.is_file() and file != output.resolve():
                        zipf.write(file, arcname=Path(output.stem) / file.relative_to(builddir))
            check_archive_destination()
            shutil.move(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)
        record["files"][str(output.resolve())] = stamp(output)
        save()

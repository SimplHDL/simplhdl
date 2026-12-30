from __future__ import annotations

import logging
import os
import re
import hashlib
from pathlib import Path
from xml.etree.ElementTree import Element, parse
from zipfile import ZipFile

from simplhdl import Fileset
from simplhdl.api.v1 import Generator
from simplhdl.plugin import FlowBase, FlowCategory, FlowTools, GeneratorBase
from simplhdl.project.attributes import Library
from simplhdl.project.files import (
    CHeaderFile,
    VivadoXcixFile,
    SdcFile,
    File,
    SystemCFile,
    SystemVerilogFile,
    TclFile,
    VerilogIncludeFile,
    VerilogFile,
    VhdlFile,
    VivadoXciFile,
    UnknownFile,
)
from simplhdl.utils import md5check, md5write

from .staging import UnverifiedObsoleteInput, stage_ip, unpack_sim_archive

logger = logging.getLogger(__name__)

DEFAULT_LIB = "xil_defaultlib"

FILETYPE_2014_MAP = {
    "systemVerilogSource": SystemVerilogFile,
    "systemVerilogSourceInclude": VerilogIncludeFile,
    ".sv": SystemVerilogFile,
    ".svh": VerilogIncludeFile,
    "verilogSource": VerilogFile,
    "verilogSourceInclude": VerilogIncludeFile,
    ".v": VerilogFile,
    ".vh": VerilogIncludeFile,
    "vhdlSource": VhdlFile,
    ".vhd": VhdlFile,
    ".vhdl": VhdlFile,
    "tclSource": TclFile,
    ".tcl": TclFile,
    "SDC": SdcFile,
    ".sdc": SdcFile,
    "systemCSource": SystemCFile,
    "systemCSourceInclude": CHeaderFile,
    "unknown": UnknownFile,
}


class Component:
    def __init__(self):
        pass

    def load(self, filename: Path) -> None:
        self.filename = str(filename)
        self.tree = parse(filename)
        self.root = self.tree.getroot()
        self.namespaces = {"ipxact": self.root.tag.split("}")[0].strip("{")}
        self.location = filename.parent.absolute()

    def views(self, pattern: str = r".*") -> list[Element]:
        views = list()
        for view in self.root.findall("ipxact:model/ipxact:views/ipxact:view", self.namespaces):
            name = view.find("ipxact:name", self.namespaces).text
            if re.match(pattern, name):
                views.append(view)
        return views

    def filesets(self, view: Element) -> list[Element]:
        fileset_refs = view.findall("ipxact:fileSetRef", self.namespaces)
        allfilesets = self.root.findall("ipxact:fileSets/ipxact:fileSet", self.namespaces)
        fileset_names = list()
        filesets = list()

        for ref in fileset_refs:
            fileset_names.append(ref.find("ipxact:localName", self.namespaces).text)

        for fileset in allfilesets:
            name = fileset.find("ipxact:name", self.namespaces).text
            if name in fileset_names:
                filesets.append(fileset)
        return filesets

    def files(self, fileset: Element) -> list[Element]:
        files = list()
        file_elements = fileset.findall("ipxact:file", self.namespaces)
        for file_element in file_elements:
            files.append(self.element_to_file(file_element))
        return file_elements

    def pyedaa_files(self, fileset: Element) -> list[Element]:
        files = list()
        file_elements = fileset.findall("ipxact:file", self.namespaces)
        for file_element in file_elements:
            files.append(self.element_to_file(file_element))
        return files

    def filepath(self, file: Element) -> Path:
        return self.location.joinpath(file.find("ipxact:name", self.namespaces).text)

    def element_to_fileset(self, element: Element) -> Fileset:
        if not element.tag.endswith("fileSet"):
            raise Exception(f"Wrong tag {element.tag}")
        name = f"{self.filename}.{element.find('ipxact:name', self.namespaces).text}"
        fileset = Fileset(name)
        for file in self.files(element):
            fileset.add_file(self.element_to_file(file))
        return fileset

    def element_to_file(self, element: Element) -> File:  # noqa C901
        if not element.tag.endswith("file"):
            raise Exception(f"Wrong tag {element.tag}")
        filepath = element.find("ipxact:name", self.namespaces).text
        if filepath.startswith("/"):
            path = Path(filepath)
        else:
            path = Path(self.location, filepath)
        if not path.exists():
            raise FileNotFoundError(f"{path}: file not found")
        try:
            filetype = element.find("ipxact:fileType", self.namespaces).text
        except AttributeError:
            filetype = "unknown"
        try:
            logicalname = element.find("ipxact:logicalName", self.namespaces).text
        except AttributeError:
            logicalname = DEFAULT_LIB
        try:
            isinclude = ""
            if element.find("ipxact:isIncludeFile", self.namespaces).text == "true":
                isinclude = "Include"
        except AttributeError:
            pass
        filetype += isinclude

        if filetype in FILETYPE_2014_MAP:
            fileclass = FILETYPE_2014_MAP.get(filetype)
        elif path.suffix in FILETYPE_2014_MAP:
            fileclass = FILETYPE_2014_MAP.get(path.suffix)
        else:
            raise Exception(f"{filetype}: Unknown file type")

        if issubclass(fileclass, (VerilogFile, SystemVerilogFile, VhdlFile)):
            library = Library(logicalname)
            if path.suffix.endswith("vh") and fileclass in [
                VerilogFile,
                SystemVerilogFile,
            ]:
                logger.info(f"Changing {path} to VerilogIncludeFile")
                fileclass = VerilogIncludeFile
                return fileclass(path)
            elif path.suffix.endswith(".sv") and fileclass in [VerilogFile]:
                logger.info(f"Changing {path} to SystemVerilogSourceFile")
                fileclass = SystemVerilogFile
            return fileclass(path, library=library)
        else:
            return fileclass(path)


class LegacyVivadoGenerator(GeneratorBase):
    supported_file_types = (VivadoXciFile, VivadoXcixFile)

    @staticmethod
    def inspection_applies(flow):
        """Describe legacy IP expansion applicability without constructing a Generator."""
        return "simulation" in flow.categories

    def accepts_file(self, file, flow=None):
        return flow is not None and flow.category == FlowCategory.SIMULATION and super().accepts_file(file, flow)

    def unpack_ip(self, filename: VivadoXciFile | VivadoXcixFile) -> Path:
        ipdir = self.builddir.joinpath("ips")
        dest = ipdir.joinpath(filename.path.stem)
        md5file = dest.with_suffix(".md5")
        ipdir.mkdir(exist_ok=True)
        if filename.path.suffix == ".xcix":
            update = True
            if md5file.exists():
                update = not md5check(filename.path, filename=md5file)
            if update:
                with ZipFile(filename.path, "r") as zip:
                    zip.extractall(ipdir)
                md5write(filename.path, filename=md5file)
                logger.debug(f"Unpack {filename.path} to {dest}")
        elif filename.path.suffix == ".xci":
            return filename.path.with_suffix(".xml")
        else:
            raise ValueError(f"Unsupported Vivado IP file: {filename.path}")
        return dest.joinpath(filename.path.name).with_suffix(".xml").resolve()

    def get_component_files(self, filename: Path) -> dict[str, str]:
        component = Component()
        component.load(filename)
        files = list()
        for view in component.views(".*elaboratesubcores.*"):
            filesets = component.filesets(view)
            corefiles = list()
            for fileset in filesets:
                corefiles += component.files(fileset)
            for file_element in corefiles:
                # Get the .xml file next to the .xci file
                file = component.filepath(file_element).with_suffix(".xml")
                if file.exists():
                    files += self.get_component_files(file)
        for view in component.views(".*(verilog|vhdl)simulation.*"):
            filesets = component.filesets(view)
            for fileset in filesets:
                files += component.pyedaa_files(fileset)
        return files

    def run(self, flow: FlowBase):
        if flow.category == FlowCategory.SIMULATION:
            os.makedirs(self.builddir, exist_ok=True)
            ipfiles = self.get_files(flow)

            for ipfile in ipfiles:
                newipfile = self.unpack_ip(ipfile)
                files = self.get_component_files(newipfile)
                last_lib = ""
                i = 0
                filesets = list()
                for file in files:
                    file.generated = True
                    file.parent_file = ipfile
                    if isinstance(
                        file,
                        (VerilogFile, VerilogIncludeFile, SystemVerilogFile, VhdlFile),
                    ):
                        if last_lib != file.library.name:
                            library = Library(file.library.name)
                            fileset = Fileset(f"{ipfile.path}.{i}", library=library)
                            i += 1
                            filesets.append(fileset)
                        last_lib = file.library.name
                    try:
                        fileset.add_file(file)
                    except Exception:
                        logger.warning(f"Failed to add {file.path}")
                for fileset in filesets:
                    ipfile.parent.add_fileset(fileset)


class VivadoGenerator(Generator, LegacyVivadoGenerator):
    """Prepare Vivado inputs using the shared v1 model."""

    # Temporary legacy inspection hint; execution queries the shared v1 model.
    inspection_input_type = ("vivadoxcifile", "vivadoxcixfile", "vivadobdfile")

    @staticmethod
    def inspection_applies(flow):
        return "simulation" in flow.categories or ("implementation" in flow.categories and "vivado" in flow.tools)

    def __new__(cls, *args, **kwargs):
        # Temporary support for direct legacy construction during migration.
        if args or kwargs:
            return LegacyVivadoGenerator(*args, **kwargs)
        return super().__new__(cls)

    def __init__(self):
        pass

    def accepts_inspection_input(self, file, flow):
        if flow.category == FlowCategory.SIMULATION:
            return "simulation" in file.usedin
        return (
            flow.category == FlowCategory.IMPLEMENTATION
            and "implementation" in file.usedin
            and FlowTools.VIVADO in flow.tools
        )

    def component_outputs(self, filename, seen=None):
        seen = set() if seen is None else seen
        filename = filename.resolve()
        if filename in seen:
            return []
        seen.add(filename)
        component = Component()
        component.load(filename)
        outputs = []
        for view in component.views(".*elaboratesubcores.*"):
            for fileset in component.filesets(view):
                for element in fileset.findall("ipxact:file", component.namespaces):
                    subcore = component.filepath(element).with_suffix(".xml")
                    if subcore.exists():
                        outputs.extend(self.component_outputs(subcore, seen))
        for view in component.views(".*(verilog|vhdl)simulation.*"):
            for fileset in component.filesets(view):
                for element in fileset.findall("ipxact:file", component.namespaces):
                    path = component.filepath(element).resolve()
                    if not path.is_file():
                        raise FileNotFoundError(f"{path}: file not found")
                    kind = element.findtext("ipxact:fileType", default="unknown", namespaces=component.namespaces)
                    if element.findtext("ipxact:isIncludeFile", namespaces=component.namespaces) == "true":
                        kind += "Include"
                    fileclass = FILETYPE_2014_MAP.get(kind, FILETYPE_2014_MAP.get(path.suffix))
                    if fileclass is None:
                        raise ValueError(f"{kind}: Unknown file type")
                    if fileclass is VerilogFile and path.suffix == ".sv":
                        fileclass = SystemVerilogFile
                    library = element.findtext(
                        "ipxact:logicalName", default=DEFAULT_LIB, namespaces=component.namespaces
                    )
                    outputs.append((path, None if fileclass is UnknownFile else fileclass.__name__.lower(), library))
        return outputs

    def run(self, context, config, project, flow, generator_dir):
        generator_dir = generator_dir.absolute()
        if "simulation" in flow.categories:
            refs = [
                ref
                for ref in project.files(usage="simulation")
                if ref.file_type is not None
                and any(
                    context.file_types.is_kind_of(ref.file_type, kind) for kind in ("vivadoxcifile", "vivadoxcixfile")
                )
            ]
            outputs = []
            protected = {ref.path.resolve() for ref in (*project.files(), *project.files(view="source"))}
            for ref in refs:
                if ref.path.suffix.lower() == ".xcix":
                    try:
                        component = unpack_sim_archive(ref.path, generator_dir / "ips", protected)
                    except UnverifiedObsoleteInput as exc:
                        fallback_id = hashlib.sha256(str(ref.path.absolute()).encode()).hexdigest()[:16]
                        root = generator_dir / f"ips-preserved-{fallback_id}"
                        logger.warning("%s; leaving it untouched and using %s", exc, root)
                        component = unpack_sim_archive(ref.path, root, protected)
                else:
                    component = ref.path.with_suffix(".xml")
                outputs.extend((ref, *output) for output in self.component_outputs(component))
            if outputs:
                with project.edit():
                    generated_filesets = {}
                    for ref, path, kind, library in outputs:
                        parent = ref.fileset
                        if parent not in generated_filesets:
                            generated_filesets[parent] = project.add_fileset(f"{parent.name}.vivado-ip")
                            parent.depends_on(generated_filesets[parent])
                        project.add_generated_file(
                            path,
                            fileset=generated_filesets[parent],
                            file_type=kind,
                            library=library,
                            usage="simulation",
                            inputs=[ref],
                        )
        if "vivado" not in flow.tools or "implementation" not in flow.categories:
            return
        references = [
            ref
            for ref in project.files(usage="implementation")
            if ref.file_type is not None
            and any(
                context.file_types.is_kind_of(ref.file_type, kind)
                for kind in ("vivadoxcifile", "vivadoxcixfile", "vivadobdfile")
            )
        ]
        if not references:
            return
        sources = project.files(view="source")
        processed = set()
        root = generator_dir / "ips"
        selected_root = getattr(context.cli.args, "outputdir", None)
        selected_root = Path(selected_root).absolute() if selected_root is not None else None
        fallback_id = hashlib.sha256(
            "\0".join(sorted(str(ref.path.absolute()) for ref in references)).encode()
        ).hexdigest()[:16]
        with project.edit():
            while references:
                protected = {ref.path.resolve() for ref in sources}
                protected.update(ref.path.resolve() for ref in project.files() if ref not in processed)
                try:
                    plans = stage_ip(references, root, protected, selected_root=selected_root)
                except UnverifiedObsoleteInput as exc:
                    if root != generator_dir / "ips":
                        raise
                    root = generator_dir / f"ips-preserved-{fallback_id}"
                    logger.warning("%s; leaving it untouched and using %s", exc, root)
                    plans = stage_ip(references, root, protected, selected_root=selected_root)
                for ref, destination in plans:
                    project.relocate_file(ref, path=destination)
                    processed.add(ref)
                references = [
                    ref
                    for ref in project.files(usage="implementation")
                    if ref not in processed
                    and ref.file_type is not None
                    and any(
                        context.file_types.is_kind_of(ref.file_type, kind)
                        for kind in ("vivadoxcifile", "vivadoxcixfile", "vivadobdfile")
                    )
                ]

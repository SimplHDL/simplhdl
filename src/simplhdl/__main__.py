from __future__ import annotations

import logging
import sys
import traceback

from rich.logging import RichHandler

from .api.v1 import CliArguments, DiagnosticFailure, RunContext
from .cli.arguments import parse_arguments
from .project.project import ProjectError
from .plugin.flow import FlowError
from .plugin.generator import GeneratorError
from .plugin.loader import load_plugins
from .plugin.parser import ParserError
from .simplhdl import Simplhdl
from .utils import CalledShError

logger = logging.getLogger(__name__)


def main():
    try:

        def display(diagnostic):
            print(f"{diagnostic.severity}: {diagnostic.identifier}: {diagnostic.message}", file=sys.stderr)
            for location in diagnostic.locations:
                source = location.source_location
                if source is not None:
                    text = str(source.path)
                    if source.line is not None:
                        text += f":{source.line}"
                    if source.column is not None:
                        text += f":{source.column}"
                    print(f"  {text}", file=sys.stderr)
                if location.model_object is not None:
                    print(f"  {location.model_object}", file=sys.stderr)
            if diagnostic.severity_note:
                print(f"  {diagnostic.severity_note}", file=sys.stderr)

        context = RunContext(sink=display)
        load_plugins(context)
        args = parse_arguments(context=context)
        context.cli = CliArguments(args)
        for setting in args.diagnostic_severity:
            pattern, separator, severity = setting.partition("=")
            if not separator:
                raise ProjectError(f"Invalid diagnostic severity setting: {setting}")
            try:
                context.diagnostics.configure({pattern: severity})
            except ValueError as exc:
                raise ProjectError(str(exc)) from exc
        context.diagnostics.validate_overrides()
        context.check_diagnostics()
        levels = [logging.INFO, logging.DEBUG, logging.NOTSET]
        level = levels[min(args.verbose, len(levels) - 1)]
        if level < logging.INFO:
            show_path = True
        else:
            show_path = False

        FORMAT = "[simplhdl.%(module)s] - %(message)s"
        console = RichHandler(level=level, show_time=False, rich_tracebacks=True, show_path=show_path)
        logging.basicConfig(level=5, format=FORMAT, handlers=[console])
        simpl = Simplhdl(args, context)
        simpl.run()
    except DiagnosticFailure:
        return 1
    except (
        NotImplementedError,
        FileNotFoundError,
        CalledShError,
        ParserError,
        FlowError,
        GeneratorError,
        ProjectError,
    ) as e:
        logger.debug(traceback.format_exc())
        logger.error(e)
        return 1
    except SystemError:
        return 1
    except Exception as exc:
        logger.debug("Unexpected run failure", exc_info=True)
        context.diagnostics.emit("simplhdl.plugin_error", message=f"Unexpected run failure: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())

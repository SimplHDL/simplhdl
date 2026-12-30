# Jinja2 & Chisel Generators

SimplHDL runs registered generator plugins prior to executing the selected flow, allowing templated files and hardware
construction languages to emit standard Verilog, SystemVerilog, VHDL, or constraint files into the build directory.

## Jinja2 Generator (`simplhdl_jinja2`)

Any file in the project ending with `.j2` (`Jinja2File`) is processed by `Jinja2Generator`:

1. The file is rendered using Jinja2 (`StrictUndefined`) into `_build/<flow>/jinja2/<filename_without_.j2>`.
2. The `os` module is exposed in the template context, allowing environment variable lookups such as
   `{{ os.environ['MY_PARAM'] }}`.
3. The `File` object's path in the project model is updated in-place to point to the rendered output file in
   `_build/<flow>/jinja2/`.

## Chisel Generator (`simplhdl_chisel`)

When a project includes a `.sbt` (`ChiselBuildFile`) file:

1. `ChiselGenerator` copies the Chisel project into a newly created workspace under
   `_build/<flow>/chisel_generator/projects/<name>/<input-identity>/`, excluding the build directory itself. It does not
   symlink the source tree, so normal sbt writes do not modify the project inputs. Old workspaces are left untouched,
   including any unrelated data, and new workspaces are not created through symlinked parents.
2. It runs `sbt --sbt-dir _build/<flow>/chisel_generator/sbt run` to emit Verilog (`.v`) files.
3. Newly created or changed `*.v` files are registered as Verilog in deterministic path order immediately after the
   `.sbt` file in its fileset, with the input's usage. Unchanged copied Verilog is not registered as generated. Each
   output records the `.sbt` input as partial provenance, since sbt may read other inputs not represented in the Project
   Model. The original input remains available.

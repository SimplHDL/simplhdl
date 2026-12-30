# Jinja2 & Chisel Generators

SimplHDL runs registered generator plugins prior to executing the selected flow, allowing templated files and hardware
construction languages to emit standard Verilog, SystemVerilog, VHDL, or constraint files into the build directory.

## Jinja2 Generator (`simplhdl_jinja2`)

Any file in the project ending with `.j2` (`Jinja2File`) is processed by `Jinja2Generator`:

1. The file is rendered using Jinja2 (`StrictUndefined`) into `_build/<flow>/jinja2/<filename_without_.j2>`.
2. The `os` module is exposed in the template context, allowing environment variable lookups such as
   `{{ os.environ['MY_PARAM'] }}`.
3. The rendered output replaces the template in the active Project Model, while the source view retains the template.
   The Generator detects the output type using the effective user extension mapping, or records an unknown type when
   no mapping applies. Provenance identifies the template as a partial input list because templates can include other
   files. Before rendering, output paths that collide with another output or with a Project Model input, including a
   hard-link alias, are rejected.

## Chisel Generator (`simplhdl_chisel`)

When a project includes a `.sbt` (`ChiselBuildFile`) file:

1. `ChiselGenerator` copies the Chisel project into a newly created workspace under
   `_build/<flow>/chisel_generator/projects/<name>/<input-identity>/`, excluding its own generator directory and aliases
   that would recursively include it. Ordinary inputs in the enclosing build or flow directory remain available. It does
   not symlink the source tree, so normal sbt writes do not modify the project inputs. Old workspaces are left
   untouched, including any unrelated data, and new workspaces are not created through symlinked parents.
2. It runs `sbt --sbt-dir <new-per-run-sbt-directory> run` to emit Verilog (`.v`) files, without reusing unknown sbt
   state in an existing directory.
3. Newly created or apparently rewritten `*.v` files are registered as Verilog in deterministic path order immediately
   after the `.sbt` file in its fileset, with the input's usage. Copied Verilog without observable content or metadata
   changes is not registered; a warning identifies this ambiguity. File metadata can change for reasons other than an
   sbt emission and can fail to reveal an identical rewrite. Arbitrary sbt invocations do not provide a universal output
   manifest, so exact output detection requires a tool-specific contract. Each output records the `.sbt` input as
   partial provenance, since sbt may read other inputs not represented in the Project Model. The original input remains
   available.

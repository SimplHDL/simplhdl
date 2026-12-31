# AMD / Xilinx Vivado (`vivado`)

The `vivado` flow implements FPGA designs in AMD/Xilinx Vivado Project Mode and supports Tcl step hooks for custom build
customization.

## Usage

```bash
simpl vivado [options]
```

## CLI Options

| Option                                                                                   | Description                                          |
| :--------------------------------------------------------------------------------------- | :--------------------------------------------------- |
| `--step {lint,project,elaborate,synthesis,opt,power_opt,place,phys_opt,route,bitstream}` | Target implementation step (default: `bitstream`).   |
| `--gui`                                                                                  | Open the generated `.xpr` project in the Vivado GUI. |
| `--archive {project,project-exclude-results,project-include-settings}`                   | Create a Vivado project archive (`.xpr.zip`).        |

## Supported File Types

| File Class           | Extension       | Description                                                                     |
| :------------------- | :-------------- | :------------------------------------------------------------------------------ |
| `VerilogFile`        | `.v`            | Verilog source file                                                             |
| `SystemVerilogFile`  | `.sv`           | SystemVerilog source file                                                       |
| `VerilogIncludeFile` | `.vh`, `.svh`   | Verilog / SystemVerilog include file                                            |
| `VhdlFile`           | `.vhd`, `.vhdl` | VHDL source file                                                                |
| `VivadoXdcFile`      | `.xdc`          | Timing and placement constraints                                                |
| `TclFile`            | `.tcl`          | Tcl constraint or script file                                                   |
| `VivadoXciFile`      | `.xci`          | Xilinx IP specification                                                         |
| `VivadoXcixFile`     | `.xcix`         | Xilinx IP core container archive (unpacked by `VivadoGenerator` for simulation) |
| `VivadoBdFile`       | `.bd`           | Vivado Block Design                                                             |
| `VivadoBdTclFile`    | `.bd.tcl`       | Vivado Tcl Block Design                                                         |
| `VivadoDcpFile`      | `.dcp`          | Design Checkpoint file                                                          |
| `EdifFile`           | `.edn`, `.edif` | EDIF netlist                                                                    |
| `VivadoStepFile`     | `.steps.tcl`    | Vivado Tcl step hook script                                                     |

## IP staging

Vivado runs in a checked, plugin-owned working directory below the flow build directory. Ordinary files elsewhere in the
build directory are not used as Vivado's working files. The Flow publishes links to its generated `.xpr`, standard
project output directories, and archive at the usual build-directory paths when those outputs exist; an existing
unowned destination is reported instead of being replaced. A symlink selected as the output root is supported. This
organization protects known normal tool outputs but does not sandbox Vivado or arbitrary Tcl scripts.
Each invocation's SimplHDL log is kept in a fresh `.simplhdl-vivado-log-*/simplhdl.log` directory so an existing log in
the build directory is not overwritten.

For implementation, the Vivado Generator copies `.xci`, `.xcix`, and `.bd` inputs into its build workspace before the
Flow starts Vivado. The Project Model retains the declared source paths while the Flow uses the staged references.
Recognized file parameters and file-set entries in XML or JSON IP descriptions are copied with their relative layout;
ordinary names and descriptions are not interpreted as paths. A same-input staged copy is refreshed if either the source
or copy changes. Internal source symlinks and hard links are copied as independent files.
The Generator reports destination conflicts, unowned workspace contents, unsafe links, and inputs that would overlap a
staging workspace instead of overwriting them.

Staging currently rejects absolute and environment-dependent paths embedded in IP descriptions. Archive entries must
remain inside the archive; archive metadata with parent traversal that would escape its immediate location is also
rejected. These are conservative plugin-specific limits, not a filesystem sandbox or a guarantee about arbitrary Tcl
scripts. A successful Vivado invocation records newly created files under each owned IP directory; unrecognized or
externally modified files are not treated as tool-owned on a later run. Obsolete staged inputs and removed simulation
archive members are discarded only when their ownership and contents can be verified; unrelated files are never removed.
If an older staging record cannot verify an obsolete file, the Generator leaves it untouched and uses a separate staging
location for the active inputs.

For `--gui` and `--archive`, the existing `.xpr` must have been produced by this Flow and match the current input
selection. Unowned or externally changed project and generated script files are reported rather than overwritten.

## Project export (`vivado-export`)

`simpl vivado-export` creates a ZIP containing a Vivado project and copies of its implementation inputs. Use
`-s flat` or `-s hierarchy` to select the source layout; hierarchy is the default. IP descriptions and their recognized
related inputs retain their required relative layout in either mode. The shared Project Model keeps its declared and
staged references unchanged by export. HDL encryption via `--encrypt` is not implemented.

The default archive is `<build>/vivado-export/<project>.zip`. A later run replaces it only when its plugin ownership can
still be verified. `-o FILE` selects an explicit destination; an existing non-conflicting file can be replaced, but a
destination that aliases a known input, staged input, log, or other known output is rejected. Each invocation uses a
fresh export workspace, which is retained, including after a tool failure. These checks are plugin-specific; they do not
sandbox Vivado or arbitrary Tcl scripts or guarantee safety against concurrent filesystem changes. Archive contents and
destination policies remain provisional.

Before generation, export checks known declared File References and the selected root specification; later checks also
cover generated and recognized related inputs. The root specification is not an exhaustive list of files read by a
Parser. Before generation and again before publication, export also checks verified outputs of a sibling `vivado` Flow
under the selected build root, including its workspace, published project, scripts, logs, and staged IP. An unrelated,
explicitly selected destination is not excluded merely because it is inside that Flow's directory.

MCP log reads for `vivado-export` require the specific `log_file` returned by `run_flow`, and verification is limited to
the current server session. A reused Vivado tool log is not attributed to the invocation.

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

For implementation, the Vivado Generator copies `.xci`, `.xcix`, and `.bd` inputs into its build workspace before the
Flow starts Vivado. The Project Model retains the declared source paths while the Flow uses the staged references.
Recognized local paths in XML or JSON IP descriptions are copied with their relative layout; a same-input staged copy is
refreshed if either the source or copy changes. Internal source symlinks and hard links are copied as independent files.
The Generator reports destination conflicts, unowned workspace contents, unsafe links, and inputs that would overlap a
staging workspace instead of overwriting them.

Staging currently rejects absolute and environment-dependent paths embedded in IP descriptions. Archive entries must
remain inside the archive; archive metadata with parent traversal that would escape its immediate location is also
rejected. These are conservative plugin-specific limits, not a filesystem sandbox or a guarantee about arbitrary Tcl
scripts. A successful Vivado invocation records newly created files under each owned IP directory; unrecognized or
externally modified files are not treated as tool-owned on a later run. Removed, verified-owned simulation archive
members are discarded during archive refresh, while unrelated files are never removed.

For `--gui` and `--archive`, the existing `.xpr` must have been produced by this Flow and match the current input
selection. Unowned or externally changed project and generated script files are reported rather than overwritten.

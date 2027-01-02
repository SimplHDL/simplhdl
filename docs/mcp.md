# MCP Server (`simpl-mcp`)

SimplHDL includes a **Model Context Protocol (MCP)** server (`simpl-mcp`) that gives AI coding agents (such as OpenCode,
VS Code GitHub Copilot, and Claude Code) structured tools and skills to inspect projects and run flows.

## Installation

Install SimplHDL (requires Python 3.10+); the MCP server and its dependencies are included:

```bash
pip install simplhdl
```

Verify the binary is available:

```bash
simpl-mcp --version
```

## Configuring Your AI Harness

=== "OpenCode (`opencode.jsonc`)"

    Add `simpl-mcp` globally or per-project via the CLI:

    ```bash
    opencode mcp add simplhdl --global -- simpl-mcp
    ```

    Or in `opencode.jsonc`:

    ```jsonc
    {
      "$schema": "https://opencode.ai/config.json",
      "mcp": {
        "servers": {
          "simplhdl": {
            "type": "local",
            "command": ["simpl-mcp"]
          }
        }
      }
    }
    ```

=== "VS Code (`.vscode/mcp.json`)"

    ```json
    {
      "servers": {
        "simplhdl": {
          "type": "stdio",
          "command": "simpl-mcp"
        }
      }
    }
    ```

=== "Cursor (`.cursor/mcp.json`)"

    Add this configuration to `.cursor/mcp.json` in your project, or to `~/.cursor/mcp.json` for all projects:

    ```json
    {
      "mcpServers": {
        "simplhdl": {
          "type": "stdio",
          "command": "simpl-mcp"
        }
      }
    }
    ```

    Ensure `simpl-mcp` is available on Cursor's `PATH`, or use the absolute path to the executable in the Python
    environment where you installed `simplhdl` and any parser plugins. See the
    [Cursor MCP documentation](https://cursor.com/docs/context/mcp) for configuration and troubleshooting.

=== "Claude Code"

    ```bash
    claude mcp add simplhdl -- simpl-mcp
    ```

## Provided MCP Tools

| Tool               | Description                                                                                                                                   |
| :----------------- | :-------------------------------------------------------------------------------------------------------------------------------------------- |
| `get_project_info` | Returns project metadata (`name`, `part`, `toplevels`, `defines`, `parameters`, `generics`, `plusargs`, `hooks`, `libraries`, and `targets`). |
| `list_files`       | Lists files in compile or hierarchy order, with filters and optional `flow` and `generate` arguments.                                         |
| `get_fileset_tree` | Validates the project DAG and returns fileset memberships, optionally for a flow or after generation.                                         |
| `list_targets`     | Lists named targets and any established legacy default. A v1 default-target policy remains undecided.                                         |
| `list_flows`       | Introspects all registered flows, categories, steps, and CLI options.                                                                         |
| `list_plugins`     | Lists all registered parsers (ordered by priority), generators, flows, and file extensions.                                                   |
| `get_skill`        | Returns the project specification guide for the highest-priority registered parser.                                                           |
| `run_flow`         | Runs any flow in an isolated async subprocess (blocks `--gui` by default unless `allow_gui=True`).                                            |
| `run_target`       | Runs `simpl run` for a named or default target.                                                                                               |
| `run_lint`         | Runs `simpl lint` (Verible, VSG, Flake8) with optional `files` and `fix` arguments.                                                           |
| `read_flow_log`    | Reads the tail of `<outputdir>/<flow>/simplhdl.log` and tool-specific logs.                                                                   |

For Vivado, pass the `log_file` returned by the specific `run_flow` call to `read_flow_log` together with the same
project and output directory. The server verifies that path against its own current-session record; it does not guess
which run is latest or read an existing build-root log. The 32 most recent session records are retained. A path from a
previous server session, an expired record, or a replaced log cannot be verified; run the flow again. The SimplHDL log
may be available even when Vivado fails, but a failure before logging starts returns `log_file: null`. Vivado's reused
tool log is reported in `unavailable_logs` rather than attributed to a particular invocation. Other Flows retain their
existing log lookup behavior. Session log handles currently require POSIX descriptor support.

Use separate output directories for overlapping Vivado runs: they otherwise share a tool workspace, and this log
tracking does not make that workspace concurrent or sandbox Vivado or Tcl scripts.

For `list_files` and `get_fileset_tree`, set `flow` to inspect that flow's modeled inputs. Before generation, the view
also includes declared generator inputs. Set `generate=true` with a flow to run generators first; this may write files
and invoke external tools. Generated files include `generated` and `parent_file` in `list_files`. The older
`run_generators_for_flow` argument to `list_files` remains supported and, without `flow`, retains its unfiltered view.

`list_files(view="active")` reports current model references, restricted to the inspection selection when a flow is
specified. `view="source"` reports all original declarations, including relocated or legacy-replaced inputs,
independently of that selection. `get_fileset_tree` accepts the same views. Entries include the effective `file_type`
identifier, declared type, library and usage. `inputs` is null when provenance is unknown; otherwise it lists the known
input references, and `inputs_complete` distinguishes complete from partial provenance. File-type filters include
specializations. The `type` field retains legacy class names where applicable. These response details remain
provisional.

`selection_declared` is false when a flow or generator has not declared its selection contract. In that case the view is
a fallback, not an exact list of tool inputs. Even for declared plugins, vendor tools or scripts can introduce
additional files outside the SimplHDL project model. The MCP `list_files` structured response contains the existing
`result` list and a request-level `selection_declared` boolean, including when filtering yields no files. The per-file
flag and one text content block per file remain available. Direct Python calls to `list_files()` still return a list.
The additional structured-response field can require an update for clients that reject unrecognized fields.

## Provided MCP Resources & Server Instructions

- **Server `instructions`**: Sent during the MCP `initialize` handshake, naming the highest-priority registered parser
  and describing how to use SimplHDL tools.
- **`simplhdl://skills/project-spec`**: On-demand MCP resource returning the format specification guide for the
  highest-priority registered parser (`#%SimplAPI=1.0` by default). A Parser can supply a `format_guide` string. If it
  does not, MCP can use its installed distribution description when the package-to-distribution mapping is unambiguous.

The guide is selected by priority, **not by matching the specification of a particular project**. SimplHDL's runtime
parser selection also calls `recognize()`, so it may select a different parser. If no custom guide is available, MCP may
include another Parser's guide as a fallback; that guide does not describe the selected Parser's format. Installed
package metadata is a snapshot: rebuild or reinstall the plugin after changing its README, then restart `simpl-mcp`.

## Extending `simpl-mcp` from Third-Party Plugins

API v1 plugins may define a classmethod or staticmethod `register_mcp(server, config, diagnostics)` on a Parser,
Generator, or Flow. The hook runs at server startup, receives its plugin section from `SIMPLHDL_CONFIG` (provisionally
`[plugins.<role>.<name>]`), and can register tools or resources on the server. Declare diagnostic identifiers once in
the scope-neutral `register_diagnostics(registry)` hook; the server and each project run register them independently.
Expected startup problems should be reported through the supplied reporter; an effective error stops startup. An
unexpected hook exception also stops startup and retains its traceback. Plugin-owned outputs may be exposed by plugin
tools or resources; there is no core artifact registry.

For example, a Parser can register an MCP resource:

```python
from simplhdl.api.v1 import Parser


class MyParser(Parser):
    @classmethod
    def register_mcp(cls, server, config, diagnostics) -> None:
        @server.resource("example://format-guide")
        def format_guide() -> str:
            return "Project format guidance."

    # Implement recognize() and parse().
```

The extension hook runs at server startup, while a Flow can execute in a separate process. An extension that exposes run
outputs is responsible for locating them. A request using another project or configuration uses its own run-scoped
configuration and diagnostics.

Configure server-startup diagnostic severity independently of run diagnostics, for example:

```bash
simpl-mcp --diagnostic-severity 'example.*=error'
```

The MCP extension hook and its integration with other extension mechanisms remain provisional until API v1 is released.
See the [plugin API v1 guide](plugin-api-v1.md) for plugin registration and the shared Project Model.

# SimplHDL

SimplHDL describes hardware projects for use by parsers, generators, and flows.

## Language

**Project Model**:
A representation of a hardware project's designs, files, dependencies, and configuration, including tool-specific
information, shared by SimplHDL plugins.

**File Reference**:
A use of a filesystem file or directory in a design, with properties such as its HDL library.

**Fileset**:
A reusable group of **File References** that can depend on other **Filesets**.

**Parser**:
A plugin that interprets a project specification to populate the **Project Model**.

**Generator**:
A plugin that derives outputs from project inputs and may update the **Project Model** to reflect them.

**Flow**:
A plugin that uses the **Project Model** to carry out a hardware development workflow.

**Target**:
A named invocation of a **Flow** for a project, including its arguments; a project may use one as its default.

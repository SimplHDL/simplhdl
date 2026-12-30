# Version plugin interfaces independently

SimplHDL will version its plugin interfaces independently of its own releases, with supported interface versions
adapting to one shared Project Model. This allows plugins using different interface versions to participate in the same
run and lets a major SimplHDL release support older plugins, at the cost of maintaining and testing each supported
version. Compatible additions stay within an interface version; breaking changes require a new version, and behavior
that cannot be faithfully preserved must be reported rather than silently changed.

API v1 will be the new contract, not the current 0.14 interface. SimplHDL 2.x will continue to support API v1, and any
eventual retirement will be announced in advance.

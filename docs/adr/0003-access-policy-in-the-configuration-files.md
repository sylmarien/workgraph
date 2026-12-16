# ADR 0003: Access policy lives in the configuration files

Status: Accepted

## Rule

The configuration files of the target level, the invocation level, and the home level hold the access policy. A workflow cannot give itself a host path or a token.

## Catalog

- Only the configuration files define the catalog (`[mounts.<name>]`, `[networks.<name>]`, `[variables.<name>]`, `[containers.<name>]`, and `[groups]`).
- A workflow file lists catalog names in its `access` setting. It defines no catalog entry and names no host path.

## Sandboxing

- `sandboxing` is a key of the configuration files.
- No workflow setting and no `run` flag changes `sandboxing`.

## Write access to the target level

A node run with an `rw` mount of the run working tree can write the target configuration file. The next `run` or `resume` reads it.

A mount of the run working tree whose read-only paths hold `.workgraph` of the target directory removes the write access to the target level for the node runs that list the mount.

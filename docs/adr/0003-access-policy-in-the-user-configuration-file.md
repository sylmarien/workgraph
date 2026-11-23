# ADR 0003: Access policy lives in the user configuration file

Status: Accepted

## Rule

The user configuration file `~/.workgraph/config.toml` holds the access policy. A workflow cannot give itself a host path or a token.

## Catalog

- Only the user configuration file defines the catalog (`[mounts.<name>]`, `[networks.<name>]`, `[variables.<name>]`, `[containers.<name>]`, and `[groups]`).
- A workflow file lists catalog names in its `access` setting. It defines no catalog entry and names no host path.

## Sandboxing

- `sandboxing` is a key of the user configuration file.
- No workflow setting and no `run` flag changes `sandboxing`.

# ADR 0005: Public names

Status: Accepted

## Module-level names

A module-level name of `src/workgraph/` is a function, a class, or a constant that a module defines at its top level.

## Public and private names

- A module-level name is public only when another module of the package uses it. Every other module-level name starts with an underscore.
- A use in `tests/` does not make a name public.
- A module imports no private name of another module. A name that two modules need is public.

## Names that stay public

Three kinds of names stay public without an import by another module:

- A name that another module reads as an attribute, such as the names of the `Harness` protocol in the five harness modules.
- The entry point `main` of `src/workgraph/cli.py`, which `pyproject.toml` names.
- The top-level variables of a script that no module imports, such as `src/workgraph/sandboxing/network_hook.py`.

## Enforcement

The reviewers enforce the rule, because no tool of the project does.

# Web (dormant)

ADRA ships no web interface, and this folder holds no code. The engine is used from the command line
(`python -m adra ...`, or the `adra` command the package installs) and from Python through the run API
(`adra/run.py`, see [../app/README.md](../app/README.md)).

The repository README, under "Two-repo layout", names a separate private ADRA Console, a web app with a backend that
consumes this engine behind access control. It is not part of this repository, and nothing of it is published here.

Why dormant: the engine's interfaces are the command line, the run API and the run records it writes; a reader
follows a run through its `adra-run` events ([../docs/contracts/catalog.md](../docs/contracts/catalog.md)) or opens
its sealed record with `python -m adra runs show <run_id> --runs-dir runs`.

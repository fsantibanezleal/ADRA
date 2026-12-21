# Deploy

ADRA deploys as a Python package on PyPI ([adra](https://pypi.org/project/adra/)). There is no hosted service, and
no credential is stored anywhere. This folder holds no files; the release flow is the one below.

## Version flow

- `VERSION` holds the repository version in the display form `X.XX.XXX` (for example `0.08.000`); `pyproject.toml`
  holds the same version in PEP 440 form (`0.8.0`). `adra/_version.py` reads the installed package's version and
  normalizes the display form to PEP 440 when a source tree is imported without being installed.
- `CHANGELOG.md` gets a section for the version, and the release is tagged `vX.XX.XXX`.

## Release and upload

Publishing a GitHub Release for the tag starts `.github/workflows/publish-pypi.yml` (ADR-0061):

1. The build job builds the sdist and the wheel with Python 3.13 (`python -m build`) and checks their metadata
   (`twine check`).
2. The publish job uploads them to PyPI with `pypa/gh-action-pypi-publish` through Trusted Publishing: GitHub's OIDC
   token, in the `pypi` environment, is exchanged for a short-lived upload token, so no API token exists to store.

The PyPI side is configured once, by hand, as a trusted publisher for this repository, this workflow and the `pypi`
environment.

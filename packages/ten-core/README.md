# TEN Core 9.0.0 (TEN V9 Final)

Provider-independent Core, capability model, TUEL, and Provider Compatibility
Layer. This package has no GUI, QEMU, or provider-mandatory dependencies.

- `ProviderCapabilities` records available/degraded/manual/unavailable/unknown
  features and actual resources without provider-name assumptions.
- `Tuel` executes real subprocesses with timeout, cancellation, session
  association, output, and diagnostics.
- `ProviderRegistry` and `TenCore` delegate through one adapter contract.
- `NotebookProviderAdapter` represents manual notebook execution honestly.
- `SSHProviderAdapter` uses an installed system `ssh` client and safely quotes
  remote arguments; absence of SSH is reported as unavailable.

Install this package before `ten-runtime` or `ten-controller` from the source
checkout (the modules inside are still imported as `tek_*` for compatibility). Run `python -m pytest` in this directory for its unit tests.

# Offline terminal installation

Use CPython 3.14 or 3.15 in a fresh virtual environment. From a checkout that
includes the terminal workspace, install the core package and inspect the command.

```console
python -m pip install .
python -m pip check
tksbrokerapi --version
tksbrokerapi shell --help
tksbrokerapi shell --demo
```

The line demo uses the standard library and synthetic data. It requires a
terminal on both input and output. Type `help`, `overview` and `exit` at the
prompt. No token, broker account or full-screen toolkit is required.

Redirected `shell --help` works without a terminal. Redirected `shell --demo`
returns status 2 before opening a session. For an unavailable or incompatible
workspace, install the complete candidate containing both the CLI and the
workspace. The command never installs dependencies at startup.

The toolkit selection is pending. No full-screen extra is currently supported.

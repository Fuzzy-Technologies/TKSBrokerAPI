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

The standard-library demo opens a full-screen workspace on supported terminals.
Press F1 for help, use Tab to complete commands and type `exit` to return to
your shell. Run `tksbrokerapi shell --demo --line` for plain text. Both modes
require an interactive terminal on input and output. All data is synthetic.
No token or broker account is required.

Redirected `shell --help` works without a terminal. Redirected `shell --demo`
returns status 2 before opening a session. For an unavailable or incompatible
workspace, install the complete candidate containing both the CLI and the
workspace. The command never installs dependencies at startup.

Selection of an optional UI toolkit is pending. This demo needs no UI extras.

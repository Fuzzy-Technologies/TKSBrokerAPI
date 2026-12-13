"""Verify what pytest actually imports while testing an installed distribution."""

import sysconfig
from importlib.metadata import distribution
from pathlib import Path

import pytest

import tksbrokerapi
from tksbrokerapi import TKSBrokerAPI


@pytest.mark.parametrize("module, filename", [(tksbrokerapi, "__init__.py"), (TKSBrokerAPI, "TKSBrokerAPI.py")])
def test_InstalledOrigin(module, filename):
    """Reject source-tree imports even when pytest configuration adds the checkout to sys.path."""

    package = distribution("tksbrokerapi")
    relative = f"tksbrokerapi/{filename}"
    expected = Path(sysconfig.get_path("purelib")).resolve(strict=True) / relative

    assert relative in {file.as_posix() for file in package.files}
    assert package.locate_file(relative).resolve(strict=True) == expected
    assert Path(module.__file__).resolve(strict=True) == expected

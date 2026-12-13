# -*- coding: utf-8 -*-
# Author: Timur Gilmullin

# Build with GitHub Actions.


import os
from pathlib import Path
import re

from setuptools import find_packages, setup

# Read the single literal version assignment without importing the package or running its code.
verPath = Path(__file__).parent / "tksbrokerapi" / "_version.py"
versionMatch = re.fullmatch(r"""__version__\s*=\s*(["'])([0-9]+\.[0-9]+)\1""", verPath.read_text(encoding="utf-8").strip())

if versionMatch is None:
    raise ValueError("Expected a single __version__ assignment with a quoted major.minor value")

moduleVer = versionMatch.group(2)

devStatus = "4 - Beta"  # Default development status.

VERSION_OFFSET = 200  # Offset for the build number.

# Determine if the build is running inside a CI environment (GitHub Actions):
if "GITHUB_RUN_NUMBER" in os.environ and "GITHUB_REF" in os.environ:
    print("This is GitHub Actions build")
    print("GITHUB_RUN_NUMBER = {}".format(os.environ["GITHUB_RUN_NUMBER"]))
    print("GITHUB_REF = {}".format(os.environ["GITHUB_REF"]))

    # Extract the branch/tag name from GITHUB_REF (e.g., refs/heads/branch-name):
    branchName = os.environ["GITHUB_REF"].split("/")[-1]

    # Generate the version based on the branch name and build number:
    moduleVer += ".{}{}".format(
        "" if "release" in branchName or branchName == "master" else "dev",
        int(os.environ["GITHUB_RUN_NUMBER"]) + VERSION_OFFSET,
    )

    # Update the development status for release branches:
    devStatus = "5 - Production/Stable" if "release" in branchName or branchName == "master" else devStatus

else:
    print("This is a local build")

    moduleVer += ".dev0"  # For local builds, use the dev0 suffix.

# Print the determined version for the build
print("TKSBrokerAPI build version = {}".format(moduleVer))

# Save current build version to file for Docker step:
with open(".version", "w") as fH:
    fH.write(moduleVer.strip() + "\n")

# Read dependencies from `requirements.txt`:
with open("requirements.txt", "r", encoding="utf-8") as f:
    installRequires = [line.strip() for line in f if line.strip() and not line.startswith("#")]

# Configure setuptools for the TKSBrokerAPI project:
setup(
    python_requires=">=3.12,<3.14",  # The legacy chart stack supports these Python minors.

    name="tksbrokerapi",

    version=moduleVer,  # Include the dynamically generated version.

    description="Python library and command-line client for the T-Invest REST API, with production and sandbox support.",

    long_description=(
        "![TKSBrokerAPI Logo]"
        "(https://raw.githubusercontent.com/Fuzzy-Technologies/TKSBrokerAPI/master/docs/media/TKSBrokerAPI-Logo.png)\n\n"
        "*By [Fuzzy Technologies](https://fuzzy-technologies.com/)*\n\n"
        "**English documentation**\n\n"
        "- [README and examples](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/README_EN.md)\n"
        "- [API reference](https://fuzzy-technologies.com/TKSBrokerAPI/docs/tksbrokerapi/TKSBrokerAPI.html)\n"
        "- [Release notes](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/CHANGELOG_EN.md)\n\n"
        "**Документация на русском**\n\n"
        "- [README и примеры](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/README.md)\n"
        "- [Справочник API](https://fuzzy-technologies.com/TKSBrokerAPI/docs/tksbrokerapi/TKSBrokerAPI.html)\n"
        "- [История изменений](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/CHANGELOG.md)\n"
    ),

    long_description_content_type="text/markdown",

    license="Apache-2.0",

    license_files=["LICENSE"],

    author="Timur Gilmullin",

    author_email="tim55667757@gmail.com",

    url="https://github.com/Fuzzy-Technologies/TKSBrokerAPI",

    download_url="https://github.com/Fuzzy-Technologies/TKSBrokerAPI/releases",

    entry_points={"console_scripts": ["tksbrokerapi=tksbrokerapi.TKSBrokerAPI:Main"]},

    classifiers=[
        "Development Status :: {}".format(devStatus),
        "Environment :: Console",
        "Intended Audience :: Financial and Insurance Industry",
        "Topic :: Utilities",
        "License :: OSI Approved :: Apache Software License",
        "Natural Language :: English",
        "Programming Language :: Python :: 3",
    ],  # Classifiers are based on PyPI specifications: https://pypi.org/classifiers/

    keywords=[
        "history",
        "csv",
        "stock",
        "prices",
        "candlesticks",
        "statistics",
        "cli",
        "client",
        "rest",
        "rest-api",
        "api-client",
        "trading-api",
        "trading",
        "trading-platform",
        "trade",
        "tinkoff",
        "tinkoff-api",
        "python-api",
        "openapi",
        "platform",
    ],

    install_requires=installRequires,  # Load dependencies from `requirements.txt`.

    packages=find_packages(),  # Automatically find packages in the project.

    include_package_data=True,  # Automatically include files from `MANIFEST.in`.

    zip_safe=True,
)

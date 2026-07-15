"""Bundle Linux Python 3.13 dependencies for Flex Consumption deployment."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

from common import ROOT, AutomationError, log, main_guard


def _uv_executable() -> Path:
    executable_name = "uv.exe" if os.name == "nt" else "uv"
    adjacent = Path(sys.executable).with_name(executable_name)
    if adjacent.is_file():
        return adjacent
    installed = shutil.which("uv")
    if installed:
        return Path(installed)

    tool_env = ROOT / ".azure" / "package-tools"
    tool_python = (
        tool_env / "Scripts" / "python.exe"
        if os.name == "nt"
        else tool_env / "bin" / "python"
    )
    tool_uv = tool_python.with_name(executable_name)
    if not tool_uv.is_file():
        log("Installing uv into an isolated packaging environment")
        venv.EnvBuilder(with_pip=True, clear=True).create(tool_env)
        completed = subprocess.run(
            [str(tool_python), "-m", "pip", "install", "uv>=0.8,<1"],
            check=False,
        )
        if completed.returncode != 0 or not tool_uv.is_file():
            raise AutomationError("Unable to install the uv packaging tool")
    return tool_uv


def action() -> None:
    source = ROOT / "src" / "mcp_server"
    requirements = source / "requirements.txt"
    package_root = source / ".python_packages"
    target = package_root / "lib" / "site-packages"
    if not requirements.is_file():
        raise AutomationError(f"Function requirements file is missing: {requirements}")

    shutil.rmtree(package_root, ignore_errors=True)
    target.mkdir(parents=True, exist_ok=True)
    command = [
        str(_uv_executable()),
        "pip",
        "install",
        "--target",
        str(target),
        "--python-platform",
        "x86_64-manylinux_2_17",
        "--python-version",
        "3.13",
        "--no-compile",
        "--requirement",
        str(requirements),
    ]
    completed = subprocess.run(command, check=False)
    if completed.returncode != 0:
        raise AutomationError(
            "Unable to bundle Linux Python 3.13 dependencies for the Function App"
        )
    log(f"Bundled Function dependencies under {target.relative_to(ROOT)}")


if __name__ == "__main__":
    main_guard(action)
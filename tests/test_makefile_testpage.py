#!/usr/bin/env python3
"""Verify that the Makefile generates and installs testpage.pdf cleanly."""

import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

STUB_CC = """#!/bin/sh
out=""
while [ "$#" -gt 0 ]; do
  if [ "$1" = "-o" ]; then
    shift
    out="$1"
  fi
  shift
done
if [ -z "$out" ]; then
  echo "stub cc: missing -o" >&2
  exit 2
fi
printf 'stub binary\\n' > "$out"
"""

STUB_GS_OK = """#!/bin/sh
out=""
src=""
for arg in "$@"; do
  case "$arg" in
    -sOutputFile=*) out="${arg#-sOutputFile=}" ;;
    -*) ;;
    *) src="$arg" ;;
  esac
done
printf '%s\\n' "$@" > "${GS_LOG:?}"
if [ -z "$out" ] || [ ! -s "$src" ]; then
  exit 2
fi
printf '%%PDF-1.4\\n%%%%stub from %s\\n' "$src" > "$out"
"""

STUB_GS_FAIL = """#!/bin/sh
for arg in "$@"; do
  case "$arg" in
    -sOutputFile=*) printf 'partial' > "${arg#-sOutputFile=}" ;;
  esac
done
exit 1
"""

STUB_GS_EMPTY = """#!/bin/sh
for arg in "$@"; do
  case "$arg" in
    -sOutputFile=*) : > "${arg#-sOutputFile=}" ;;
  esac
done
exit 0
"""

STUB_GS_FORBIDDEN = """#!/bin/sh
echo "stub gs: should not have been called" >&2
exit 99
"""

STUB_NOOP = """#!/bin/sh
exit 0
"""


def write_executable(path: Path, content: str) -> None:
    path.write_text(content)
    path.chmod(0o755)


def run_make(args: list[str], cwd: Path, env: dict[str, str], check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["make", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"make {' '.join(args)} failed with {result.returncode}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result


def stage_tree(work: Path, gs_script: str) -> tuple[Path, Path, dict[str, str]]:
    src = work / "src"
    src.mkdir()
    shutil.copy2(ROOT / "Makefile", src / "Makefile")
    shutil.copy2(ROOT / "testpage.ps", src / "testpage.ps")
    shutil.copy2(ROOT / "hplip-printer-app.1", src / "hplip-printer-app.1")
    shutil.copy2(ROOT / "hplip-printer-app.service", src / "hplip-printer-app.service")
    shutil.copy2(ROOT / "HP", src / "HP")
    (src / "scripts").mkdir()
    shutil.copy2(
        ROOT / "scripts" / "hplip-plugin-state.sh",
        src / "scripts" / "hplip-plugin-state.sh",
    )
    for name in (
        "hplip-printer-app.c",
        "hplip-plugin-verify.c",
        "hplip-plugin-verify.h",
        "hplip-download-policy.c",
        "hplip-download-policy.h",
        "hplip-plugin-arch.c",
        "hplip-plugin-arch.h",
    ):
        (src / name).write_text("/* stub */\n")

    bins = work / "bin"
    bins.mkdir()
    write_executable(bins / "cc", STUB_CC)
    write_executable(bins / "gs", gs_script)
    write_executable(bins / "pkg-config", STUB_NOOP)
    write_executable(bins / "cups-config", STUB_NOOP)

    gs_log = work / "gs.args"
    env = os.environ.copy()
    env["PATH"] = f"{bins}:{env.get('PATH', '')}"
    env["CC"] = str(bins / "cc")
    env["GS_LOG"] = str(gs_log)
    return src, gs_log, env


class MakefileTestPageTests(unittest.TestCase):
    def test_default_make_install_builds_and_installs_testpage_pdf(self):
        source = (ROOT / "hplip-printer-app.c").read_text()
        match = re.search(r'^#define TESTPAGE "([^"]+)"', source, re.MULTILINE)
        self.assertIsNotNone(match)
        expected_name = match.group(1)
        self.assertEqual(expected_name, "testpage.pdf")

        with tempfile.TemporaryDirectory(prefix="hp-make-testpage-") as tmp:
            work = Path(tmp)
            src, gs_log, env = stage_tree(work, STUB_GS_OK)
            dest = work / "dest"

            run_make(["-j2"], cwd=src, env=env)
            built = src / expected_name
            self.assertTrue(built.is_file())
            self.assertTrue(built.read_bytes().startswith(b"%PDF-"))
            self.assertFalse((src / f"{expected_name}.tmp").exists())
            self.assertEqual(
                gs_log.read_text().splitlines(),
                [
                    "-q",
                    "-dSAFER",
                    "-dBATCH",
                    "-dNOPAUSE",
                    "-sDEVICE=pdfwrite",
                    f"-sOutputFile={expected_name}.tmp",
                    "testpage.ps",
                ],
            )

            run_make(["install", f"DESTDIR={dest}", "unitdir="], cwd=src, env=env)
            installed = dest / "usr/share/hplip-printer-app" / expected_name
            self.assertTrue(installed.is_file())
            self.assertEqual(installed.read_bytes(), built.read_bytes())
            self.assertEqual(stat.S_IMODE(installed.stat().st_mode), 0o644)
            self.assertFalse((dest / "usr/share/hplip-printer-app/testpage.ps").exists())
            self.assertFalse((dest / "usr/bin" / expected_name).exists())

            run_make(["clean"], cwd=src, env=env)
            self.assertFalse(built.exists())
            self.assertFalse((src / "hplip-printer-app").exists())
            self.assertTrue((src / "testpage.ps").is_file())

    def test_direct_make_install_generates_testpage_pdf(self):
        with tempfile.TemporaryDirectory(prefix="hp-make-direct-") as tmp:
            work = Path(tmp)
            src, _, env = stage_tree(work, STUB_GS_OK)
            dest = work / "dest"

            run_make(["-j2", "install", f"DESTDIR={dest}", "unitdir="], cwd=src, env=env)
            installed = dest / "usr/share/hplip-printer-app/testpage.pdf"
            self.assertTrue(installed.is_file())
            self.assertTrue(installed.read_bytes().startswith(b"%PDF-"))
            self.assertEqual(stat.S_IMODE(installed.stat().st_mode), 0o644)

    def test_oci_make_install_installs_testpage_pdf(self):
        with tempfile.TemporaryDirectory(prefix="hp-make-oci-") as tmp:
            work = Path(tmp)
            src, _, env = stage_tree(work, STUB_GS_OK)
            dest = work / "dest"

            run_make(["-j2", "HPLIP_OCI=1"], cwd=src, env=env)
            run_make(
                ["HPLIP_OCI=1", f"DESTDIR={dest}", "unitdir=", "install"],
                cwd=src,
                env=env,
            )
            installed = dest / "usr/share/hplip-printer-app/testpage.pdf"
            self.assertTrue(installed.is_file())
            self.assertEqual(stat.S_IMODE(installed.stat().st_mode), 0o644)

    def test_failed_or_empty_gs_leaves_no_partial_testpage(self):
        for label, gs_script in (("nonzero", STUB_GS_FAIL), ("empty", STUB_GS_EMPTY)):
            with self.subTest(mode=label):
                with tempfile.TemporaryDirectory(prefix="hp-make-fail-") as tmp:
                    work = Path(tmp)
                    src, _, env = stage_tree(work, gs_script)
                    result = run_make(["testpage.pdf"], cwd=src, env=env, check=False)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse((src / "testpage.pdf").exists())
                    self.assertFalse((src / "testpage.pdf.tmp").exists())

    def test_snap_build_skips_testpage_pdf_and_gs(self):
        with tempfile.TemporaryDirectory(prefix="hp-make-snap-") as tmp:
            work = Path(tmp)
            src, _, env = stage_tree(work, STUB_GS_FORBIDDEN)
            dest = work / "dest"

            run_make(["-j2", "SNAP=1"], cwd=src, env=env)
            run_make(
                ["SNAP=1", f"DESTDIR={dest}", "unitdir=", "install"],
                cwd=src,
                env=env,
            )
            self.assertFalse((src / "testpage.pdf").exists())
            self.assertFalse((dest / "usr/share/hplip-printer-app/testpage.pdf").exists())
            self.assertFalse((dest / "usr/share/hplip-printer-app/testpage.ps").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)

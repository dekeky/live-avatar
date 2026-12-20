"""Disable the upstream per-step profiling barriers on supported FlashHead revisions."""
import shutil
import subprocess
import sys
from pathlib import Path


def prepare(root: Path):
    patch = Path(__file__).resolve().with_name("flashhead-timing.patch")
    source = root / "flash_head/src/pipeline/flash_head_pipeline.py"
    if not source.is_file() or not shutil.which("git"):
        print("FlashHead timing patch skipped. Backend will use the original profiling settings.")
        return
    command = ["git", "-C", str(root), "apply"]
    if subprocess.run([*command, "--reverse", "--check", str(patch)], capture_output=True).returncode == 0:
        return
    if subprocess.run([*command, "--check", str(patch)], capture_output=True).returncode:
        print("FlashHead timing patch skipped. The current upstream version differs.")
        return
    subprocess.run([*command, str(patch)], check=True)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]).resolve())

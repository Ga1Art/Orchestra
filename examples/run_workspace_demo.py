"""Disposable Git-only demonstration: scripted producers, not AI or sandbox."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess

from orchestra.workspaces import GitWorkspaceManager


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args()
    cache = (Path(__file__).resolve().parents[1] / ".cache").resolve()
    directory = args.run_dir.resolve()
    if (not cache.is_dir() or directory == cache or not directory.is_relative_to(cache)
            or not directory.parent.is_dir()):
        parser.error("--run-dir must be a new path within the existing workspace/.cache")
    if os.path.lexists(args.run_dir):
        raise FileExistsError(str(args.run_dir))
    directory.mkdir(exist_ok=False)
    repo, owned = directory / "source", directory / "managed"
    repo.mkdir()
    owned.mkdir()
    git_executable = shutil.which("git")
    if git_executable is None or Path(git_executable).suffix.lower() in (".cmd", ".bat"):
        raise RuntimeError("native Git is unavailable")
    def git(*argv):
        result = subprocess.run(
            [git_executable, "-c", "core.autocrlf=false", "-c", "core.eol=lf", *argv],
            cwd=repo, shell=False, stdin=subprocess.DEVNULL, capture_output=True,
            timeout=30, check=True,
        )
        return result.stdout
    git("init")
    (repo / "source.txt").write_bytes(b"committed baseline\n")
    git("add", "--", "source.txt")
    git("-c", "user.name=Orchestra Demo", "-c", "user.email=demo@example.invalid",
        "commit", "-m", "Disposable demonstration baseline")
    head = git("rev-parse", "HEAD")
    index = (repo / ".git/index").read_bytes()
    (repo / "source.txt").write_bytes(b"dirty source is not copied\n")
    sentinel = repo / "sentinel-untracked.txt"
    sentinel.write_bytes(b"source sentinel\n")
    manager = GitWorkspaceManager(repo, owned, git_executable)
    first, second = manager.prepare(owned / "producer-one"), manager.prepare(owned / "producer-two")
    if first.status != "prepared" or second.status != "prepared":
        print(f"blocked: {first.errors} {second.errors}")
        return 1
    assert first.workspace.baseline == second.workspace.baseline
    assert not (first.workspace.path / sentinel.name).exists()
    assert (first.workspace.path / "source.txt").read_bytes() == b"committed baseline\n"
    (first.workspace.path / "source.txt").write_bytes(b"scripted first producer\r\n")
    (second.workspace.path / "added.bin").write_bytes(b"\x00\xffscripted second producer")
    exported_one = manager.export(first.workspace, ("source.txt",), export_dir=owned / "candidate-one")
    exported_two = manager.export(second.workspace, ("added.bin",), export_dir=owned / "candidate-two")
    assert git("rev-parse", "HEAD") == head
    assert (repo / ".git/index").read_bytes() == index
    assert (repo / "source.txt").read_bytes() == b"dirty source is not copied\n"
    assert sentinel.read_bytes() == b"source sentinel\n"
    print("Scripted Git API demo; no AI invocation or technical sandbox")
    print(f"first={exported_one.status} manifest={exported_one.manifest} errors={exported_one.errors}")
    print(f"second={exported_two.status} manifest={exported_two.manifest} errors={exported_two.errors}")
    print(f"Source HEAD/index/files preserved; artifacts retained in {directory}")
    return 0 if exported_one.status == exported_two.status == "exported" else 1


if __name__ == "__main__":
    raise SystemExit(main())

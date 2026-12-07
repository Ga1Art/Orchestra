"""Git-only worktree preparation and reviewable raw-byte candidate export.

This module is not a sandbox. Repositories/configuration are trusted, and any
producer must be stopped before export. No cleanup or apply operation is offered.
"""

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

from .providers.codex import _stop_process


_LIMIT = 8 * 1024 * 1024
_TOTAL = 64 * 1024 * 1024
_PROTECTED = {".git", ".codex", ".agents", ".aws"}


@dataclass(frozen=True)
class GitWorkspace:
    repo: Path
    path: Path
    baseline: str


@dataclass(frozen=True)
class WorkspaceResult:
    status: str
    workspace: GitWorkspace | None
    errors: tuple[str, ...]


@dataclass(frozen=True)
class CandidateChange:
    path: str
    action: str
    sha256: str | None
    size: int
    content_file: str | None


@dataclass(frozen=True)
class ExportResult:
    status: str
    manifest: Path | None
    changes: tuple[CandidateChange, ...]
    errors: tuple[str, ...]


class _Blocked(Exception):
    pass


def _text(value, name):
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str")
    if not value or "\0" in value:
        raise ValueError(f"invalid {name}")
    try:
        value.encode("utf-8")
    except UnicodeError as error:
        raise ValueError(f"{name} must be UTF-8") from error


def _path(value, name):
    if not isinstance(value, Path):
        raise TypeError(f"{name} must be Path")
    try:
        _text(str(value), name)
        return value.resolve()
    except (OSError, RuntimeError) as error:
        raise ValueError(f"invalid {name}: {error}") from error


def _parts(path):
    return tuple(os.path.normcase(p) for p in path.parts)


def _inside(path, parent):
    a, b = _parts(path), _parts(parent)
    return a[:len(b)] == b


def _overlap(a, b):
    return _inside(a, b) or _inside(b, a)


def _relative(value):
    _text(value, "relative path")
    components = value.split("/")
    if "\\" in value or ":" in value or any(p in ("", ".", "..") for p in components):
        raise ValueError("unsafe relative path")
    if any(p.casefold() in _PROTECTED for p in components):
        raise ValueError("protected path component")
    return components


def _safe_name(value):
    parts = _relative(value)
    for part in parts:
        lowered = part.casefold()
        if (lowered == ".env" or (lowered.startswith(".env.") and lowered != ".env.example")
                or lowered.endswith((".pem", ".key"))):
            raise ValueError("secret-like filenames are unsupported")


def _nul(data):
    if data and not data.endswith(b"\0"):
        raise _Blocked("truncated Git NUL protocol")
    return data[:-1].split(b"\0") if data else []


def _utf8(data):
    try:
        return data.decode("utf-8")
    except UnicodeError as error:
        raise _Blocked("Git path/protocol is not UTF-8") from error


def _oid(value):
    if not re.fullmatch(r"[0-9a-fA-F]+", value):
        raise _Blocked("invalid Git object ID")
    return value.lower()


def _regular(path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
            or not stat.S_ISREG(info.st_mode) or info.st_nlink > 1):
        raise _Blocked("links, reparse points, hardlinks and special files are unsupported")
    return info


class GitWorkspaceManager:
    def __init__(self, repo: Path, allowed_root: Path,
                 git_executable: str = "git", timeout_seconds: float = 30.0):
        self.repo = _path(repo, "repo")
        self.allowed_root = _path(allowed_root, "allowed_root")
        if not self.repo.is_dir() or not self.allowed_root.is_dir():
            raise ValueError("repo and allowed_root must exist as directories")
        if _inside(self.repo, self.allowed_root):
            raise ValueError("allowed_root cannot equal repo or be its ancestor")
        if any(p.casefold() in _PROTECTED for p in self.allowed_root.parts):
            raise ValueError("allowed_root is protected")
        _text(git_executable, "git_executable")
        if Path(git_executable).suffix.lower() in (".cmd", ".bat"):
            raise ValueError("batch Git launchers are forbidden")
        resolved = shutil.which(git_executable)
        if resolved is None and Path(git_executable).is_file():
            resolved = git_executable
        if resolved is not None and Path(resolved).suffix.lower() in (".cmd", ".bat"):
            raise ValueError("batch Git launchers are forbidden")
        self._git = str(Path(resolved).resolve()) if resolved else None
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
            raise TypeError("timeout_seconds must be int/float")
        try:
            valid = math.isfinite(timeout_seconds) and timeout_seconds > 0
        except OverflowError:
            valid = False
        if not valid:
            raise ValueError("timeout_seconds must be positive and finite")
        self.timeout_seconds = timeout_seconds
        self._baseline = None
        self._tree = None
        self._owned = None
        self._counter = 0
        self._issued = {}

    def _destination(self, value, name):
        path = _path(value, name)
        if os.path.lexists(value) or path.exists():
            raise FileExistsError(str(path))
        if not path.parent.is_dir() or not _inside(path, self.allowed_root):
            raise ValueError(f"{name} requires an existing parent within allowed_root")
        if _overlap(path, self.repo) and not _inside(path, self.repo):
            raise ValueError("destination intersects repository")
        if any(p.casefold() in _PROTECTED for p in path.parts):
            raise ValueError("protected destination")
        if self._owned is not None and _overlap(path, self._owned):
            raise ValueError("destination intersects manager metadata")
        for workspace, _metadata, _gitdir in self._issued.values():
            if _overlap(path, workspace.path):
                raise ValueError("destination intersects prepared worktree")
        return path

    def _initialize(self):
        if self._git is None:
            raise _Blocked("Git executable is unavailable")
        if self._owned is None:
            self._owned = Path(tempfile.mkdtemp(prefix="orchestra-git-", dir=self.allowed_root))
            (self._owned / "hooks").mkdir()

    def _command(self, cwd, *arguments, allowed_codes=(0,)):
        self._initialize()
        self._counter += 1
        stdout_path = self._owned / f"{self._counter:06d}.stdout"
        stderr_path = self._owned / f"{self._counter:06d}.stderr"
        errors, timed_out = [], False
        argv = [self._git, "-c", f"core.hooksPath={self._owned / 'hooks'}",
                "-c", "core.autocrlf=false", "-c", "core.eol=lf", *arguments]
        with stdout_path.open("xb") as stdout, stderr_path.open("xb") as stderr:
            process = subprocess.Popen(argv, cwd=cwd, shell=False, stdin=subprocess.DEVNULL,
                                       stdout=stdout, stderr=stderr,
                                       start_new_session=(os.name != "nt"))
            try:
                process.wait(timeout=self.timeout_seconds)
            except subprocess.TimeoutExpired:
                timed_out = True
                errors.append("Git command timed out")
                _stop_process(process, errors)
        captured = []
        for path in (stdout_path, stderr_path):
            with path.open("rb") as stream:
                data = stream.read(_LIMIT + 1)
            if len(data) > _LIMIT:
                errors.append(f"Git {path.suffix} exceeded 8 MiB")
            captured.append(data[:_LIMIT])
        if errors or timed_out or process.returncode not in allowed_codes:
            diagnostic = captured[1].decode("utf-8", errors="replace")
            raise _Blocked(f"Git exit={process.returncode}: {'; '.join(errors)} {diagnostic}")
        return captured[0], process.returncode

    def _source(self):
        top, _ = self._command(self.repo, "rev-parse", "--show-toplevel")
        common, _ = self._command(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        gitdir, _ = self._command(self.repo, "rev-parse", "--absolute-git-dir")
        if (_path(Path(_utf8(top).strip()), "Git toplevel") != self.repo
                or not (self.repo / ".git").is_dir()
                or (self.repo / ".git").is_symlink()
                or _path(Path(_utf8(common).strip()), "Git common dir") != (self.repo / ".git").resolve()
                or _path(Path(_utf8(gitdir).strip()), "Git dir") != (self.repo / ".git").resolve()):
            raise _Blocked("source must be an ordinary repository root, not bare/linked")
        if _inside(self.allowed_root, self.repo):
            _output, code = self._command(self.repo, "check-ignore", "--quiet", "--",
                                          str(self.allowed_root), allowed_codes=(0, 1))
            if code != 0:
                raise _Blocked("allowed_root inside repo must be ignored by Git")

    def _baseline_tree(self):
        data, _ = self._command(self.repo, "ls-tree", "-r", "-z", self._baseline)
        tree = {}
        for entry in _nul(data):
            try:
                header, raw_name = entry.split(b"\t", 1)
                mode, kind, oid = header.split(b" ")
                name = _utf8(raw_name)
                _safe_name(name)
                if mode not in (b"100644", b"100755") or kind != b"blob":
                    raise _Blocked("baseline contains unsupported file mode/type")
                if name in tree:
                    raise _Blocked("duplicate baseline path")
                tree[name] = (_utf8(mode), _oid(_utf8(oid)))
            except ValueError as error:
                raise _Blocked(f"invalid/unsupported baseline path: {error}") from error
        return tree

    def _identity(self, workspace, metadata=None, gitdir=None):
        root_link = workspace.path / ".git"
        _regular(root_link)
        current_metadata = root_link.read_bytes()
        if metadata is not None and current_metadata != metadata:
            raise _Blocked("worktree .git metadata was changed")
        top, _ = self._command(workspace.path, "rev-parse", "--show-toplevel")
        common, _ = self._command(workspace.path, "rev-parse", "--path-format=absolute", "--git-common-dir")
        actual_gitdir, _ = self._command(workspace.path, "rev-parse", "--absolute-git-dir")
        head, _ = self._command(workspace.path, "rev-parse", "--verify", "HEAD^{commit}")
        actual_gitdir = Path(_utf8(actual_gitdir).strip()).resolve()
        if (Path(_utf8(top).strip()).resolve() != workspace.path
                or Path(_utf8(common).strip()).resolve() != (self.repo / ".git").resolve()
                or _oid(_utf8(head).strip()) != workspace.baseline
                or (gitdir is not None and actual_gitdir != gitdir)):
            raise _Blocked("worktree Git identity mismatch")
        records, _ = self._command(self.repo, "worktree", "list", "--porcelain", "-z")
        found = False
        for record in records.split(b"\0\0"):
            fields = record.split(b"\0")
            if fields and fields[0].startswith(b"worktree "):
                registered = Path(_utf8(fields[0][9:])).resolve()
                if registered == workspace.path:
                    found = b"detached" in fields and f"HEAD {workspace.baseline}".encode() in fields
        if not found:
            raise _Blocked("worktree registration or detached baseline mismatch")
        return current_metadata, actual_gitdir

    def prepare(self, workspace_dir: Path) -> WorkspaceResult:
        destination = self._destination(workspace_dir, "workspace_dir")
        try:
            self._source()
            if self._baseline is None:
                raw, _ = self._command(self.repo, "rev-parse", "--verify", "HEAD^{commit}")
                self._baseline = _oid(_utf8(raw).strip())
            tree = self._baseline_tree()
            self._command(self.repo, "worktree", "add", "--detach", str(destination), self._baseline)
            workspace = GitWorkspace(self.repo, destination, self._baseline)
            metadata, gitdir = self._identity(workspace)
            self._tree = tree
            self._issued[id(workspace)] = (workspace, metadata, gitdir)
            return WorkspaceResult("prepared", workspace, ())
        except (OSError, ValueError, _Blocked) as error:
            return WorkspaceResult("blocked", None, (str(error),))

    def _scopes(self, scopes, workspace):
        if not isinstance(scopes, tuple):
            raise TypeError("scopes must be tuple")
        resolved = []
        for scope in scopes:
            _relative(scope)
            path = (workspace.path / scope).resolve()
            if not _inside(path, workspace.path):
                raise ValueError("scope escapes worktree")
            if any(_overlap(path, previous) for previous in resolved):
                raise ValueError("overlapping scopes")
            resolved.append(path)

    @staticmethod
    def _covered(name, scopes):
        parts = tuple(os.path.normcase(p) for p in name.split("/"))
        return any(parts[:len(scope.split("/"))] == tuple(os.path.normcase(p) for p in scope.split("/"))
                   for scope in scopes)

    def _files(self, workspace):
        files = {}
        def walk(directory, relative):
            for entry in os.scandir(directory):
                name = f"{relative}/{entry.name}" if relative else entry.name
                if name == ".git":
                    continue
                _safe_name(name)
                # Windows DirEntry.stat may omit st_nlink; lstat queries the file.
                info = Path(entry.path).lstat()
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    raise _Blocked("symlink/junction/reparse entry is unsupported")
                if stat.S_ISDIR(info.st_mode):
                    walk(Path(entry.path), name)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    files[name] = (Path(entry.path), info)
                else:
                    raise _Blocked("special file or hardlink is unsupported")
        walk(workspace.path, "")
        return files

    def _index(self, workspace, scopes):
        changed, _ = self._command(workspace.path, "diff", "--cached", "--name-only",
                                   "--no-renames", "-z", workspace.baseline, "--")
        for raw in _nul(changed):
            name = _utf8(raw)
            _safe_name(name)
            if not self._covered(name, scopes):
                raise _Blocked(f"staged change outside scopes: {name}")
        index, _ = self._command(workspace.path, "ls-files", "--stage", "-z")
        for entry in _nul(index):
            try:
                header, raw = entry.split(b"\t", 1)
                mode, oid, stage = header.split(b" ")
                name = _utf8(raw)
                _safe_name(name)
                _oid(_utf8(oid))
                if stage != b"0" or mode not in (b"100644", b"100755"):
                    raise _Blocked("unsupported index stage/mode")
                if name in self._tree and _utf8(mode) != self._tree[name][0]:
                    raise _Blocked("staged file mode change is unsupported")
            except ValueError as error:
                raise _Blocked(f"invalid index protocol: {error}") from error

    def export(self, workspace: GitWorkspace, scopes: tuple[str, ...], *, export_dir: Path) -> ExportResult:
        if not isinstance(workspace, GitWorkspace):
            raise TypeError("workspace must be GitWorkspace")
        destination = self._destination(export_dir, "export_dir")
        self._scopes(scopes, workspace)
        issued = self._issued.get(id(workspace))
        if issued is None or issued[0] is not workspace:
            return ExportResult("blocked", None, (), ("workspace was not issued by this manager",))
        try:
            self._identity(workspace, issued[1], issued[2])
            self._index(workspace, scopes)
            files = self._files(workspace)
            contents, changes, total = {}, [], 0
            for name in sorted(set(self._tree) | set(files)):
                current = None
                if name in files:
                    path, info = files[name]
                    _regular(path)
                    if info.st_size > _LIMIT:
                        raise _Blocked(f"file exceeds 8 MiB: {name}")
                    with path.open("rb") as stream:
                        current = stream.read(_LIMIT + 1)
                    if len(current) > _LIMIT:
                        raise _Blocked(f"file exceeds 8 MiB: {name}")
                if name in self._tree:
                    mode, oid = self._tree[name]
                    if current is not None and os.name != "nt":
                        actual_mode = "100755" if files[name][1].st_mode & 0o111 else "100644"
                        if actual_mode != mode:
                            raise _Blocked(f"file mode change is unsupported: {name}")
                    baseline, _ = self._command(self.repo, "cat-file", "blob", oid)
                    if current == baseline:
                        continue
                    action = "deleted" if current is None else "modified"
                else:
                    action = "added"
                if not self._covered(name, scopes):
                    raise _Blocked(f"change outside scopes: {name}")
                if current is None:
                    change = CandidateChange(name, action, None, 0, None)
                else:
                    total += len(current)
                    if total > _TOTAL:
                        raise _Blocked("candidate aggregate exceeds 64 MiB")
                    content_file = f"files/{len(contents):06d}.bin"
                    contents[content_file] = current
                    change = CandidateChange(name, action, hashlib.sha256(current).hexdigest(),
                                             len(current), content_file)
                changes.append(change)
            destination.mkdir(exist_ok=False)
            (destination / "files").mkdir()
            for name, content in contents.items():
                (destination / name).write_bytes(content)
            manifest = destination / "manifest.json"
            data = dict(schema_version=1, repo=str(self.repo), workspace=str(workspace.path),
                        baseline=workspace.baseline, scopes=list(scopes),
                        changes=[asdict(c) for c in changes])
            manifest.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
            return ExportResult("exported", manifest, tuple(changes), ())
        except (OSError, ValueError, _Blocked) as error:
            return ExportResult("blocked", None, (), (str(error),))

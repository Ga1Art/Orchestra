"""Review and explicitly approved, guarded application of raw Git candidates.

Trusted operators must stop producers/editors. This is not a hostile-process
sandbox or a crash-safe multi-file transaction. Evidence commands are never run.
"""

from dataclasses import asdict, dataclass
import difflib
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile

from .workspaces import GitWorkspaceManager


_LIMIT = 8 * 1024 * 1024
_TOTAL = 64 * 1024 * 1024
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_CHANGE_FIELDS = {"path", "action", "sha256", "size", "content_file"}
_PLAN_CHANGE_FIELDS = {"path", "action", "before_sha256", "before_size", "before_file",
    "after_sha256", "after_size", "after_file", "mode", "diff_kind", "diff", "diff_truncated"}
_PLAN_FIELDS = {"schema_version", "source_repo", "candidate_dir", "baseline", "branch",
                "index_sha256", "candidate_digest", "check_evidence", "changes", "plan_digest"}


@dataclass(frozen=True)
class CheckEvidence:
    command: tuple[str, ...]
    returncode: int | None
    result: str


@dataclass(frozen=True)
class ApplyApproval:
    plan_digest: str
    reference: str


@dataclass(frozen=True)
class ReviewResult:
    status: str
    plan: Path | None
    plan_digest: str | None
    errors: tuple[str, ...]


@dataclass(frozen=True)
class ApplyResult:
    status: str
    journal: Path | None
    errors: tuple[str, ...]


def _text(value, name, *, nonempty=False):
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str")
    if "\0" in value or nonempty and not value.strip():
        raise ValueError(f"invalid {name}")
    value.encode("utf-8")


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _keys(value, keys):
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("unexpected JSON fields")


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = item
    return value


def _constant(value):
    raise ValueError("invalid JSON numeric constant")


def _ancestors(path):
    """lstat each lexical prefix before resolve or content access."""
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
                or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
                or stat.S_ISREG(info.st_mode) and info.st_nlink > 1):
            raise ValueError(f"unsupported link/special path: {current}")


def _path(value, name):
    if not isinstance(value, Path):
        raise TypeError(f"{name} must be Path")
    _text(str(value), name, nonempty=True)
    absolute = value.absolute()
    _ancestors(absolute)
    return absolute.resolve()


def _inside(path, parent):
    a = tuple(os.path.normcase(p) for p in path.parts)
    b = tuple(os.path.normcase(p) for p in parent.parts)
    return a[:len(b)] == b


def _overlap(a, b):
    return _inside(a, b) or _inside(b, a)


def _relative(value):
    _text(value, "relative path", nonempty=True)
    parts = value.split("/")
    if (any(p in ("", ".", "..") or p.endswith((".", " ")) for p in parts)
            or any(ord(c) < 32 or ord(c) == 127 or c in '\\:<>|"*?' for c in value)):
        raise ValueError("unsafe candidate path")
    for part in parts:
        lower = part.casefold()
        stem = lower.split(".", 1)[0]
        if (lower in {".git", ".codex", ".agents", ".aws"}
                or lower == ".env" or lower.startswith(".env.") and lower != ".env.example"
                or lower.endswith((".pem", ".key"))
                or stem in {"con", "prn", "aux", "nul"}
                or re.fullmatch(r"(?:com|lpt)[1-9]", stem)):
            raise ValueError("protected/secret/device path")
    return tuple(p.casefold() for p in parts)


def _paths(values):
    if not isinstance(values, list):
        raise ValueError("paths must be array")
    previous = []
    for value in values:
        parts = _relative(value)
        if any(parts[:len(other)] == other or other[:len(parts)] == parts for other in previous):
            raise ValueError("colliding or overlapping paths")
        previous.append(parts)


def _bounded(path):
    _ancestors(path.absolute())
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > _LIMIT:
        raise ValueError("not a supported bounded regular file")
    with path.open("rb") as stream:
        data = stream.read(_LIMIT + 1)
    if len(data) > _LIMIT:
        raise ValueError("file exceeds 8 MiB")
    return data


def _json(path):
    raw = _bounded(path)
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant)
    _canonical(value)
    return value, raw


def _write_json(path, value):
    data = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8")
    if len(data) > _LIMIT:
        raise ValueError("JSON artifact exceeds 8 MiB")
    with path.open("xb") as stream:
        stream.write(data)


def _arguments(workspace, destination, git_executable, timeout_seconds):
    workspace = _path(workspace, "workspace")
    if not workspace.is_dir():
        raise ValueError("workspace must exist")
    destination_path = _path(destination, "destination")
    if os.path.lexists(destination) or destination_path.exists():
        raise FileExistsError(str(destination_path))
    cache = _path(workspace / ".cache", "cache")
    if (not cache.is_dir() or not destination_path.parent.is_dir()
            or destination_path == cache or not _inside(destination_path, cache)):
        raise ValueError("new service destination must be strictly inside workspace/.cache")
    _text(git_executable, "git_executable", nonempty=True)
    if Path(git_executable).suffix.lower() in (".cmd", ".bat"):
        raise ValueError("batch launchers are forbidden")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        raise TypeError("timeout_seconds must be int/float")
    try:
        valid = math.isfinite(timeout_seconds) and timeout_seconds > 0
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError("timeout_seconds must be positive finite")
    return workspace, destination_path


def _within(path, workspace):
    if not _inside(path, workspace):
        raise ValueError("path escapes allowed workspace")


def _evidence(entries, *, wire=False):
    if not isinstance(entries, list if wire else tuple):
        raise TypeError("evidence must be an array" if wire else "check_evidence must be tuple")
    if len(entries) > 1000:
        raise ValueError("invalid evidence collection")
    result = []
    for entry in entries:
        if wire:
            _keys(entry, {"command", "returncode", "result", "provenance"})
            if entry["provenance"] != "caller_supplied_not_verified" or not isinstance(entry["command"], list):
                raise ValueError("invalid evidence provenance/command")
            command, returncode, text = entry["command"], entry["returncode"], entry["result"]
        else:
            if not isinstance(entry, CheckEvidence):
                raise TypeError("evidence must contain CheckEvidence")
            command, returncode, text = entry.command, entry.returncode, entry.result
            if not isinstance(command, tuple):
                raise TypeError("command must be tuple")
        if not command:
            raise ValueError("evidence command cannot be empty")
        for arg in command:
            _text(arg, "evidence command argument", nonempty=True)
        if returncode is not None and type(returncode) is not int:
            raise TypeError("evidence returncode must be int/null")
        _text(text, "evidence result")
        if len(text.encode("utf-8")) > 65536:
            raise ValueError("evidence result exceeds 64 KiB")
        result.append(dict(command=list(command), returncode=returncode, result=text,
                           provenance="caller_supplied_not_verified"))
    return result


def _bundle(directory, source, workspace):
    manifest, raw = _json(directory / "manifest.json")
    _keys(manifest, {"schema_version", "repo", "workspace", "baseline", "scopes", "changes"})
    if type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1:
        raise ValueError("unsupported manifest version")
    for key in ("repo", "workspace", "baseline"):
        _text(manifest[key], key, nonempty=True)
    if _path(Path(manifest["repo"]), "manifest repo") != source:
        raise ValueError("manifest source mismatch")
    _within(_path(Path(manifest["workspace"]), "producer workspace"), workspace)
    if not re.fullmatch(r"[0-9a-fA-F]+", manifest["baseline"]):
        raise ValueError("invalid baseline OID")
    _paths(manifest["scopes"])
    changes = manifest["changes"]
    if not isinstance(changes, list) or len(changes) > 1000:
        raise ValueError("invalid changes collection")
    for change in changes:
        _keys(change, _CHANGE_FIELDS)
    names = [c["path"] for c in changes]
    _paths(names)
    if names != sorted(names):
        raise ValueError("changes are not sorted")
    content, records, total = {}, [], 0
    for change in changes:
        path, action = change["path"], change["action"]
        parts = _relative(path)
        if not any(parts[:len(scope.split("/"))] == tuple(p.casefold() for p in scope.split("/")) for scope in manifest["scopes"]):
            raise ValueError("candidate path is outside scopes")
        if action not in ("added", "modified", "deleted") or type(change["size"]) is not int or change["size"] < 0:
            raise ValueError("invalid action/size")
        if action == "deleted":
            if change["sha256"] is not None or change["content_file"] is not None or change["size"] != 0:
                raise ValueError("invalid deleted representation")
            continue
        filename = change["content_file"]
        digest = change["sha256"]
        if (not isinstance(filename, str) or not re.fullmatch(r"files/[0-9]{6}\.bin", filename)
                or filename in content or not isinstance(digest, str) or not _HEX.fullmatch(digest)):
            raise ValueError("invalid blob reference/digest")
        data = _bounded(directory / filename)
        if len(data) != change["size"] or _hash(data) != digest:
            raise ValueError("blob hash/size mismatch")
        total += len(data)
        if total > _TOTAL:
            raise ValueError("candidate aggregate exceeds 64 MiB")
        content[filename] = data
        records.append(dict(content_file=filename, sha256=_hash(data), size=len(data)))
    files_dir = directory / "files"
    _ancestors(files_dir)
    if not files_dir.is_dir() or {p.name for p in files_dir.iterdir()} != {Path(n).name for n in content}:
        raise ValueError("unaccounted/missing candidate blobs")
    digest = _hash(_canonical(dict(manifest_sha256=_hash(raw), files=sorted(records, key=lambda x:x["content_file"]))))
    return manifest, content, digest


def _git(source, service, executable, timeout):
    # Validate ordinary source metadata before Git can load redirected config.
    metadata = source / ".git"
    _ancestors(metadata)
    if not metadata.is_dir():
        raise ValueError("source must have an ordinary .git directory")
    manager = GitWorkspaceManager(source, service, executable, timeout)
    manager._source()
    return manager


def _command(git, *args):
    return git._command(git.repo, *args)[0]


def _identity(git):
    head = _command(git, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
    if not re.fullmatch(r"[0-9a-fA-F]+", head):
        raise ValueError("invalid HEAD OID")
    branch, code = git._command(git.repo, "symbolic-ref", "-q", "HEAD", allowed_codes=(0, 1))
    branch = branch.decode("utf-8").strip() if code == 0 else None
    index = git.repo / ".git/index"
    index_hash = _hash(_bounded(index)) if os.path.lexists(index) else None
    return head, branch, index_hash


def _entry(git, baseline, name):
    raw = _command(git, "ls-tree", "-z", baseline, "--", name)
    if not raw:
        return None
    if not raw.endswith(b"\0") or len(raw[:-1].split(b"\0")) != 1:
        raise ValueError("invalid baseline entry protocol")
    header, filename = raw[:-1].split(b"\t", 1)
    mode, kind, oid = header.split(b" ")
    if filename.decode("utf-8") != name or mode not in (b"100644", b"100755") or kind != b"blob":
        raise ValueError("unsupported baseline type/mode")
    oid = oid.decode("ascii")
    if not re.fullmatch(r"[0-9a-fA-F]+", oid):
        raise ValueError("invalid blob OID")
    return mode.decode("ascii"), _command(git, "cat-file", "blob", oid)


def _source_state(source, name):
    target = source / name
    _ancestors(target)
    if not os.path.lexists(target):
        return None, None
    info = target.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("source target is not a regular file")
    return _bounded(target), stat.S_IMODE(info.st_mode)


def _check_mode(mode, permissions):
    if os.name != "nt" and ("100755" if permissions & 0o111 else "100644") != mode:
        raise ValueError("source executable mode differs from baseline")


def _diff(name, before, after, remaining):
    try:
        left, right = (before or b"").decode("utf-8"), (after or b"").decode("utf-8")
    except UnicodeError:
        return "binary", "", False
    if b"\0" in (before or b"") or b"\0" in (after or b""):
        return "binary", "", False
    if len(before or b"") > 65536 or len(after or b"") > 65536:
        return "omitted", "", False
    text = "".join(difflib.unified_diff(left.splitlines(keepends=True), right.splitlines(keepends=True),
                                       fromfile="a/"+name, tofile="b/"+name))
    limit = min(65536, remaining)
    return "text", text[:limit], len(text) > limit


def prepare_review(candidate_dir: Path, *, source_repo: Path, workspace: Path,
                   review_dir: Path, check_evidence: tuple[CheckEvidence, ...] = (),
                   git_executable: str = "git", timeout_seconds: float = 30.0) -> ReviewResult:
    workspace, review = _arguments(workspace, review_dir, git_executable, timeout_seconds)
    source, candidate = _path(source_repo, "source_repo"), _path(candidate_dir, "candidate_dir")
    _within(source, workspace)
    _within(candidate, workspace)
    if not source.is_dir() or not candidate.is_dir() or _overlap(review, candidate):
        raise ValueError("invalid source/candidate/service directory")
    evidence = _evidence(check_evidence)
    # Bundle paths determine where service allocation is safe. Validate these
    # before mkdir/log creation, including when source_repo equals workspace.
    try:
        manifest, contents, candidate_digest = _bundle(candidate, source, workspace)
    except Exception as error:
        return ReviewResult("blocked", None, None, (str(error),))
    if any(_overlap(source / change["path"], review) for change in manifest["changes"]):
        raise ValueError("review directory overlaps source target")
    review.mkdir(exist_ok=False)
    try:
        git = _git(source, review, git_executable, timeout_seconds)
        head, branch, index_hash = _identity(git)
        if head != manifest["baseline"]:
            raise ValueError("source HEAD differs from candidate baseline")
        (review / "before").mkdir()
        (review / "after").mkdir()
        changes, before_index, after_index, total, diff_total = [], 0, 0, 0, 0
        for change in manifest["changes"]:
            name, action = change["path"], change["action"]
            if _overlap(source / name, review):
                raise ValueError("review directory overlaps source target")
            entry = _entry(git, head, name)
            current, permissions = _source_state(source, name)
            if action == "added":
                if entry is not None or current is not None:
                    raise ValueError("added source target already exists")
                before, mode = None, "100644"
            else:
                if entry is None or current is None or current != entry[1]:
                    raise ValueError("dirty/missing source target conflicts with baseline")
                mode, before = entry
                _check_mode(mode, permissions)
            after = None if action == "deleted" else contents[change["content_file"]]
            total += len(before or b"")
            if total > _TOTAL:
                raise ValueError("before snapshots exceed 64 MiB")
            before_file, after_file = None, None
            if before is not None:
                before_file = f"before/{before_index:06d}.bin"
                (review / before_file).write_bytes(before)
                before_index += 1
            if after is not None:
                after_file = f"after/{after_index:06d}.bin"
                (review / after_file).write_bytes(after)
                after_index += 1
            kind, diff, truncated = _diff(name, before, after, 262144-diff_total)
            diff_total += len(diff)
            changes.append(dict(path=name, action=action, before_sha256=_hash(before) if before is not None else None,
                before_size=len(before or b""), before_file=before_file,
                after_sha256=_hash(after) if after is not None else None,
                after_size=len(after or b""), after_file=after_file, mode=mode,
                diff_kind=kind, diff=diff, diff_truncated=truncated))
        body = dict(schema_version=1, source_repo=str(source), candidate_dir=str(candidate), baseline=head,
                    branch=branch, index_sha256=index_hash, candidate_digest=candidate_digest,
                    check_evidence=evidence, changes=changes)
        digest = _hash(_canonical(body))
        plan = review / "plan.json"
        _write_json(plan, dict(body, plan_digest=digest))
        return ReviewResult("reviewed", plan, digest, ())
    except Exception as error:
        _write_json(review / "review-error.json", {"error": str(error)})
        return ReviewResult("blocked", None, None, (str(error),))


def _plan(path, workspace):
    value, raw = _json(path)
    _keys(value, _PLAN_FIELDS)
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ValueError("unsupported plan version")
    for key in ("plan_digest", "candidate_digest"):
        if not isinstance(value[key], str) or not _HEX.fullmatch(value[key]):
            raise ValueError("invalid plan/candidate digest")
    body = {key: item for key, item in value.items() if key != "plan_digest"}
    if _hash(_canonical(body)) != value["plan_digest"]:
        raise ValueError("plan digest mismatch")
    _text(value["baseline"], "baseline", nonempty=True)
    if not re.fullmatch(r"[0-9a-fA-F]+", value["baseline"]):
        raise ValueError("invalid plan baseline")
    if value["branch"] is not None:
        _text(value["branch"], "branch", nonempty=True)
    if value["index_sha256"] is not None and (not isinstance(value["index_sha256"], str) or not _HEX.fullmatch(value["index_sha256"])):
        raise ValueError("invalid index hash")
    _evidence(value["check_evidence"], wire=True)
    for key in ("source_repo", "candidate_dir"):
        _text(value[key], key, nonempty=True)
    source, candidate = _path(Path(value["source_repo"]), "source"), _path(Path(value["candidate_dir"]), "candidate")
    _within(source, workspace)
    _within(candidate, workspace)
    changes = value["changes"]
    if not isinstance(changes, list) or len(changes) > 1000:
        raise ValueError("invalid plan changes")
    for change in changes:
        _keys(change, _PLAN_CHANGE_FIELDS)
    names = [c["path"] for c in changes]
    _paths(names)
    if names != sorted(names):
        raise ValueError("plan changes must be sorted")
    counts, totals, snapshots = {"before":0, "after":0}, {"before":0, "after":0}, []
    diff_total = 0
    for change in changes:
        if change["action"] not in ("added", "modified", "deleted") or change["mode"] not in ("100644", "100755"):
            raise ValueError("invalid plan action/mode")
        if change["action"] == "added" and change["mode"] != "100644":
            raise ValueError("added file mode must be 100644")
        if change["diff_kind"] not in ("text", "binary", "omitted") or type(change["diff_truncated"]) is not bool:
            raise ValueError("invalid diff metadata")
        _text(change["diff"], "diff")
        diff_total += len(change["diff"])
        if len(change["diff"]) > 65536 or diff_total > 262144 or (change["diff_kind"] != "text" and change["diff"]):
            raise ValueError("invalid diff size/representation")
        data = {}
        for side in ("before", "after"):
            filename, size, digest = (change[f"{side}_{suffix}"] for suffix in ("file", "size", "sha256"))
            present = not (side == "before" and change["action"] == "added" or side == "after" and change["action"] == "deleted")
            if type(size) is not int or size < 0:
                raise ValueError("invalid snapshot size")
            if not present:
                if filename is not None or digest is not None or size != 0:
                    raise ValueError("invalid absent snapshot")
                data[side] = None
                continue
            expected = f"{side}/{counts[side]:06d}.bin"
            if filename != expected or not isinstance(digest, str) or not _HEX.fullmatch(digest):
                raise ValueError("invalid snapshot reference/hash")
            counts[side] += 1
            content = _bounded(path.parent / filename)
            if len(content) != size or _hash(content) != digest:
                raise ValueError("snapshot mismatch")
            totals[side] += size
            if totals[side] > _TOTAL:
                raise ValueError("snapshots exceed 64 MiB")
            data[side] = content
        snapshots.append(data)
    return value, source, candidate, snapshots, raw


class _Journal:
    def __init__(self, path):
        self.path, self.seq = path, 0

    def event(self, event, path=None, **data):
        self.seq += 1
        record = dict(seq=self.seq, event=event, path=path, data=data)
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False)+"\n")
            stream.flush()


def _parents(path, created):
    missing, parent = [], path.parent
    while not parent.exists():
        missing.append(parent)
        parent = parent.parent
    _ancestors(parent)
    for directory in reversed(missing):
        directory.mkdir()
        created.append(str(directory))


def _replace(path, content, permissions):
    descriptor, temporary = tempfile.mkstemp(prefix=".orchestra-", dir=path.parent)
    temporary = Path(temporary)
    # Owned temporary files may remain on IO failure for diagnosis; never remove
    # a path supplied by a caller or candidate as a cleanup side effect.
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(content)
    os.chmod(temporary, permissions)
    os.replace(temporary, path)


def _restore(path, before, permissions):
    if before is None:
        path.unlink()
    elif not os.path.lexists(path):
        with path.open("xb") as stream:
            stream.write(before)
        os.chmod(path, permissions)
    else:
        _replace(path, before, permissions)


def _create(path, content, record):
    # Keep the identity and actual bytes of an interrupted exclusive creation.
    # Only this observed owned partial state may subsequently be rolled back.
    with path.open("xb", buffering=0) as stream:
        owned = os.fstat(stream.fileno())
        record["owned_identity"] = (owned.st_dev, owned.st_ino)
        try:
            position = 0
            while position < len(content):
                written = stream.write(content[position:])
                if not written:
                    raise OSError("exclusive write made no progress")
                position += written
        except Exception:
            descriptor_state = os.fstat(stream.fileno())
            path_state = path.lstat()
            if (descriptor_state.st_dev, descriptor_state.st_ino) == (path_state.st_dev, path_state.st_ino):
                partial = _bounded(path)
                if partial == content[:len(partial)]:
                    record["owned_partial"] = partial
                    record["owned_identity"] = (path_state.st_dev, path_state.st_ino)
            raise


def apply_candidate(plan: Path, *, workspace: Path, apply_dir: Path,
                    approval: ApplyApproval | None = None, git_executable: str = "git",
                    timeout_seconds: float = 30.0) -> ApplyResult:
    workspace, service = _arguments(workspace, apply_dir, git_executable, timeout_seconds)
    plan_path = _path(plan, "plan")
    _within(plan_path, workspace)
    if not plan_path.is_file() or _overlap(service, plan_path.parent):
        raise ValueError("invalid plan/service path")
    if approval is not None:
        if not isinstance(approval, ApplyApproval):
            raise TypeError("approval must be ApplyApproval/None")
        _text(approval.reference, "approval reference", nonempty=True)
        _text(approval.plan_digest, "approval digest", nonempty=True)
        if not _HEX.fullmatch(approval.plan_digest):
            raise ValueError("approval digest must be lowercase SHA256")
    # Parsing is read-only and must precede allocation: even a denied apply
    # must not create its diagnostics inside a bundle or an added source path.
    try:
        value, source, candidate, snapshots, raw_plan = _plan(plan_path, workspace)
        manifest, _contents, candidate_digest = _bundle(candidate, source, workspace)
        if candidate_digest != value["candidate_digest"]:
            raise ValueError("original candidate changed since review")
        if manifest["baseline"] != value["baseline"] or len(manifest["changes"]) != len(value["changes"]):
            raise ValueError("candidate/plan changes mismatch")
        for change, candidate_change in zip(value["changes"], manifest["changes"]):
            if (change["path"] != candidate_change["path"]
                    or change["action"] != candidate_change["action"]
                    or change["after_sha256"] != candidate_change["sha256"]
                    or change["after_size"] != candidate_change["size"]):
                raise ValueError("candidate and plan change differ")
    except Exception as error:
        return ApplyResult("blocked", None, (str(error),))
    if _overlap(service, candidate):
        raise ValueError("apply directory intersects candidate")
    if any(_overlap(source / change["path"], service) for change in value["changes"]):
        raise ValueError("apply directory overlaps source target")
    service.mkdir(exist_ok=False)
    journal = _Journal(service / "journal.jsonl")
    started, records, created = [], [], []
    errors = []
    try:
        if approval is None:
            raise ValueError("explicit approval is required")
        if value["plan_digest"] != approval.plan_digest:
            raise ValueError("approval digest mismatch")
        if not value["changes"]:
            raise ValueError("empty plan is a no-op")
        git = _git(source, service, git_executable, timeout_seconds)
        if _identity(git) != (value["baseline"], value["branch"], value["index_sha256"]):
            raise ValueError("source HEAD/branch/index changed since review")
        (service / "backup").mkdir()
        backup_map = {}
        for index, (change, candidate_change, snapshot) in enumerate(zip(value["changes"], manifest["changes"], snapshots)):
            name = change["path"]
            if change["action"] != candidate_change["action"] or name != candidate_change["path"]:
                raise ValueError("candidate and plan path/action differ")
            if change["after_sha256"] != candidate_change["sha256"] or change["after_size"] != candidate_change["size"]:
                raise ValueError("candidate and plan after bytes differ")
            target = source / name
            if _overlap(target, service) or _overlap(target, plan_path.parent) or _overlap(target, candidate):
                raise ValueError("service directories intersect source target")
            current, permissions = _source_state(source, name)
            entry = _entry(git, value["baseline"], name)
            if current != snapshot["before"]:
                raise ValueError("touched source changed since review")
            if change["action"] == "added":
                if entry is not None:
                    raise ValueError("added file already exists in baseline")
                permissions = 0o644
            else:
                if entry is None or entry != (change["mode"], snapshot["before"]):
                    raise ValueError("plan before state differs from baseline")
                _check_mode(change["mode"], permissions)
            backup = None
            if current is not None:
                backup = f"backup/{len(backup_map):06d}.bin"
                (service / backup).write_bytes(current)
                if _bounded(service / backup) != current:
                    raise OSError("backup verification failed")
                backup_map[name] = dict(file=backup, sha256=_hash(current), size=len(current))
            records.append(dict(change=change, target=target, before=current,
                                after=snapshot["after"], permissions=permissions))
        with (service / "approved-plan.json").open("xb") as stream:
            stream.write(raw_plan)
        _write_json(service / "approval.json", asdict(approval))
        journal.event("prepared", plan_digest=value["plan_digest"], reference=approval.reference, backup=backup_map)
        for record in records:
            change, target = record["change"], record["target"]
            current, permissions = _source_state(source, change["path"])
            if current != record["before"] or current is not None and permissions != record["permissions"]:
                raise ValueError("source changed immediately before mutation")
            journal.event("operation_started", change["path"], action=change["action"])
            started.append(record)
            _parents(target, created)
            if record["after"] is None:
                target.unlink()
            elif record["before"] is None:
                _create(target, record["after"], record)
                os.chmod(target, record["permissions"])
            else:
                _replace(target, record["after"], record["permissions"])
            if _source_state(source, change["path"])[0] != record["after"]:
                raise OSError("source postcondition mismatch")
            journal.event("operation_done", change["path"], created_directories=created)
        journal.event("finished", status="applied")
        return ApplyResult("applied", journal.path, ())
    except Exception as error:
        errors.append(str(error))
        def log(event, path=None, **data):
            try:
                journal.event(event, path, **data)
            except Exception as failure:
                errors.append(f"journal persistence error: {failure}")
        log("error", error=str(error))
        if not started:
            log("finished", status="blocked")
            if not journal.path.exists():
                raise OSError("unable to persist blocked result") from error
            return ApplyResult("blocked", journal.path, tuple(errors))
        log("rollback_started")
        conflicts = []
        for record in reversed(started):
            name, target = record["change"]["path"], record["target"]
            try:
                current, _permissions = _source_state(source, name)
                if current == record["before"]:
                    pass
                elif record["before"] is None:
                    # Bytes alone cannot prove ownership of an added path. An
                    # exclusive open may have failed because another writer won,
                    # or the successfully created file may since be replaced.
                    identity = (target.lstat().st_dev, target.lstat().st_ino)
                    if (record.get("owned_identity") != identity
                            or current not in (record["after"], record.get("owned_partial"))):
                        raise ValueError("added target is not the owned exclusive creation")
                    _restore(target, None, record["permissions"])
                elif current == record["after"]:
                    _restore(target, record["before"], record["permissions"])
                elif ("owned_partial" in record and current == record["owned_partial"]
                      and (target.lstat().st_dev, target.lstat().st_ino) == record["owned_identity"]):
                    _restore(target, record["before"], record["permissions"])
                else:
                    raise ValueError("current source bytes are foreign to this operation")
                if _source_state(source, name)[0] != record["before"]:
                    raise OSError("rollback postcondition mismatch")
                log("rollback_done", name)
            except Exception as failure:
                conflicts.append(name)
                errors.append(f"rollback conflict {name}: {failure}")
                log("rollback_conflict", name, error=str(failure))
        status = "rollback_failed" if conflicts else "rolled_back"
        log("finished", status=status)
        return ApplyResult(status, journal.path, tuple(errors))

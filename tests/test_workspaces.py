"""Independent Git-only acceptance tests in disposable repositories.

No test stages or commits the Orchestra repository. Real worktrees are not a sandbox.
All tmp_path locations must be supplied by a workspace-local --basetemp.
"""

from dataclasses import FrozenInstanceError, replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from orchestra.workspaces import GitWorkspace, GitWorkspaceManager


MIB = 1024 * 1024
GIT = shutil.which('git')


def git(repo, *args, input=None, check=True):
    result = subprocess.run(
        [GIT, '-c', 'core.autocrlf=false', '-c', 'core.eol=lf',
         '-c', 'user.name=Orchestra Disposable QA', '-c', 'user.email=qa@example.invalid',
         '-C', str(repo), *args], input=input, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, shell=False, timeout=15,
    )
    if check:
        assert result.returncode == 0, result.stderr.decode('utf-8', errors='replace')
    return result


@pytest.fixture
def disposable(tmp_path):
    assert GIT, 'Real Git is required for these acceptance tests'
    repo = tmp_path / 'source repo'
    allowed = tmp_path / 'managed spaces'
    repo.mkdir()
    allowed.mkdir()
    git(repo, 'init', '-q')
    contents = {
        '.gitignore': b'*.ignored\n.cache/\n',
        'src/a.txt': b'baseline A\n', 'src/ab.txt': b'baseline AB\n',
        'tests/test.txt': b'test baseline\n', 'delete.txt': b'delete me\n',
        'sentinel.txt': 'Исходный sentinel\n'.encode(),
    }
    for name, raw in contents.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    git(repo, 'add', '--', '.')
    git(repo, 'commit', '-qm', 'Disposable baseline only')
    return repo, allowed


def manager_and_tree(disposable):
    repo, allowed = disposable
    manager = GitWorkspaceManager(repo, allowed)
    result = manager.prepare(allowed / 'tree')
    assert result.status == 'prepared' and result.workspace is not None and not result.errors
    return manager, result.workspace, allowed


def assert_blocked(result):
    assert result.status == 'blocked' and result.errors
    if hasattr(result, 'changes'):
        assert result.manifest is None and result.changes == ()
    else:
        assert result.workspace is None


def source_snapshot(repo):
    # Git status may refresh its own index stat cache; do that before snapshotting bytes.
    status = git(repo, 'status', '--porcelain=v1', '-z', '--untracked-files=all').stdout
    return {
        'head': git(repo, 'rev-parse', 'HEAD').stdout,
        'branch': git(repo, 'symbolic-ref', 'HEAD').stdout,
        'index': (repo / '.git' / 'index').read_bytes(),
        'status': status,
        'files': {p.relative_to(repo).as_posix(): p.read_bytes()
                  for p in repo.rglob('*') if p.is_file() and '.git' not in p.relative_to(repo).parts},
    }


def test_two_real_detached_worktrees_preserve_dirty_source_and_each_other(disposable):
    repo, allowed = disposable
    (repo / 'src/a.txt').write_bytes(b'dirty unstaged source\r\n')
    (repo / 'sentinel.txt').write_bytes(b'staged user contents')
    git(repo, 'add', '--', 'sentinel.txt')
    (repo / 'untracked.txt').write_bytes(b'untracked user data')
    before = source_snapshot(repo)
    manager = GitWorkspaceManager(repo, allowed)
    first = manager.prepare(allowed / 'first')
    second = manager.prepare(allowed / 'second')
    assert first.status == second.status == 'prepared'
    a, b = first.workspace, second.workspace
    assert a.baseline == b.baseline == before['head'].decode().strip()
    assert git(a.path, 'symbolic-ref', '-q', 'HEAD', check=False).returncode == 1
    assert git(b.path, 'symbolic-ref', '-q', 'HEAD', check=False).returncode == 1
    assert (a.path / 'src/a.txt').read_bytes() == b'baseline A\n'
    assert not (a.path / 'untracked.txt').exists()
    (a.path / 'src/a.txt').write_bytes(b'producer one')
    assert (b.path / 'src/a.txt').read_bytes() == b'baseline A\n'
    assert source_snapshot(repo) == before
    with pytest.raises(FrozenInstanceError):
        a.baseline = 'changed'


def test_manager_captures_first_head_and_does_not_follow_later_commit(disposable):
    repo, allowed = disposable
    manager = GitWorkspaceManager(repo, allowed)
    first = manager.prepare(allowed / 'first')
    assert first.status == 'prepared'
    old = first.workspace.baseline
    (repo / 'src/a.txt').write_bytes(b'new committed source')
    git(repo, 'add', '--', 'src/a.txt')
    git(repo, 'commit', '-qm', 'Advance disposable source')
    assert git(repo, 'rev-parse', 'HEAD').stdout.decode().strip() != old
    second = manager.prepare(allowed / 'second')
    assert second.status == 'prepared' and second.workspace.baseline == old
    assert (second.workspace.path / 'src/a.txt').read_bytes() == b'baseline A\n'


def test_manifest_raw_binary_crlf_hash_order_delete_and_no_source_apply(disposable):
    manager, workspace, allowed = manager_and_tree(disposable)
    before = source_snapshot(workspace.repo)
    binary = b'\x00\xff\r\nRAW\x80\r\n'
    (workspace.path / 'src/a.txt').write_bytes(binary)
    (workspace.path / 'new file.txt').write_bytes(b'new\r\n')
    (workspace.path / 'delete.txt').unlink()
    result = manager.export(workspace, ('src/a.txt', 'new file.txt', 'delete.txt'), export_dir=allowed / 'candidate')
    assert result.status == 'exported' and result.errors == ()
    assert result.manifest.is_absolute()
    manifest = json.loads(result.manifest.read_bytes().decode('utf-8'))
    assert manifest['schema_version'] == 1
    assert Path(manifest['repo']) == workspace.repo
    assert Path(manifest['workspace']) == workspace.path
    assert manifest['baseline'] == workspace.baseline
    assert manifest['scopes'] == ['src/a.txt', 'new file.txt', 'delete.txt']
    assert [change.path for change in result.changes] == ['delete.txt', 'new file.txt', 'src/a.txt']
    assert [change.action for change in result.changes] == ['deleted', 'added', 'modified']
    for change, serialized in zip(result.changes, manifest['changes'], strict=True):
        assert serialized['path'] == change.path and serialized['action'] == change.action
        if change.action == 'deleted':
            assert change.sha256 is None and change.size == 0 and change.content_file is None
        else:
            expected = (workspace.path / change.path).read_bytes()
            assert change.sha256 == hashlib.sha256(expected).hexdigest()
            assert change.size == len(expected)
            assert change.content_file.startswith('files/') and change.content_file.endswith('.bin')
            assert (result.manifest.parent / change.content_file).read_bytes() == expected
    assert source_snapshot(workspace.repo) == before


def test_empty_candidate_with_empty_scopes_has_empty_manifest(disposable):
    manager, workspace, allowed = manager_and_tree(disposable)
    result = manager.export(workspace, (), export_dir=allowed / 'empty')
    assert result.status == 'exported' and result.changes == () and not result.errors
    assert json.loads(result.manifest.read_text(encoding='utf-8'))['changes'] == []
    assert list((result.manifest.parent / 'files').iterdir()) == []


@pytest.mark.parametrize('kind', ['untracked', 'ignored', 'modified', 'deleted', 'staged_restored', 'assume_unchanged', 'skip_worktree'])
def test_every_out_of_scope_change_is_blocked_even_if_git_status_hides_it(disposable, kind):
    manager, workspace, allowed = manager_and_tree(disposable)
    path = workspace.path / 'src/ab.txt'
    if kind == 'untracked':
        (workspace.path / 'src/untracked.txt').write_bytes(b'new')
    elif kind == 'ignored':
        (workspace.path / 'hidden.ignored').write_bytes(b'ignored but real')
    elif kind == 'deleted':
        path.unlink()
    elif kind == 'staged_restored':
        original = path.read_bytes()
        path.write_bytes(b'index-only unauthorized content')
        git(workspace.path, 'add', '--', 'src/ab.txt')
        path.write_bytes(original)
    else:
        if kind in ('assume_unchanged', 'skip_worktree'):
            git(workspace.path, 'update-index', '--' + kind.replace('_', '-'), '--', 'src/ab.txt')
        path.write_bytes(b'changed actual final bytes')
    assert_blocked(manager.export(workspace, ('src/a.txt',), export_dir=allowed / 'candidate'))


@pytest.mark.parametrize('flag', ['--assume-unchanged', '--skip-worktree'])
def test_hidden_final_worktree_change_is_exported_inside_scope(disposable, flag):
    manager, workspace, allowed = manager_and_tree(disposable)
    git(workspace.path, 'update-index', flag, '--', 'src/a.txt')
    (workspace.path / 'src/a.txt').write_bytes(b'final despite index hint')
    result = manager.export(workspace, ('src/a.txt',), export_dir=allowed / 'candidate')
    assert result.status == 'exported' and len(result.changes) == 1
    change = result.changes[0]
    assert change.path == 'src/a.txt' and change.action == 'modified'
    assert (result.manifest.parent / change.content_file).read_bytes() == b'final despite index hint'


@pytest.mark.parametrize('scopes', [('renamed.txt',), ('src/a.txt',)])
def test_rename_requires_both_sides_in_scope(disposable, scopes):
    manager, workspace, allowed = manager_and_tree(disposable)
    git(workspace.path, 'mv', '--', 'src/a.txt', 'renamed.txt')
    assert_blocked(manager.export(workspace, scopes, export_dir=allowed / 'candidate'))


def test_rename_both_sides_becomes_delete_and_add(disposable):
    manager, workspace, allowed = manager_and_tree(disposable)
    git(workspace.path, 'mv', '--', 'src/a.txt', 'renamed.txt')
    result = manager.export(workspace, ('src/a.txt', 'renamed.txt'), export_dir=allowed / 'candidate')
    assert result.status == 'exported'
    assert [(change.path, change.action) for change in result.changes] == [('renamed.txt', 'added'), ('src/a.txt', 'deleted')]


def test_staged_version_is_not_exported_instead_of_final_bytes(disposable):
    manager, workspace, allowed = manager_and_tree(disposable)
    path = workspace.path / 'src/a.txt'
    path.write_bytes(b'staged version')
    git(workspace.path, 'add', '--', 'src/a.txt')
    path.write_bytes(b'final version\r\n')
    result = manager.export(workspace, ('src/a.txt',), export_dir=allowed / 'candidate')
    assert result.status == 'exported'
    assert (result.manifest.parent / result.changes[0].content_file).read_bytes() == b'final version\r\n'


def test_file_mode_changes_are_blocked(disposable):
    manager, workspace, allowed = manager_and_tree(disposable)
    git(workspace.path, 'update-index', '--chmod=+x', '--', 'src/a.txt')
    assert_blocked(manager.export(workspace, ('src/a.txt',), export_dir=allowed / 'candidate'))


@pytest.mark.parametrize('scopes', [('src/a',), ()])
def test_component_prefix_is_not_scope_permission(disposable, scopes):
    manager, workspace, allowed = manager_and_tree(disposable)
    (workspace.path / 'src/ab.txt').write_bytes(b'not covered by src/a')
    assert_blocked(manager.export(workspace, scopes, export_dir=allowed / 'candidate'))


@pytest.mark.parametrize('scope', ['', '.', '..', '../out', '/abs', '//server/share', 'C:/drive', 'a\\b', 'a:b', 'a//b', 'a/./b', 'a\x00b', '.git', 'src/.codex/x', '.agents/x', '.aws'])
def test_bad_or_protected_scopes_raise_before_export(disposable, scope):
    manager, workspace, allowed = manager_and_tree(disposable)
    destination = allowed / 'candidate'
    with pytest.raises(ValueError):
        manager.export(workspace, (scope,), export_dir=destination)
    assert not destination.exists()


@pytest.mark.parametrize('scopes', [('src', 'src/a.txt'), ('src/a.txt', 'src/a.txt')])
def test_overlapping_scopes_rejected(disposable, scopes):
    manager, workspace, allowed = manager_and_tree(disposable)
    with pytest.raises(ValueError):
        manager.export(workspace, scopes, export_dir=allowed / 'candidate')


@pytest.mark.parametrize('name', ['.env', '.env.local', 'secret.pem', 'private.key', 'nested/.env', '.aws/credentials'])
def test_secret_like_names_block_before_content_reads(disposable, monkeypatch, name):
    manager, workspace, allowed = manager_and_tree(disposable)
    secret = workspace.path / name
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_bytes(b'synthetic-not-a-real-secret')
    original_open = Path.open
    def guarded_open(path, *args, **kwargs):
        if path == secret:
            pytest.fail('Secret-like candidate content was opened before rejection')
        return original_open(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', guarded_open)
    scope = name.split('/')[0]
    # .aws scope itself is invalid; use an unrelated valid scope and still reject tree.
    if scope == '.aws':
        scope = 'src'
    assert_blocked(manager.export(workspace, (scope,), export_dir=allowed / 'candidate'))


def test_env_example_is_allowed(disposable):
    manager, workspace, allowed = manager_and_tree(disposable)
    (workspace.path / '.env.example').write_bytes(b'EXAMPLE=placeholder\n')
    result = manager.export(workspace, ('.env.example',), export_dir=allowed / 'candidate')
    assert result.status == 'exported'


@pytest.mark.parametrize('kind', ['hardlink', 'symlink'])
def test_regular_file_links_block_without_reading_targets(disposable, tmp_path, kind):
    manager, workspace, allowed = manager_and_tree(disposable)
    target = tmp_path / 'synthetic-link-target'
    target.write_bytes(b'not a real secret')
    link = workspace.path / 'linked.txt'
    try:
        if kind == 'hardlink':
            os.link(target, link)
        else:
            link.symlink_to(target)
    except OSError as error:
        pytest.skip(f'OS did not permit {kind}: {error}')
    assert_blocked(manager.export(workspace, ('linked.txt',), export_dir=allowed / 'candidate'))


def test_symlink_directory_escape_blocked_if_permitted(disposable, tmp_path):
    manager, workspace, allowed = manager_and_tree(disposable)
    outside = tmp_path / 'synthetic-outside'
    outside.mkdir()
    (outside / 'file').write_bytes(b'outside')
    try:
        (workspace.path / 'linked').symlink_to(outside, target_is_directory=True)
    except OSError as error:
        pytest.skip(f'OS did not permit directory symlink: {error}')
    assert_blocked(manager.export(workspace, ('linked',), export_dir=allowed / 'candidate'))


@pytest.mark.parametrize('kind', ['directory', 'file'])
def test_prepare_refuses_existing_destination_without_overwrite(disposable, kind):
    repo, allowed = disposable
    destination = allowed / 'existing'
    if kind == 'directory':
        destination.mkdir()
        marker = destination / 'marker'
    else:
        marker = destination
    marker.write_bytes(b'keep')
    with pytest.raises(FileExistsError):
        GitWorkspaceManager(repo, allowed).prepare(destination)
    assert marker.read_bytes() == b'keep'


def test_export_refuses_existing_destination_and_keeps_bytes(disposable):
    manager, workspace, allowed = manager_and_tree(disposable)
    destination = allowed / 'candidate'
    destination.mkdir()
    marker = destination / 'marker'
    marker.write_bytes(b'keep')
    with pytest.raises(FileExistsError):
        manager.export(workspace, (), export_dir=destination)
    assert marker.read_bytes() == b'keep'


@pytest.mark.parametrize('kind', ['outside_allowed', 'missing_parent', 'protected'])
def test_bad_prepare_destinations_raise(disposable, tmp_path, kind):
    repo, allowed = disposable
    if kind == 'outside_allowed':
        destination = tmp_path / 'outside'
    elif kind == 'missing_parent':
        destination = allowed / 'missing' / 'tree'
    else:
        (allowed / '.codex').mkdir()
        destination = allowed / '.codex' / 'tree'
    with pytest.raises(ValueError):
        GitWorkspaceManager(repo, allowed).prepare(destination)
    assert not destination.exists()


def test_prepare_cannot_nest_under_existing_managed_worktree(disposable):
    manager, workspace, _ = manager_and_tree(disposable)
    with pytest.raises(ValueError):
        manager.prepare(workspace.path / 'nested')


def test_export_cannot_live_inside_candidate_worktree(disposable):
    manager, workspace, _ = manager_and_tree(disposable)
    with pytest.raises(ValueError):
        manager.export(workspace, (), export_dir=workspace.path / 'export')


@pytest.mark.parametrize('forgery', ['another_manager', 'new_dataclass', 'changed_baseline', 'changed_repo'])
def test_unissued_or_forged_workspace_is_blocked(disposable, forgery):
    manager, workspace, allowed = manager_and_tree(disposable)
    if forgery == 'another_manager':
        manager = GitWorkspaceManager(workspace.repo, allowed)
    elif forgery == 'new_dataclass':
        workspace = GitWorkspace(workspace.repo, workspace.path, workspace.baseline)
    elif forgery == 'changed_baseline':
        workspace = replace(workspace, baseline='0' * len(workspace.baseline))
    else:
        workspace = replace(workspace, repo=allowed)
    assert_blocked(manager.export(workspace, (), export_dir=allowed / 'candidate'))


def test_tampered_git_metadata_blocks_export(disposable):
    manager, workspace, allowed = manager_and_tree(disposable)
    # Git marks this existing metadata file hidden on Windows; avoid O_CREAT.
    with (workspace.path / '.git').open('r+b') as metadata:
        metadata.write(b'gitdir: nonexistent-gitdir\n')
        metadata.truncate()
    assert_blocked(manager.export(workspace, (), export_dir=allowed / 'candidate'))


@pytest.mark.parametrize('kind', ['nonrepo', 'unborn', 'bare'])
def test_git_repository_failures_are_blocked_without_committing(tmp_path, kind):
    repo, allowed = tmp_path / 'repo', tmp_path / 'allowed'
    repo.mkdir()
    allowed.mkdir()
    if kind != 'nonrepo':
        git(repo, 'init', '-q', *(['--bare'] if kind == 'bare' else []))
    result = GitWorkspaceManager(repo, allowed).prepare(allowed / 'tree')
    assert_blocked(result)
    if kind == 'unborn':
        assert git(repo, 'rev-parse', '--verify', 'HEAD', check=False).returncode != 0


def test_source_subdirectory_is_not_accepted_as_repository_root(disposable):
    repo, allowed = disposable
    assert_blocked(GitWorkspaceManager(repo / 'src', allowed).prepare(allowed / 'tree'))


def test_linked_source_worktree_is_not_supported(disposable):
    _, workspace, allowed = manager_and_tree(disposable)
    sibling_allowed = allowed / 'linked-source-managed'
    sibling_allowed.mkdir()
    result = GitWorkspaceManager(workspace.path, sibling_allowed).prepare(sibling_allowed / 'second')
    assert_blocked(result)


@pytest.mark.parametrize('extension', ['.cmd', '.CMD', '.bat', '.BaT'])
def test_batch_git_launcher_rejected(disposable, extension):
    repo, allowed = disposable
    launcher = allowed / ('git' + extension)
    launcher.write_bytes(b'@echo fake')
    with pytest.raises(ValueError):
        GitWorkspaceManager(repo, allowed, git_executable=str(launcher))


@pytest.mark.parametrize('timeout', [0, -1, float('nan'), float('inf')])
def test_invalid_timeout_values(disposable, timeout):
    with pytest.raises(ValueError):
        GitWorkspaceManager(*disposable, timeout_seconds=timeout)


@pytest.mark.parametrize('timeout', [True, False, None, '1'])
def test_invalid_timeout_types(disposable, timeout):
    with pytest.raises(TypeError):
        GitWorkspaceManager(*disposable, timeout_seconds=timeout)


def test_missing_git_executable_is_operational_blocked(disposable):
    manager = GitWorkspaceManager(*disposable, git_executable='orchestra-no-such-git-executable')
    assert_blocked(manager.prepare(disposable[1] / 'tree'))


def test_real_git_timeout_is_blocked(disposable):
    repo, allowed = disposable
    assert_blocked(GitWorkspaceManager(repo, allowed, timeout_seconds=.000001).prepare(allowed / 'tree'))


def test_allowed_root_inside_source_must_be_ignored(disposable):
    repo, _ = disposable
    unignored = repo / 'managed'
    unignored.mkdir()
    assert_blocked(GitWorkspaceManager(repo, unignored).prepare(unignored / 'tree'))


def test_ignored_allowed_root_inside_source_is_supported(disposable):
    repo, _ = disposable
    allowed = repo / '.cache'
    allowed.mkdir()
    before = git(repo, 'status', '--porcelain=v1', '-z').stdout
    result = GitWorkspaceManager(repo, allowed).prepare(allowed / 'tree')
    assert result.status == 'prepared'
    assert git(repo, 'status', '--porcelain=v1', '-z').stdout == before


def test_checkout_overrides_autocrlf_without_persistently_changing_config(disposable):
    repo, allowed = disposable
    # This is disposable repo-local config, never global or Orchestra config.
    git(repo, 'config', 'core.autocrlf', 'true')
    before_config = (repo / '.git' / 'config').read_bytes()
    result = GitWorkspaceManager(repo, allowed).prepare(allowed / 'tree')
    assert result.status == 'prepared'
    assert (result.workspace.path / 'src/a.txt').read_bytes() == b'baseline A\n'
    assert (repo / '.git' / 'config').read_bytes() == before_config


def test_hooks_are_overridden_without_running_or_persisting_config(disposable):
    repo, allowed = disposable
    marker = allowed / 'hook-ran'
    hook = repo / '.git' / 'hooks' / 'post-checkout'
    # Git executes hook through its bundled shell on Windows too.
    hook.write_text('#!/bin/sh\nprintf unsafe > "' + marker.as_posix() + '"\n', encoding='utf-8', newline='\n')
    hook.chmod(0o755)
    before_config = (repo / '.git' / 'config').read_bytes()
    result = GitWorkspaceManager(repo, allowed).prepare(allowed / 'tree')
    assert result.status == 'prepared' and not marker.exists()
    assert (repo / '.git' / 'config').read_bytes() == before_config


@pytest.mark.parametrize('name', ['.env', 'private.key'])
def test_baseline_secret_names_block_prepare_before_checkout(disposable, name):
    repo, allowed = disposable
    (repo / name).write_bytes(b'synthetic fixture')
    git(repo, 'add', '-f', '--', name)
    git(repo, 'commit', '-qm', 'Disposable unsupported baseline')
    assert_blocked(GitWorkspaceManager(repo, allowed).prepare(allowed / 'tree'))


@pytest.mark.parametrize('mode', ['120000', '160000'])
def test_unsupported_baseline_git_modes_fail_closed(disposable, mode):
    repo, allowed = disposable
    oid = git(repo, 'hash-object', '-w', '--stdin', input=b'synthetic target').stdout.decode().strip()
    if mode == '160000':
        oid = git(repo, 'rev-parse', 'HEAD').stdout.decode().strip()
    git(repo, 'update-index', '--add', '--cacheinfo', f'{mode},{oid},unsupported')
    git(repo, 'commit', '-qm', 'Disposable unsupported git mode')
    assert_blocked(GitWorkspaceManager(repo, allowed).prepare(allowed / 'tree'))


def test_file_over_eight_mib_is_blocked(disposable):
    manager, workspace, allowed = manager_and_tree(disposable)
    (workspace.path / 'large.bin').write_bytes(b'x' * (8 * MIB + 1))
    assert_blocked(manager.export(workspace, ('large.bin',), export_dir=allowed / 'candidate'))


def test_exact_eight_mib_file_is_exported(disposable):
    manager, workspace, allowed = manager_and_tree(disposable)
    data = b'\x80' * (8 * MIB)
    (workspace.path / 'large.bin').write_bytes(data)
    result = manager.export(workspace, ('large.bin',), export_dir=allowed / 'candidate')
    assert result.status == 'exported'
    assert result.changes[0].size == 8 * MIB
    assert result.changes[0].sha256 == hashlib.sha256(data).hexdigest()


def test_aggregate_over_sixtyfour_mib_is_blocked_efficiently(disposable):
    manager, workspace, allowed = manager_and_tree(disposable)
    tree = workspace.path / 'many'
    tree.mkdir()
    data = b'x' * (8 * MIB)
    for index in range(9):
        (tree / f'{index}.bin').write_bytes(data)
    assert_blocked(manager.export(workspace, ('many',), export_dir=allowed / 'candidate'))


def test_partial_manifest_io_error_never_returns_exported(disposable, monkeypatch):
    manager, workspace, allowed = manager_and_tree(disposable)
    (workspace.path / 'new.txt').write_bytes(b'candidate')
    destination = allowed / 'candidate'
    original_open = Path.open
    def fail_manifest(path, *args, **kwargs):
        if path == destination / 'manifest.json':
            raise OSError('injected final manifest IO failure')
        return original_open(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', fail_manifest)
    result = manager.export(workspace, ('new.txt',), export_dir=destination)
    assert_blocked(result)
    assert not (destination / 'manifest.json').exists()

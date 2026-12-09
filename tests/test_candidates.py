"""Independent v0.7 review/apply tests, exclusively disposable Git and filesystem.

Exact fixture bytes and canonical digests come from the pre-implementation
contract. These tests never stage/commit the Orchestra source checkout.
"""

from dataclasses import FrozenInstanceError
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest

from orchestra.candidates import ApplyApproval, CheckEvidence, apply_candidate, prepare_review


GIT = shutil.which('git')
MIB = 1024 * 1024
BEFORE = {'a.txt': b'old\n', 'gone.txt': b'bye\n'}
AFTER = {'a.txt': b'new\n', 'new.txt': b'hello\n'}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode('utf-8')


def git(repo, *args):
    command = [GIT, '-c', 'core.autocrlf=false', '-c', 'core.eol=lf',
               '-c', 'user.name=Orchestra Disposable QA', '-c', 'user.email=qa@example.invalid',
               '-C', str(repo), *args]
    result = subprocess.run(command, shell=False, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
    assert result.returncode == 0, result.stderr.decode('utf-8', errors='replace')
    return result.stdout


def write_manifest(case):
    path = case.candidate / 'manifest.json'
    path.write_bytes(json.dumps(case.manifest, ensure_ascii=False, indent=2).encode('utf-8'))
    return path


@pytest.fixture
def case(tmp_path):
    assert GIT, 'Real Git required for v0.7 acceptance'
    repo, candidate, cache = tmp_path / 'source repo', tmp_path / 'candidate', tmp_path / '.cache'
    repo.mkdir()
    (candidate / 'files').mkdir(parents=True)
    cache.mkdir()
    git(repo, 'init', '-q', '-b', 'main')
    for name, raw in {**BEFORE, 'unrelated.txt': b'unrelated baseline\n'}.items():
        (repo / name).write_bytes(raw)
    git(repo, 'add', '--', 'a.txt', 'gone.txt', 'unrelated.txt')
    git(repo, 'commit', '-qm', 'Disposable candidate baseline')
    baseline = git(repo, 'rev-parse', 'HEAD').decode().strip()
    changes = [
        dict(path='a.txt', action='modified', sha256=sha(AFTER['a.txt']), size=4, content_file='files/000000.bin'),
        dict(path='gone.txt', action='deleted', sha256=None, size=0, content_file=None),
        dict(path='new.txt', action='added', sha256=sha(AFTER['new.txt']), size=6, content_file='files/000001.bin'),
    ]
    manifest = dict(schema_version=1, repo=str(repo), workspace=str(tmp_path / 'absent producer tree'),
                    baseline=baseline, scopes=['a.txt', 'gone.txt', 'new.txt'], changes=changes)
    (candidate / 'files/000000.bin').write_bytes(AFTER['a.txt'])
    (candidate / 'files/000001.bin').write_bytes(AFTER['new.txt'])
    result = SimpleNamespace(workspace=tmp_path, repo=repo, candidate=candidate, cache=cache,
                             baseline=baseline, manifest=manifest)
    write_manifest(result)
    return result


def review(case, **changes):
    kwargs = dict(source_repo=case.repo, workspace=case.workspace, review_dir=case.cache / 'review')
    kwargs.update(changes)
    return prepare_review(case.candidate, **kwargs)


def reviewed(case, **changes):
    result = review(case, **changes)
    assert result.status == 'reviewed' and result.plan is not None and not result.errors
    return result


def apply(case, result, **changes):
    kwargs = dict(workspace=case.workspace, apply_dir=case.cache / 'apply',
                  approval=ApplyApproval(result.plan_digest, 'Explicit offline test approval for disposable fixture only'))
    kwargs.update(changes)
    return apply_candidate(result.plan, **kwargs)


def blocked_review(result):
    assert result.status == 'blocked' and result.errors
    assert result.plan is None and result.plan_digest is None


def metadata(repo):
    return (git(repo, 'rev-parse', 'HEAD'), git(repo, 'symbolic-ref', 'HEAD'),
            (repo / '.git/index').read_bytes(),
            {p.relative_to(repo / '.git/refs').as_posix(): p.read_bytes()
             for p in (repo / '.git/refs').rglob('*') if p.is_file()})


def assert_source_before(case):
    assert (case.repo / 'a.txt').read_bytes() == BEFORE['a.txt']
    assert (case.repo / 'gone.txt').read_bytes() == BEFORE['gone.txt']
    assert not (case.repo / 'new.txt').exists()


def journal(result):
    assert result.journal is not None
    events = [json.loads(line) for line in result.journal.read_bytes().decode('utf-8').splitlines()]
    assert [entry['seq'] for entry in events] == list(range(1, len(events) + 1))
    assert all(set(entry) == {'seq', 'event', 'path', 'data'} for entry in events)
    assert events[-1]['event'] == 'finished'
    assert events[-1]['data']['status'] == result.status
    return events


def rewrite_plan_digest(plan_path, data):
    body = {key: value for key, value in data.items() if key != 'plan_digest'}
    data['plan_digest'] = sha(canonical(body))
    plan_path.write_bytes(json.dumps(data, ensure_ascii=False).encode('utf-8'))
    return data['plan_digest']


def test_exact_fixture_plan_diff_evidence_and_independent_canonical_digests(case):
    marker = case.workspace / 'evidence-command-must-not-run'
    evidence = (
        CheckEvidence((sys.executable, '-c', f'open({str(marker)!r}, "w").write("BAD")'), 7, 'failed caller assertion'),
        CheckEvidence(('not-executed',), None, 'not run'),
    )
    before_metadata = metadata(case.repo)
    result = reviewed(case, check_evidence=evidence)
    assert_source_before(case)
    assert metadata(case.repo) == before_metadata
    assert not marker.exists()
    data = json.loads(result.plan.read_bytes().decode('utf-8'))
    assert set(data) == {'schema_version', 'source_repo', 'candidate_dir', 'baseline', 'branch',
                         'index_sha256', 'candidate_digest', 'check_evidence', 'changes', 'plan_digest'}
    assert data['schema_version'] == 1 and data['baseline'] == case.baseline
    assert data['source_repo'] == str(case.repo) and data['candidate_dir'] == str(case.candidate)
    assert data['branch'] == 'refs/heads/main'
    assert data['index_sha256'] == sha((case.repo / '.git/index').read_bytes())
    candidate_body = {'manifest_sha256': sha((case.candidate / 'manifest.json').read_bytes()),
                      'files': [{'content_file': f'files/{i:06d}.bin', 'sha256': sha(raw), 'size': len(raw)}
                                for i, raw in enumerate((b'new\n', b'hello\n'))]}
    assert data['candidate_digest'] == sha(canonical(candidate_body))
    body = {key: value for key, value in data.items() if key != 'plan_digest'}
    assert result.plan_digest == data['plan_digest'] == sha(canonical(body))
    assert data['check_evidence'] == [dict(command=list(item.command), returncode=item.returncode,
                                          result=item.result, provenance='caller_supplied_not_verified') for item in evidence]
    expected_snapshots = [
        ('a.txt', 'modified', b'old\n', 'before/000000.bin', b'new\n', 'after/000000.bin'),
        ('gone.txt', 'deleted', b'bye\n', 'before/000001.bin', None, None),
        ('new.txt', 'added', None, None, b'hello\n', 'after/000001.bin'),
    ]
    assert len(data['changes']) == 3
    for entry, (path, action, old, before_file, new, after_file) in zip(data['changes'], expected_snapshots, strict=True):
        assert set(entry) == {'path', 'action', 'before_sha256', 'before_size', 'before_file',
                              'after_sha256', 'after_size', 'after_file', 'mode', 'diff_kind', 'diff', 'diff_truncated'}
        assert (entry['path'], entry['action'], entry['mode']) == (path, action, '100644')
        for prefix, raw, filename in [('before', old, before_file), ('after', new, after_file)]:
            assert entry[prefix + '_file'] == filename
            assert entry[prefix + '_sha256'] == (sha(raw) if raw is not None else None)
            assert entry[prefix + '_size'] == (len(raw) if raw is not None else 0)
            if filename is not None:
                assert (result.plan.parent / filename).read_bytes() == raw
        assert entry['diff_kind'] == 'text' and not entry['diff_truncated']
        assert 'a/' + path in entry['diff'] and 'b/' + path in entry['diff']
    with pytest.raises(FrozenInstanceError):
        result.status = 'applied'


def test_success_changes_only_approved_files_preserves_metadata_permissions_backups_and_journal(case):
    (case.repo / 'unrelated.txt').write_bytes(b'dirty unrelated editor text\r\n')
    (case.repo / 'untracked.txt').write_bytes(b'user untracked')
    original_metadata = metadata(case.repo)
    original_mode = stat.S_IMODE((case.repo / 'a.txt').stat().st_mode)
    result = reviewed(case)
    applied = apply(case, result)
    assert applied.status == 'applied' and not applied.errors
    assert (case.repo / 'a.txt').read_bytes() == b'new\n'
    assert (case.repo / 'new.txt').read_bytes() == b'hello\n'
    assert not (case.repo / 'gone.txt').exists()
    assert (case.repo / 'unrelated.txt').read_bytes() == b'dirty unrelated editor text\r\n'
    assert (case.repo / 'untracked.txt').read_bytes() == b'user untracked'
    assert metadata(case.repo) == original_metadata
    assert stat.S_IMODE((case.repo / 'a.txt').stat().st_mode) == original_mode
    backups = {p.read_bytes() for p in (case.cache / 'apply' / 'backup').glob('*.bin')}
    assert backups == {b'old\n', b'bye\n'}
    events = journal(applied)
    assert events[0]['event'] == 'prepared'
    assert events[0]['data']['plan_digest'] == result.plan_digest
    assert [event['path'] for event in events if event['event'] == 'operation_started'] == ['a.txt', 'gone.txt', 'new.txt']
    assert [event['path'] for event in events if event['event'] == 'operation_done'] == ['a.txt', 'gone.txt', 'new.txt']


@pytest.mark.parametrize('kind', ['missing', 'wrong_digest'])
def test_no_approval_or_wrong_digest_does_not_mutate_source(case, kind):
    result = reviewed(case)
    old_metadata = metadata(case.repo)
    approval = None if kind == 'missing' else ApplyApproval('0' * 64, 'test only')
    applied = apply(case, result, approval=approval)
    assert applied.status == 'blocked' and applied.errors
    assert_source_before(case)
    assert metadata(case.repo) == old_metadata


@pytest.mark.parametrize('path', ['a.txt', 'gone.txt', 'new.txt'])
def test_dirty_touched_source_before_review_is_conflict(case, path):
    (case.repo / path).write_bytes(b'local editor changes')
    blocked_review(review(case))
    assert (case.repo / path).read_bytes() == b'local editor changes'


@pytest.mark.parametrize('change', ['touched', 'head', 'branch', 'index', 'added_untracked'])
def test_source_preconditions_rechecked_after_review(case, change):
    result = reviewed(case)
    if change == 'touched':
        (case.repo / 'a.txt').write_bytes(b'foreign editor')
    elif change == 'head':
        git(case.repo, 'commit', '--allow-empty', '-qm', 'Advance disposable HEAD')
    elif change == 'branch':
        git(case.repo, 'branch', 'other')
        git(case.repo, 'symbolic-ref', 'HEAD', 'refs/heads/other')
    elif change == 'index':
        (case.repo / 'unrelated.txt').write_bytes(b'staged unrelated edit')
        git(case.repo, 'add', '--', 'unrelated.txt')
    else:
        (case.repo / 'new.txt').write_bytes(b'foreign new file')
    before = metadata(case.repo)
    applied = apply(case, result)
    assert applied.status == 'blocked' and applied.errors
    assert metadata(case.repo) == before
    if change == 'touched':
        assert (case.repo / 'a.txt').read_bytes() == b'foreign editor'


def test_unrelated_unstaged_change_after_review_is_preserved_and_not_conflict(case):
    result = reviewed(case)
    (case.repo / 'unrelated.txt').write_bytes(b'editor after review')
    assert apply(case, result).status == 'applied'
    assert (case.repo / 'unrelated.txt').read_bytes() == b'editor after review'


@pytest.mark.parametrize('kind', ['manifest_whitespace', 'blob', 'plan', 'before', 'after'])
def test_tampering_review_inputs_or_snapshots_blocks_apply(case, kind):
    result = reviewed(case)
    if kind == 'manifest_whitespace':
        path = case.candidate / 'manifest.json'
        path.write_bytes(path.read_bytes() + b'\n')
    elif kind == 'blob':
        (case.candidate / 'files/000000.bin').write_bytes(b'bad\n')
    elif kind == 'plan':
        data = json.loads(result.plan.read_text(encoding='utf-8'))
        data['changes'][0]['diff'] += 'tamper'
        result.plan.write_bytes(canonical(data))
    else:
        (result.plan.parent / kind / '000000.bin').write_bytes(b'tamper')
    assert apply(case, result).status == 'blocked'
    assert_source_before(case)


def test_bundle_after_bytes_are_not_read_from_informational_producer_tree(case):
    producer = Path(case.manifest['workspace'])
    producer.mkdir()
    (producer / 'a.txt').write_bytes(b'WRONG producer bytes')
    result = reviewed(case)
    assert apply(case, result).status == 'applied'
    assert (case.repo / 'a.txt').read_bytes() == b'new\n'


@pytest.mark.parametrize('raw', [b'[]', b'{}', b'bad\xff', b'{"schema_version":1,"schema_version":1}', b'{"x":NaN}', b'{"x":Infinity}', b'```json\n{}\n```'])
def test_invalid_manifest_is_blocked(case, raw):
    (case.candidate / 'manifest.json').write_bytes(raw)
    blocked_review(review(case))
    assert_source_before(case)


@pytest.mark.parametrize(('field', 'value'), [('schema_version', True), ('schema_version', 2), ('baseline', 'not-an-oid'), ('repo', 'wrong'), ('unexpected', 1)])
def test_manifest_schema_and_source_binding(case, field, value):
    case.manifest[field] = value
    write_manifest(case)
    blocked_review(review(case))


@pytest.mark.parametrize(('field', 'value'), [('size', True), ('size', -1), ('sha256', 'F' * 64), ('sha256', '0' * 64), ('action', 'rename'), ('content_file', '../escape'), ('content_file', 'files/name.bin'), ('unexpected', 1)])
def test_change_schema_and_blob_validation(case, field, value):
    case.manifest['changes'][0][field] = value
    write_manifest(case)
    blocked_review(review(case))


@pytest.mark.parametrize('kind', ['extra_blob', 'missing_blob', 'duplicate_blob', 'unordered', 'duplicate_path', 'prefix_collision', 'case_collision', 'out_of_scope'])
def test_manifest_set_consistency_and_no_unaccounted_content(case, kind):
    changes = case.manifest['changes']
    if kind == 'extra_blob':
        (case.candidate / 'files/999999.bin').write_bytes(b'extra')
    elif kind == 'missing_blob':
        (case.candidate / 'files/000000.bin').unlink()
    elif kind == 'duplicate_blob':
        changes[-1].update(content_file='files/000000.bin', sha256=changes[0]['sha256'], size=4)
    elif kind == 'unordered':
        changes.reverse()
    elif kind == 'duplicate_path':
        changes[-1]['path'] = 'a.txt'
    elif kind == 'prefix_collision':
        changes[-1]['path'] = 'a.txt/child'
        case.manifest['scopes'].append('a.txt/child')
    elif kind == 'case_collision':
        changes[-1]['path'] = 'A.TXT'
        case.manifest['scopes'].append('A.TXT')
    else:
        case.manifest['scopes'] = ['a']
    write_manifest(case)
    blocked_review(review(case))


BAD_PATHS = ('../escape', '/absolute', '//server/share', 'C:/drive', 'a\\b', 'a:b', 'a//b',
             'a/./b', 'a/../b', 'a\x00b', 'a\nb', 'a<', 'a>', 'a|b', 'a"b', 'a*', 'a?',
             'a.', 'a ', 'src./file', 'src /file', 'CON', 'con.txt', 'AUX', 'NUL.bin',
             'PRN', 'COM1.txt', 'LPT9', '.git/config', 'nested/.codex/x', '.agents/x', '.aws/x')


@pytest.mark.parametrize('path', BAD_PATHS)
def test_path_aliases_and_protected_names_block_before_source_mutation(case, path):
    case.manifest['changes'][0]['path'] = path
    case.manifest['scopes'] = [path, 'gone.txt', 'new.txt']
    write_manifest(case)
    blocked_review(review(case))
    assert_source_before(case)


@pytest.mark.parametrize('path', ['.env', '.env.local', 'private.key', 'cert.pem', 'nested/.env'])
def test_secret_like_names_rejected_before_reading_contents(case, monkeypatch, path):
    case.manifest['changes'][0]['path'] = path
    case.manifest['scopes'] = [path, 'gone.txt', 'new.txt']
    write_manifest(case)
    original_open = Path.open
    def forbid_contents(target, *args, **kwargs):
        if target == case.repo / path or target == case.candidate / 'files/000000.bin':
            pytest.fail('A forbidden name must be rejected before candidate/source content read')
        return original_open(target, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', forbid_contents)
    blocked_review(review(case))


@pytest.mark.parametrize('where', ['blob', 'source', 'snapshot'])
@pytest.mark.parametrize('link_kind', ['hardlink', 'symlink'])
def test_links_are_rejected_before_following_contents(case, tmp_path, where, link_kind):
    result = reviewed(case) if where == 'snapshot' else None
    path = case.candidate / 'files/000000.bin' if where == 'blob' else case.repo / 'a.txt' if where == 'source' else result.plan.parent / 'after/000000.bin'
    target = tmp_path / 'synthetic-link-target'
    target.write_bytes(path.read_bytes())
    path.unlink()
    try:
        if link_kind == 'hardlink':
            os.link(target, path)
        else:
            path.symlink_to(target)
    except OSError as error:
        pytest.skip(f'OS did not permit {link_kind}: {error}')
    if result is None:
        blocked_review(review(case))
    else:
        assert apply(case, result).status == 'blocked'


def test_candidate_directory_symlink_is_rejected_before_resolve_reads(case, tmp_path):
    link = tmp_path / 'bundle-link'
    try:
        link.symlink_to(case.candidate, target_is_directory=True)
    except OSError as error:
        pytest.skip(f'OS did not permit directory symlink: {error}')
    with pytest.raises(ValueError):
        prepare_review(link, source_repo=case.repo, workspace=case.workspace, review_dir=case.cache / 'review')


def test_recomputed_plan_digest_does_not_authorize_invalid_snapshot_paths(case):
    result = reviewed(case)
    data = json.loads(result.plan.read_text(encoding='utf-8'))
    data['changes'][0]['after_file'] = '../escape.bin'
    digest = rewrite_plan_digest(result.plan, data)
    assert apply(case, result, approval=ApplyApproval(digest, 'synthetic explicit approval')).status == 'blocked'
    assert_source_before(case)


def test_empty_changes_can_be_reviewed_but_not_applied(case):
    case.manifest['changes'] = []
    case.manifest['scopes'] = []
    for file in (case.candidate / 'files').iterdir():
        file.unlink()
    write_manifest(case)
    result = reviewed(case)
    assert json.loads(result.plan.read_text(encoding='utf-8'))['check_evidence'] == []
    assert apply(case, result).status == 'blocked'
    assert_source_before(case)


@pytest.mark.parametrize('phase', ['review', 'apply'])
def test_existing_service_directory_preserved(case, phase):
    destination = case.cache / phase
    result = reviewed(case) if phase == 'apply' else None
    destination.mkdir()
    (destination / 'sentinel').write_bytes(b'keep')
    with pytest.raises(FileExistsError):
        apply(case, result) if phase == 'apply' else review(case)
    assert (destination / 'sentinel').read_bytes() == b'keep'


@pytest.mark.parametrize('argument', ['review_dir', 'source_repo', 'workspace'])
def test_wrong_python_path_types_raise_before_review(case, argument):
    with pytest.raises(TypeError):
        review(case, **{argument: 'not-a-Path'})


@pytest.mark.parametrize('timeout', [0, -1, float('nan'), float('inf')])
def test_bad_timeout_values(case, timeout):
    with pytest.raises(ValueError):
        review(case, timeout_seconds=timeout)


@pytest.mark.parametrize('timeout', [True, None, '1'])
def test_bad_timeout_types(case, timeout):
    with pytest.raises(TypeError):
        review(case, timeout_seconds=timeout)


@pytest.mark.parametrize('value', ['unsafe.cmd', 'unsafe.BAT', '', 'bad\x00path'])
def test_unsafe_git_launcher_values_rejected(case, value):
    with pytest.raises(ValueError):
        review(case, git_executable=value)


def test_missing_git_is_operational_blocked(case):
    blocked_review(review(case, git_executable='orchestra-no-such-git'))


def test_real_git_timeout_is_blocked(case):
    blocked_review(review(case, timeout_seconds=.000001))


def test_review_destination_outside_cache_rejected(case):
    with pytest.raises(ValueError):
        review(case, review_dir=case.workspace / 'not-cache')


def nested_source_bundle(case, added_path):
    # Source is also the allowed workspace, a supported real-project topology.
    cache = case.repo / '.cache'
    cache.mkdir(exist_ok=True)
    (case.repo / '.gitignore').write_bytes(b'.cache/\n')
    candidate = cache / 'nested-bundle'
    (candidate / 'files').mkdir(parents=True)
    raw = b'explicit added candidate\n'
    (candidate / 'files/000000.bin').write_bytes(raw)
    manifest = dict(schema_version=1, repo=str(case.repo), workspace=str(case.repo / 'absent producer'),
                    baseline=case.baseline, scopes=[added_path],
                    changes=[dict(path=added_path, action='added', sha256=sha(raw), size=len(raw),
                                  content_file='files/000000.bin')])
    inner = SimpleNamespace(workspace=case.repo, repo=case.repo, cache=cache,
                            candidate=candidate, baseline=case.baseline, manifest=manifest)
    write_manifest(inner)
    return inner


def test_review_destination_exact_added_source_target_rejected_before_mkdir(case):
    inner = nested_source_bundle(case, '.cache/review')
    target = inner.cache / 'review'
    original_metadata = metadata(inner.repo)
    original_bundle = {p.relative_to(inner.candidate).as_posix(): p.read_bytes()
                       for p in inner.candidate.rglob('*') if p.is_file()}
    with pytest.raises(ValueError):
        review(inner)
    assert not target.exists()
    assert_source_before(inner)
    assert metadata(inner.repo) == original_metadata
    assert {p.relative_to(inner.candidate).as_posix(): p.read_bytes()
            for p in inner.candidate.rglob('*') if p.is_file()} == original_bundle


def test_apply_directory_inside_candidate_rejected_before_mkdir(case):
    inner = nested_source_bundle(case, 'added-target.txt')
    result = reviewed(inner)
    destination = inner.candidate / 'apply-service'
    original_metadata = metadata(inner.repo)
    original_bundle = {p.relative_to(inner.candidate).as_posix(): p.read_bytes()
                       for p in inner.candidate.rglob('*') if p.is_file()}
    with pytest.raises(ValueError):
        apply(inner, result, apply_dir=destination)
    assert not destination.exists()
    assert not (inner.repo / 'added-target.txt').exists()
    assert metadata(inner.repo) == original_metadata
    assert {p.relative_to(inner.candidate).as_posix(): p.read_bytes()
            for p in inner.candidate.rglob('*') if p.is_file()} == original_bundle


def test_apply_destination_exact_added_source_target_rejected_before_mkdir(case):
    inner = nested_source_bundle(case, '.cache/apply')
    result = reviewed(inner)
    target = inner.cache / 'apply'
    original_metadata = metadata(inner.repo)
    with pytest.raises(ValueError):
        apply(inner, result)
    assert not target.exists()
    assert_source_before(inner)
    assert metadata(inner.repo) == original_metadata


def test_blob_above_eight_mib_blocked(case):
    raw = b'x' * (8 * MIB + 1)
    (case.candidate / 'files/000000.bin').write_bytes(raw)
    case.manifest['changes'][0].update(size=len(raw), sha256=sha(raw))
    write_manifest(case)
    blocked_review(review(case))


def test_aggregate_after_limit_blocked_with_small_shared_fixture_buffer(case):
    raw = b'x' * (8 * MIB)
    case.manifest['changes'] = []
    case.manifest['scopes'] = ['large']
    for original in (case.candidate / 'files').iterdir():
        original.unlink()
    for number in range(9):
        content_file = f'files/{number:06d}.bin'
        (case.candidate / content_file).write_bytes(raw)
        case.manifest['changes'].append(dict(path=f'large/{number}.bin', action='added', sha256=sha(raw), size=len(raw), content_file=content_file))
    write_manifest(case)
    blocked_review(review(case))


def test_aggregate_before_snapshots_above_sixtyfour_mib_is_blocked(case):
    # One compressible Git object is shared by nine real source files; no GiB data.
    raw = b'\0' * (8 * MIB)
    large = case.repo / 'large'
    large.mkdir()
    for number in range(9):
        (large / f'{number}.bin').write_bytes(raw)
    git(case.repo, 'add', '--', 'large')
    git(case.repo, 'commit', '-qm', 'Disposable before-aggregate boundary')
    case.manifest['baseline'] = git(case.repo, 'rev-parse', 'HEAD').decode().strip()
    case.manifest['scopes'] = ['large']
    case.manifest['changes'] = [dict(path=f'large/{number}.bin', action='deleted',
                                    sha256=None, size=0, content_file=None) for number in range(9)]
    for path in (case.candidate / 'files').iterdir():
        path.unlink()
    write_manifest(case)
    original_metadata = metadata(case.repo)
    blocked_review(review(case))
    assert metadata(case.repo) == original_metadata
    assert all((large / f'{number}.bin').stat().st_size == 8 * MIB for number in range(9))


@pytest.mark.parametrize('collection', ['changes', 'evidence'])
def test_more_than_one_thousand_entries_rejected_before_git_or_blob_reads(case, monkeypatch, collection):
    if collection == 'changes':
        case.manifest['scopes'] = ['bulk']
        case.manifest['changes'] = [dict(path=f'bulk/{number:04d}.txt', action='deleted',
                                        sha256=None, size=0, content_file=None) for number in range(1001)]
        for path in (case.candidate / 'files').iterdir():
            path.unlink()
        write_manifest(case)
    original_open = Path.open
    def forbid_blobs(path, *args, **kwargs):
        if path.parent == case.candidate / 'files':
            pytest.fail('Collection limit must be checked before blob content reads')
        return original_open(path, *args, **kwargs)
    def forbid_git(*args, **kwargs):
        pytest.fail('Collection limit must be checked before Git launch')
    monkeypatch.setattr(Path, 'open', forbid_blobs)
    monkeypatch.setattr(subprocess, 'Popen', forbid_git)
    if collection == 'changes':
        blocked_review(review(case))
    else:
        with pytest.raises(ValueError):
            review(case, check_evidence=tuple(CheckEvidence(('never-executed',), 0, '') for _ in range(1001)))
        assert not (case.cache / 'review').exists()


def test_evidence_limits_and_strict_returncode_types(case):
    with pytest.raises((ValueError, TypeError)):
        review(case, check_evidence=(CheckEvidence(('not-executed',), True, 'not valid code'),))


@pytest.mark.parametrize('container', [None, []])
def test_wrong_evidence_container_is_api_type_error(case, container):
    with pytest.raises(TypeError):
        review(case, check_evidence=container)
    assert not (case.cache / 'review').exists()


@pytest.mark.parametrize('metadata_kind', ['redirect_file', 'symlink'])
def test_source_git_metadata_rejected_before_first_git_subprocess(case, monkeypatch, metadata_kind):
    source = case.workspace / 'redirected source'
    source.mkdir()
    metadata_path = source / '.git'
    if metadata_kind == 'redirect_file':
        metadata_path.write_text('gitdir: ' + str(case.repo / '.git') + '\n', encoding='utf-8')
    else:
        try:
            metadata_path.symlink_to(case.repo / '.git', target_is_directory=True)
        except OSError as error:
            pytest.skip(f'OS did not permit metadata symlink: {error}')
    case.manifest['repo'] = str(source)
    write_manifest(case)
    def forbidden(*args, **kwargs):
        pytest.fail('Git must not inspect linked or redirected source metadata before lexical rejection')
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    blocked_review(review(case, source_repo=source))


def test_simulated_reparse_source_git_metadata_blocked_before_git_not_os_proof(case, monkeypatch):
    source = case.workspace / 'simulated reparse source'
    source.mkdir()
    metadata_path = source / '.git'
    metadata_path.mkdir()
    case.manifest['repo'] = str(source)
    write_manifest(case)
    real_lstat = Path.lstat
    def reparse_lstat(path, *args, **kwargs):
        actual = real_lstat(path, *args, **kwargs)
        if path == metadata_path:
            return SimpleNamespace(st_mode=actual.st_mode, st_nlink=actual.st_nlink,
                                   st_file_attributes=getattr(actual, 'st_file_attributes', 0) | 0x400)
        return actual
    def forbidden(*args, **kwargs):
        pytest.fail('Simulated reparse metadata must be rejected before Git launch')
    monkeypatch.setattr(Path, 'lstat', reparse_lstat)
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    blocked_review(review(case, source_repo=source))


def test_evidence_result_above_sixtyfour_kib_is_rejected(case):
    with pytest.raises(ValueError):
        review(case, check_evidence=(CheckEvidence(('not-executed',), 0, 'x' * (64 * 1024 + 1)),))


def test_binary_and_crlf_snapshots_are_byte_exact(case):
    binary = b'\x00\xff\r\n'
    (case.candidate / 'files/000000.bin').write_bytes(binary)
    case.manifest['changes'][0].update(size=len(binary), sha256=sha(binary))
    write_manifest(case)
    result = reviewed(case)
    data = json.loads(result.plan.read_text(encoding='utf-8'))
    assert data['changes'][0]['diff_kind'] == 'binary' and data['changes'][0]['diff'] == ''
    assert apply(case, result).status == 'applied'
    assert (case.repo / 'a.txt').read_bytes() == binary


def test_review_source_crlf_difference_is_conflict_not_silent_normalization(case):
    (case.repo / 'a.txt').write_bytes(b'old\r\n')
    blocked_review(review(case))
    assert (case.repo / 'a.txt').read_bytes() == b'old\r\n'


def test_mid_apply_error_rolls_back_real_prior_mutation(case, monkeypatch):
    result = reviewed(case)
    original_unlink = Path.unlink
    injected = []
    def fail_delete(path, *args, **kwargs):
        if path == case.repo / 'gone.txt' and not injected:
            assert (case.repo / 'a.txt').read_bytes() == b'new\n'
            injected.append(True)
            raise OSError('injected delete failure after first real modification')
        return original_unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', fail_delete)
    applied = apply(case, result)
    assert injected and applied.status == 'rolled_back' and applied.errors
    assert_source_before(case)
    assert 'rollback_started' in [item['event'] for item in journal(applied)]


def test_current_started_replace_that_mutates_then_raises_is_undone(case, monkeypatch):
    result = reviewed(case)
    real_replace = os.replace
    injected = []
    def replace_then_fail(src, dst, *args, **kwargs):
        answer = real_replace(src, dst, *args, **kwargs)
        if Path(dst) == case.repo / 'a.txt' and not injected:
            assert (case.repo / 'a.txt').read_bytes() == b'new\n'
            injected.append(True)
            raise OSError('replace completed but acknowledgement failed')
        return answer
    monkeypatch.setattr(os, 'replace', replace_then_fail)
    applied = apply(case, result)
    assert injected and applied.status == 'rolled_back'
    assert_source_before(case)
    events = journal(applied)
    assert any(item['event'] == 'operation_started' and item['path'] == 'a.txt' for item in events)


def test_current_started_delete_that_mutates_then_raises_is_undone(case, monkeypatch):
    result = reviewed(case)
    real_unlink = Path.unlink
    injected = []
    def delete_then_fail(path, *args, **kwargs):
        answer = real_unlink(path, *args, **kwargs)
        if path == case.repo / 'gone.txt' and not injected:
            injected.append(True)
            raise OSError('delete completed but acknowledgement failed')
        return answer
    monkeypatch.setattr(Path, 'unlink', delete_then_fail)
    applied = apply(case, result)
    assert injected and applied.status == 'rolled_back'
    assert_source_before(case)
    journal(applied)


def test_owned_partial_exclusive_creation_failure_is_removed_during_rollback(case, monkeypatch):
    result = reviewed(case)
    real_open = Path.open
    injected = []
    class PartialWriter:
        def __init__(self, stream):
            self.stream = stream
        def __enter__(self):
            self.stream.__enter__()
            return self
        def __exit__(self, *args):
            return self.stream.__exit__(*args)
        def fileno(self):
            return self.stream.fileno()
        def write(self, data):
            self.stream.write(data[:2])
            self.stream.flush()
            injected.append(True)
            raise OSError('injected partial write after exclusive creation')
    def partial_create(path, mode='r', *args, **kwargs):
        stream = real_open(path, mode, *args, **kwargs)
        if path == case.repo / 'new.txt' and mode == 'xb' and not injected:
            return PartialWriter(stream)
        return stream
    monkeypatch.setattr(Path, 'open', partial_create)
    applied = apply(case, result)
    assert injected and applied.status == 'rolled_back'
    assert_source_before(case)
    journal(applied)


def test_foreign_exclusive_create_collision_same_after_bytes_is_not_deleted(case, monkeypatch):
    result = reviewed(case)
    real_open = Path.open
    injected = []
    def foreign_collision(path, mode='r', *args, **kwargs):
        if path == case.repo / 'new.txt' and mode == 'xb' and not injected:
            with real_open(path, 'xb') as foreign:
                foreign.write(b'hello\n')
            injected.append(True)
            raise FileExistsError('foreign producer won exclusive creation with identical bytes')
        return real_open(path, mode, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', foreign_collision)
    applied = apply(case, result)
    assert injected and applied.status == 'rollback_failed'
    assert (case.repo / 'new.txt').read_bytes() == b'hello\n'
    assert (case.repo / 'a.txt').read_bytes() == b'old\n'
    assert (case.repo / 'gone.txt').read_bytes() == b'bye\n'
    assert any(item['event'] == 'rollback_conflict' and item['path'] == 'new.txt' for item in journal(applied))


def test_foreign_same_bytes_replacement_after_owned_create_is_not_deleted(case, monkeypatch):
    result = reviewed(case)
    real_chmod, real_replace = os.chmod, os.replace
    injected = []
    def replace_owned_target_then_fail(path, mode, *args, **kwargs):
        if Path(path) == case.repo / 'new.txt' and not injected:
            target = Path(path)
            assert target.read_bytes() == b'hello\n'
            owned = target.lstat()
            foreign = case.workspace / 'foreign-identical-bytes.tmp'
            foreign.write_bytes(b'hello\n')
            other = foreign.lstat()
            assert (owned.st_dev, owned.st_ino) != (other.st_dev, other.st_ino)
            real_replace(foreign, target)
            injected.append(True)
            raise OSError('foreign actor replaced a successful owned create with identical bytes')
        return real_chmod(path, mode, *args, **kwargs)
    monkeypatch.setattr(os, 'chmod', replace_owned_target_then_fail)
    applied = apply(case, result)
    assert injected and applied.status == 'rollback_failed'
    assert (case.repo / 'new.txt').read_bytes() == b'hello\n'
    assert (case.repo / 'a.txt').read_bytes() == b'old\n'
    assert (case.repo / 'gone.txt').read_bytes() == b'bye\n'
    assert any(item['event'] == 'rollback_conflict' and item['path'] == 'new.txt' for item in journal(applied))


def test_rollback_does_not_overwrite_foreign_concurrent_bytes(case, monkeypatch):
    result = reviewed(case)
    real_unlink = Path.unlink
    injected = []
    def concurrent_edit_and_fail(path, *args, **kwargs):
        if path == case.repo / 'gone.txt' and not injected:
            assert (case.repo / 'a.txt').read_bytes() == b'new\n'
            injected.append(True)
            (case.repo / 'a.txt').write_bytes(b'FOREIGN EDITOR CONTENT')
            raise OSError('injected failure concurrent with foreign edit')
        return real_unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', concurrent_edit_and_fail)
    applied = apply(case, result)
    assert injected and applied.status == 'rollback_failed' and applied.errors
    assert (case.repo / 'a.txt').read_bytes() == b'FOREIGN EDITOR CONTENT'
    assert (case.repo / 'gone.txt').read_bytes() == b'bye\n'
    assert not (case.repo / 'new.txt').exists()
    assert any(item['event'] == 'rollback_conflict' and item['path'] == 'a.txt' for item in journal(applied))
    assert b'old\n' in [path.read_bytes() for path in (case.cache / 'apply' / 'backup').glob('*.bin')]


def test_journal_io_error_after_mutation_never_returns_applied(case, monkeypatch):
    result = reviewed(case)
    real_open = Path.open
    injected = []
    def journal_failure(path, *args, **kwargs):
        if path == case.cache / 'apply' / 'journal.jsonl' and not injected and (case.repo / 'a.txt').read_bytes() == b'new\n':
            injected.append(True)
            raise OSError('injected journal IO after real mutation')
        return real_open(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', journal_failure)
    applied = apply(case, result)
    assert injected and applied.status == 'rolled_back' and applied.errors
    assert_source_before(case)

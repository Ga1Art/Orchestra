"""Independent pilot-001 show tests with workspace-local runtime fixtures.

The pilot caller places --basetemp/cache outside its producer. In a normal
checkout, an ordinary checkout/.cache basetemp is valid too.

Constructed WorkflowResult is an explicitly trusted unit fixture, not an AI run.
Git/worktree/export/prepare_approval and CLI subprocesses are real.
"""

from dataclasses import replace
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from orchestra.approval_workflow import (
    ApprovalDecision, decide_approval, load_approval, prepare_approval,
)
from orchestra.orchestrator import AgentReport, CheckResult, CheckSpec, TaskSpec, WorkflowResult
from orchestra.workspaces import GitWorkspaceManager


PRODUCER = Path(__file__).resolve().parents[1]
CLI = PRODUCER / 'examples' / 'run_approval_workflow.py'
SRC = PRODUCER / 'src'
GIT = shutil.which('git')
ENVELOPE = {'schema_version', 'status', 'approval_digest', 'plan_digest', 'applicability', 'changes', 'final_checks', 'errors'}
PROJECTION = ('path', 'action', 'before_size', 'before_sha256', 'after_size', 'after_sha256', 'diff_kind', 'diff', 'diff_truncated')
CHECK_FIELDS = {'check_id', 'command', 'status', 'returncode', 'stdout', 'stderr', 'errors', 'provenance'}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode('utf-8')


def strict_object(pairs):
    result = {}
    for key, value in pairs:
        assert key not in result, 'Duplicate JSON key'
        result[key] = value
    return result


def decode_stdout(raw):
    # Platform CRLF is JSON framing whitespace, not unescaped content. Parse the
    # original bytes strictly: raw CR/LF inside strings still fail json.loads.
    ending = b'\r\n' if raw.endswith(b'\r\n') else b'\n'
    assert raw.endswith(ending) and not raw[:-len(ending)].endswith((b'\r', b'\n'))
    assert b'\x1b' not in raw
    assert all(byte < 128 for byte in raw), 'ensure_ascii=True is required'
    def reject_constant(value):
        pytest.fail('Non-JSON constant on stdout: ' + value)
    value = json.loads(raw.decode('ascii'), object_pairs_hook=strict_object, parse_constant=reject_constant)
    assert isinstance(value, dict) and set(value) == ENVELOPE
    assert value['schema_version'] == 1 and type(value['schema_version']) is int
    assert value['applicability'] == 'not_revalidated'
    assert isinstance(value['errors'], list)
    assert all(isinstance(item, str) for item in value['errors'])
    assert all(set(item) == set(PROJECTION) for item in value['changes'])
    assert all(set(item) == CHECK_FIELDS for item in value['final_checks'])
    return value


def git(repo, *args):
    result = subprocess.run([GIT, '-c', 'core.autocrlf=false', '-c', 'core.eol=lf',
        '-c', 'user.name=Disposable Pilot QA', '-c', 'user.email=qa@example.invalid', '-C', str(repo), *args],
        shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
    assert result.returncode == 0, result.stderr.decode('utf-8', errors='replace')
    return result.stdout


@pytest.fixture
def case(tmp_path):
    # Keep the caller's runtime paths workspace-local without hardcoding the
    # pilot's parent/artifacts layout into the exported, reusable test file.
    # A producer nested under workspace/.cache belongs to that workspace; a
    # normal checkout uses its own .cache. Pilot separation is enforced by argv.
    workspace = PRODUCER.resolve()
    for ancestor in PRODUCER.resolve().parents:
        if ancestor.name.casefold() == '.cache':
            workspace = ancestor.parent
            break
    tmp_path.resolve().relative_to((workspace / '.cache').resolve())
    assert GIT, 'Real disposable Git is required'
    source, cache = tmp_path / 'source', tmp_path / '.cache'
    source.mkdir()
    cache.mkdir()
    (source / 'agents').mkdir()
    for role in ('architect', 'developer', 'qa_engineer', 'reviewer'):
        (source / 'agents' / (role + '.md')).write_text('Synthetic instruction ' + role, encoding='utf-8')
    (source / 'a.txt').write_bytes(b'old\n')
    (source / 'gone.txt').write_bytes(b'bye\n')
    git(source, 'init', '-q', '-b', 'main')
    git(source, 'add', '--', 'a.txt', 'gone.txt', 'agents')
    git(source, 'commit', '-qm', 'Disposable show baseline')
    managed = cache / 'managed'
    managed.mkdir()
    manager = GitWorkspaceManager(source, managed)
    prepared = manager.prepare(managed / 'producer')
    assert prepared.status == 'prepared', prepared.errors
    tree = prepared.workspace
    (tree.path / 'a.txt').write_bytes(b'new\n')
    (tree.path / 'gone.txt').unlink()
    (tree.path / 'new.txt').write_bytes(b'hello\n')
    exported = manager.export(tree, ('a.txt', 'gone.txt', 'new.txt'), export_dir=managed / 'bundle')
    assert exported.status == 'exported', exported.errors
    task = TaskSpec('pilot-show-fixture', 'Independent CLI projection fixture', tree.path, tree.path / 'agents',
        ('a.txt', 'gone.txt', 'new.txt'), (), ('show-schema', 'read-only', 'fail-closed', 'regression'),
        (CheckSpec('verify', (sys.executable, '-c', "print('FINAL_SHOW_CHECK')"), 5),))
    reports = []
    for role in ('architect', 'developer', 'qa_engineer', 'reviewer'):
        payload = {}
        if role == 'architect':
            payload = dict(plan='Explicit unit fixture', developer_paths=list(task.developer_paths), qa_paths=[], criteria=list(task.criteria))
        elif role == 'reviewer':
            payload = dict(verdict='approved', accepted_criteria=list(task.criteria))
        reports.append(AgentReport(task.task_id, role, 'completed', 'NARRATIVE_NOT_A_CHECK', (), (), (), 'continue', payload))
    result = WorkflowResult(task.task_id, 'accepted', 1, tree.path / '.cache' / 'historical-workflow', tuple(reports),
        (CheckResult('verify', 'completed', 7, 'EARLIER_FAILED_CYCLE', '', ()),
         CheckResult('verify', 'completed', 0, 'FINAL_SHOW_CHECK\n', '', ())), ())
    return SimpleNamespace(workspace=tmp_path, source=source, cache=cache, candidate=exported.manifest.parent,
                           tree=tree, task=task, result=result, ticket=cache / 'ticket')


def pending(case):
    state = prepare_approval(case.task, case.result, case.candidate, source_repo=case.source,
                             workspace=case.workspace, approval_dir=case.ticket)
    assert state.status == 'pending_approval', state.errors
    return state


CLI_BOOTSTRAP = r'''
import runpy,sys
sys.path.insert(0,sys.argv[1])
script=sys.argv[2]
sys.argv=sys.argv[2:]
runpy.run_path(script,run_name='__main__')
'''


def cli_process(case, command='show', *extra):
    result = subprocess.run([sys.executable, '-I', '-S', '-B', '-c', CLI_BOOTSTRAP, str(SRC), str(CLI), command,
        '--workspace', str(case.workspace), '--approval-dir', str(case.ticket), *extra], cwd=case.workspace,
        shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
    return result


def import_cli(monkeypatch):
    monkeypatch.setattr(sys, 'dont_write_bytecode', True)
    spec = importlib.util.spec_from_file_location('pilot_show_cli_under_test', CLI)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def invoke_main(module, case, monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', [str(CLI), 'show', '--workspace', str(case.workspace), '--approval-dir', str(case.ticket)])
    try:
        code = module.main()
    except SystemExit as error:
        code = error.code
    out = capsys.readouterr()
    assert not out.err
    return code, decode_stdout(out.out.encode('utf-8'))


def files_below(path):
    return {p.relative_to(path).as_posix(): p.read_bytes() for p in path.rglob('*') if p.is_file()}


def assert_projection(value, case, state):
    plan = json.loads(state.plan.read_bytes())
    assert value['status'] == state.status
    assert value['approval_digest'] == state.approval_digest
    assert value['plan_digest'] == plan['plan_digest']
    assert value['changes'] == [{key: entry[key] for key in PROJECTION} for entry in plan['changes']]
    expected_checks = []
    for evidence in plan['check_evidence']:
        check = json.loads(evidence['result'])
        expected_checks.append(dict(check_id=check['check_id'], command=evidence['command'], status=check['status'],
            returncode=evidence['returncode'], stdout=check['stdout'], stderr=check['stderr'], errors=check['errors'],
            provenance='caller_supplied_not_verified'))
    assert value['final_checks'] == expected_checks
    assert value['errors'] == list(state.errors)


def test_new_process_exact_projection_uses_final_checks_and_preserves_every_saved_byte(case):
    state = pending(case)
    before = files_below(case.workspace)
    result = cli_process(case)
    assert result.returncode == 0 and not result.stderr
    value = decode_stdout(result.stdout)
    assert_projection(value, case, state)
    assert [item['path'] for item in value['changes']] == ['a.txt', 'gone.txt', 'new.txt']
    assert [item['before_size'] for item in value['changes']] == [4, 4, 0]
    assert [item['after_size'] for item in value['changes']] == [4, 0, 6]
    assert value['changes'][0]['before_sha256'] == sha(b'old\n')
    assert value['changes'][0]['after_sha256'] == sha(b'new\n')
    assert value['changes'][1]['after_sha256'] is None
    assert value['changes'][2]['before_sha256'] is None
    assert 'EARLIER_FAILED_CYCLE' not in result.stdout.decode()
    assert 'NARRATIVE_NOT_A_CHECK' not in result.stdout.decode()
    assert files_below(case.workspace) == before


def test_unit_show_forbids_git_providers_checks_decision_apply_and_source_reads(case, monkeypatch, capsys):
    state = pending(case)
    module = import_cli(monkeypatch)
    before = files_below(case.workspace)
    def forbidden(*args, **kwargs):
        pytest.fail('show must not invoke a mutating/executing path')
    import orchestra.approval_workflow as workflow
    import orchestra.candidates as candidates
    from orchestra.orchestrator import Orchestrator
    from orchestra.providers.codex import CodexAdapter
    from orchestra.runners import SubprocessCheckRunner
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    monkeypatch.setattr(workflow, 'decide_approval', forbidden)
    monkeypatch.setattr(workflow, 'prepare_approval', forbidden)
    monkeypatch.setattr(candidates, 'apply_candidate', forbidden)
    monkeypatch.setattr(GitWorkspaceManager, '_command', forbidden)
    monkeypatch.setattr(CodexAdapter, 'run', forbidden)
    monkeypatch.setattr(SubprocessCheckRunner, '__call__', forbidden)
    monkeypatch.setattr(Orchestrator, 'run', forbidden)
    for name in ('decide_approval', 'prepare_approval', 'apply_candidate'):
        monkeypatch.setattr(module, name, forbidden, raising=False)
    real_open = Path.open
    def guarded_open(path, mode='r', *args, **kwargs):
        absolute = path.absolute()
        if absolute.is_relative_to(case.source) or absolute.is_relative_to(case.candidate) or absolute.is_relative_to(case.tree.path):
            pytest.fail('show must not read current source/producer/bundle contents')
        if any(flag in mode for flag in ('w', 'a', 'x', '+')):
            pytest.fail('show must not create or rewrite files')
        return real_open(path, mode, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path, 'open', guarded_open)
        code, value = invoke_main(module, case, monkeypatch, capsys)
    assert code == 0
    assert_projection(value, case, state)
    assert files_below(case.workspace) == before


def test_changed_source_is_not_revalidated_and_saved_summary_stays_identical(case):
    state = pending(case)
    first = cli_process(case)
    assert first.returncode == 0
    (case.source / 'a.txt').write_bytes(b'current editor changes')
    second = cli_process(case)
    assert second.returncode == 0
    assert decode_stdout(second.stdout) == decode_stdout(first.stdout)
    assert_projection(decode_stdout(second.stdout), case, state)
    assert (case.source / 'a.txt').read_bytes() == b'current editor changes'


def test_unicode_and_ansi_from_check_output_and_diff_are_escaped(case):
    raw = 'Новая строка\x1b[31m\nещё\r\n'.encode('utf-8')
    (case.candidate / 'files/000000.bin').write_bytes(raw)
    manifest_path = case.candidate / 'manifest.json'
    manifest = json.loads(manifest_path.read_bytes())
    manifest['changes'][0].update(sha256=sha(raw), size=len(raw))
    manifest_path.write_bytes(canonical(manifest))
    check = replace(case.result.checks[-1], stdout='Привет\x1b[0m\nrow\r\n', stderr='диагностика\tend')
    case.result = replace(case.result, checks=case.result.checks[:-1] + (check,))
    state = pending(case)
    result = cli_process(case)
    assert result.returncode == 0
    value = decode_stdout(result.stdout)
    assert_projection(value, case, state)
    assert value['final_checks'][0]['stdout'] == check.stdout
    assert b'\\u001b' in result.stdout and b'\\u' in result.stdout


@pytest.mark.parametrize(('raw', 'kind'), [(b'\x00\xff\r\n', 'binary'), (b'x' * 65537, 'omitted')])
def test_binary_and_omitted_projection_does_not_dump_snapshot_contents(case, raw, kind):
    (case.candidate / 'files/000000.bin').write_bytes(raw)
    manifest_path = case.candidate / 'manifest.json'
    manifest = json.loads(manifest_path.read_bytes())
    manifest['changes'][0].update(sha256=sha(raw), size=len(raw))
    manifest_path.write_bytes(canonical(manifest))
    pending(case)
    result = cli_process(case)
    assert result.returncode == 0
    value = decode_stdout(result.stdout)
    assert value['changes'][0]['diff_kind'] == kind and value['changes'][0]['diff'] == ''
    assert len(result.stdout) < 12000


@pytest.mark.parametrize('action', ['approve', 'reject'])
def test_existing_decision_cli_and_show_preserve_terminal_receipts(case, action):
    state = pending(case)
    status_result = cli_process(case, 'status')
    assert status_result.returncode == 0 and json.loads(status_result.stdout)['status'] == 'pending_approval'
    decided = cli_process(case, action, '--digest', state.approval_digest, '--reference', 'Explicit disposable fixture decision')
    assert decided.returncode == 0
    expected = 'applied' if action == 'approve' else 'rejected'
    assert json.loads(decided.stdout)['status'] == expected
    before_show = files_below(case.workspace)
    shown = cli_process(case)
    assert shown.returncode == 0 and decode_stdout(shown.stdout)['status'] == expected
    assert files_below(case.workspace) == before_show


def test_valid_manual_intent_shows_verified_plan_without_retry(case):
    state = pending(case)
    plan = json.loads(state.plan.read_bytes())
    (case.ticket / 'decision.json').write_bytes(canonical(dict(schema_version=1, action='approve', digest=state.approval_digest, reference='Explicit synthetic saved intent')))
    (case.ticket / 'apply-started.json').write_bytes(canonical(dict(schema_version=1, approval_digest=state.approval_digest, plan_digest=plan['plan_digest'])))
    before = files_below(case.workspace)
    result = cli_process(case)
    assert result.returncode == 2
    value = decode_stdout(result.stdout)
    assert value['status'] == 'needs_manual' and value['errors'] and len(value['changes']) == 3
    assert value['approval_digest'] == state.approval_digest
    assert files_below(case.workspace) == before
    assert not (case.ticket / 'apply').exists()


@pytest.mark.parametrize('name', ['binding.json', 'review/plan.json', 'review/after/000000.bin'])
def test_corrupt_ticket_suppresses_unverified_summary_without_healing(case, name):
    pending(case)
    path = case.ticket / name
    path.write_bytes(b'corrupted')
    before = files_below(case.workspace)
    result = cli_process(case)
    assert result.returncode == 2
    value = decode_stdout(result.stdout)
    assert value['status'] == 'blocked' and value['errors']
    assert value['plan_digest'] is None and value['changes'] == [] and value['final_checks'] == []
    assert files_below(case.workspace) == before


@pytest.mark.parametrize('raw', [b'{"schema_version":1,"schema_version":1}', b'{"x":NaN}', b'bad\xff', b' ' * (8 * 1024 * 1024 + 1)])
def test_invalid_strict_json_or_oversize_is_safe_envelope(case, raw):
    pending(case)
    (case.ticket / 'binding.json').write_bytes(raw)
    result = cli_process(case)
    assert result.returncode == 2
    value = decode_stdout(result.stdout)
    assert value['status'] == 'blocked' and value['errors']
    assert value['approval_digest'] is None and value['plan_digest'] is None
    assert value['changes'] == [] and value['final_checks'] == []
    assert (case.ticket / 'binding.json').read_bytes() == raw


def test_missing_ticket_is_safe_envelope_not_created(case):
    result = cli_process(case)
    assert result.returncode == 2
    value = decode_stdout(result.stdout)
    assert value['status'] == 'blocked' and value['errors']
    assert value['approval_digest'] is None and value['plan_digest'] is None
    assert not case.ticket.exists()


def test_corruption_after_intent_keeps_needs_manual_and_no_untrusted_diff(case):
    state = pending(case)
    (case.ticket / 'decision.json').write_bytes(canonical(dict(schema_version=1, action='approve', digest=state.approval_digest, reference='Synthetic intent')))
    (case.ticket / 'review/plan.json').write_bytes(b'bad plan')
    before = files_below(case.workspace)
    result = cli_process(case)
    assert result.returncode == 2
    value = decode_stdout(result.stdout)
    assert value['status'] == 'needs_manual' and value['errors']
    assert value['plan_digest'] is None and value['changes'] == [] and value['final_checks'] == []
    assert files_below(case.workspace) == before


def test_plan_changed_between_load_and_summary_cannot_keep_old_digest(case, monkeypatch, capsys):
    pending(case)
    module = import_cli(monkeypatch)
    original_loader = load_approval
    changed = []
    def change_after_load(*args, **kwargs):
        state = original_loader(*args, **kwargs)
        if not changed and state.plan is not None:
            plan = json.loads(state.plan.read_bytes())
            plan['changes'][0]['diff'] += 'TAMPERED_AFTER_LOAD'
            body = {key: value for key, value in plan.items() if key != 'plan_digest'}
            plan['plan_digest'] = sha(canonical(body))
            state.plan.write_bytes(canonical(plan))
            changed.append(True)
        return state
    import orchestra.approval_workflow as workflow
    monkeypatch.setattr(workflow, 'load_approval', change_after_load)
    monkeypatch.setattr(module, 'load_approval', change_after_load, raising=False)
    code, value = invoke_main(module, case, monkeypatch, capsys)
    assert changed and code == 2
    assert value['status'] == 'blocked' and value['errors']
    assert value['approval_digest'] is None and value['plan_digest'] is None
    assert value['changes'] == [] and value['final_checks'] == []


def test_loader_io_exception_is_escaped_without_traceback_or_rewrite(case, monkeypatch, capsys):
    pending(case)
    module = import_cli(monkeypatch)
    before = files_below(case.workspace)
    def fail_loader(*args, **kwargs):
        raise OSError('Synthetic read failure Привет\x1b[31m')
    import orchestra.approval_workflow as workflow
    monkeypatch.setattr(workflow, 'load_approval', fail_loader)
    monkeypatch.setattr(module, 'load_approval', fail_loader, raising=False)
    code, value = invoke_main(module, case, monkeypatch, capsys)
    assert code == 2 and value['status'] == 'blocked' and value['errors']
    assert value['approval_digest'] is None and value['plan_digest'] is None
    assert value['changes'] == [] and value['final_checks'] == []
    assert files_below(case.workspace) == before


@pytest.mark.parametrize('kind', ['hardlink', 'symlink'])
def test_linked_plan_is_not_followed_to_display_unverified_summary(case, kind):
    state = pending(case)
    target = case.cache / 'synthetic-plan-target.json'
    target.write_bytes(state.plan.read_bytes())
    state.plan.unlink()
    try:
        if kind == 'hardlink':
            os.link(target, state.plan)
        else:
            state.plan.symlink_to(target)
    except OSError as error:
        pytest.skip(f'OS did not permit {kind}: {error}')
    result = cli_process(case)
    assert result.returncode == 2
    value = decode_stdout(result.stdout)
    assert value['status'] == 'blocked' and value['errors']
    assert value['changes'] == [] and value['final_checks'] == []


@pytest.mark.parametrize('argument', ['--digest', '--reference'])
def test_show_rejects_decision_arguments(case, argument):
    pending(case)
    before = files_below(case.workspace)
    result = cli_process(case, 'show', argument, 'must-not-approve')
    assert result.returncode == 2 and result.stderr
    assert not (case.ticket / 'decision.json').exists()
    assert files_below(case.workspace) == before


def test_cli_help_preserves_previous_commands_and_adds_show(case):
    result = subprocess.run([sys.executable, '-I', '-S', '-B', '-c', CLI_BOOTSTRAP, str(SRC), str(CLI), '--help'],
        cwd=case.workspace, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
    assert result.returncode == 0
    for command in ('status', 'approve', 'reject', 'demo', 'show'):
        assert command in result.stdout.decode('utf-8')

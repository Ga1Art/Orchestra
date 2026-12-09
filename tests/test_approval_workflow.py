"""Independent v0.8 checkpoint tests; scripted fixtures are not AI attestations.

Every Git repository and filesystem artifact is disposable and lives below the
workspace-local pytest --basetemp. The Orchestra source Git index is untouched.
"""

from dataclasses import asdict, replace
import hashlib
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
from orchestra.orchestrator import (
    AgentReport, CheckResult, CheckSpec, Orchestrator, TaskSpec, WorkflowResult,
)
from orchestra.runners import SubprocessCheckRunner
from orchestra.workspaces import GitWorkspaceManager


GIT = shutil.which('git')
SRC = Path(__file__).resolve().parents[1] / 'src'
ROLES = ('architect', 'developer', 'qa_engineer', 'reviewer')
DECISION_REFERENCE = 'Explicit offline fixture decision, not real user authorization'


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode('utf-8')


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def jsonable(value):
    return json.loads(json.dumps(value, default=lambda item: str(item) if isinstance(item, Path) else item))


def write_json(path, value):
    path.write_bytes(canonical(value))


def git(repo, *args):
    result = subprocess.run(
        [GIT, '-c', 'core.autocrlf=false', '-c', 'core.eol=lf', '-c', 'user.name=Disposable QA',
         '-c', 'user.email=qa@example.invalid', '-C', str(repo), *args],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False, timeout=15,
    )
    assert result.returncode == 0, result.stderr.decode('utf-8', errors='replace')
    return result.stdout


def role_report(task, role):
    payload = {}
    if role == 'architect':
        payload = dict(plan='Scripted test plan, no AI invocation', developer_paths=list(task.developer_paths),
                       qa_paths=list(task.qa_paths), criteria=list(task.criteria))
    if role == 'reviewer':
        payload = dict(verdict='approved', accepted_criteria=list(task.criteria))
    return AgentReport(task.task_id, role, 'completed', 'Scripted fixture; narrative is not check evidence',
                       (), (), (), 'continue', payload)


def mutate_producer(path):
    (path / 'a.txt').write_bytes(b'new\n')
    (path / 'gone.txt').unlink(missing_ok=True)
    (path / 'new.txt').write_bytes(b'hello\n')


@pytest.fixture
def case(tmp_path):
    assert GIT, 'Real Git required for v0.8 tests'
    cache, source = tmp_path / '.cache', tmp_path / 'source'
    cache.mkdir()
    source.mkdir()
    (source / 'agents').mkdir()
    for role in ROLES:
        (source / 'agents' / f'{role}.md').write_text(f'Полная инструкция {role}\n', encoding='utf-8')
    (source / 'a.txt').write_bytes(b'old\n')
    (source / 'gone.txt').write_bytes(b'bye\n')
    (source / 'unrelated.txt').write_bytes(b'unrelated\n')
    git(source, 'init', '-q', '-b', 'main')
    git(source, 'add', '--', 'a.txt', 'gone.txt', 'unrelated.txt', 'agents')
    git(source, 'commit', '-qm', 'Disposable v08 baseline')
    managed = cache / 'managed'
    managed.mkdir()
    manager = GitWorkspaceManager(source, managed)
    prepared = manager.prepare(managed / 'producer')
    assert prepared.status == 'prepared', prepared.errors
    producer = prepared.workspace
    mutate_producer(producer.path)
    export = manager.export(producer, ('a.txt', 'gone.txt', 'new.txt'), export_dir=managed / 'bundle')
    assert export.status == 'exported', export.errors
    task = TaskSpec('fixture-v08', 'Scripted trusted fixture', producer.path, producer.path / 'agents',
                    ('a.txt', 'gone.txt', 'new.txt'), ('qa-tests',), ('content-correct',),
                    (CheckSpec('verify', (sys.executable, '-c', "print('CHECK_V08_OK')"), 5),))
    run_dir = cache / 'explicit-unit-workflow'
    run_dir.mkdir()
    # Explicit unit fixture only: E2E tests below execute the real core/check runner.
    workflow = WorkflowResult(task.task_id, 'accepted', 0, run_dir,
                              tuple(role_report(task, role) for role in ROLES),
                              (CheckResult('verify', 'completed', 0, 'CHECK_V08_OK\n', '', ()),), ())
    return SimpleNamespace(workspace=tmp_path, cache=cache, source=source, manager=manager,
                            producer=producer, candidate=export.manifest.parent, task=task,
                            workflow=workflow, ticket=cache / 'ticket')


def prepare(case, **changes):
    kwargs = dict(source_repo=case.source, workspace=case.workspace, approval_dir=case.ticket)
    kwargs.update(changes)
    return prepare_approval(case.task, case.workflow, case.candidate, **kwargs)


def pending(case, **changes):
    state = prepare(case, **changes)
    assert state.status == 'pending_approval' and state.approval_digest and state.plan and not state.errors
    return state


def decision(case, state, action='approve', **changes):
    item = ApprovalDecision(action, state.approval_digest, DECISION_REFERENCE)
    return decide_approval(case.ticket, item, workspace=case.workspace, **changes)


def source_before(case):
    assert (case.source / 'a.txt').read_bytes() == b'old\n'
    assert (case.source / 'gone.txt').read_bytes() == b'bye\n'
    assert not (case.source / 'new.txt').exists()


def source_after(case):
    assert (case.source / 'a.txt').read_bytes() == b'new\n'
    assert not (case.source / 'gone.txt').exists()
    assert (case.source / 'new.txt').read_bytes() == b'hello\n'


def metadata(case):
    return git(case.source, 'rev-parse', 'HEAD'), git(case.source, 'symbolic-ref', 'HEAD'), (case.source / '.git/index').read_bytes()


def ticket_files(case):
    return {path.relative_to(case.ticket).as_posix(): path.read_bytes()
            for path in case.ticket.rglob('*') if path.is_file()}


FRESH_API = r'''
import dataclasses,json,pathlib,sys
sys.path.insert(0,sys.argv[1])
from orchestra.approval_workflow import ApprovalDecision,load_approval,decide_approval
workspace,ticket=map(pathlib.Path,sys.argv[2:4])
action,digest,reference=sys.argv[4:7]
if action=='status': state=load_approval(ticket,workspace=workspace)
else: state=decide_approval(ticket,ApprovalDecision(action,digest,reference),workspace=workspace)
print(json.dumps(dataclasses.asdict(state),default=str,ensure_ascii=True,allow_nan=False))
'''


def fresh(case, action='status', digest_value='', reference='Explicit synthetic fresh-process decision'):
    result = subprocess.run([sys.executable, '-I', '-S', '-B', '-c', FRESH_API, str(SRC),
                             str(case.workspace), str(case.ticket), action, digest_value, reference],
                            cwd=case.workspace, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, shell=False, timeout=20)
    assert result.returncode == 0, result.stderr.decode('utf-8', errors='replace')
    return json.loads(result.stdout.decode('utf-8'))


def assert_binding(case, state):
    binding = json.loads((case.ticket / 'binding.json').read_bytes())
    assert set(binding) == {'schema_version', 'task_id', 'workspace', 'source_repo', 'candidate_dir',
                            'task_sha256', 'workflow_sha256', 'plan_digest', 'candidate_digest', 'approval_digest'}
    assert binding['schema_version'] == 1 and type(binding['schema_version']) is int
    assert binding['task_id'] == case.task.task_id
    assert binding['workspace'] == str(case.workspace)
    assert binding['source_repo'] == str(case.source) and binding['candidate_dir'] == str(case.candidate)
    assert binding['task_sha256'] == digest((case.ticket / 'task.json').read_bytes())
    assert binding['workflow_sha256'] == digest((case.ticket / 'workflow.json').read_bytes())
    assert json.loads((case.ticket / 'task.json').read_bytes()) == jsonable(asdict(case.task))
    assert json.loads((case.ticket / 'workflow.json').read_bytes()) == jsonable(asdict(case.workflow))
    plan = json.loads(state.plan.read_bytes())
    assert binding['plan_digest'] == plan['plan_digest'] and binding['candidate_digest'] == plan['candidate_digest']
    body = {key: value for key, value in binding.items() if key != 'approval_digest'}
    assert state.approval_digest == binding['approval_digest'] == digest(canonical(body))
    snapshot = json.loads((case.ticket / 'state.json').read_bytes())
    assert snapshot == dict(schema_version=1, status='pending_approval', approval_digest=state.approval_digest, errors=[])
    assert state.plan == case.ticket / 'review' / 'plan.json'
    evidence = plan['check_evidence']
    assert len(evidence) == len(case.task.checks)
    for actual, spec, check in zip(evidence, case.task.checks, case.workflow.checks[-len(case.task.checks):], strict=True):
        assert actual['command'] == list(spec.argv) and actual['returncode'] == check.returncode
        assert actual['provenance'] == 'caller_supplied_not_verified'
        assert json.loads(actual['result']) == dict(check_id=check.check_id, status=check.status,
                                                    stdout=check.stdout, stderr=check.stderr, errors=list(check.errors))


@pytest.mark.parametrize('fix_first', [False, True])
def test_real_core_subprocess_git_export_pending_fresh_approve_and_replay(case, fix_first):
    prepared = case.manager.prepare(case.cache / 'managed' / 'e2e-producer')
    assert prepared.status == 'prepared'
    producer = prepared.workspace
    task = replace(case.task, workspace=producer.path, instructions_dir=producer.path / 'agents')
    if fix_first:
        counter = case.cache / 'actual-check-counter'
        code = ("from pathlib import Path; import sys; p=Path(" + repr(str(counter)) + "); "
                "n=int(p.read_text()) if p.exists() else 0; p.write_text(str(n+1)); "
                "print('CHECK_V08_OK'); sys.exit(7 if n==0 else 0)")
        task = replace(task, checks=(CheckSpec('verify', (sys.executable, '-c', code), 5),))
    calls = []
    def scripted_agent(request):
        calls.append((request.role, request.cycle))
        if request.role == 'developer':
            mutate_producer(request.workspace)
        return role_report(task, request.role)
    (producer.path / '.cache').mkdir()
    original_run_dir = producer.path / '.cache' / 'workflow'
    workflow = Orchestrator(scripted_agent, SubprocessCheckRunner()).run(task, run_dir=original_run_dir)
    assert workflow.status == 'accepted' and workflow.cycle == int(fix_first)
    assert workflow.checks[-1].returncode == 0 and 'CHECK_V08_OK' in workflow.checks[-1].stdout
    if fix_first:
        assert workflow.checks[0].returncode == 7
        assert calls.count(('qa_engineer', 0)) == 1
    # Archive only this completed run's owned logs outside the producer before
    # strict export scans actual files. Preserve the historical WorkflowResult.
    archived = case.cache / 'workflow-evidence'
    original_run_dir.resolve().relative_to(case.workspace.resolve())
    archived.resolve().relative_to(case.workspace.resolve())
    assert not archived.exists()
    original_run_dir.rename(archived)
    export = case.manager.export(producer, task.developer_paths, export_dir=case.cache / 'managed' / 'e2e-bundle')
    assert export.status == 'exported'
    case.task, case.workflow, case.candidate = task, workflow, export.manifest.parent
    old_meta = metadata(case)
    state = pending(case)
    source_before(case)
    assert_binding(case, state)
    assert fresh(case)['status'] == 'pending_approval'
    source_before(case)
    assert fresh(case, 'approve', state.approval_digest)['status'] == 'applied'
    source_after(case)
    before_replay = ticket_files(case)
    # Deliberately make a new apply invalid: terminal replay must not call v0.7 again.
    (case.source / 'a.txt').write_bytes(b'editor after applied receipt')
    assert fresh(case, 'approve', state.approval_digest)['status'] == 'applied'
    assert fresh(case)['status'] == 'applied'
    assert ticket_files(case) == before_replay
    assert (case.source / 'a.txt').read_bytes() == b'editor after applied receipt'
    assert metadata(case) == old_meta


def test_pending_is_exact_checkpoint_and_none_never_decides(case):
    old_meta = metadata(case)
    state = pending(case)
    assert_binding(case, state)
    assert decide_approval(case.ticket, workspace=case.workspace).status == 'pending_approval'
    assert not (case.ticket / 'decision.json').exists()
    assert not (case.ticket / 'apply-started.json').exists()
    assert not (case.ticket / 'apply').exists()
    source_before(case)
    assert metadata(case) == old_meta


def test_fresh_reject_is_irreversible_and_never_applies(case):
    state = pending(case)
    assert fresh(case, 'reject', state.approval_digest)['status'] == 'rejected'
    source_before(case)
    assert not (case.ticket / 'apply').exists() and not (case.ticket / 'apply-started.json').exists()
    saved = ticket_files(case)
    assert fresh(case, 'reject', state.approval_digest)['status'] == 'rejected'
    assert fresh(case, 'approve', state.approval_digest)['status'] == 'blocked'
    assert ticket_files(case) == saved
    assert load_approval(case.ticket, workspace=case.workspace).status == 'rejected'


@pytest.mark.parametrize('kind', ['wrong_task', 'not_accepted', 'issues', 'bool_cycle', 'cycle_four', 'no_checks',
                                      'wrong_check_id', 'nonzero', 'bool_code', 'check_errors', 'timed_out',
                                      'review_rejected', 'review_missing_criterion', 'review_issues'])
def test_semantically_unfit_workflow_is_blocked_not_narrative_pass(case, kind):
    task, result = case.task, case.workflow
    if kind == 'wrong_task':
        result = replace(result, task_id='different')
    elif kind == 'not_accepted':
        result = replace(result, status='completed')
    elif kind == 'issues':
        result = replace(result, issues=('unresolved',))
    elif kind == 'bool_cycle':
        result = replace(result, cycle=True)
    elif kind == 'cycle_four':
        result = replace(result, cycle=4)
    elif kind == 'no_checks':
        task = replace(task, checks=())
    elif kind.startswith('review_'):
        report = result.reports[-1]
        if kind == 'review_rejected':
            report = replace(report, payload=dict(verdict='changes_requested', accepted_criteria=list(task.criteria)))
        elif kind == 'review_missing_criterion':
            report = replace(report, payload=dict(verdict='approved', accepted_criteria=[]))
        else:
            report = replace(report, issues=('not ready',))
        result = replace(result, reports=result.reports[:-1] + (report,))
    else:
        check = result.checks[-1]
        changes = {'wrong_check_id': {'check_id': 'other'}, 'nonzero': {'returncode': 7},
                   'bool_code': {'returncode': False}, 'check_errors': {'errors': ('cannot verify',)},
                   'timed_out': {'status': 'timed_out', 'returncode': None}}[kind]
        result = replace(result, checks=(replace(check, **changes),))
    case.task, case.workflow = task, result
    state = prepare(case)
    assert state.status == 'blocked' and state.errors
    source_before(case)


def test_last_check_set_order_is_exact_and_history_is_not_all_green(case):
    second = CheckSpec('second', ('never-executed-unit-fixture',), 3)
    case.task = replace(case.task, checks=case.task.checks + (second,))
    case.workflow = replace(case.workflow, cycle=1,
        checks=(CheckResult('verify', 'completed', 9, 'earlier failure', '', ()),
                CheckResult('second', 'completed', 1, 'earlier failure', '', ()),
                CheckResult('second', 'completed', 0, 'wrong current order', '', ()),
                CheckResult('verify', 'completed', 0, 'wrong current order', '', ())))
    assert prepare(case).status == 'blocked'


def test_manifest_producer_workspace_must_match_task_workspace(case):
    manifest_path = case.candidate / 'manifest.json'
    manifest = json.loads(manifest_path.read_bytes())
    manifest['workspace'] = str(case.source)
    write_json(manifest_path, manifest)
    assert prepare(case).status == 'blocked'
    source_before(case)


def test_oversized_actual_check_evidence_is_blocked_without_truncating(case):
    check = replace(case.workflow.checks[-1], stdout='x' * (64 * 1024 + 1))
    case.workflow = replace(case.workflow, checks=(check,))
    state = prepare(case)
    assert state.status == 'blocked' and state.errors
    source_before(case)


def test_wrong_decision_digest_does_not_save_or_apply(case):
    state = pending(case)
    result = decide_approval(case.ticket, ApprovalDecision('approve', '0' * 64, 'explicit test'), workspace=case.workspace)
    assert result.status == 'blocked' and result.errors
    assert not (case.ticket / 'decision.json').exists() and not (case.ticket / 'apply-started.json').exists()
    assert load_approval(case.ticket, workspace=case.workspace).approval_digest == state.approval_digest
    source_before(case)


@pytest.mark.parametrize(('action', 'reference'), [('unknown', 'explicit'), ('approve', ''), ('reject', ' ')])
def test_invalid_decision_values_never_create_decision(case, action, reference):
    state = pending(case)
    with pytest.raises(ValueError):
        decide_approval(case.ticket, ApprovalDecision(action, state.approval_digest, reference), workspace=case.workspace)
    assert not (case.ticket / 'decision.json').exists()
    source_before(case)


@pytest.mark.parametrize('name', ['task.json', 'workflow.json', 'binding.json', 'review/plan.json', 'review/before/000000.bin', 'review/after/000000.bin'])
def test_ticket_tamper_is_not_rewritten_into_a_new_approval(case, name):
    state = pending(case)
    path = case.ticket / name
    if name == 'binding.json':
        value = json.loads(path.read_bytes())
        value['approval_digest'] = '0' * 64
        write_json(path, value)
    elif name == 'review/plan.json':
        value = json.loads(path.read_bytes())
        value['changes'][0]['diff'] += 'semantic tamper'
        write_json(path, value)
    else:
        path.write_bytes(path.read_bytes() + b'\n')
    tampered_bytes = path.read_bytes()
    observed = decide_approval(case.ticket, ApprovalDecision('approve', state.approval_digest, 'explicit test'), workspace=case.workspace)
    assert observed.status in ('blocked', 'conflict') and observed.errors
    assert path.read_bytes() == tampered_bytes
    source_before(case)


@pytest.mark.parametrize('kind', ['source', 'candidate_manifest', 'candidate_blob'])
def test_pending_source_or_bundle_conflict_does_not_overwrite(case, kind):
    state = pending(case)
    if kind == 'source':
        (case.source / 'a.txt').write_bytes(b'editor changed touched source')
        assert load_approval(case.ticket, workspace=case.workspace).status == 'pending_approval'
    elif kind == 'candidate_manifest':
        path = case.candidate / 'manifest.json'
        path.write_bytes(path.read_bytes() + b'\n')
    else:
        (case.candidate / 'files/000000.bin').write_bytes(b'changed export')
    result = decision(case, state)
    assert result.status in ('conflict', 'blocked') and result.errors
    if kind == 'source':
        assert (case.source / 'a.txt').read_bytes() == b'editor changed touched source'
    else:
        source_before(case)


def test_unrelated_editor_change_does_not_prevent_approved_apply(case):
    state = pending(case)
    (case.source / 'unrelated.txt').write_bytes(b'editor unrelated changes')
    assert decision(case, state).status == 'applied'
    source_after(case)
    assert (case.source / 'unrelated.txt').read_bytes() == b'editor unrelated changes'


@pytest.mark.parametrize('marker', ['decision_only', 'decision_and_marker', 'bad_outcome'])
def test_crash_after_approve_intent_requires_manual_and_never_retries(case, marker):
    state = pending(case)
    plan = json.loads(state.plan.read_bytes())
    write_json(case.ticket / 'decision.json', dict(schema_version=1, action='approve', digest=state.approval_digest, reference=DECISION_REFERENCE))
    if marker != 'decision_only':
        write_json(case.ticket / 'apply-started.json', dict(schema_version=1, approval_digest=state.approval_digest, plan_digest=plan['plan_digest']))
    if marker == 'bad_outcome':
        (case.ticket / 'outcome.json').write_bytes(b'{"schema_version":1,"status":"applied","x":NaN}')
    assert load_approval(case.ticket, workspace=case.workspace).status == 'needs_manual'
    assert decision(case, state).status == 'needs_manual'
    if marker != 'bad_outcome':
        saved_intent = {name: (case.ticket / name).read_bytes() for name in ('decision.json', 'apply-started.json')
                        if (case.ticket / name).exists()}
        conflicting = ApprovalDecision('approve', state.approval_digest, DECISION_REFERENCE + ' changed reference')
        assert decide_approval(case.ticket, conflicting, workspace=case.workspace).status == 'blocked'
        assert {name: (case.ticket / name).read_bytes() for name in saved_intent} == saved_intent
    source_before(case)
    assert not (case.ticket / 'apply').exists()


def test_durable_reject_without_receipt_is_not_resumed_as_approve(case):
    state = pending(case)
    write_json(case.ticket / 'decision.json', dict(schema_version=1, action='reject', digest=state.approval_digest, reference='explicit durable rejection'))
    assert load_approval(case.ticket, workspace=case.workspace).status == 'rejected'
    assert decision(case, state).status == 'blocked'
    source_before(case)


def test_valid_terminal_receipt_overrules_stale_pending_snapshot(case):
    state = pending(case)
    pending_snapshot = (case.ticket / 'state.json').read_bytes()
    assert decision(case, state).status == 'applied'
    (case.ticket / 'state.json').write_bytes(pending_snapshot)
    assert fresh(case)['status'] == 'applied'
    assert decision(case, state).status == 'applied'
    source_after(case)


def test_rehashed_workflow_snapshot_still_requires_accepted_semantics(case):
    pending(case)
    wire = json.loads((case.ticket / 'workflow.json').read_bytes())
    wire['status'] = 'blocked'
    write_json(case.ticket / 'workflow.json', wire)
    binding = json.loads((case.ticket / 'binding.json').read_bytes())
    binding['workflow_sha256'] = digest((case.ticket / 'workflow.json').read_bytes())
    binding['approval_digest'] = digest(canonical({key: value for key, value in binding.items() if key != 'approval_digest'}))
    write_json(case.ticket / 'binding.json', binding)
    snapshot = json.loads((case.ticket / 'state.json').read_bytes())
    snapshot['approval_digest'] = binding['approval_digest']
    write_json(case.ticket / 'state.json', snapshot)
    assert load_approval(case.ticket, workspace=case.workspace).status == 'blocked'
    source_before(case)


def test_receipt_may_not_redirect_journal_to_arbitrary_path(case):
    state = pending(case)
    assert decision(case, state).status == 'applied'
    receipt = json.loads((case.ticket / 'outcome.json').read_bytes())
    receipt['journal'] = '../outside-journal.jsonl'
    write_json(case.ticket / 'outcome.json', receipt)
    assert load_approval(case.ticket, workspace=case.workspace).status == 'needs_manual'
    assert decision(case, state).status == 'needs_manual'
    source_after(case)


def test_opposite_replay_after_applied_does_not_change_receipt(case):
    state = pending(case)
    assert decision(case, state).status == 'applied'
    before_replay = ticket_files(case)
    assert decision(case, state, 'reject').status == 'blocked'
    assert ticket_files(case) == before_replay
    source_after(case)


@pytest.mark.parametrize('foreign', [False, True])
def test_real_mid_apply_failure_and_guarded_rollback_outcomes_survive_reload(case, monkeypatch, foreign):
    state = pending(case)
    real_unlink = Path.unlink
    injected = []
    def fail_delete(path, *args, **kwargs):
        if path == case.source / 'gone.txt' and not injected:
            assert (case.source / 'a.txt').read_bytes() == b'new\n'
            injected.append(True)
            if foreign:
                (case.source / 'a.txt').write_bytes(b'FOREIGN EDITOR')
            raise OSError('real mid-apply injected failure')
        return real_unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', fail_delete)
    result = decision(case, state)
    expected = 'rollback_failed' if foreign else 'rolled_back'
    assert injected and result.status == expected and result.errors
    receipt = json.loads((case.ticket / 'outcome.json').read_bytes())
    assert receipt['status'] == receipt['apply_status'] == expected
    assert receipt['journal'] == 'apply/journal.jsonl'
    before_replay = ticket_files(case)
    assert fresh(case)['status'] == expected
    assert decision(case, state).status == expected
    assert ticket_files(case) == before_replay
    if foreign:
        assert (case.source / 'a.txt').read_bytes() == b'FOREIGN EDITOR'
    else:
        source_before(case)


def test_marker_persistence_failure_prevents_apply_and_leaves_manual_checkpoint(case, monkeypatch):
    state = pending(case)
    real_open = Path.open
    injected = []
    def fail_marker(path, *args, **kwargs):
        if path == case.ticket / 'apply-started.json':
            injected.append(True)
            raise OSError('injected marker persistence failure')
        return real_open(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path, 'open', fail_marker)
        try:
            result = decision(case, state)
        except OSError:
            result = None
        assert injected
        assert result is None or result.status == 'needs_manual'
    source_before(case)
    assert not (case.ticket / 'apply').exists()
    assert load_approval(case.ticket, workspace=case.workspace).status == 'needs_manual'


def test_outcome_persistence_failure_after_mutation_never_returns_applied(case, monkeypatch):
    state = pending(case)
    real_open = Path.open
    injected = []
    def fail_outcome(path, *args, **kwargs):
        if path == case.ticket / 'outcome.json':
            injected.append(True)
            raise OSError('injected outcome persistence failure after apply')
        return real_open(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path, 'open', fail_outcome)
        try:
            result = decision(case, state)
        except OSError:
            result = None
        assert injected
        assert result is None or result.status == 'needs_manual'
    source_after(case)
    assert fresh(case)['status'] == 'needs_manual'
    assert decision(case, state).status == 'needs_manual'


def test_terminal_snapshot_failure_raises_but_durable_receipt_can_be_loaded(case, monkeypatch):
    state = pending(case)
    real_replace = os.replace
    injected = []
    def fail_final_state(src, dst, *args, **kwargs):
        if Path(dst) == case.ticket / 'state.json' and (case.ticket / 'outcome.json').exists():
            injected.append(True)
            raise OSError('injected terminal snapshot failure after receipt')
        return real_replace(src, dst, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(os, 'replace', fail_final_state)
        with pytest.raises(OSError):
            decision(case, state)
    assert injected and fresh(case)['status'] == 'applied'
    source_after(case)


@pytest.mark.parametrize('raw', [b'{}', b'[]', b'bad\xff', b'{"schema_version":1,"schema_version":1}', b'{"x":NaN}', b'{"x":Infinity}'])
def test_strict_ticket_state_json_does_not_become_pending_or_applied(case, raw):
    pending(case)
    (case.ticket / 'state.json').write_bytes(raw)
    result = load_approval(case.ticket, workspace=case.workspace)
    assert result.status == 'blocked' and result.errors
    source_before(case)


def test_oversized_ticket_json_is_blocked(case):
    pending(case)
    (case.ticket / 'workflow.json').write_bytes(b' ' * (8 * 1024 * 1024 + 1))
    assert load_approval(case.ticket, workspace=case.workspace).status == 'blocked'
    source_before(case)


@pytest.mark.parametrize('kind', ['candidate', 'producer', 'workflow_run'])
def test_ticket_overlap_rejected_before_allocation(case, kind):
    root = {'candidate': case.candidate, 'producer': case.producer.path, 'workflow_run': case.workflow.run_dir}[kind]
    target = root / 'ticket'
    with pytest.raises(ValueError):
        prepare(case, approval_dir=target)
    assert not target.exists()
    source_before(case)


def test_whole_ticket_not_just_review_must_avoid_added_source_target(case):
    # Make the source also the allowed workspace, as in a real project .cache.
    inner_cache = case.source / '.cache'
    inner_cache.mkdir()
    (case.source / '.gitignore').write_bytes(b'.cache/\n')
    # Producer/candidate/result remain within the new allowed root; independent unit wire.
    producer = inner_cache / 'producer'
    producer.mkdir()
    (producer / 'agents').mkdir()
    for role in ROLES:
        (producer / 'agents' / f'{role}.md').write_text(role, encoding='utf-8')
    candidate = inner_cache / 'bundle'
    (candidate / 'files').mkdir(parents=True)
    raw = b'added source target'
    (candidate / 'files/000000.bin').write_bytes(raw)
    baseline = git(case.source, 'rev-parse', 'HEAD').decode().strip()
    write_json(candidate / 'manifest.json', dict(schema_version=1, repo=str(case.source), workspace=str(producer),
        baseline=baseline, scopes=['.cache/ticket'], changes=[dict(path='.cache/ticket', action='added',
        sha256=digest(raw), size=len(raw), content_file='files/000000.bin')]))
    task = replace(case.task, workspace=producer, instructions_dir=producer / 'agents', developer_paths=('.cache/ticket',))
    run = inner_cache / 'workflow'
    run.mkdir()
    result = replace(case.workflow, run_dir=run, reports=tuple(role_report(task, role) for role in ROLES))
    ticket = inner_cache / 'ticket'
    with pytest.raises(ValueError):
        prepare_approval(task, result, candidate, source_repo=case.source, workspace=case.source, approval_dir=ticket)
    assert not ticket.exists()
    source_before(case)


def test_existing_ticket_is_never_reused(case):
    case.ticket.mkdir()
    (case.ticket / 'sentinel').write_bytes(b'keep')
    with pytest.raises(FileExistsError):
        prepare(case)
    assert (case.ticket / 'sentinel').read_bytes() == b'keep'


@pytest.mark.parametrize('kind', ['hardlink', 'symlink'])
def test_ticket_snapshot_links_rejected_not_followed(case, kind):
    pending(case)
    original = case.ticket / 'task.json'
    target = case.cache / 'synthetic-linked-task.json'
    target.write_bytes(original.read_bytes())
    original.unlink()
    try:
        if kind == 'hardlink':
            os.link(target, original)
        else:
            original.symlink_to(target)
    except OSError as error:
        pytest.skip(f'OS did not permit {kind}: {error}')
    assert load_approval(case.ticket, workspace=case.workspace).status == 'blocked'
    source_before(case)

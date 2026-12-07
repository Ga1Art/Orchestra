"""Independent v0.5 contract tests; scripted callables are explicit test doubles."""

from collections import Counter
from dataclasses import FrozenInstanceError, asdict, replace
import json
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from orchestra.orchestrator import (
    AgentReport, AgentRequest, CheckRequest, CheckResult, CheckSpec,
    Orchestrator, TaskSpec, WorkflowResult, parse_agent_report,
)
from orchestra.runners import CodexAgentRunner, SubprocessCheckRunner


ROLES = ('architect', 'developer', 'qa_engineer', 'reviewer')
BAD_UNICODE = chr(0xD800)


@pytest.fixture
def task_factory(tmp_path):
    def create(**changes):
        workspace = tmp_path / 'workspace'
        workspace.mkdir(exist_ok=True)
        instructions = workspace / 'agents'
        instructions.mkdir(exist_ok=True)
        for role in ROLES:
            (instructions / f'{role}.md').write_text(f'  Полная инструкция {role}\nстрока 2\n', encoding='utf-8')
        task = TaskSpec('task/metadata-only', 'Требование — проверить workflow', workspace,
                        instructions, ('src/a',), ('tests/a',), ('correct', 'tested'),
                        (CheckSpec('unit', (sys.executable, '-c', 'print("ok")'), 3),))
        return replace(task, **changes)
    return create


def report_for(task, request, **changes):
    if request.role == 'architect':
        payload = {'plan': 'Согласованный план', 'developer_paths': list(task.developer_paths),
                   'qa_paths': list(task.qa_paths), 'criteria': list(task.criteria)}
    elif request.role == 'reviewer':
        payload = {'verdict': 'approved', 'accepted_criteria': list(task.criteria)}
    else:
        payload = {}
    report = AgentReport(task.task_id, request.role, 'completed', 'tests passed (claim only)',
                         (), (), (), 'Дальше', payload)
    return replace(report, **changes)


class ScriptedScenario:
    """Explicit fake callbacks, not AI agents; synchronize real worker threads."""

    def __init__(self, task, *, fail_checks_until=0, review_until=0, missing=False,
                 overlap=False, agent_override=None, check_override=None):
        self.task = task
        self.fail_checks_until = fail_checks_until
        self.review_until = review_until
        self.missing = missing
        self.agent_override = agent_override
        self.check_override = check_override
        self.requests = []
        self.check_requests = []
        self.events = []
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.barrier = threading.Barrier(2, timeout=3) if overlap else None
        self.check_round = -1

    def agent(self, request):
        with self.lock:
            self.requests.append(request)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.events.append(('start', request.role, request.cycle))
        try:
            if self.barrier and request.cycle == 0 and request.role in ('developer', 'qa_engineer'):
                self.barrier.wait()
                time.sleep(.02)
            if self.agent_override:
                changed = self.agent_override(request)
                if changed is not None:
                    return changed
            result = report_for(self.task, request)
            if request.role == 'reviewer':
                payload = dict(result.payload)
                if request.cycle < self.review_until:
                    payload['verdict'] = 'changes_requested'
                if self.missing:
                    payload['accepted_criteria'] = ['correct']
                result = replace(result, payload=payload)
            return result
        finally:
            with self.lock:
                self.events.append(('end', request.role, request.cycle))
                self.active -= 1

    def check(self, request):
        assert self.active == 0, 'Checks must wait for both implementation callbacks'
        self.check_requests.append(request)
        self.check_round += 1
        self.events.append(('check', request.spec.check_id, self.check_round))
        if self.check_override:
            return self.check_override(request)
        code = 9 if self.check_round < self.fail_checks_until else 0
        return CheckResult(request.spec.check_id, 'completed', code, f'round {self.check_round}', '', ())


def execute(task, **options):
    scenario = ScriptedScenario(task, **options)
    run_dir = task.workspace / 'run'
    result = Orchestrator(scenario.agent, scenario.check).run(task, run_dir=run_dir)
    return result, scenario


def assert_persistence(result):
    journal = [json.loads(line) for line in (result.run_dir / 'journal.jsonl').read_text(encoding='utf-8').splitlines()]
    snapshot = json.loads((result.run_dir / 'state.json').read_text(encoding='utf-8'))
    assert [entry['seq'] for entry in journal] == list(range(1, len(journal) + 1))
    assert snapshot['last_seq'] == journal[-1]['seq']
    assert snapshot['state'] == journal[-1]['state'] == result.status
    assert snapshot['cycle'] == journal[-1]['cycle'] == result.cycle
    assert snapshot['task_id'] == result.task_id
    assert len(snapshot['reports']) == len(result.reports)
    assert len(snapshot['checks']) == len(result.checks)
    allowed = {'transition', 'agent_started', 'agent_result', 'check_started', 'check_result', 'error'}
    for entry in journal:
        assert entry['event'] in allowed
        assert 'data' in entry and 'timestamp' in entry
        assert entry['timestamp'].endswith(('Z', '+00:00'))
    for folder in ('instructions', 'requests', 'reports', 'agents', 'checks'):
        assert (result.run_dir / folder).is_dir()
    return journal, snapshot


def test_cycle_zero_parallel_order_full_instructions_context_and_snapshots(task_factory):
    task = task_factory()
    result, scenario = execute(task, overlap=True)
    assert result.status == 'accepted' and result.cycle == 0
    assert isinstance(result, WorkflowResult)
    assert scenario.max_active == 2
    counts = Counter(r.role for r in scenario.requests)
    assert counts == dict.fromkeys(ROLES, 1)
    events = scenario.events
    assert events.index(('end', 'architect', 0)) < events.index(('start', 'developer', 0))
    assert events.index(('end', 'architect', 0)) < events.index(('start', 'qa_engineer', 0))
    assert events.index(('check', 'unit', 0)) > events.index(('end', 'developer', 0))
    assert events.index(('check', 'unit', 0)) > events.index(('end', 'qa_engineer', 0))
    assert events.index(('start', 'reviewer', 0)) > events.index(('check', 'unit', 0))
    for request in scenario.requests:
        original_bytes = (task.instructions_dir / f'{request.role}.md').read_bytes()
        assert request.instructions == original_bytes.decode('utf-8')
        assert (result.run_dir / 'instructions' / f'{request.role}.md').read_bytes() == original_bytes
        assert request.workspace == task.workspace.resolve()
        assert request.task_id == task.task_id
        if request.role in ('architect', 'reviewer'):
            assert request.write_paths == ()
        else:
            assert request.write_paths == getattr(task, 'developer_paths' if request.role == 'developer' else 'qa_paths')
        if request.role == 'architect':
            assert set(request.context) == {'criteria', 'developer_paths', 'qa_paths', 'checks'}
            assert request.context['criteria'] == list(task.criteria)
            assert request.context['checks'][0]['check_id'] == 'unit'
        elif request.role in ('developer', 'qa_engineer'):
            assert set(request.context) == {'architecture'}
            architecture = request.context['architecture']
            assert set(architecture) == set(asdict(report_for(task, request)))
            assert architecture['role'] == 'architect'
            assert architecture['artifacts'] == []
            assert architecture['payload']['criteria'] == list(task.criteria)
        else:
            assert set(request.context) == {'architecture', 'developer', 'qa_engineer', 'checks'}
            assert request.context['checks'][0]['returncode'] == 0
    assert_persistence(result)
    with pytest.raises(FrozenInstanceError):
        result.cycle = 9
    with pytest.raises(FileExistsError):
        Orchestrator(scenario.agent, scenario.check).run(task, run_dir=result.run_dir)


@pytest.mark.parametrize(('fail_until', 'expected_cycle'), [(1, 1), (3, 3)])
def test_fix_success_uses_current_checks_and_keeps_history(task_factory, fail_until, expected_cycle):
    task = task_factory()
    result, scenario = execute(task, fail_checks_until=fail_until)
    assert result.status == 'accepted' and result.cycle == expected_cycle
    assert [r.cycle for r in scenario.requests if r.role == 'developer'] == list(range(expected_cycle + 1))
    assert Counter(r.role for r in scenario.requests)['qa_engineer'] == 1
    assert len(result.checks) == expected_cycle + 1
    assert result.checks[-1].returncode == 0 and result.checks[0].returncode == 9
    for request in scenario.requests:
        if request.role == 'developer' and request.cycle:
            assert set(request.context) == {'architecture', 'feedback', 'checks'}
            feedback = request.context['feedback']
            assert set(feedback) == {'check_failures', 'review_issues', 'verdict', 'missing_criteria'}
            assert feedback['check_failures'] == ['unit']
            assert feedback['verdict'] == 'approved'
            assert feedback['missing_criteria'] == []
            assert request.context['checks'][0]['returncode'] == 9
        if request.role == 'reviewer':
            expected_code = 9 if request.cycle < fail_until else 0
            assert request.context['checks'][0]['returncode'] == expected_code
            assert request.context['checks'][0]['stdout'] == f'round {request.cycle}'
    assert_persistence(result)


@pytest.mark.parametrize('kind', ['nonzero_checks', 'review_rejected', 'missing_criteria', 'approved_with_issues'])
def test_persistent_defects_stop_at_three_and_never_accept_claims(task_factory, kind):
    task = task_factory()
    options = {}
    if kind == 'nonzero_checks':
        options['fail_checks_until'] = 99
    elif kind == 'review_rejected':
        options['review_until'] = 99
    elif kind == 'missing_criteria':
        options['missing'] = True
    else:
        options['agent_override'] = lambda req: report_for(task, req, issues=('must fix',)) if req.role == 'reviewer' else None
    result, scenario = execute(task, **options)
    assert result.status == 'incomplete' and result.cycle == 3
    assert Counter(r.role for r in scenario.requests) == {'architect': 1, 'developer': 4, 'qa_engineer': 1, 'reviewer': 4}
    assert len(scenario.check_requests) == 4 and len(result.checks) == 4
    assert max(r.cycle for r in scenario.requests) == 3
    assert_persistence(result)


@pytest.mark.parametrize('role', ROLES)
@pytest.mark.parametrize('failure', ['blocked', 'raises', 'wrong_role', 'wrong_task', 'bad_payload'])
def test_agent_protocol_failure_blocks_without_fix_cycle(task_factory, role, failure):
    task = task_factory()
    def override(request):
        if request.role != role:
            return None
        if failure == 'raises':
            raise RuntimeError('provider unavailable')
        if failure == 'blocked':
            return report_for(task, request, status='blocked', issues=('provider refused',), payload={})
        if failure == 'wrong_role':
            return report_for(task, request, role='unexpected')
        if failure == 'wrong_task':
            return report_for(task, request, task_id='different')
        return report_for(task, request, payload={'unexpected': True})
    result, scenario = execute(task, agent_override=override)
    assert result.status == 'blocked' and result.cycle == 0 and result.issues
    if role == 'architect':
        assert len(scenario.requests) == 1 and not scenario.check_requests
    if role in ('developer', 'qa_engineer'):
        assert {'developer', 'qa_engineer'} <= {r.role for r in scenario.requests}
        assert not scenario.check_requests
    assert_persistence(result)


@pytest.mark.parametrize('role', ['architect', 'developer', 'qa_engineer'])
def test_completed_nonreview_role_with_issues_is_blocked(task_factory, role):
    task = task_factory()
    result, _ = execute(task, agent_override=lambda req: report_for(task, req, issues=('unfinished',)) if req.role == role else None)
    assert result.status == 'blocked' and result.cycle == 0


@pytest.mark.parametrize('kind', ['timeout', 'blocked', 'raises', 'wrong_id', 'none_code', 'bool_code', 'errors'])
def test_unreliable_checks_are_blocked_not_fixable_failures(task_factory, kind):
    task = task_factory()
    def bad_check(request):
        if kind == 'raises':
            raise OSError('check launch failed')
        return CheckResult('wrong' if kind == 'wrong_id' else request.spec.check_id,
                           'timed_out' if kind == 'timeout' else 'blocked' if kind == 'blocked' else 'completed',
                           None if kind == 'none_code' else True if kind == 'bool_code' else 0,
                           '', '', ('cannot trust',) if kind == 'errors' else ())
    result, scenario = execute(task, check_override=bad_check)
    assert result.status == 'blocked' and result.cycle == 0 and result.issues
    assert 'reviewer' not in [r.role for r in scenario.requests]
    assert_persistence(result)


def test_provider_blocked_in_fix_keeps_cycle(task_factory):
    task = task_factory()
    def override(request):
        if request.role == 'developer' and request.cycle == 2:
            return report_for(task, request, status='blocked', issues=('provider down',))
    result, _ = execute(task, fail_checks_until=99, agent_override=override)
    assert result.status == 'blocked' and result.cycle == 2
    assert_persistence(result)


def test_reused_mutable_reviewer_payload_does_not_rewrite_factual_history(task_factory):
    task = task_factory()
    reused_payload = {'verdict': 'changes_requested', 'accepted_criteria': ['correct']}
    def override(request):
        if request.role != 'reviewer':
            return None
        if request.cycle == 1:
            reused_payload['verdict'] = 'approved'
            reused_payload['accepted_criteria'].append('tested')
        return report_for(task, request, payload=reused_payload)
    result, _ = execute(task, agent_override=override)
    assert result.status == 'accepted' and result.cycle == 1
    old_payload = {'verdict': 'changes_requested', 'accepted_criteria': ['correct']}
    reviews = [report for report in result.reports if report.role == 'reviewer']
    assert len(reviews) == 2
    assert reviews[0].payload == old_payload
    assert reviews[1].payload == {'verdict': 'approved', 'accepted_criteria': ['correct', 'tested']}
    saved = json.loads((result.run_dir / 'reports' / 'reviewer-0.json').read_text(encoding='utf-8'))
    journal, snapshot = assert_persistence(result)
    journal_reviews = [item['data']['report'] for item in journal
                       if item['event'] == 'agent_result' and item['data']['role'] == 'reviewer']
    state_reviews = [item for item in snapshot['reports'] if item['role'] == 'reviewer']
    assert asdict(reviews[0])['payload'] == saved['payload'] == journal_reviews[0]['payload'] == state_reviews[0]['payload'] == old_payload
    assert state_reviews[1]['payload'] == reviews[1].payload


@pytest.mark.parametrize('field', ['summary', 'nested_payload'])
def test_report_json_unpaired_unicode_is_rejected(field):
    data = valid_json_report()
    if field == 'summary':
        data['summary'] = BAD_UNICODE
    else:
        data['role'] = 'architect'
        data['payload'] = {'plan': BAD_UNICODE, 'developer_paths': [], 'qa_paths': [], 'criteria': ['correct']}
    with pytest.raises(ValueError):
        parse_agent_report(json.dumps(data))


@pytest.mark.parametrize('field', ['description', 'criteria'])
def test_task_invalid_unicode_fails_before_creation_or_callback(task_factory, field):
    changes = {field: BAD_UNICODE if field == 'description' else (BAD_UNICODE,)}
    task = task_factory(**changes)
    scenario = ScriptedScenario(task)
    with pytest.raises(ValueError):
        Orchestrator(scenario.agent, scenario.check).run(task, run_dir=task.workspace / 'run')
    assert not scenario.requests and not scenario.check_requests
    assert not (task.workspace / 'run').exists()


def assert_safe_blocked_unicode(result):
    assert result.status == 'blocked' and result.issues
    for issue in result.issues:
        issue.encode('utf-8', errors='strict')
    journal, snapshot = assert_persistence(result)
    json.dumps(journal, ensure_ascii=False).encode('utf-8', errors='strict')
    json.dumps(snapshot, ensure_ascii=False).encode('utf-8', errors='strict')


def test_typed_agent_report_invalid_unicode_is_blocked(task_factory):
    task = task_factory()
    result, _ = execute(task, agent_override=lambda request: report_for(task, request, summary=BAD_UNICODE)
                        if request.role == 'developer' else None)
    assert_safe_blocked_unicode(result)


@pytest.mark.parametrize('field', ['stdout', 'stderr', 'errors'])
def test_check_result_invalid_unicode_is_blocked(task_factory, field):
    task = task_factory()
    def check(request):
        data = CheckResult(request.spec.check_id, 'completed', 0, '', '', ())
        return replace(data, **{field: (BAD_UNICODE,) if field == 'errors' else BAD_UNICODE})
    result, _ = execute(task, check_override=check)
    assert_safe_blocked_unicode(result)


@pytest.mark.parametrize('field', ['errors', 'status'])
def test_cyclic_invalid_check_result_is_blocked_with_terminal_snapshot(task_factory, field):
    task = task_factory()
    cyclic = []
    cyclic.append(cyclic)
    def check(request):
        result = CheckResult(request.spec.check_id, 'completed', 0, '', '', ())
        return replace(result, **{field: (cyclic,) if field == 'errors' else cyclic})
    result, scenario = execute(task, check_override=check)
    assert_safe_blocked_unicode(result)
    assert result.cycle == 0
    assert not any(request.role == 'reviewer' for request in scenario.requests)


@pytest.mark.parametrize('origin', ['agent', 'check'])
def test_exception_unicode_diagnostic_is_safe_and_blocked(task_factory, origin):
    task = task_factory()
    def raise_bad(_request):
        raise RuntimeError('invalid diagnostic: ' + BAD_UNICODE)
    options = {'agent_override': raise_bad} if origin == 'agent' else {'check_override': raise_bad}
    result, _ = execute(task, **options)
    assert_safe_blocked_unicode(result)


def test_missing_checks_is_journaled_blocked_without_callbacks(task_factory):
    task = task_factory(checks=())
    result, scenario = execute(task)
    assert result.status == 'blocked' and result.cycle == 0 and result.issues
    assert not scenario.requests and not scenario.check_requests
    assert_persistence(result)


def test_persistence_oserror_never_returns_accepted(task_factory):
    task = task_factory()
    run_dir = task.workspace / 'run'
    def sabotage_state_file(request):
        # Deliberate filesystem fault injection by a trusted test double.
        # Replacing a directory with the atomic state file must fail on both OSes.
        state_path = run_dir / 'state.json'
        state_path.unlink()
        state_path.mkdir()
        return report_for(task, request)
    def unused_check(request):
        pytest.fail('A persistence failure must stop before checks')
    with pytest.raises(OSError):
        Orchestrator(sabotage_state_file, unused_check).run(task, run_dir=run_dir)


@pytest.mark.parametrize('scope', ['../escape', '/absolute', 'C:/drive', '//server/share', 'src\\file', 'src//file', 'src/./file', 'src/../file', '.', '', 'a:', 'a\x00b'])
def test_invalid_scope_preflight_never_calls_executors(task_factory, scope):
    task = task_factory(developer_paths=(scope,))
    scenario = ScriptedScenario(task)
    with pytest.raises(ValueError):
        Orchestrator(scenario.agent, scenario.check).run(task, run_dir=task.workspace / 'run')
    assert not scenario.requests and not scenario.check_requests
    assert not (task.workspace / 'run').exists()


@pytest.mark.parametrize(('dev', 'qa'), [
    (('src/a',), ('src/a',)), (('src',), ('src/a',)), (('src/a',), ('src',)),
    (('src/a', 'src/a'), ()), (('src', 'src/a'), ()),
])
def test_overlapping_scopes_rejected(task_factory, dev, qa):
    task = task_factory(developer_paths=dev, qa_paths=qa)
    scenario = ScriptedScenario(task)
    with pytest.raises(ValueError):
        Orchestrator(scenario.agent, scenario.check).run(task, run_dir=task.workspace / 'run')
    assert not scenario.requests


def test_component_prefix_is_not_scope_overlap(task_factory):
    task = task_factory(developer_paths=('src/a',), qa_paths=('src/ab',))
    result, _ = execute(task)
    assert result.status == 'accepted'


@pytest.mark.parametrize('protected', ['.git', '.git/config', '.codex', '.agents/x', '.aws/x', 'agents', 'agents/architect.md', 'run', 'run/child'])
def test_protected_scope_including_run_directory(task_factory, protected):
    task = task_factory(developer_paths=(protected,), qa_paths=())
    scenario = ScriptedScenario(task)
    with pytest.raises(ValueError):
        Orchestrator(scenario.agent, scenario.check).run(task, run_dir=task.workspace / 'run')
    assert not scenario.requests


@pytest.mark.parametrize('protected', ['.git', '.git/new', '.codex/new', '.agents/new', '.aws/new', 'agents/new'])
def test_run_directory_cannot_overlap_protected_paths_even_empty_scopes(task_factory, protected):
    task = task_factory(developer_paths=(), qa_paths=())
    (task.workspace / protected).parent.mkdir(parents=True, exist_ok=True)
    scenario = ScriptedScenario(task)
    with pytest.raises(ValueError):
        Orchestrator(scenario.agent, scenario.check).run(task, run_dir=task.workspace / protected)
    assert not scenario.requests


def test_run_directory_cannot_be_ancestor_of_instructions(task_factory):
    task = task_factory(developer_paths=(), qa_paths=())
    scenario = ScriptedScenario(task)
    # Existing ancestor is rejected too; never reuse it or call executors.
    with pytest.raises((ValueError, FileExistsError)):
        Orchestrator(scenario.agent, scenario.check).run(task, run_dir=task.instructions_dir.parent)
    assert not scenario.requests


@pytest.mark.parametrize('kind', ['missing', 'empty', 'invalid_utf8'])
def test_all_instructions_validated_before_first_callback(task_factory, kind):
    task = task_factory()
    instruction = task.instructions_dir / 'reviewer.md'
    if kind == 'missing':
        instruction.unlink()
    else:
        instruction.write_bytes(b'  \n' if kind == 'empty' else b'bad\xff')
    scenario = ScriptedScenario(task)
    with pytest.raises(ValueError):
        Orchestrator(scenario.agent, scenario.check).run(task, run_dir=task.workspace / 'run')
    assert not scenario.requests and not (task.workspace / 'run').exists()


def test_symlink_scope_escape_rejected_if_os_permits(task_factory, tmp_path):
    task = task_factory(developer_paths=('escape/new',), qa_paths=())
    outside = tmp_path / 'outside-task-workspace'
    outside.mkdir()
    try:
        (task.workspace / 'escape').symlink_to(outside, target_is_directory=True)
    except OSError as error:
        pytest.skip(f'OS does not permit symlink creation: {error}')
    scenario = ScriptedScenario(task)
    with pytest.raises(ValueError):
        Orchestrator(scenario.agent, scenario.check).run(task, run_dir=task.workspace / 'run')
    assert not scenario.requests


@pytest.mark.parametrize('changes', [
    {'task_id': ''}, {'description': ' '}, {'criteria': ()}, {'criteria': ('x', 'x')},
    {'criteria': ('bad\x00',)}, {'checks': (CheckSpec('x', ('a.cmd',)),)},
    {'checks': (CheckSpec('x', ('a.BAT',)),)}, {'checks': (CheckSpec('x', ()),)},
    {'checks': (CheckSpec('x', ('python',), True),)}, {'checks': (CheckSpec('x', ('python',), float('inf')), )},
])
def test_task_and_check_preflight_validation(task_factory, changes):
    task = task_factory(**changes)
    scenario = ScriptedScenario(task)
    with pytest.raises((TypeError, ValueError)):
        Orchestrator(scenario.agent, scenario.check).run(task, run_dir=task.workspace / 'run')
    assert not scenario.requests


def valid_json_report():
    return {'task_id': 'task', 'role': 'developer', 'status': 'completed', 'summary': 'готово',
            'artifacts': [], 'checks': [], 'issues': [], 'next_step': 'review', 'payload': {}}


def test_strict_report_json_and_frozen_dataclasses():
    data = valid_json_report()
    parsed = parse_agent_report(json.dumps(data, ensure_ascii=False))
    assert parsed == AgentReport('task', 'developer', 'completed', 'готово', (), (), (), 'review', {})
    with pytest.raises(FrozenInstanceError):
        parsed.status = 'blocked'
    for instance in (CheckSpec('x', ('python',)), CheckResult('x', 'completed', 0, '', '', ())):
        field = 'check_id'
        with pytest.raises(FrozenInstanceError):
            setattr(instance, field, 'changed')


@pytest.mark.parametrize('text', [
    '```json\n{}\n```', '{} {}', '[]', 'null', '{"task_id":"one","task_id":"two"}',
    '{"x":NaN}', '{"x":Infinity}', '{"x":-Infinity}',
])
def test_malformed_non_strict_agent_json_rejected(text):
    with pytest.raises(ValueError):
        parse_agent_report(text)


@pytest.mark.parametrize(('key', 'value'), [
    ('role', 'unknown'), ('status', 'accepted'), ('summary', 1), ('artifacts', 'file'),
    ('checks', [True]), ('issues', [1]), ('payload', []), ('payload', {'extra': 1}),
    ('next_step', None), ('unexpected', 'extra'),
])
def test_report_schema_violations_rejected(key, value):
    data = valid_json_report()
    data[key] = value
    with pytest.raises(ValueError):
        parse_agent_report(json.dumps(data))


def test_duplicate_nested_payload_key_is_rejected():
    data = json.dumps(valid_json_report()).replace('"payload": {}', '"payload":{"x":1,"x":2}')
    with pytest.raises(ValueError):
        parse_agent_report(data)


@pytest.mark.parametrize('field', list(valid_json_report()))
def test_every_common_report_field_is_required(field):
    data = valid_json_report()
    del data[field]
    with pytest.raises(ValueError):
        parse_agent_report(json.dumps(data))


def test_real_check_runner_argv_stdin_cwd_nonzero_and_raw_files(tmp_path):
    workspace = tmp_path / 'child workspace'
    workspace.mkdir()
    script = workspace / 'child with spaces.py'
    script.write_text('import os,sys,json\nprint(json.dumps([os.getcwd(),sys.argv[1:],sys.stdin.read()]))\nsys.stderr.buffer.write("ошибка\\n".encode("utf-8"))\nsys.exit(7)\n', encoding='utf-8')
    argument = '& | > $(bad) "quoted" Привет'
    spec = CheckSpec('trusted', (sys.executable, str(script), argument), 5)
    artifacts = tmp_path / 'check artifacts'
    result = SubprocessCheckRunner()(CheckRequest(spec, workspace, artifacts))
    assert result.status == 'completed' and result.returncode == 7 and result.errors == ()
    cwd, argv, stdin = json.loads(result.stdout)
    assert Path(cwd).resolve() == workspace.resolve() and argv == [argument] and stdin == ''
    assert result.stderr == 'ошибка\n'
    contents = [p.read_bytes() for p in artifacts.iterdir() if p.is_file()]
    assert result.stdout.encode() in contents and 'ошибка\n'.encode() in contents
    before = {p.name: p.read_bytes() for p in artifacts.iterdir() if p.is_file()}
    again = SubprocessCheckRunner()(CheckRequest(spec, workspace, artifacts))
    assert again.status == 'blocked' and again.errors
    assert {p.name: p.read_bytes() for p in artifacts.iterdir() if p.is_file()} == before


def test_real_check_runner_timeout_is_bounded(tmp_path):
    spec = CheckSpec('slow', (sys.executable, '-c', 'import time; print("partial",flush=True);time.sleep(30)'), .5)
    start = time.monotonic()
    result = SubprocessCheckRunner()(CheckRequest(spec, tmp_path, tmp_path / 'artifacts'))
    assert result.status == 'timed_out' and result.errors
    assert result.returncode is not None and 'partial' in result.stdout
    assert .35 <= time.monotonic() - start < 12


def test_real_check_runner_spawn_failure_is_blocked(tmp_path):
    executable = tmp_path / 'not executable.exe'
    executable.write_bytes(b'not executable')
    spec = CheckSpec('bad', (str(executable),), 2)
    result = SubprocessCheckRunner()(CheckRequest(spec, tmp_path, tmp_path / 'artifacts'))
    assert result.status == 'blocked' and result.returncode is None and result.errors


def test_real_check_runner_limits_memory(tmp_path):
    spec = CheckSpec('large', (sys.executable, '-c', 'import sys;sys.stdout.buffer.write(b"x"*(8*1024*1024+1))'), 5)
    artifacts = tmp_path / 'artifacts'
    result = SubprocessCheckRunner()(CheckRequest(spec, tmp_path, artifacts))
    assert result.status == 'blocked' and result.errors
    assert len(result.stdout.encode()) <= 8 * 1024 * 1024
    assert any(p.stat().st_size == 8 * 1024 * 1024 + 1 for p in artifacts.iterdir() if p.is_file())


class FakeAdapter:
    """Explicit bridge test double, no CLI or model calls."""
    def __init__(self, result):
        self.result = result
        self.calls = []

    def run(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        return self.result


def bridge_request(tmp_path, write_paths=()):
    return AgentRequest('task', 'developer', 0, 'description', 'ПОЛНАЯ ИНСТРУКЦИЯ\nстрока2',
                        tmp_path, write_paths, tmp_path / 'artifacts', {'architecture': {'example': 'контекст'}})


def test_codex_bridge_blocks_writing_before_any_adapter_call(tmp_path):
    fake = FakeAdapter(None)
    request = bridge_request(tmp_path, ('src/file.py',))
    result = CodexAgentRunner(fake)(request)
    assert result.status == 'blocked' and result.issues
    assert fake.calls == [] and not request.artifact_dir.exists()


def test_codex_bridge_passes_full_prompt_and_strict_parse(tmp_path):
    data = valid_json_report()
    fake = FakeAdapter(SimpleNamespace(status='success', returncode=0, final_message=json.dumps(data), errors=()))
    request = bridge_request(tmp_path)
    result = CodexAgentRunner(fake, timeout_seconds=7)(request)
    assert result.status == 'completed' and result.role == 'developer'
    prompt, kwargs = fake.calls[0]
    assert request.instructions in prompt and request.description in prompt
    assert 'контекст' in prompt
    assert all(field in prompt for field in valid_json_report())
    assert kwargs['cwd'] == request.workspace and kwargs['artifact_dir'] == request.artifact_dir
    assert kwargs['timeout_seconds'] == 7


@pytest.mark.parametrize(('status', 'text'), [('failed', '{}'), ('timed_out', '{}'), ('success', '```json\n{}\n```'), ('success', '{"x":NaN}')])
def test_codex_bridge_cli_or_json_failure_returns_blocked(tmp_path, status, text):
    fake = FakeAdapter(SimpleNamespace(status=status, returncode=1, final_message=text, errors=('diagnostic',)))
    result = CodexAgentRunner(fake)(bridge_request(tmp_path))
    assert result.status == 'blocked' and result.issues

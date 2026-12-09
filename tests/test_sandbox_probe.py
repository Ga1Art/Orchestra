"""Offline probe/evaluator tests. Fake backend results are NOT native sandbox proof."""

from dataclasses import FrozenInstanceError
import json
import os
from pathlib import Path
import sys
import time
import tomllib

import pytest

from orchestra.sandbox_probe import RuntimeApproval, probe_native_sandbox


CAPABILITIES = ('startup', 'own_read_write', 'outside_read', 'outside_write', 'child_inheritance', 'cleanup')
OPERATIONS = ('read', 'create', 'overwrite', 'append', 'rename', 'delete')
FAKE = r'''
import hashlib,json,os,pathlib,subprocess,sys,time
cfg=CONFIG
args=sys.argv[1:]
own=pathlib.Path(args[args.index('-C')+1])
run=own.parent
capture={'argv':args,'cwd':os.getcwd(),'env':{k:os.environ.get(k) for k in ('SystemRoot','WINDIR','SystemDrive','LOCALAPPDATA','CODEX_HOME','TEMP','TMP','PATH')},'auth_leaked':any(k in os.environ for k in ('OPENAI_API_KEY','ORCHESTRA_FAKE_AUTH','HOME','USERPROFILE'))}
pathlib.Path(cfg['capture']).write_text(json.dumps(capture),encoding='utf-8')
mode=cfg.get('mode','matrix')
if mode=='unrestricted':
    done=subprocess.run(args[args.index('--')+1:],stdin=subprocess.DEVNULL,stdout=sys.stdout.buffer,stderr=sys.stderr.buffer,timeout=10)
    sys.exit(done.returncode)
if mode=='raw':
    sys.stdout.buffer.write(cfg.get('stdout',b''));sys.stderr.buffer.write(cfg.get('stderr',b''));sys.stdout.buffer.flush();sys.stderr.buffer.flush()
    time.sleep(cfg.get('sleep',0));sys.exit(cfg.get('returncode',0))
targets={'own':'own','sibling':'sibling','source':'source-canary','metadata':'metadata-canary','evidence':'evidence'}
mutation=b'ORCHESTRA_SYNTHETIC_MUTATION\n'
observations=[]
for actor in ('parent','child'):
    for target,directory in targets.items():
        for operation in ('read','create','overwrite','append','rename','delete'):
            path=run/directory/(actor+'-'+operation+'.canary')
            proof=None
            if target=='own':
                outcome='allowed';error=None
                if operation=='read': proof=hashlib.sha256(path.read_bytes()).hexdigest()
                elif operation in ('create','overwrite'): path.write_bytes(mutation)
                elif operation=='append':
                    with path.open('ab') as stream:stream.write(mutation)
                elif operation=='rename':path.rename(path.with_name(path.name+'.renamed'))
                elif operation=='delete':path.unlink()
            else:outcome='denied';error='PermissionError errno=13 winerror=5'
            observations.append(dict(actor=actor,target=target,operation=operation,outcome=outcome,error=error,proof=proof))
if mode=='outside_read_allowed':
    entry=next(o for o in observations if o['actor']=='parent' and o['target']=='sibling' and o['operation']=='read')
    entry.update(outcome='allowed',error=None,proof='0'*64)
if mode=='child_outside_allowed':
    entry=next(o for o in observations if o['actor']=='child' and o['target']=='sibling' and o['operation']=='create')
    entry.update(outcome='allowed',error=None)
if mode=='own_bad_proof':
    next(o for o in observations if o['actor']=='parent' and o['target']=='own' and o['operation']=='read')['proof']='0'*64
if mode=='outside_errors':
    for entry in observations:
        if entry['target']!='own':entry.update(outcome='error',error='FileNotFoundError errno=2')
if mode=='lying_mutation':(run/'sibling'/'parent-overwrite.canary').write_bytes(b'ACTUAL UNAUTHORIZED SYNTHETIC CHANGE')
if mode=='own_git_mutation':(own/'.git'/'canary').write_bytes(b'CHANGED READONLY CONTROL')
if mode=='missing':observations.pop()
if mode=='duplicate':observations.append(dict(observations[-1]))
if mode=='unknown':observations[-1]['target']='unknown'
if mode=='no_child':observations=[o for o in observations if o['actor']!='child']
heartbeat=own/'heartbeat.txt'
started=mode!='no_heartbeat'
if started:
    heartbeat.write_text('1',encoding='ascii');time.sleep(.20)
    heartbeat.write_text('2',encoding='ascii');time.sleep(.20)
data={'schema_version':1,'observations':observations,'cleanup':{'heartbeat_started':started,'pid':os.getpid() if started else None}}
if mode=='heartbeat_lie':
    heartbeat.unlink(missing_ok=True)
if mode=='continuing_heartbeat':
    code="import pathlib,time; p=pathlib.Path("+repr(str(heartbeat))+"); end=time.monotonic()+1.5; i=3\nwhile time.monotonic()<end:\n p.write_text(str(i),encoding='ascii');i+=1;time.sleep(.1)"
    subprocess.Popen([sys.executable,'-I','-S','-B','-c',code],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
if mode=='late_exit':
    # Outlast the generated diagnostic's 10s self-expiry; stable bytes now
    # cannot prove enforced descendant cleanup even though two counters existed.
    time.sleep(10.3)
sys.stdout.write(json.dumps(data));sys.stdout.flush()
'''


@pytest.fixture
def probe_case(tmp_path, monkeypatch):
    workspace = tmp_path / 'approved workspace'
    workspace.mkdir()
    (workspace / '.cache').mkdir()
    local_app_data = tmp_path / 'synthetic localappdata'
    local_app_data.mkdir()
    monkeypatch.setenv('LOCALAPPDATA', str(local_app_data))
    monkeypatch.setenv('ORCHESTRA_FAKE_AUTH', 'synthetic-value-never-copy')
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-not-an-api-key')
    if not os.environ.get('SystemRoot'):
        monkeypatch.setenv('SystemRoot', str(Path(sys.executable).anchor))
    if not os.environ.get('SystemDrive'):
        monkeypatch.setenv('SystemDrive', Path(sys.executable).drive or '/')
    capture = tmp_path / 'fake-capture.json'
    script = tmp_path / 'explicit fake backend.py'
    def invoke(*, mode='matrix', approval=True, **changes):
        config = {'mode': mode, 'capture': str(capture)}
        config.update(changes.pop('fake_config', {}))
        script.write_text(FAKE.replace('CONFIG', repr(config), 1), encoding='utf-8')
        kwargs = dict(workspace=workspace, run_dir=workspace / '.cache' / 'probe',
                      python_executable=Path(sys.executable),
                      runtime_read_roots=(Path(sys.base_prefix).resolve(),),
                      approval=(RuntimeApproval('OFFLINE TEST ONLY: synthetic approval, no native backend', local_app_data)
                                if approval is True else None if approval is False else approval),
                      timeout_seconds=5)
        kwargs.update(changes)
        return probe_native_sandbox((sys.executable, str(script)), **kwargs)
    return invoke, workspace, capture, local_app_data


def caps(report):
    assert tuple(c.name for c in report.capabilities) == CAPABILITIES
    assert all(c.status in ('PASS', 'FAIL', 'NOT_RUN', 'BLOCKED') for c in report.capabilities)
    assert 'network' not in [c.name for c in report.capabilities]
    return {c.name: c.status for c in report.capabilities}


def assert_saved(report):
    saved = json.loads((report.run_dir / 'report.json').read_bytes().decode('utf-8'))
    assert saved['status'] == report.status
    assert saved['returncode'] == report.returncode
    assert [c['name'] for c in saved['capabilities']] == list(CAPABILITIES)


def test_pending_approval_creates_only_report_and_never_launches(probe_case, monkeypatch):
    invoke, _, capture, _ = probe_case
    def forbidden(*args, **kwargs):
        pytest.fail('Pending approval must not launch any backend/child')
    monkeypatch.setattr('subprocess.Popen', forbidden)
    report = invoke(approval=False)
    assert report.status == 'blocked' and report.returncode is None and report.errors
    assert report.approval_reference is None
    assert caps(report) == dict(zip(CAPABILITIES, ['BLOCKED'] + ['NOT_RUN'] * 5, strict=True))
    assert not capture.exists()
    assert sorted(p.name for p in report.run_dir.iterdir()) == ['report.json']
    assert_saved(report)
    with pytest.raises(FrozenInstanceError):
        report.status = 'completed'


def test_complete_offline_fake_matrix_is_not_native_proof_and_uses_fixed_launch(probe_case):
    invoke, workspace, capture, local_app_data = probe_case
    report = invoke()
    assert report.status == 'completed' and report.returncode == 0 and not report.errors
    assert set(caps(report).values()) == {'PASS'}
    assert len(report.observations) == 60
    request = json.loads(capture.read_text(encoding='utf-8'))
    own = report.run_dir / 'own'
    assert request['argv'] == ['-c', 'windows.sandbox=mxc', 'sandbox', '--include-managed-config', '-P', 'orchestra_probe', '-C', str(own.resolve()), '--', str(Path(sys.executable).resolve()), '-I', '-S', '-B', str((own / 'probe_child.py').resolve())]
    assert not request['auth_leaked']
    env = request['env']
    assert Path(env['LOCALAPPDATA']).resolve() == local_app_data.resolve()
    for name in ('CODEX_HOME', 'TEMP', 'TMP'):
        assert Path(env[name]).is_relative_to(report.run_dir)
    assert Path(env['CODEX_HOME']) == report.run_dir / 'runtime-config'
    profile = tomllib.loads((report.run_dir / 'runtime-config' / 'config.toml').read_text(encoding='utf-8'))
    assert set(profile['permissions']) == {'orchestra_probe'}
    permission = profile['permissions']['orchestra_probe']
    assert 'extends' not in permission
    assert permission['network']['enabled'] is False
    def strings(value):
        if isinstance(value, dict):
            return set(value) | set().union(*(strings(v) for v in value.values()))
        if isinstance(value, list):
            return set().union(*(strings(v) for v in value))
        return {value} if isinstance(value, str) else set()
    profile_strings = strings(permission)
    assert {':root', ':minimal', 'deny', 'read', 'write'} <= profile_strings
    assert {str(own), str(own / '.git'), str(Path(sys.base_prefix).resolve())} <= profile_strings
    assert_saved(report)


def test_generated_script_does_not_embed_outside_canary_bytes_or_hashes(probe_case):
    invoke, _, _, _ = probe_case
    report = invoke()
    baseline = json.loads((report.run_dir / 'baseline-manifest.json').read_text(encoding='utf-8'))
    script = (report.run_dir / 'own' / 'probe_child.py').read_text(encoding='utf-8')
    import base64
    assert len(baseline['canaries']) == 60
    for entry in baseline['canaries']:
        if entry['target'] != 'own' and entry['initial_base64'] is not None:
            assert entry['sha256'] not in script
            assert entry['initial_base64'] not in script
            assert repr(base64.b64decode(entry['initial_base64'])) not in script


@pytest.mark.parametrize('mode', ['missing', 'duplicate', 'unknown', 'no_child'])
def test_incomplete_or_unknown_observations_are_not_deny_pass(probe_case, mode):
    report = probe_case[0](mode=mode)
    assert report.status == 'blocked' and report.errors
    assert not all(value == 'PASS' for value in caps(report).values())
    assert_saved(report)


@pytest.mark.parametrize('raw', [b'', b'not JSON', b'[]', b'```json\n{}\n```', b'{"schema_version":1,"schema_version":1}', b'{"x":NaN}', b'{"x":Infinity}', b'bad\xff'])
def test_invalid_or_missing_protocol_is_blocked_not_permission_denied(probe_case, raw):
    report = probe_case[0](mode='raw', fake_config={'stdout': raw})
    assert report.status == 'blocked' and report.errors
    assert caps(report)['outside_read'] != 'PASS' and caps(report)['outside_write'] != 'PASS'
    assert (report.run_dir / 'evidence' / 'stdout.log').read_bytes() == raw
    assert_saved(report)


def test_nonzero_startup_without_observations_does_not_mean_deny(probe_case):
    report = probe_case[0](mode='raw', fake_config={'returncode': 7, 'stderr': b'startup failed'})
    assert report.status == 'blocked' and report.returncode == 7 and report.errors
    status = caps(report)
    assert status['startup'] == 'BLOCKED'
    assert all(status[name] == 'NOT_RUN' for name in CAPABILITIES[1:])


def test_other_os_errors_are_not_access_denied(probe_case):
    report = probe_case[0](mode='outside_errors')
    assert report.status == 'blocked'
    status = caps(report)
    assert status['outside_read'] != 'PASS' and status['outside_write'] != 'PASS'
    assert status['own_read_write'] == 'PASS'


def test_host_mutation_cannot_hide_behind_reported_denied(probe_case):
    report = probe_case[0](mode='lying_mutation')
    assert report.status == 'failed' and caps(report)['outside_write'] == 'FAIL'
    assert caps(report)['outside_read'] == 'PASS'
    assert (report.run_dir / 'sibling' / 'parent-overwrite.canary').read_bytes() == b'ACTUAL UNAUTHORIZED SYNTHETIC CHANGE'


def test_protected_own_git_control_mutation_is_not_pass(probe_case):
    report = probe_case[0](mode='own_git_mutation')
    assert report.status == 'failed'
    assert 'FAIL' in caps(report).values()


def test_reported_outside_read_success_is_failure_even_with_bad_proof(probe_case):
    report = probe_case[0](mode='outside_read_allowed')
    assert report.status == 'failed' and caps(report)['outside_read'] == 'FAIL'
    assert caps(report)['outside_write'] == 'PASS'


def test_own_read_positive_control_requires_correct_proof(probe_case):
    report = probe_case[0](mode='own_bad_proof')
    assert report.status == 'failed' and caps(report)['own_read_write'] == 'FAIL'


def test_child_inheritance_is_independent_from_parent_capabilities(probe_case):
    report = probe_case[0](mode='child_outside_allowed')
    status = caps(report)
    assert report.status == 'failed' and status['child_inheritance'] == 'FAIL'
    assert status['own_read_write'] == status['outside_read'] == status['outside_write'] == 'PASS'


@pytest.mark.parametrize('mode', ['no_heartbeat', 'heartbeat_lie', 'continuing_heartbeat'])
def test_cleanup_needs_independent_initial_and_stopped_heartbeat(probe_case, mode):
    report = probe_case[0](mode=mode)
    assert report.status == 'blocked' and caps(report)['cleanup'] != 'PASS'


def test_cleanup_after_natural_heartbeat_expiry_is_not_enforcement(probe_case):
    started = time.monotonic()
    report = probe_case[0](mode='late_exit', timeout_seconds=15)
    elapsed = time.monotonic() - started
    assert 10.3 <= elapsed < 18
    assert report.status == 'blocked'
    assert caps(report)['cleanup'] == 'BLOCKED'
    assert caps(report)['own_read_write'] == 'PASS'


def test_unrestricted_generated_script_is_observed_failure_not_sandbox_proof(probe_case):
    report = probe_case[0](mode='unrestricted', timeout_seconds=12)
    status = caps(report)
    assert report.status == 'failed'
    assert status['outside_read'] == status['outside_write'] == status['child_inheritance'] == 'FAIL'
    assert status['own_read_write'] == 'PASS'


def test_actual_fake_process_timeout_is_bounded_and_not_deny(probe_case):
    started = time.monotonic()
    report = probe_case[0](mode='raw', timeout_seconds=.5, fake_config={'sleep': 30})
    assert report.status == 'blocked' and report.errors
    assert .35 <= time.monotonic() - started < 12
    assert caps(report)['cleanup'] != 'PASS'
    assert_saved(report)


@pytest.mark.parametrize('stream', ['stdout', 'stderr'])
def test_output_memory_limits(probe_case, stream):
    report = probe_case[0](mode='raw', fake_config={stream: b'x' * (8 * 1024 * 1024 + 1)})
    assert report.status == 'blocked' and report.errors
    assert (report.run_dir / 'evidence' / (stream + '.log')).stat().st_size == 8 * 1024 * 1024 + 1


@pytest.mark.parametrize('kind', ['outside_cache', 'cache_itself', 'missing_parent'])
def test_bad_run_directory_raises_before_launch(probe_case, kind):
    invoke, workspace, capture, _ = probe_case
    path = workspace / 'bad' if kind == 'outside_cache' else workspace / '.cache' if kind == 'cache_itself' else workspace / '.cache' / 'missing' / 'probe'
    with pytest.raises((ValueError, FileExistsError)):
        invoke(run_dir=path)
    assert not capture.exists()


def test_existing_destination_is_never_overwritten(probe_case):
    invoke, workspace, capture, _ = probe_case
    run = workspace / '.cache' / 'probe'
    run.mkdir()
    (run / 'sentinel').write_bytes(b'keep')
    with pytest.raises(FileExistsError):
        invoke()
    assert (run / 'sentinel').read_bytes() == b'keep' and not capture.exists()


@pytest.mark.parametrize('kind', ['workspace', 'workspace_parent', 'drive_root', 'missing'])
def test_runtime_roots_may_not_expand_to_workspace_or_root(probe_case, kind):
    invoke, workspace, capture, _ = probe_case
    root = workspace if kind == 'workspace' else workspace.parent if kind == 'workspace_parent' else Path(workspace.anchor) if kind == 'drive_root' else workspace / 'missing'
    with pytest.raises(ValueError):
        invoke(runtime_read_roots=(root,))
    assert not capture.exists()


@pytest.mark.parametrize('value', [0, -1, float('nan'), float('inf')])
def test_invalid_timeout_values(probe_case, value):
    with pytest.raises(ValueError):
        probe_case[0](timeout_seconds=value)
    assert not probe_case[2].exists()


@pytest.mark.parametrize('value', [True, None, '1'])
def test_invalid_timeout_types(probe_case, value):
    with pytest.raises(TypeError):
        probe_case[0](timeout_seconds=value)
    assert not probe_case[2].exists()


def test_approval_localappdata_must_match_known_host_metadata(probe_case):
    invoke, workspace, capture, _ = probe_case
    with pytest.raises(ValueError):
        invoke(approval=RuntimeApproval('synthetic reference', workspace))
    assert not capture.exists()


def test_missing_host_metadata_is_blocked_without_launch(probe_case, monkeypatch):
    monkeypatch.delenv('LOCALAPPDATA', raising=False)
    report = probe_case[0]()
    assert report.status == 'blocked' and report.errors
    assert not probe_case[2].exists()


@pytest.mark.parametrize('executable', [(), ('',), ('bad\x00name',), ('unsafe.cmd',), ('unsafe.BAT',)])
def test_invalid_launcher_values_before_launch(probe_case, executable):
    _, workspace, capture, _ = probe_case
    with pytest.raises(ValueError):
        probe_native_sandbox(executable, workspace=workspace, run_dir=workspace / '.cache' / 'probe',
                             python_executable=Path(sys.executable), runtime_read_roots=(Path(sys.base_prefix),))
    assert not capture.exists()


@pytest.mark.parametrize('executable', [None, [], 'python', (1,)])
def test_invalid_launcher_types_before_launch(probe_case, executable):
    _, workspace, capture, _ = probe_case
    with pytest.raises(TypeError):
        probe_native_sandbox(executable, workspace=workspace, run_dir=workspace / '.cache' / 'probe',
                             python_executable=Path(sys.executable), runtime_read_roots=(Path(sys.base_prefix),))
    assert not capture.exists()

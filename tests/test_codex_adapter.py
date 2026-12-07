"""Contract-driven tests using real Python subprocesses, never a model."""

import ctypes
from dataclasses import FrozenInstanceError, is_dataclass
import json
import os
from pathlib import Path
import sys
import time

import pytest

from orchestra.providers import CodexAdapter, CodexResult


LIMIT = 8 * 1024 * 1024
FAKE_SOURCE = r'''
import json, os, pathlib, subprocess, sys, time
cfg = CONFIG
argv = sys.argv[1:]
prompt = sys.stdin.buffer.read()
pathlib.Path(cfg['capture']).write_text(json.dumps({'argv': argv, 'cwd': os.getcwd(), 'stdin': prompt.decode('utf-8')}), encoding='utf-8')
final = pathlib.Path(argv[argv.index('--output-last-message') + 1])
if cfg.get('descendant'):
    code = "import pathlib,os,time; pathlib.Path(" + repr(cfg['descendant_pid']) + ").write_text(str(os.getpid())); time.sleep(20)"
    child = subprocess.Popen([sys.executable, '-c', code])
    deadline = time.monotonic() + 3
    while not pathlib.Path(cfg['descendant_pid']).exists() and time.monotonic() < deadline:
        time.sleep(.02)
if cfg.get('write_final', True):
    final.write_bytes(cfg.get('final', b'final answer\n'))
if cfg.get('large_stdout'):
    sys.stdout.buffer.write(b' ' * cfg['large_stdout'])
else:
    sys.stdout.buffer.write(cfg.get('stdout', b'{"type":"unknown.future","value":1}\n'))
sys.stdout.buffer.flush()
sys.stderr.buffer.write(cfg.get('stderr', b''))
sys.stderr.buffer.flush()
if cfg.get('sleep'):
    time.sleep(cfg['sleep'])
sys.exit(cfg.get('returncode', 0))
'''


@pytest.fixture
def child_factory(tmp_path):
    def create(**config):
        capture = tmp_path / 'captured request.json'
        config['capture'] = str(capture)
        script = tmp_path / 'fake cli with spaces.py'
        script.write_text(FAKE_SOURCE.replace('CONFIG', repr(config), 1), encoding='utf-8')
        cwd = tmp_path / 'working directory'
        cwd.mkdir(exist_ok=True)
        return CodexAdapter((sys.executable, str(script))), cwd, tmp_path / 'artifacts', capture
    return create


def run_child(child_factory, **config):
    adapter, cwd, artifacts, capture = child_factory(**config)
    result = adapter.run('test prompt', cwd=cwd, artifact_dir=artifacts, timeout_seconds=5)
    return result, artifacts, capture


def assert_success(result):
    assert isinstance(result, CodexResult)
    assert result.status == 'success'
    assert result.returncode == 0
    assert result.errors == ()
    assert isinstance(result.events, tuple) and result.events
    assert result.elapsed_seconds >= 0


def test_real_child_argv_cwd_utf8_and_literal_shell_metacharacters(child_factory):
    answer = '  Ответ\r\nследующая строка\n '
    stdout = '{"type":"thread.started","thread_id":"session-123"}\n{"type":"future.event","extra":{"error":"ordinary data"}}\n'
    adapter, cwd, artifacts, capture = child_factory(stdout=stdout.encode(), final=answer.encode(), stderr='диагностика\n'.encode())
    prompt = '  Привет & | > < ^ %PATH% !x! "quoted" `text` $(echo bad)\nвторая строка  '
    result = adapter.run(prompt, cwd=cwd, artifact_dir=artifacts, timeout_seconds=5)
    assert_success(result)
    assert is_dataclass(result)
    with pytest.raises(FrozenInstanceError):
        result.status = 'failed'
    request = json.loads(capture.read_text(encoding='utf-8'))
    assert request['stdin'] == prompt
    assert Path(request['cwd']).resolve() == cwd.resolve()
    assert request['argv'] == ['-a', 'never', '-s', 'read-only', 'exec', '-C', str(cwd.resolve()), '--json', '--color', 'never', '--output-last-message', str((artifacts / 'final-message.txt').resolve()), '-']
    assert prompt not in request['argv']
    assert result.stdout == stdout
    assert result.stderr == 'диагностика\n'
    assert result.final_message == answer
    assert result.session_id == 'session-123'
    assert result.events[1] == {'type': 'future.event', 'extra': {'error': 'ordinary data'}}
    assert (artifacts / 'stdout.jsonl').read_bytes() == stdout.encode()
    assert (artifacts / 'stderr.log').read_bytes() == 'диагностика\n'.encode()
    assert sorted(p.name for p in artifacts.iterdir()) == ['final-message.txt', 'stderr.log', 'stdout.jsonl']


@pytest.mark.parametrize('thread_id', [None, 'explicit-session'])
def test_resume_explicit_id_and_flags_before_resume(child_factory, thread_id):
    event = {'type': 'thread.started', 'thread_id': thread_id} if thread_id else {'type': 'future'}
    adapter, cwd, artifacts, capture = child_factory(stdout=(json.dumps(event) + '\n').encode())
    result = adapter.resume('explicit-session', 'продолжай', cwd=cwd, artifact_dir=artifacts, timeout_seconds=5)
    assert_success(result)
    assert result.session_id == 'explicit-session'
    argv = json.loads(capture.read_text(encoding='utf-8'))['argv']
    assert argv == ['-a', 'never', '-s', 'read-only', 'exec', '-C', str(cwd.resolve()), '--json', '--color', 'never', '--output-last-message', str((artifacts / 'final-message.txt').resolve()), 'resume', 'explicit-session', '-']


def test_resume_thread_mismatch_is_failure(child_factory):
    adapter, cwd, artifacts, _ = child_factory(stdout=b'{"type":"thread.started","thread_id":"different"}\n')
    result = adapter.resume('original', 'continue', cwd=cwd, artifact_dir=artifacts, timeout_seconds=5)
    assert result.status == 'failed' and result.returncode == 0 and result.errors


@pytest.mark.parametrize('event', [
    {'type': 'future'}, {'type': 'thread.started', 'thread_id': ''},
    {'type': 'thread.started', 'thread_id': 123}, {'extra': 'no type'},
])
def test_unknown_events_and_absent_session_are_valid(child_factory, event):
    result, _, _ = run_child(child_factory, stdout=(json.dumps(event) + '\n\n').encode())
    assert_success(result)
    assert result.events == (event,)
    assert result.session_id is None


@pytest.mark.parametrize('event_type', ['error', 'turn.failed'])
def test_explicit_error_events_fail_even_with_exit_zero(child_factory, event_type):
    event = {'type': event_type, 'message': 'failed deliberately'}
    result, _, _ = run_child(child_factory, stdout=(json.dumps(event) + '\n').encode())
    assert result.status == 'failed' and result.returncode == 0 and result.errors
    assert result.events == (event,)
    assert result.final_message is not None


def test_nonzero_process_code_has_priority_over_final_answer(child_factory):
    result, _, _ = run_child(child_factory, returncode=7)
    assert result.status == 'failed' and result.returncode == 7 and result.errors
    assert result.final_message is not None


@pytest.mark.parametrize('bad_line', ['not JSON', '42', '[]', 'null', '"text"'])
def test_bad_jsonl_does_not_discard_other_events(child_factory, bad_line):
    output = '{"type":"first"}\n' + bad_line + '\n{"type":"last","n":2}\n'
    result, _, _ = run_child(child_factory, stdout=output.encode())
    assert result.status == 'failed' and result.errors
    assert result.events == ({'type': 'first'}, {'type': 'last', 'n': 2})
    assert result.stdout == output


@pytest.mark.parametrize('constant', ['NaN', 'Infinity', '-Infinity'])
def test_nonstandard_json_numeric_constants_are_rejected(child_factory, constant):
    output = '{"type":"first"}\n{"type":"bad","value":' + constant + '}\n{"type":"last"}\n'
    result, _, _ = run_child(child_factory, stdout=output.encode())
    assert result.status == 'failed' and result.errors
    assert result.events == ({'type': 'first'}, {'type': 'last'})


@pytest.mark.parametrize('separator', ['\u0085', '\u2028', '\u2029'])
def test_unicode_line_separators_inside_valid_json_string_are_preserved(child_factory, separator):
    event = {'type': 'future', 'text': 'before' + separator + 'after'}
    output = json.dumps(event, ensure_ascii=False) + '\n'
    result, _, _ = run_child(child_factory, stdout=output.encode())
    assert_success(result)
    assert result.stdout == output
    assert result.events == (event,)


@pytest.mark.parametrize('output', [b'', b'\n  \r\n'])
def test_no_json_objects_is_failure(child_factory, output):
    result, _, _ = run_child(child_factory, stdout=output)
    assert result.status == 'failed' and result.errors and result.events == ()


@pytest.mark.parametrize('final', [None, b'', b' \r\n\t'])
def test_stdout_agent_text_cannot_replace_missing_final_file(child_factory, final):
    config = {'stdout': b'{"type":"item.completed","text":"plausible final answer"}\n'}
    config.update({'write_final': False} if final is None else {'final': final})
    result, _, _ = run_child(child_factory, **config)
    assert result.status == 'failed' and result.errors
    if final is None:
        assert result.final_message is None


@pytest.mark.parametrize('stream', ['stdout', 'stderr', 'final'])
def test_invalid_utf8_is_reported_and_raw_bytes_preserved(child_factory, stream):
    raw = b'{"type":"future","text":"\xff"}\n' if stream == 'stdout' else b'broken\xff\n'
    result, artifacts, _ = run_child(child_factory, **{stream: raw})
    assert result.status == 'failed' and result.errors
    names = {'stdout': 'stdout.jsonl', 'stderr': 'stderr.log', 'final': 'final-message.txt'}
    assert (artifacts / names[stream]).read_bytes() == raw
    if stream == 'final':
        assert result.final_message is None
    else:
        assert '\ufffd' in getattr(result, stream)


@pytest.mark.parametrize('stream', ['stdout', 'stderr', 'final'])
def test_each_output_file_has_memory_limit(child_factory, stream):
    raw = b'x' * (LIMIT + 1)
    config = {'large_stdout': LIMIT + 1} if stream == 'stdout' else {stream: raw}
    result, artifacts, _ = run_child(child_factory, **config)
    assert result.status == 'failed' and result.errors
    names = {'stdout': 'stdout.jsonl', 'stderr': 'stderr.log', 'final': 'final-message.txt'}
    assert (artifacts / names[stream]).stat().st_size == LIMIT + 1
    text = result.final_message if stream == 'final' else getattr(result, stream)
    if text is not None:
        assert len(text.encode('utf-8')) <= LIMIT


@pytest.mark.parametrize('field', ['stderr', 'final'])
def test_exact_output_limit_is_allowed(child_factory, field):
    result, _, _ = run_child(child_factory, **{field: b'x' * LIMIT})
    assert_success(result)


@pytest.mark.parametrize('value', ['', '  ', '\x00', 'text\x00tail'])
def test_bad_prompt_values_are_rejected_before_artifacts(child_factory, value):
    adapter, cwd, artifacts, capture = child_factory()
    with pytest.raises(ValueError):
        adapter.run(value, cwd=cwd, artifact_dir=artifacts)
    assert not artifacts.exists() and not capture.exists()


@pytest.mark.parametrize('value', [None, 1, True, b'prompt', []])
def test_bad_prompt_types_are_rejected_before_artifacts(child_factory, value):
    adapter, cwd, artifacts, capture = child_factory()
    with pytest.raises(TypeError):
        adapter.run(value, cwd=cwd, artifact_dir=artifacts)
    assert not artifacts.exists() and not capture.exists()


@pytest.mark.parametrize('value', ['', 'has space', 'tab\tvalue', '-option', 'x\x00y', '\n'])
def test_bad_resume_ids(child_factory, value):
    adapter, cwd, artifacts, capture = child_factory()
    with pytest.raises(ValueError):
        adapter.resume(value, 'prompt', cwd=cwd, artifact_dir=artifacts)
    assert not artifacts.exists() and not capture.exists()


@pytest.mark.parametrize('value', [None, 1, True, []])
def test_bad_resume_id_types(child_factory, value):
    adapter, cwd, artifacts, capture = child_factory()
    with pytest.raises(TypeError):
        adapter.resume(value, 'prompt', cwd=cwd, artifact_dir=artifacts)
    assert not artifacts.exists() and not capture.exists()


@pytest.mark.parametrize('value', [0, -1, float('nan'), float('inf'), -float('inf')])
def test_bad_timeout_values(child_factory, value):
    adapter, cwd, artifacts, capture = child_factory()
    with pytest.raises(ValueError):
        adapter.run('prompt', cwd=cwd, artifact_dir=artifacts, timeout_seconds=value)
    assert not artifacts.exists() and not capture.exists()


@pytest.mark.parametrize('value', [True, False, None, '1'])
def test_bad_timeout_types(child_factory, value):
    adapter, cwd, artifacts, capture = child_factory()
    with pytest.raises(TypeError):
        adapter.run('prompt', cwd=cwd, artifact_dir=artifacts, timeout_seconds=value)
    assert not artifacts.exists() and not capture.exists()


@pytest.mark.parametrize('value', [(), ('',), ('x\x00y',), ('not-a-real-executable-orchestra',)])
def test_invalid_launcher_values(value):
    with pytest.raises(ValueError):
        CodexAdapter(value)


@pytest.mark.parametrize('value', [None, [], 'python', (None,), (1,)])
def test_invalid_launcher_types(value):
    with pytest.raises(TypeError):
        CodexAdapter(value)


@pytest.mark.parametrize('extension', ['.cmd', '.CMD', '.bat', '.BaT'])
def test_batch_launchers_rejected_even_when_existing(tmp_path, extension):
    launcher = tmp_path / ('unsafe' + extension)
    launcher.write_text('@echo unsafe', encoding='utf-8')
    with pytest.raises(ValueError):
        CodexAdapter((str(launcher),))


@pytest.mark.parametrize('path_kind', ['missing', 'file'])
def test_invalid_cwd_before_artifacts(child_factory, tmp_path, path_kind):
    adapter, _, artifacts, capture = child_factory()
    cwd = tmp_path / 'bad cwd'
    if path_kind == 'file':
        cwd.write_text('file', encoding='utf-8')
    with pytest.raises(ValueError):
        adapter.run('prompt', cwd=cwd, artifact_dir=artifacts)
    assert not artifacts.exists() and not capture.exists()


def test_artifact_parent_must_exist(child_factory, tmp_path):
    adapter, cwd, _, capture = child_factory()
    artifacts = tmp_path / 'missing parent' / 'artifacts'
    with pytest.raises(ValueError):
        adapter.run('prompt', cwd=cwd, artifact_dir=artifacts)
    assert not artifacts.exists() and not capture.exists()


@pytest.mark.parametrize('existing_kind', ['empty_directory', 'stale_directory', 'file'])
def test_existing_artifacts_are_never_reused_or_overwritten(child_factory, existing_kind):
    adapter, cwd, artifacts, capture = child_factory()
    if existing_kind == 'file':
        artifacts.write_bytes(b'do not change')
    else:
        artifacts.mkdir()
        if existing_kind == 'stale_directory':
            (artifacts / 'final-message.txt').write_bytes(b'stale answer')
    with pytest.raises(FileExistsError):
        adapter.run('prompt', cwd=cwd, artifact_dir=artifacts)
    assert not capture.exists()
    if existing_kind == 'file':
        assert artifacts.read_bytes() == b'do not change'
    elif existing_kind == 'stale_directory':
        assert (artifacts / 'final-message.txt').read_bytes() == b'stale answer'


def test_real_os_spawn_error_is_result_not_api_exception(tmp_path):
    launcher = tmp_path / 'not executable.exe'
    launcher.write_bytes(b'This is not a native executable')
    adapter = CodexAdapter((str(launcher),))
    result = adapter.run('prompt', cwd=tmp_path, artifact_dir=tmp_path / 'artifacts', timeout_seconds=2)
    assert result.status == 'failed' and result.returncode is None and result.errors
    assert result.elapsed_seconds >= 0


def process_has_exited(pid):
    if os.name == 'nt':
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel.GetExitCodeProcess.restype = ctypes.c_int
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle.restype = ctypes.c_int
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            error = ctypes.get_last_error()
            assert error == 87, f'Cannot verify descendant process: OpenProcess error {error}'
            return True
        try:
            code = ctypes.c_ulong()
            assert kernel.GetExitCodeProcess(handle, ctypes.byref(code)), 'Cannot query descendant'
            return code.value != 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    # A terminated orphan can remain as a zombie briefly on Linux.
    stat = Path(f'/proc/{pid}/stat')
    return stat.exists() and stat.read_text().split()[2] == 'Z'


def test_real_timeout_kills_scoped_descendant_and_preserves_partial_output(child_factory, tmp_path):
    pid_file = tmp_path / 'descendant.pid'
    adapter, cwd, artifacts, _ = child_factory(
        descendant=True, descendant_pid=str(pid_file), sleep=60,
        stdout=b'{"type":"partial"}\n', stderr=b'partial diagnostic\n')
    start = time.monotonic()
    result = adapter.run('prompt', cwd=cwd, artifact_dir=artifacts, timeout_seconds=2)
    elapsed = time.monotonic() - start
    assert result.status == 'timed_out' and result.errors
    assert result.returncode is not None
    assert 1.5 <= elapsed < 13, elapsed
    assert result.elapsed_seconds >= 1.5
    assert result.events == ({'type': 'partial'},)
    assert result.stderr == 'partial diagnostic\n'
    assert pid_file.exists(), 'Descendant never started: timeout tree test would be inconclusive'
    pid = int(pid_file.read_text())
    assert process_has_exited(pid), f'Descendant PID {pid} survived timeout cleanup: {result.errors}'

import base64
import json
import shutil
from types import SimpleNamespace

import pytest

from harness.codex_runtime import parse_returns


@pytest.mark.parametrize('mode', ['single', 'same-page'])
def test_codex_modes_are_available_through_shared_provider_registry(mode):
    from harness.web_fetch.providers.base import build_provider
    from harness.web_fetch.providers.codex import CodexProvider
    provider = build_provider('codex-' + mode, {'type': 'codex_cli', 'mode': mode})
    try:
        assert isinstance(provider, CodexProvider) and provider.mode == mode
    finally:
        provider.work.cleanup()


def trace(targets):
    events, session = [], []
    for i, target in enumerate(targets):
        events.append({"type": "item.completed", "item": {
            "type": "web_search", "results": [{"ref_id": f"view{i}"}]}})
        call = {"type": "custom_tool_call", "name": "exec", "call_id": str(i),
                "input": 'const r = await tools.web__run({open:[{ref_id:"' + target +
                         '"}],response_length:"long"}); text(r)'}
        output = {"type": "custom_tool_call_output", "call_id": str(i),
                  "output": [{"text": f"L{i}: paragraph {i}"}]}
        session.extend({"type": "response_item", "payload": p} for p in (call, output))
    session.append({"type": "response_item", "payload": {"type": "message", "text": "model answer"}})
    return events, session


def test_single_open_only_scores_tool_text():
    result = parse_returns("url", "single", *trace(["url"]))
    assert result.ok and result.content == "paragraph 0"
    assert not parse_returns("url", "single", *trace(["url", "view0"])).content


@pytest.mark.parametrize('source', [
    "let result=await tools.web__run({response_length:'long',open:[{ref_id:'url'}]});text(result)",
    "text(await tools['web__run']({open:[{ref_id:'url',}],response_length:'long'}));",
    "// native call\nconst r=await tools.web__run({response_length: 'long', /* scope */ open: [{ref_id: 'url'}]});text(r);",
])
def test_equivalent_native_call_syntax_retains_the_same_content(source):
    events, session = trace(['url'])
    session[0]['payload']['input'] = source
    result = parse_returns('url','single',events,session)
    assert result.ok and result.content=='paragraph 0'


@pytest.mark.parametrize('source', [
    "const r=await tools.web__run({open:[{ref_id:target}],response_length:'long'});text(r)",
    "const r=await tools.web__run({open:[{ref_id:'url'}],response_length:'long'});text(r);other()",
    "const r=await tools.web__run({open:[{ref_id:'other'}],response_length:'long'});text(r)",
    "const r=await tools.web__run({get open(){return [{ref_id:'url'}]},response_length:'long'});text(r)",
])
def test_dynamic_or_out_of_scope_native_calls_are_not_executed_or_accepted(source):
    events, session = trace(['url'])
    session[0]['payload']['input'] = source
    result = parse_returns('url','single',events,session)
    assert not result.ok and not result.content


@pytest.mark.parametrize('output', ['L0: paragraph 0', [{'text': 'L0: paragraph 0'}]])
def test_native_tool_output_supports_string_and_blocks(output):
    events, session = trace(['url'])
    session[1]['payload']['output'] = output
    result = parse_returns('url', 'single', events, session)
    assert result.ok and result.content == 'paragraph 0'


@pytest.mark.parametrize('output', [None, 1, {}, ['text'], [{'text': 1}]])
def test_native_tool_output_rejects_invalid_shapes(output):
    events, session = trace(['url'])
    session[1]['payload']['output'] = output
    with pytest.raises(ValueError, match='Invalid Codex tool'):
        parse_returns('url', 'single', events, session)


def test_continuation_accepts_only_this_pages_references():
    result = parse_returns("url", "same-page", *trace(["url", "view0"]))
    assert result.ok and result.content == "paragraph 0\nparagraph 1"
    assert not parse_returns("url", "same-page", *trace(["url", "elsewhere"])).ok


@pytest.mark.parametrize('phrase', ['Internal Error', 'Failed to fetch'])
def test_error_words_in_page_body_are_not_transport_failures(phrase):
    events, session = trace(['url'])
    session[1]['payload']['output'][0]['text'] = 'Page header\nL12: How to fix ' + phrase
    assert parse_returns('url','single',events,session).ok
    session[1]['payload']['output'][0]['text'] = 'How to fix ' + phrase + '\nL12: body'
    assert parse_returns('url','single',events,session).ok
    session[1]['payload']['output'][0]['text'] = phrase + ' troubleshooting guide (https://example.test/)\nL12: body'
    assert parse_returns('url','single',events,session).ok
    session[1]['payload']['output'][0]['text'] = phrase + '\nL12: body'
    assert not parse_returns('url','single',events,session).ok


@pytest.mark.parametrize('terminated', [False, True])
def test_native_cli_partial_jsonl_retains_diagnostics_and_offsets(tmp_path, monkeypatch, terminated):
    from harness.web_fetch.providers.codex import CodexProvider
    node=shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    home=tmp_path/'codex-home';home.mkdir();monkeypatch.setenv('CODEX_HOME',str(home))
    ident='12345678-1234-1234-1234-123456789abc'
    valid=json.dumps({'type':'session_meta','payload':{}}).encode()+b'\n'
    tail=b'{"type":"response_item"'
    binary=tmp_path/'synthetic-codex'
    binary.write_text(f'#!{node}\n'+f"""
const fs=require('node:fs');
fs.mkdirSync(process.env.CODEX_HOME+'/sessions',{{recursive:true}});
fs.writeFileSync(process.env.CODEX_HOME+'/sessions/rollout-{ident}.jsonl',Buffer.from({list(valid+tail)}));
process.stdout.write(JSON.stringify({{type:'thread.started',thread_id:'{ident}'}})+'\\n');
process.stdout.write('{{"type":"item');
{'setInterval(()=>{},1000);' if terminated else ''}
""", encoding="utf-8")
    binary.chmod(0o700)
    provider=CodexProvider('synthetic',{'mode':'single','executable':str(binary)})
    try:
        result=provider.fetch(SimpleNamespace(url='https://example.test/',task_prompt='Read once.'),5)
        assert not result.ok
        assert result.metadata['timed_out'] == terminated
        diagnostic=json.loads(base64.b64decode(result.metadata['_diagnostic_log_b64']))
        assert base64.b64decode(diagnostic['raw_stdout_b64']).endswith(b'{"type":"item')
        if terminated:
            assert base64.b64decode(diagnostic['raw_session_b64']) == valid+tail
            assert provider.offset == 0 and provider.session is None and provider.thread is None
            assert provider.process.returncode < 0
        else:
            assert provider.offset == 0
    finally:
        provider.cancel()
        provider.work.cleanup()


@pytest.mark.parametrize('terminated', [False, True])
def test_invalid_turn_cannot_contaminate_next_url_on_reused_provider(tmp_path, monkeypatch, terminated):
    from harness.web_fetch.providers.codex import CodexProvider
    node=shutil.which('node')
    if not node: pytest.skip('Node.js is required')
    home=tmp_path/'home';home.mkdir();monkeypatch.setenv('CODEX_HOME',str(home))
    second_url='https://second.example.test/'
    events,session=trace([second_url])
    payload={'events':events,'session':session,'terminated':terminated}
    binary=tmp_path/'synthetic-codex'
    binary.write_text(f'#!{node}\n'+r"""
const fs=require('node:fs');const home=process.env.CODEX_HOME;
const payload=JSON.parse(fs.readFileSync(__dirname+'/payload.json'));
const count=fs.existsSync(home+'/count')?Number(fs.readFileSync(home+'/count'))+1:1;
fs.writeFileSync(home+'/count',String(count));
fs.appendFileSync(home+'/arguments.jsonl',JSON.stringify(process.argv.slice(2))+'\n');
const id=count===1?'12345678-1234-1234-1234-123456789abc':'12345678-1234-1234-1234-123456789abd';
fs.mkdirSync(home+'/sessions',{recursive:true});
const meta=JSON.stringify({type:'session_meta',payload:{}})+'\n';
fs.writeFileSync(home+'/sessions/rollout-'+id+'.jsonl',meta+(count===1
  ? '{"type":"response_item"' : payload.session.map(JSON.stringify).join('\n')+'\n'));
process.stdout.write(JSON.stringify({type:'thread.started',thread_id:id})+'\n');
if(count===1){if(payload.terminated)setInterval(()=>{},1000);}
else{
 for(const event of payload.events)process.stdout.write(JSON.stringify(event)+'\n');
 process.stdout.write(JSON.stringify({type:'turn.completed',usage:{input_tokens:100,output_tokens:5}})+'\n');
}
""", encoding="utf-8")
    (tmp_path/'payload.json').write_text(json.dumps(payload), encoding="utf-8");binary.chmod(0o700)
    provider=CodexProvider('synthetic',{'mode':'single','executable':str(binary)})
    try:
        first=provider.fetch(SimpleNamespace(url='https://first.example.test/',task_prompt='Read.'),5)
        assert not first.ok and provider.thread is None and provider.session is None
        second=provider.fetch(SimpleNamespace(url=second_url,task_prompt='Read.'),5)
        assert second.ok and second.content=='paragraph 0'
        arguments=[json.loads(s) for s in (home/'arguments.jsonl').read_text(encoding="utf-8").splitlines()]
        assert len(arguments)==2 and all('resume' not in argv for argv in arguments)
        assert second.metadata['usage_delta']=={'input_tokens':100,'output_tokens':5}
        diagnostic=json.loads(base64.b64decode(first.metadata['_diagnostic_log_b64']))
        assert base64.b64decode(diagnostic['raw_session_b64']).endswith(b'{"type":"response_item"')
    finally:
        provider.cancel();provider.work.cleanup()


@pytest.mark.parametrize('detached', [False, True])
def test_timeout_kills_pipe_holding_descendant_after_cli_leader_exits(tmp_path, detached):
    import time
    from harness.web_fetch.providers.codex import CodexProvider

    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    binary = tmp_path / 'synthetic-codex'
    binary.write_text(f'#!{node}\n' + f'const detached={json.dumps(detached)};\n' + r"""
const {spawn} = require('node:child_process');
spawn(process.execPath, ['-e', 'setTimeout(()=>{},6000)'], {stdio:'inherit',detached});
process.stdout.write('leader exited\n');
setTimeout(()=>process.exit(0),20);
""", encoding='utf-8')
    binary.chmod(0o700)
    provider = CodexProvider('synthetic', {'mode':'single', 'executable':str(binary)})
    try:
        started = time.monotonic()
        result = provider.fetch(SimpleNamespace(url='https://example.test/', task_prompt='Read.'), 2)
        elapsed = time.monotonic() - started
        assert not result.ok and result.metadata['timed_out']
        diagnostic = json.loads(base64.b64decode(result.metadata['_diagnostic_log_b64']))
        assert b'leader exited' in base64.b64decode(diagnostic['raw_stdout_b64'])
        assert elapsed < 4, f'Pipe-holding descendant survived cancellation: {elapsed}'
        assert not provider.cleanup_unresolved and not result.metadata['pipe_drain_incomplete']
    finally:
        provider.cancel()
        provider.work.cleanup()


def test_unresolved_detached_child_quarantines_provider_and_retains_diagnostics(tmp_path, monkeypatch):
    import os
    import signal
    import time
    from harness.web_fetch.providers.codex import CodexProvider
    from harness.web_fetch.providers.base import ProcessCleanupError

    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    pid_path = tmp_path / 'child.pid'
    binary = tmp_path / 'synthetic-codex'
    binary.write_text(f'#!{node}\n' + r"""
const fs = require('node:fs');
const {spawn} = require('node:child_process');
const child = spawn(process.execPath, ['-e', 'setTimeout(()=>{},6000)'], {stdio:'inherit', detached:true});
fs.writeFileSync(__dirname+'/child.pid', String(child.pid));
process.stdout.write('retained diagnostic\n');
setTimeout(()=>process.exit(0),20);
""", encoding='utf-8')
    binary.chmod(0o700)
    monkeypatch.setattr(CodexProvider, 'cancellation_cleanup_seconds', property(lambda _: .2))
    monkeypatch.setattr('harness.codex_runtime.terminate_owned_process_tree', lambda process: False)
    provider = CodexProvider('synthetic', {'mode':'single', 'executable':str(binary)})
    try:
        started = time.monotonic()
        with pytest.raises(ProcessCleanupError) as failed:
            provider.fetch(SimpleNamespace(url='https://example.test/', task_prompt='Read.'), 2)
        result = failed.value.result
        assert time.monotonic() - started < 4
        assert not result.ok and result.metadata['pipe_drain_incomplete']
        diagnostic = json.loads(base64.b64decode(result.metadata['_diagnostic_log_b64']))
        assert b'retained diagnostic' in base64.b64decode(diagnostic['raw_stdout_b64'])
        assert provider.thread is None
        assert provider.process.stdout.closed and provider.process.stderr.closed
        original_pid = provider.process.pid
        with pytest.raises(ProcessCleanupError, match='Prior Codex'):
            provider.fetch(SimpleNamespace(url='https://next.example.test/', task_prompt='Read.'), 5)
        assert provider.process.pid == original_pid
    finally:
        provider.cancel()
        if pid_path.exists():
            try:
                os.killpg(int(pid_path.read_text(encoding="utf-8")), signal.SIGKILL)
            except ProcessLookupError:
                pass
        provider.work.cleanup()


@pytest.mark.parametrize('first_exit_code,first_state', [
    (0,'incomplete'), (7,'incomplete'), (0,'success'),
    (0,'missing_session'), (0,'unreadable_session'), (0,'success_with_child'), (0,'success_with_detached_child'),
    (0,'cleanup_unobservable'), (0,'cleanup_log_failure'), (0,'success_relative'),
])
def test_each_task_is_isolated_after_success_or_unreadable_records(tmp_path, monkeypatch, first_exit_code, first_state):
    from harness.web_fetch.providers.codex import CodexProvider
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    home = tmp_path/'home'
    home.mkdir()
    monkeypatch.setenv('CODEX_HOME', str(home))
    first_url, second_url = 'https://first.example.test/', 'https://second.example.test/'
    payload = {'first': dict(zip(('events', 'session'), trace([first_url]), strict=True)),
               'second': dict(zip(('events', 'session'), trace([second_url]), strict=True)),
               'first_exit_code': first_exit_code, 'first_state':first_state}
    (tmp_path/'payload.json').write_text(json.dumps(payload), encoding='utf-8')
    binary = tmp_path/'synthetic-codex'
    binary.write_text(f'#!{node}\n' + r"""
const fs=require('node:fs'),home=process.env.CODEX_HOME;
const payload=JSON.parse(fs.readFileSync(__dirname+'/payload.json'));
const first=!fs.existsSync(home+'/called');fs.writeFileSync(home+'/called','yes');
fs.appendFileSync(home+'/arguments.jsonl',JSON.stringify(process.argv.slice(2))+'\n');
const id=first?'12345678-1234-1234-1234-123456789abc':'12345678-1234-1234-1234-123456789abd';
const data=first?payload.first:payload.second;
fs.mkdirSync(home+'/sessions',{recursive:true});
if(!first || payload.first_state!=='missing_session')fs.writeFileSync(home+'/sessions/rollout-'+id+'.jsonl',data.session.map(JSON.stringify).join('\n')+'\n');
process.stdout.write(JSON.stringify({type:'thread.started',thread_id:id})+'\n');
for(const event of data.events)process.stdout.write(JSON.stringify(event)+'\n');
if(!first || payload.first_state!=='incomplete')process.stdout.write(JSON.stringify({type:'turn.completed',usage:{input_tokens:100,output_tokens:5}})+'\n');
if(first && payload.first_state.startsWith('success_with_')){
 const child=require('node:child_process').spawn(process.execPath,['-e','setInterval(()=>{},1000)'],
  {stdio:'ignore',detached:payload.first_state==='success_with_detached_child'});
 fs.writeFileSync(home+'/child-pid',String(child.pid));child.unref();
}
process.exitCode=first?payload.first_exit_code:0;
""", encoding='utf-8')
    binary.chmod(0o700)
    if first_state == 'unreadable_session':
        original_open = __import__('pathlib').Path.open
        def unreadable(path, *args, **kwargs):
            if path.name.endswith('12345678-1234-1234-1234-123456789abc.jsonl'):
                raise PermissionError('Synthetic unreadable session')
            return original_open(path, *args, **kwargs)
        monkeypatch.setattr(__import__('pathlib').Path, 'open', unreadable)
    executable = str(binary)
    if first_state == 'success_relative':
        monkeypatch.chdir(tmp_path)
        executable = './synthetic-codex'
    provider = CodexProvider('synthetic', {'mode':'single', 'executable':executable})
    try:
        if first_state in {'cleanup_unobservable', 'cleanup_log_failure'}:
            from harness.web_fetch.providers.base import ProcessCleanupError
            monkeypatch.setattr('harness.codex_runtime.terminate_owned_process_tree', lambda process:False)
            from harness.call_diagnostics import diagnostic_context
            def fail_emit(*args, **kwargs):
                raise OSError('Synthetic diagnostic disk failure')
            sink = (SimpleNamespace(emit=fail_emit)
                    if first_state == 'cleanup_log_failure' else None)
            with diagnostic_context(sink), pytest.raises(ProcessCleanupError) as failed:
                provider.fetch(SimpleNamespace(url=first_url, task_prompt='Read.'), 5)
            result = failed.value.result
            assert not result.ok and provider.cleanup_unresolved
            assert result.content == 'paragraph 0'
            assert result.metadata['usage_delta'] == {'input_tokens':100, 'output_tokens':5}
            diagnostic = json.loads(base64.b64decode(result.metadata['_diagnostic_log_b64']))
            assert diagnostic['stdout'] and diagnostic['session']
            if first_state == 'cleanup_log_failure':
                assert result.metadata['diagnostic_emission_error'] == {
                    'type':'OSError', 'message':'Synthetic diagnostic disk failure'}
            with pytest.raises(ProcessCleanupError, match='Prior Codex'):
                provider.fetch(SimpleNamespace(url=second_url, task_prompt='Read.'), 5)
            assert len((home/'arguments.jsonl').read_text(encoding="utf-8").splitlines()) == 1
            return
        first = provider.fetch(SimpleNamespace(url=first_url, task_prompt='Read.'), 5)
        assert first.ok == first_state.startswith('success')
        assert first.metadata['turn_completed'] == (first_state != 'incomplete')
        assert provider.thread is None and provider.session is None and provider.offset == 0
        diagnostic = json.loads(base64.b64decode(first.metadata['_diagnostic_log_b64']))
        assert diagnostic['stdout']
        if first_state == 'unreadable_session':
            assert diagnostic['record_error'] == 'PermissionError'
        if first_state.startswith('success_with_'):
            import subprocess
            pid = (home/'child-pid').read_text(encoding="utf-8")
            state = subprocess.run(['ps','-p',pid,'-o','stat='],capture_output=True,text=True).stdout.strip()
            assert not state or state.startswith('Z')
        second = provider.fetch(SimpleNamespace(url=second_url, task_prompt='Read.'), 5)
        assert second.ok and second.metadata['turn_completed']
        arguments = [json.loads(s) for s in (home/'arguments.jsonl').read_text(encoding="utf-8").splitlines()]
        assert len(arguments) == 2 and all('resume' not in argv for argv in arguments)
        assert second.metadata['usage_delta'] == {'input_tokens':100, 'output_tokens':5}
    finally:
        provider.cancel()
        provider.work.cleanup()


@pytest.mark.parametrize('cleanup_observable', [False, True])
def test_pipe_read_exception_always_cleans_or_quarantines(tmp_path, monkeypatch, cleanup_observable):
    import subprocess
    from harness.web_fetch.providers.codex import CodexProvider
    from harness.web_fetch.providers.base import ProcessCleanupError, terminate_owned_process_tree

    binary = tmp_path/'synthetic-worker'
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is required')
    binary.write_text(f'#!{node}\nsetInterval(()=>{{}},1000);\n', encoding='utf-8')
    binary.chmod(0o700)
    original = subprocess.Popen
    def launch(command, *args, **kwargs):
        process = original(command, *args, **kwargs)
        if command[0] == str(binary):
            process.communicate = lambda **kw: (_ for _ in ()).throw(OSError('Synthetic pipe failure'))
        return process
    monkeypatch.setattr(subprocess, 'Popen', launch)
    if not cleanup_observable:
        monkeypatch.setattr('harness.codex_runtime.terminate_owned_process_tree', lambda _: False)
    provider = CodexProvider('synthetic', {'mode':'single','executable':str(binary)})
    try:
        with pytest.raises(OSError if cleanup_observable else ProcessCleanupError):
            provider.fetch(SimpleNamespace(url='https://example.test/',task_prompt='Read.'),5)
        assert provider.cleanup_unresolved is (not cleanup_observable)
        assert provider.thread is None
        if cleanup_observable:
            assert provider.process.poll() is not None
            assert provider.process.stdout.closed and provider.process.stderr.closed
        else:
            first = provider.process
            with pytest.raises(ProcessCleanupError, match='Prior Codex'):
                provider.fetch(SimpleNamespace(url='https://next.example.test/',task_prompt='Read.'),5)
            assert provider.process is first
    finally:
        terminate_owned_process_tree(provider.process)
        if provider.process.poll() is None:
            provider.process.kill()
        provider.process.wait(timeout=5)


def test_cancel_never_falls_back_to_an_unverified_group(monkeypatch):
    import os
    from harness.web_fetch.providers.codex import CodexProvider

    provider = CodexProvider('synthetic', {'mode':'single'})
    provider.process = SimpleNamespace(pid=42)
    monkeypatch.setattr('harness.codex_runtime.terminate_owned_process_tree', lambda _: False)
    monkeypatch.setattr(os, 'killpg', lambda *a: pytest.fail('Unverified process-group signal'))
    try:
        assert provider.cancel()=='ProcessCleanupError'
    finally:
        provider.work.cleanup()


@pytest.mark.parametrize('marked', [False, True])
def test_reaped_leader_never_signals_a_reused_unrelated_group(monkeypatch, marked):
    import os
    import subprocess
    from harness import process_ownership as base
    process = SimpleNamespace(pid=42000, poll=lambda:0)
    if marked:
        process._webstone_owner = 'synthetic-owner'
    owners = []
    monkeypatch.setattr(base, 'terminate_process_owner', lambda owner:owners.append(owner) or True)
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw:SimpleNamespace(
        stdout='42000 1 42000\n42001 42000 42000\n'))
    monkeypatch.setattr(os, 'killpg', lambda *a:pytest.fail('Signaled an unrelated reused process group'))
    assert base.terminate_owned_process_tree(process) is marked
    assert owners == (['synthetic-owner'] if marked else [])


def test_unavailable_identity_signals_reject_before_starting_a_cli(monkeypatch):
    import subprocess
    from harness.web_fetch.providers.codex import CodexProvider
    monkeypatch.setattr('harness.process_ownership.identity_signals_available', lambda:False)
    monkeypatch.setattr(subprocess,'Popen',lambda *a,**kw:pytest.fail('CLI was started'))
    provider = CodexProvider('synthetic',{'mode':'single'})
    try:
        assert 'Identity-safe CLI process cleanup' in provider.validate()
        with pytest.raises(OSError,match='Identity-safe'):
            provider.fetch(SimpleNamespace(url='https://example.test/',task_prompt='Read.'),5)
        assert provider.process is None
    finally:
        provider.work.cleanup()

"""Preserve prior calls while adding a method to the same frozen population."""
import hashlib
import json
from pathlib import Path

import pytest

from harness.web_fetch.report_saved_matrix import build_saved_matrix, check_saved_matrix
from tests.test_saved_matrix_evidence import build, fixture, write
from harness.web_fetch.report_model import RenderContext


def reports(tmp_path, *, different_task=False, duplicate=False, undecidable=False,
            families=False, public=False, usage=False, mixed_latency=False, two_families=False):
    entries = []
    for i in range(2):
        folder = tmp_path / str(i)
        spec, source, record, _ = fixture(folder)
        if public:
            spec['public_evidence_views'] = True
        if families:
            spec['report_families'] = [{'id': 'web', 'label': 'Static websites'}]
        provider = 'method' if duplicate else 'method-' + str(i)
        spec['providers'] = [{'id': provider, 'label': provider}]
        record.update(provider=provider, attempt_id='run-' + str(i))
        if usage:
            record['provider_metadata']['terminal_usage' if i == 0 else 'subagent_usage'] = dict(
                input_tokens=100 * (i + 1), cached_input_tokens=80 * (i + 1),
                output_tokens=10 * (i + 1), total_tokens=110 * (i + 1))
        if i and undecidable:
            record['metrics']['acceptance_checks'] = {'content': None}
        records = [record]
        if mixed_latency:
            from copy import deepcopy
            data = json.loads((source/'dataset.json').read_text(encoding="utf-8"))
            data['cases'].append({**data['cases'][0], 'id':'second'})
            if two_families:
                data['cases'][1]['track'] = 'document'
                spec['report_families'] = [{'id':'web', 'label':'Static websites'},
                                           {'id':'document', 'label':'Documents'}]
            spec['suites'][0]['dataset'] = write(source/'dataset.json', data)
            spec['sources'][0]['case_ids'].append('second')
            second = deepcopy(record)
            second.update(case_id='second', attempt_id='second-'+str(i), elapsed_ms=1000)
            if i:
                second.update(ok=False)
                second['metrics'].update(request_ok=False, content_pass=False)
            records.append(second)
        raw = ''.join(json.dumps(row)+'\n' for row in records).encode()
        (source / 'results.jsonl').write_bytes(raw)
        spec['sources'][0]['results']['sha256'] = hashlib.sha256(raw).hexdigest()
        if i and different_task:
            data = json.loads((source / 'dataset.json').read_bytes())
            data['cases'][0]['expected_any'] = ['different']
            spec['suites'][0]['dataset'] = write(source / 'dataset.json', data)
        root = build(folder, spec).parent
        audit = root / 'saved-matrix-audit.json'
        entries.append({'id': 'source-' + str(i), 'root': str(root),
                        'audit': {'path': str(audit), 'sha256': hashlib.sha256(audit.read_bytes()).hexdigest()}})
    spec = {'schema_version': 1, 'title': 'Combined', 'saved_reports': entries}
    path = tmp_path / 'combined.json'
    write(path, spec)
    return path, entries


def test_frozen_public_composition_reuses_full_renderer_with_selected_labels(tmp_path):
    from bs4 import BeautifulSoup
    path, entries = reports(tmp_path, families=True, public=True, undecidable=True)
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec.update(scope_notes='external', ranking='saved_task_pass_rate',
                provider_labels={'method-0': 'Method zero', 'method-1': 'Method one'},
                report_families=[{'id': 'web', 'label': 'Web content'}])
    write(path, spec)
    root = build_saved_matrix(path, tmp_path/'joined').parent
    assert check_saved_matrix(root, spec_path=path)['valid']
    model = json.loads((root/'matrix.json').read_text(encoding="utf-8"))
    assert all(row['public_evidence_views'] for row in model['rows'])
    assert model['totals']['undecidable'] == 1
    soup = BeautifulSoup((root/'index.html').read_text(encoding="utf-8"), 'html.parser')
    assert soup.select_one('main[data-scope-notes="external"]')
    assert len(soup.select('#ranking-overall tbody tr')) == 2
    assert not soup.select('#ranking-overall [data-rank]')
    assert 'Web content' in soup.get_text()
    assert 'Method zero' in soup.get_text() and 'Method one' in soup.get_text()
    assert not soup.select('[data-evidence-state], #overview .callout')
    assert '仅供诊断' not in soup.select_one('#overview').get_text()
    for row, entry in zip(model['rows'], entries, strict=True):
        original = json.loads((Path(entry['root'])/'matrix.json').read_text(encoding="utf-8"))['rows'][0]
        assert row['passed'] == original['passed']
        assert (root/row['record_path']).read_bytes() == (Path(entry['root'])/original['record_path']).read_bytes()
    # Frozen snapshots remain bound even when someone rebinds the outer audit.
    original = root/model['rows'][0]['record_path']
    binding = write(original, {'changed': True})
    audit = json.loads((root/'saved-matrix-audit.json').read_text(encoding="utf-8"))
    audit['files'][original.relative_to(root).as_posix()] = binding['sha256']
    write(root/'saved-matrix-audit.json', audit)
    with pytest.raises(ValueError, match='Frozen report file changed'):
        check_saved_matrix(root)


def test_frozen_view_flag_cannot_replace_source_admission(tmp_path):
    spec, _, _, _ = fixture(tmp_path)
    root = build(tmp_path, spec).parent
    model = json.loads((root/'matrix.json').read_text(encoding="utf-8"))
    model['rows'][0]['public_evidence_views'] = True
    binding = write(root/'matrix.json', model)
    audit = json.loads((root/'saved-matrix-audit.json').read_text(encoding="utf-8"))
    audit['files']['matrix.json'] = binding['sha256']
    write(root/'saved-matrix-audit.json', audit)
    with pytest.raises(ValueError, match='bound saved composition'):
        check_saved_matrix(root)


@pytest.mark.parametrize('labels', [{'missing': 'Unknown'}, {'method-0': ''}])
def test_composition_rejects_invalid_provider_labels(tmp_path, labels):
    path, _ = reports(tmp_path)
    spec = json.loads(path.read_text(encoding='utf-8'))
    spec['provider_labels'] = labels
    write(path, spec)
    with pytest.raises(ValueError, match='provider labels'):
        build_saved_matrix(path, tmp_path/'joined')


@pytest.fixture(scope='module')
def shared_reports(tmp_path_factory):
    """Two saved source reports for tests that only read them."""
    return reports(tmp_path_factory.mktemp('saved-reports'))


def test_composition_retains_exact_source_records(tmp_path, shared_reports):
    spec, entries = shared_reports
    output = build_saved_matrix(spec, tmp_path / 'combined').parent
    assert check_saved_matrix(output, spec_path=spec)['valid']
    model = json.loads((output / 'matrix.json').read_bytes())
    assert len(model['providers']) == 2 and len(model['rows']) == 2
    for row, entry in zip(model['rows'], entries, strict=True):
        source = Path(entry['root'])
        original = json.loads((source / 'matrix.json').read_bytes())['rows'][0]
        assert (output / row['record_path']).read_bytes() == (source / original['record_path']).read_bytes()
        assert row['passed'] == original['passed'] and row['elapsed_ms'] == original['elapsed_ms']
    # A row change that is rebound in the audit still differs from the immutable sources.
    matrix = json.loads((output / 'matrix.json').read_bytes())
    matrix['rows'][0]['elapsed_ms'] = 0
    binding = write(output / 'matrix.json', matrix)
    audit = json.loads((output / 'saved-matrix-audit.json').read_bytes())
    audit['files']['matrix.json'] = binding['sha256']
    write(output / 'saved-matrix-audit.json', audit)
    with pytest.raises(ValueError, match='immutable source reports'):
        check_saved_matrix(output)


def test_nested_composition_retains_native_public_views_and_diagnosis(tmp_path):
    spec, source, record, _ = fixture(tmp_path)
    spec['public_evidence_views'] = True
    record.update(ok=False, error_message='HTTP 403')
    (source/record['artifact_path']).write_bytes(b'')
    record['metrics'].update(content_pass=False, request_ok=False,
                             content_sha256=hashlib.sha256(b'').hexdigest())
    native = source/'private_artifacts/response.json'
    native.parent.mkdir()
    native.write_text(json.dumps({'code':'BLOCKED_TARGET', 'error':'Target resolves to a private address'}), encoding='utf-8')
    record['provider_metadata'].update(raw_response_path=native.relative_to(source).as_posix(),
        raw_response_sha256=hashlib.sha256(native.read_bytes()).hexdigest(),
        raw_response_bytes=native.stat().st_size)
    raw = (json.dumps(record)+'\n').encode()
    (source/'results.jsonl').write_bytes(raw)
    spec['sources'][0]['results']['sha256'] = hashlib.sha256(raw).hexdigest()
    output = build(tmp_path, spec).parent
    for level in range(2):
        audit = output/'saved-matrix-audit.json'
        path = tmp_path/f'composition-{level}.json'
        write(path, {'schema_version':1, 'title':'Combined', 'frozen_sources':True, 'saved_reports':[{
            'id':'source', 'root':str(output), 'retain_public_evidence_views':True, 'audit':{'path':str(audit),
            'sha256':hashlib.sha256(audit.read_bytes()).hexdigest()}}]})
        output = build_saved_matrix(path, tmp_path/f'combined-{level}').parent
        assert check_saved_matrix(output, spec_path=path)['valid']
        current = json.loads((output/'results.jsonl').read_text(encoding='utf-8'))
        assert current['metrics'] == record['metrics']
        assert current['diagnosis']['category'] in {'Method safety restriction', '方法安全限制'}
        assert current['diagnosis']['evidence'] == 'Target resolves to a private address'
        assert (output/current['provider_metadata']['public_response_path']).is_file()


@pytest.mark.parametrize('option', ['different_task', 'duplicate'])
def test_composition_rejects_incompatible_reports(tmp_path, option):
    spec, _ = reports(tmp_path, **{option: True})
    with pytest.raises(ValueError, match='different frozen tasks|duplicate methods'):
        build_saved_matrix(spec, tmp_path / 'combined')


def test_composition_selects_method_without_changing_saved_results(tmp_path, shared_reports):
    spec, _ = shared_reports
    source = build_saved_matrix(spec, tmp_path / 'combined').parent
    audit = source / 'saved-matrix-audit.json'
    selection = {'schema_version': 1, 'title': 'Selected method', 'saved_reports': [{
        'id': 'prior', 'root': str(source), 'providers': ['method-1'],
        'audit': {'path': str(audit), 'sha256': hashlib.sha256(audit.read_bytes()).hexdigest()}}]}
    path = tmp_path / 'selection.json'
    write(path, selection)
    output = build_saved_matrix(path, tmp_path / 'selected').parent
    assert check_saved_matrix(output, spec_path=path)['valid']
    model = json.loads((output / 'matrix.json').read_bytes())
    assert [p['id'] for p in model['providers']] == ['method-1']
    assert {group['provider'] for group in model['execution_settings']} == {'method-1'}
    assert len(model['rows']) == 1
    row = model['rows'][0]
    original = json.loads((source / 'matrix.json').read_bytes())['rows'][1]
    assert (output / row['record_path']).read_bytes() == (source / original['record_path']).read_bytes()
    assert row['passed'] == original['passed'] and row['elapsed_ms'] == original['elapsed_ms']


@pytest.mark.parametrize('source_mode', ['verified', 'frozen_report'])
def test_method_selection_updates_usage_and_removes_incomplete_population_notice(tmp_path, source_mode):
    from bs4 import BeautifulSoup
    _, entries = reports(tmp_path, usage=True)
    spec = {'schema_version': 1, 'title': 'Selected caller', 'ranking': 'saved_task_pass_rate',
            'saved_reports': [{**entries[1], 'providers': ['method-1'], 'source_mode': source_mode}]}
    path = tmp_path/'selected.json'
    write(path, spec)
    output = build_saved_matrix(path, tmp_path/'selected').parent
    page = BeautifulSoup((output/'index.html').read_text(encoding="utf-8"), 'html.parser')
    assert 'method-0' not in page.get_text()
    assert '结果未覆盖同一组完整任务' not in page.get_text()
    rows = page.select('#token-usage tbody tr')
    assert len(rows) == 1 and '220' in rows[0].get_text()


def test_frozen_selection_rejects_changed_source_bytes(tmp_path):
    _, entries = reports(tmp_path)
    source = Path(entries[1]['root'])
    (source/'index.html').write_text('changed', encoding="utf-8")
    spec = {'schema_version': 1, 'title': 'Selected caller', 'saved_reports': [
        {**entries[1], 'providers': ['method-1'], 'source_mode': 'frozen_report'}]}
    path = tmp_path/'selected.json'
    write(path, spec)
    with pytest.raises(ValueError, match='Frozen report file changed'):
        build_saved_matrix(path, tmp_path/'selected')


def test_missing_legacy_configuration_does_not_create_placeholder_rows(tmp_path):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import build_published_extension
    _, spec_path = _real_extension(tmp_path)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    base = Path(spec['published_base']['root'])
    home = base/'index.html'
    home.write_text(home.read_text(encoding="utf-8").replace(
        '<section id="method-overview-section"><table id="method-overview"><tbody></tbody></table></section>', ''), encoding="utf-8")
    audit = json.loads((base/'saved-matrix-audit.json').read_text(encoding="utf-8"))
    audit['files']['index.html'] = hashlib.sha256(home.read_bytes()).hexdigest()
    spec['published_base']['audit'] = write(base/'saved-matrix-audit.json', audit)
    write(spec_path, spec)
    output = tmp_path/'compact-extension'
    build_published_extension(spec_path, output)
    page = BeautifulSoup((output/'index.html').read_text(encoding="utf-8"), 'html.parser')
    table = page.select_one('#method-overview')
    assert len(table.select('tbody tr')) == 1
    assert len(table.select('thead th')) == 2
    assert '沿用原报告设置' not in table.get_text()
    assert '未记录' not in table.get_text()


def test_complete_joined_home_omits_base_only_coverage_counts(tmp_path):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import refresh_published_extension
    output, path = _real_extension(tmp_path)
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec['presentation'] = 'ranked'
    write(path, spec)
    refresh_published_extension(output, spec_path=path)
    page = BeautifulSoup((output/'index.html').read_text(encoding="utf-8"), 'html.parser')
    assert not page.select('.reliability, #overview p.callout, #completion, #saved-limitations')
    assert len(page.select('#ranking-overall tbody tr')) == 2


@pytest.mark.parametrize('selected', [[], ['unknown'], ['method-0', 'method-0'], 'method-0', [None], None])
def test_composition_rejects_invalid_method_selection(tmp_path, selected, shared_reports):
    spec = json.loads(shared_reports[0].read_bytes())
    spec['saved_reports'][0]['providers'] = selected
    path = tmp_path / 'combined.json'
    write(path, spec)
    with pytest.raises(ValueError, match='Invalid saved report provider selection'):
        build_saved_matrix(path, tmp_path / 'combined')


def test_composition_preserves_shared_revision_attachments(tmp_path):
    from tests.test_saved_matrix_revision import revision_fixture
    spec, _, _ = revision_fixture(tmp_path, second_provider=True)
    spec['offline_revision']['review_files'] = {'notes': write(tmp_path / 'notes.json', {'reviewed': True})}
    path = tmp_path / 'revised-spec.json'
    write(path, spec)
    source = build_saved_matrix(path, tmp_path / 'revised').parent
    audit = source / 'saved-matrix-audit.json'
    combined = {'schema_version': 1, 'title': 'Shared attachments', 'saved_reports': [{
        'id': 'source', 'root': str(source),
        'audit': {'path': str(audit), 'sha256': hashlib.sha256(audit.read_bytes()).hexdigest()}}]}
    write(tmp_path / 'combined.json', combined)
    output = build_saved_matrix(tmp_path / 'combined.json', tmp_path / 'combined').parent
    assert check_saved_matrix(output)['valid']
    model = json.loads((output / 'matrix.json').read_bytes())
    assert len(model['rows']) == 2
    for row in model['rows']:
        receipt = json.loads((output / row['score_revision']['receipt_path']).read_bytes())
        attachment = output / receipt['review_files']['notes']
        assert json.loads(attachment.read_bytes()) == {'reviewed': True}
    attachment.write_text('{}', encoding='utf-8')
    with pytest.raises(ValueError):
        check_saved_matrix(output)


def _published_extension(tmp_path, *, external=True, reviewed=False, base_method_overview=True):
    from harness.web_fetch.report_saved_composition import build_published_extension, check_published_extension
    families = ['web', 'document']

    def snapshot(name, order, values):
        root = tmp_path / name
        root.mkdir()
        has_review = reviewed if isinstance(reviewed, bool) else reviewed[name == 'extra']
        header = '<thead><tr>' + '<th>value</th>' * 9 + ('<th>审查结果</th>' if has_review else '') + '</tr></thead>'
        def table(identifier, numbers):
            cells = '<td>1</td><td><a href="providers/' + name + '.html">' + name + '</a></td>'
            cells += ''.join('<td data-sort="' + str(n) + '"><strong class="good">' + str(n) + '</strong></td>' for n in numbers)
            if has_review and identifier == 'ranking-overall':
                cells += '<td>Reviewed</td>'
            return '<table id="' + identifier + '">' + header + '<tbody><tr>' + cells + '</tr></tbody></table>'
        home = '<html><body><section id="overall-ranking"><h2>Ranking</h2>'
        home += table('ranking-overall', [90, 80, *values, 10, 20, 30]) + '</section>'
        for family in families:
            home += table('ranking-' + family, [1])
        if name != 'base' or base_method_overview:
            home += ('<section id="method-overview-section"><p>Old billing disclaimer</p>'
                     '<div><table id="method-overview"><tbody><tr>'
                     '<td>original configuration</td></tr></tbody></table></div></section>')
        home += '</body></html>'
        home = home.replace('</body>', '<img src="logo.png"></body>')
        (root / 'logo.png').write_bytes(b'synthetic public image')
        (root / 'index.html').write_text(home, encoding='utf-8')
        (root / 'providers').mkdir()
        provider_html = '<html lang="en"><head><script defer src="../assets/report.js"></script></head><body><button data-call-log-open="evidence" onclick="openCallLog(this)">Evidence</button><dialog id="evidence" aria-label="Evidence"><button data-call-log-close onclick="closeCallLog(this)">Close</button><pre data-file="answer.txt"></pre></dialog></body></html>'
        (root / 'providers' / (name + '.html')).write_text(provider_html, encoding='utf-8')
        (root/'assets').mkdir()
        (root/'assets/report.js').write_bytes((Path(__file__).resolve().parents[1]/'src/harness/web_fetch/assets/report.js').read_bytes())
        (root/'analysis').mkdir()
        analysis = f'<html><body><main><section id="scope-{name}"><h2>Source</h2><p>{name}</p></section>'
        analysis += f'<select id="compare-a"><option value="{name}">{name}</option></select><div class="method-checks"><input data-compare-method value="{name}"></div>'
        analysis += f'<table id="filtered-table"><thead><tr><th>No.</th><th>Method</th></tr></thead><tbody><tr data-provider="{name}"><td>1</td><td>{name}</td></tr></tbody></table></main></body></html>'
        (root/'analysis/index.html').write_text(analysis, encoding='utf-8')
        (root / 'answer.txt').write_text('unchanged answer: ' + name, encoding='utf-8')
        model = {'providers': [{'id': name}], 'report_families': [{'id': f} for f in order],
                 'rows': [{'provider': name, 'suite': 'suite', 'case_id': 'one', 'url': 'https://example.com/', 'passed': True}]}
        (root / 'matrix.json').write_text(json.dumps(model), encoding='utf-8')
        audit = {'files': {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                           for p in root.rglob('*') if p.is_file()}}
        binding = write(root / 'saved-matrix-audit.json', audit)
        return {'root': str(root), 'audit': binding}

    base = snapshot('base', families, [11, 22])
    addition = snapshot('extra', list(reversed(families)), [33, 44])
    overview = write(tmp_path / 'methods.json', [{'id': 'extra', 'label': 'Extra',
        'execution': 'Remote API', 'configuration': '30 seconds',
        'configurations': [{'category': 'All task families', 'parameters': [
            {'label': 'Target URL', 'name': 'url', 'value': '<target-url>'}]}], 'price': 'Unknown',
        'billing': 'Undisclosed', 'sources': [{'url': 'https://example.com/prices', 'label': 'Official'}]}])
    spec = write(tmp_path / 'extension.json', {'published_base': base, 'additional_report': addition,
        'method_overview': overview, 'comparison_note': 'Different scoring editions; retained scores.'})
    output = tmp_path / 'extended'
    build_published_extension(Path(spec['path']), output)
    assert check_published_extension(output)['providers'] == 2
    assert (output / 'answer.txt').read_bytes() == (Path(base['root']) / 'answer.txt').read_bytes()
    assert (output / 'additional/answer.txt').read_bytes() == (Path(addition['root']) / 'answer.txt').read_bytes()
    from bs4 import BeautifulSoup
    home = BeautifulSoup((output / 'index.html').read_text(encoding='utf-8'), 'html.parser')
    row = home.select('#ranking-overall tbody tr')[1]
    assert [c.get_text() for c in row.find_all('td')][4:6] == ['44', '33']
    assert row.a['href'] == 'additional/providers/extra.html'
    assert not home.select('#ranking-overall .good, #ranking-overall strong')
    assert home.select_one('[data-added-method="extra"]')
    assert home.select_one('[data-added-method="extra"] .method-parameters code').get_text() == 'url="<target-url>"'
    from harness.reporting.packs import write_compact_packs
    from harness.web_fetch.report_package import extend_published_content, _save_wire_manifest, _write_archive, check_extension_archive
    packed = tmp_path / 'baseline-package'
    original_root = Path(base['root'])
    entries = [(p.relative_to(original_root).as_posix(),
                {'size':p.stat().st_size, 'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),
                 'mime':'text/html' if p.suffix == '.html' else 'text/plain'}, p.read_bytes())
               for p in original_root.rglob('*') if p.is_file()]
    manifest = write_compact_packs(entries, packed)
    manifest['external_packs'] = {name:{'url':'https://example.com/pinned/' + name,
        'sha256':hashlib.sha256((packed/name).read_bytes()).hexdigest()} for name in manifest['packs']} if external else {}
    _save_wire_manifest(packed, manifest)
    (packed/'index.html').write_text('<html><head></head><body></body></html>', encoding='utf-8')
    (packed/'style.css').write_text('body { color: black; }', encoding='utf-8')
    (packed/'report.js').write_text('/* synthetic report controls */', encoding='utf-8')
    content = tmp_path / 'extension-package'
    extended = extend_published_content(output, packed, content)
    assert extended['external_packs'] == manifest['external_packs']
    assert all((content/name).is_file() is (not external) for name in manifest['packs'])
    archive = tmp_path / 'extension.zip'
    _write_archive(content, archive)
    checked = check_extension_archive(archive, output, baseline=packed)
    assert checked['reused_packs'] == len(manifest['packs'])
    assert checked['appended_files'] > 0
    return output, packed, content, archive


@pytest.mark.parametrize('external,reviewed', [(False, False), (True, (True, False)), (False, (False, True))])
def test_published_extension_retains_scoring_editions_and_reorders_columns(tmp_path, external, reviewed):
    from harness.web_fetch.report_package import extend_published_content, _write_archive, check_extension_archive
    from harness.web_fetch.report_saved_composition import check_published_extension
    output, packed, content, _ = _published_extension(tmp_path, external=external, reviewed=reviewed)
    if isinstance(reviewed, tuple):
        from bs4 import BeautifulSoup
        page = BeautifulSoup((output/'index.html').read_text(encoding='utf-8'), 'html.parser')
        table = page.select_one('#ranking-overall')
        rows = table.select('tbody tr')
        assert all(len(r.find_all('td', recursive=False)) == len(table.select('thead th')) for r in rows)
        for row, present in zip(rows, reviewed, strict=True):
            review = row.find_all('td', recursive=False)[-1]
            assert review.get_text() == ('Reviewed' if present else '未记录')
            if not present:
                assert review.find('a') is None
    assert (output/'additional/providers/extra.html').read_bytes() == (tmp_path/'extra/providers/extra.html').read_bytes()
    from harness.reporting.packs import read_packed_file
    import zipfile
    with zipfile.ZipFile(tmp_path/'extension.zip') as bundle:
        assert b'data-file="additional/answer.txt"' in read_packed_file(bundle, 'additional/providers/extra.html')
    refreshed = tmp_path / 'refreshed-package'
    extend_published_content(output, content, refreshed)
    refreshed_archive = tmp_path / 'refreshed.zip'
    _write_archive(refreshed, refreshed_archive)
    assert check_extension_archive(refreshed_archive, output, baseline=packed)['valid']
    (output / 'additional/answer.txt').write_text('changed', encoding='utf-8')
    with pytest.raises(ValueError, match='bytes changed'):
        check_published_extension(output)






@pytest.mark.parametrize('tamper', ['local_pack', 'trailing_bytes', 'unreferenced_block', 'shell', 'style', 'home_asset'])
def test_extension_publication_rejects_tampered_physical_bytes(tmp_path, tamper):
    import gzip
    import struct
    from harness.web_fetch.report_package import _wire_manifest, _save_wire_manifest, _write_archive, check_extension_archive
    output, baseline, content, _ = _published_extension(tmp_path, external=False)
    manifest = _wire_manifest(content)
    old = _wire_manifest(baseline)
    if tamper == 'local_pack':
        (content/old['packs'][0]).write_bytes(b'corrupted retained pack')
    elif tamper in {'trailing_bytes', 'unreferenced_block'}:
        target = content/manifest['packs'][-1]
        target.write_bytes(gzip.compress(gzip.decompress(target.read_bytes())+b'X'))
        if tamper == 'unreferenced_block':
            catalog = content/'catalog.bin.gz'
            raw = gzip.decompress(catalog.read_bytes())
            split = manifest['block_count']*2
            catalog.write_bytes(gzip.compress(raw[:split]+struct.pack('<H', 1)+raw[split:]))
            manifest['block_count'] += 1
            _save_wire_manifest(content, manifest)
    elif tamper == 'shell':
        path = content/'index.html'
        path.write_bytes(path.read_bytes()+b'<script>untrusted()</script>')
    elif tamper == 'style':
        (content/'style.css').write_bytes(b'body { display: none; }')
    else:
        next((content/'home-assets').iterdir()).write_bytes(b'changed image')
    archive = tmp_path/'tampered.zip'
    _write_archive(content, archive)
    with pytest.raises(ValueError, match='Retained local pack differs|undeclared bytes|unreferenced appended blocks|physical home|physical stylesheet'):
        check_extension_archive(archive, output, baseline=baseline)


def test_extension_publication_checks_sensitive_appended_content_at_boundary(tmp_path):
    from unittest.mock import patch
    from harness.web_fetch.report_package import extend_published_content, _write_archive, check_extension_archive
    output, baseline, _, _ = _published_extension(tmp_path)
    path = output/'note.txt'
    path.write_bytes(b'Authorization: Bearer synthetic-private-value')
    proof_path = output/'saved-extension.json'
    proof = json.loads(proof_path.read_bytes())
    proof['files']['note.txt'] = hashlib.sha256(path.read_bytes()).hexdigest()
    proof_path.write_text(json.dumps(proof), encoding='utf-8')
    malicious = tmp_path/'supplied-package'
    # Model a supplied archive that bypassed the trusted builder's privacy check.
    with patch('harness.web_fetch.report_package.publication_file_risk', return_value=None):
        extend_published_content(output, baseline, malicious)
    archive = tmp_path/'supplied.zip'
    _write_archive(malicious, archive)
    with pytest.raises(ValueError, match='Private content in extension'):
        check_extension_archive(archive, output, baseline=baseline)





def test_extension_updates_only_explicit_population_summary():
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import _extension_page
    base = {'providers': [{'id': 'one'}, {'id': 'two'}], 'rows': [
        {'suite': 'suite', 'case_id': str(i), 'url': 'https://example.com/'+str(i)} for i in range(3)]}
    added = {'providers': [{'id': 'three'}], 'rows': base['rows']}
    raw = '<html><body><section class="hero"><p class="lead">2 种方法，3 个逻辑结果。</p></section><p id="evidence">13 ms, $3, 2023-03-03, task-3; 10 种方法</p></body></html>'
    result = BeautifulSoup(_extension_page(raw, '<html><body></body></html>',
        'analysis/index.html', base, added, [], ''), 'html.parser')
    assert result.select_one('.lead').get_text() == '3 种方法，6 个逻辑结果。'
    assert result.select_one('#evidence').get_text() == '13 ms, $3, 2023-03-03, task-3; 10 种方法'


def test_extension_updates_reproduction_population_and_records_bound_change_note():
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import _extension_page
    base = {'providers':[{'id':'one'}], 'rows':[{}]*1000}
    added = {'providers':[{'id':'two'}], 'rows':[{}]*1000}
    raw = '<html><body><main><section class="hero"></section><p>本报告纳入 1,000 个逻辑结果。运行参数见下表。</p><p id="history">Previous scope: 1,000 results.</p></main></body></html>'
    result = BeautifulSoup(_extension_page(raw, '<html></html>', 'reproduce/index.html',
        base, added, [], ''), 'html.parser')
    assert '本报告纳入 2,000 个逻辑结果。' in result.get_text()
    assert result.select_one('#history').get_text() == 'Previous scope: 1,000 results.'
    result = BeautifulSoup(_extension_page(raw, '<html></html>', 'changes/index.html',
        base, added, [], 'A saved correction <not markup>'), 'html.parser')
    note = result.select_one('#report-extension-change')
    assert note.p.get_text() == 'A saved correction <not markup>'
    assert note.find('not') is None and result.select_one('#history')
    assert result.select_one('.hero').find_next_sibling() == note




def test_extension_reuses_standard_rankings_and_timing(tmp_path, shared_reports):
    import shutil
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import _shared_presentations, _joined_presentation
    _, entries = shared_reports
    output = tmp_path / 'presentation'
    shutil.copytree(entries[0]['root'], output)
    shutil.copytree(entries[1]['root'], output / 'additional')
    cases, records, providers, _, _ = _joined_presentation(output, ctx=RenderContext())
    assert len(cases) == 1 and len(records) == len(providers) == 2
    rendered = _shared_presentations(output)
    overall = BeautifulSoup(rendered['overall'], 'html.parser')
    assert len(overall.select('#ranking-overall tbody tr')) == 2
    # Identical method timings are ties, so neither receives a unique-best marker.
    assert not overall.select('strong.comparison-winner.good')
    from harness.reporting.presentation import check_presentation
    check_presentation(overall)
    assert [r.find('td').get_text() for r in overall.select('#ranking-overall tbody tr')] == ['1', '1']
    timing = BeautifulSoup(rendered['timing'], 'html.parser')
    assert len(timing.select('#overall-matched-latency-table tbody tr')) == 2
    assert not timing.select('#overall-matched-latency-table strong, #overall-matched-latency-table [data-rank]')



    analysis = BeautifulSoup(rendered['analysis'], 'html.parser')
    assert len(analysis.select('#compare-a option')) == 2
    assert len(analysis.select('[data-compare-method]')) == 2
    assert len(analysis.select('#filtered-table tbody tr')) == 2
    assert len(analysis.select('#compare-rows tr')) == 1


def test_frozen_namespaced_extension_keeps_verifying_without_double_prefix(tmp_path):
    from harness.web_fetch.report_saved_composition import _namespace_extension_evidence, check_published_extension
    from harness.web_fetch.report_package import extend_published_content, _write_archive, check_extension_archive
    from harness.reporting.packs import read_packed_file
    import zipfile
    output, baseline, _, _ = _published_extension(tmp_path)
    proof_path = output/'saved-extension.json'
    proof = json.loads(proof_path.read_bytes())
    # Reproduce the older producer's declared presentation projection.
    for page in (output/'additional').rglob('*.html'):
        page.write_text(_namespace_extension_evidence(page.read_text(encoding='utf-8')), encoding='utf-8')
        proof['files'][page.relative_to(output).as_posix()] = hashlib.sha256(page.read_bytes()).hexdigest()
    write(proof_path, proof)
    assert check_published_extension(output)['valid']
    content = tmp_path/'legacy-package'
    extend_published_content(output, baseline, content)
    archive = tmp_path/'legacy.zip'
    _write_archive(content, archive)
    assert check_extension_archive(archive, output, baseline=baseline)['valid']
    with zipfile.ZipFile(archive) as bundle:
        page = read_packed_file(bundle, 'additional/providers/extra.html')
        assert b'data-file="additional/answer.txt"' in page
        assert b'data-file="additional/additional/answer.txt"' not in page



def test_extension_writer_uses_little_endian_on_native_big_endian_host(tmp_path):
    import array
    import sys
    from types import SimpleNamespace
    from unittest.mock import patch
    from harness.web_fetch import report_package
    source, baseline, _, _ = _published_extension(tmp_path)
    native_array = array.array

    class BigEndianArray(native_array):
        def tobytes(self):
            copy = native_array(self.typecode, self)
            if sys.byteorder == 'little':
                copy.byteswap()
            return copy.tobytes()

    output = tmp_path/'big-endian-package'
    # Emulate native writer byte order; the independent wire-format reader
    # remains on this machine's real byte order and reads little-endian bytes.
    with patch.object(array, 'array', BigEndianArray), \
         patch.object(report_package, 'sys', SimpleNamespace(byteorder='big')):
        report_package.extend_published_content(source, baseline, output)
    assert report_package.check_extended_content(source, baseline, output)['valid']


def _real_extension(tmp_path, *, undecidable=False, source_reports=None, source_languages=('zh', 'zh')):
    from harness.web_fetch.report_saved_composition import build_published_extension
    entries = source_reports
    if entries is None:
        _, entries = reports(tmp_path, undecidable=undecidable, families=True)
    # Frozen public reports include a method metadata section alongside the
    # standard renderer. Keep real records, datasets and comparison tables.
    for entry, language in zip(entries, source_languages, strict=True):
        root = Path(entry['root'])
        home = root/'index.html'
        home.write_text(home.read_text(encoding='utf-8').replace('</main>',
            '<section id="method-overview-section"><table id="method-overview"><tbody></tbody></table></section></main>'), encoding='utf-8')
        audit = json.loads((root/'saved-matrix-audit.json').read_bytes())
        if language != 'zh':
            from harness.web_fetch.report_i18n import write_english_report
            from harness.report_languages import REPORT_PAGE_MARKER, write_language_contract, select_report_language
            routes = [p.relative_to(root).as_posix() for p in root.rglob('*.html')
                      if 'en' not in p.relative_to(root).parts
                      and REPORT_PAGE_MARKER in p.read_text(encoding='utf-8')]
            write_english_report(root, source_routes=routes)
            write_language_contract(root, include_english=True)
            if language == 'en':
                select_report_language(root, 'en')
        audit['files'] = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in root.rglob('*') if p.is_file() and p.name != 'saved-matrix-audit.json'}
        entry['audit'] = write(root/'saved-matrix-audit.json', audit)
    overview = write(tmp_path/'methods.json', [{'id': 'method-1', 'label': 'Method 1',
        'execution': 'Fixture', 'configuration': 'Default', 'price': 'Unavailable',
        'billing': 'Synthetic test', 'sources': [{'url': 'https://example.com/', 'label': 'Source'}]}])
    path = tmp_path/'extension.json'
    write(path, {'published_base': entries[0], 'additional_report': entries[1],
                 'method_overview': overview, 'comparison_note': 'Different scoring editions.'})
    output = tmp_path/'extension'
    build_published_extension(path, output)
    return output, path


def test_extension_cli_rejects_ignored_options(tmp_path, monkeypatch):
    from harness.web_fetch.report_package import main
    archive = tmp_path/'requested.zip'
    args = ['package', str(tmp_path/'output'), str(archive), '--reuse-published', str(tmp_path/'baseline'),
            '--refresh-privacy']
    monkeypatch.setattr('sys.argv', args)
    with pytest.raises(SystemExit):
        main()
    assert not archive.exists() and not archive.with_suffix('.content').exists()


@pytest.mark.parametrize('destination', ['source', 'symlink', 'directory'])
def test_extension_cli_rejects_unsafe_outputs_without_changing_inputs(tmp_path, monkeypatch, destination):
    from harness.web_fetch.report_package import main
    from harness.safety import evidence_tree_identity
    output, baseline, _, _ = _published_extension(tmp_path)
    archive = tmp_path/'requested.zip'
    retained = tmp_path/'retained.txt'
    retained.write_bytes(b'retained original')
    if destination in {'source', 'baseline'}:
        archive = (output if destination == 'source' else baseline)/'requested.zip'
    elif destination == 'symlink':
        archive.symlink_to(retained)
    else:
        archive.mkdir()
    before = [evidence_tree_identity(p) for p in (output, baseline)]
    monkeypatch.setattr('sys.argv', ['package', str(output), str(archive), '--reuse-published', str(baseline)])
    with pytest.raises(ValueError):
        main()
    assert [evidence_tree_identity(p) for p in (output, baseline)] == before
    assert retained.read_bytes() == b'retained original'
    assert not archive.with_suffix('.content').exists()


def test_extension_cli_keeps_previous_archive_on_validation_failure(tmp_path, monkeypatch):
    from harness.web_fetch import report_package
    output, baseline, _, _ = _published_extension(tmp_path)
    archive = tmp_path/'requested.zip'
    archive.write_bytes(b'previous release')
    def reject(*args, **kwargs):
        raise ValueError('injected archive rejection')
    monkeypatch.setattr(report_package, 'check_extension_archive', reject)
    monkeypatch.setattr('sys.argv', ['package', str(output), str(archive), '--reuse-published', str(baseline)])
    with pytest.raises(ValueError, match='injected archive rejection'):
        report_package.main()
    assert archive.read_bytes() == b'previous release'
    assert not archive.with_suffix('.content').exists()


def test_ordinary_packager_requires_extension_mode(tmp_path):
    from harness.web_fetch.report_package import build as package
    output, _, _, _ = _published_extension(tmp_path)
    with pytest.raises(ValueError, match='--reuse-published'):
        package(output, tmp_path/'ordinary.zip')


@pytest.mark.parametrize('unranked', ['extra', 'both'])
def test_extension_audit_keeps_method_links_in_unranked_tables(tmp_path, unranked):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import _extended_home
    output, _, _, _ = _published_extension(tmp_path)
    pages = []
    for name in ('base', 'extra'):
        page = BeautifulSoup((tmp_path/name/'index.html').read_text(encoding='utf-8'), 'html.parser')
        if unranked in {name, 'both'}:
            for table in page.select('table[id^="ranking-"]'):
                table['data-row-index'] = 'false'
                table.thead.tr.find('th').decompose()
                for row in table.tbody.find_all('tr'):
                    row.find('td').decompose()
        pages.append(str(page))
    result = BeautifulSoup(_extended_home(*pages,
        json.loads((output/'matrix.json').read_bytes()),
        json.loads((output/'additional/matrix.json').read_bytes()),
        json.loads((output/'extension-methods.json').read_bytes()), 'Different scoring editions.'), 'html.parser')
    rows = result.select('#ranking-overall tbody tr')
    assert [r.a['href'] for r in rows] == ['providers/base.html', 'additional/providers/extra.html']
    assert [c.get_text() for c in rows[1].find_all('td')][4:6] == ['44', '33']


def test_extension_audit_aligns_optional_price_column(tmp_path):
    import re

    from bs4 import BeautifulSoup
    from harness.web_fetch.report import table as render_table
    from harness.web_fetch.report_saved_composition import _extended_home
    output, _, _, _ = _published_extension(tmp_path, reviewed=[True, False])
    base = BeautifulSoup((tmp_path/'base/index.html').read_text(encoding='utf-8'), 'html.parser')
    extra = BeautifulSoup((tmp_path/'extra/index.html').read_text(encoding='utf-8'), 'html.parser')
    table = extra.select_one('#ranking-overall')
    rendered = BeautifulSoup(render_table(['方法', '参考价格'], [('', '<td>方法</td><td>$1</td>')],
        'price-fixture', sortable=True, include_index=False), 'html.parser')
    heading = rendered.select('thead th')[-1]
    table.thead.tr.append(heading)
    for row in table.tbody.find_all('tr', recursive=False):
        cell = extra.new_tag('td', attrs={'data-sort': '-1'})
        cell.string = '$0.39–$0.51/千次'
        row.append(cell)
    result = BeautifulSoup(_extended_home(str(base), str(extra),
        json.loads((output/'matrix.json').read_bytes()),
        json.loads((output/'additional/matrix.json').read_bytes()),
        json.loads((output/'extension-methods.json').read_bytes()),
        'Different scoring editions.'), 'html.parser')
    rows = result.select('#ranking-overall tbody tr')
    headers = [re.sub(r'\s*[↕↑↓]\s*$', '', cell.get_text(' ', strip=True))
               for cell in result.select('#ranking-overall thead th')]
    assert headers[-2:] == ['参考价格', '审查结果']
    assert [[cell.get_text(strip=True) for cell in row.find_all('td')[-2:]] for row in rows] == [
        ['未记录', 'Reviewed'], ['$0.39–$0.51/千次', '未记录'],
    ]


def test_extension_audit_shows_escaped_comparison_note(tmp_path):
    from harness.web_fetch.report_saved_composition import refresh_published_extension
    from bs4 import BeautifulSoup
    output, _, _, _ = _published_extension(tmp_path)
    path = tmp_path/'extension.json'
    spec = json.loads(path.read_bytes())
    spec['comparison_note'] = 'Different editions <not a tag> & retained scores.'
    write(path, spec)
    refresh_published_extension(output, spec_path=path)
    page = BeautifulSoup((output/'index.html').read_text(encoding='utf-8'), 'html.parser')
    assert spec['comparison_note'] in page.get_text()
    assert page.find('not') is None


# Row-number columns are renumbered once per appended row; rank values and unindexed data cells are kept.
@pytest.mark.parametrize('table,expected', [
    ('<table><thead><tr><th>序号</th><th>方法</th><th>外层超时</th></tr></thead><tbody><tr><td>1</td>'
     '<td><a href="../providers/{p}.html">{p}</a></td><td>90</td></tr></tbody></table>',
     [['1', 'base', '90'], ['2', 'extra', '90']]),
    ('<table><thead><tr><th>Rank</th><th>Method</th></tr></thead><tbody><tr><td>1</td><td>{p}</td></tr></tbody></table>',
     [['1', 'base'], ['1', 'extra']]),
    ('<table data-row-index="false"><thead><tr><th>Method</th><th>Value</th></tr></thead><tbody><tr>'
     '<td><a href="../providers/{p}.html">{p}</a></td><td>Kept</td></tr></tbody></table>',
     [['base', 'Kept'], ['extra', 'Kept']]),
])
def test_extension_methodology_table_rows(table, expected):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import _extension_page
    def page(provider):
        return '<html><body><main>' + table.replace('{p}', provider) + '</main></body></html>'
    base, added = ({'providers': [{'id': p}], 'rows': []} for p in ('base', 'extra'))
    result = BeautifulSoup(_extension_page(page('base'), page('extra'), 'methodology/index.html',
        base, added, [], ''), 'html.parser')
    rows = result.select('tbody tr')
    assert [[c.get_text() for c in r.find_all('td')] for r in rows] == expected
    links = [a['href'] for a in result.select('tbody a')]
    assert links in ([], ['../providers/base.html', '../additional/providers/extra.html'])


@pytest.mark.parametrize('failure', ['render', 'link'])
def test_extension_refresh_rejection_preserves_prior_tree(tmp_path, monkeypatch, failure):
    from harness.web_fetch import report_saved_composition as composition
    from harness.safety import evidence_tree_identity
    output, _, _, _ = _published_extension(tmp_path)
    before = evidence_tree_identity(output)
    path = tmp_path/'extension.json'
    spec = json.loads(path.read_bytes())
    if failure == 'render':
        spec['presentation'] = 'ranked'
        monkeypatch.setattr(composition, '_shared_presentations', lambda _, **kwargs: {})
        monkeypatch.setattr(composition, '_unified_home', lambda *args: None)
        def reject(*args, **kwargs):
            raise ValueError('injected render rejection')
        monkeypatch.setattr(composition, '_extension_views', reject)
        spec['comparison_note'] = 'Changed note for new home'
    else:
        methods = json.loads((tmp_path/'methods.json').read_bytes())
        methods[0]['sources'][0]['url'] = 'missing.html'
        spec['method_overview'] = write(tmp_path/'methods.json', methods)
    write(path, spec)
    with pytest.raises(ValueError, match='injected render rejection|broken page link'):
        composition.refresh_published_extension(output, spec_path=path)
    assert evidence_tree_identity(output) == before
    monkeypatch.undo()
    assert composition.check_published_extension(output)['valid']


def test_extension_shared_guide_excludes_undecidable_from_denominator(tmp_path):
    import shutil
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import _shared_presentations
    _, entries = reports(tmp_path, undecidable=True)
    output = tmp_path/'presentation'
    shutil.copytree(entries[0]['root'], output)
    shutil.copytree(entries[1]['root'], output/'additional')
    result = _shared_presentations(output)
    guide = BeautifulSoup(result['guide'], 'html.parser').get_text(' ', strip=True)
    assert '1/2' not in guide
    assert ('1 measurable' in guide or '1 条可判定' in guide)
    assert 'unavailable' in guide or '无法判定' in guide


def test_extension_real_unmeasured_report_preserves_methods_and_metrics(tmp_path):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import refresh_published_extension, check_published_extension
    output, spec_path = _real_extension(tmp_path, undecidable=True)
    spec = json.loads(spec_path.read_bytes())
    spec['presentation'] = 'ranked'
    write(spec_path, spec)
    refresh_published_extension(output, spec_path=spec_path)
    page = BeautifulSoup((output/'index.html').read_text(encoding='utf-8'), 'html.parser')
    rows = page.select('#ranking-overall tbody tr')
    assert {r.a['href'] for r in rows} == {'providers/method-0.html', 'additional/providers/method-1.html'}
    assert '排名' not in page.select_one('#ranking-overall thead').get_text()
    assert check_published_extension(output)['valid']
    for index, header in enumerate(page.select('#ranking-overall thead th')):
        button = header.find('button', class_='sort-button')
        if button:
            assert button['onclick'] == f"sortTable('ranking-overall',{index})"


def test_extension_refresh_restores_prior_tree_on_install_failure(tmp_path, monkeypatch):
    from harness.web_fetch import report_saved_composition as composition
    from harness.safety import evidence_tree_identity
    output, _, _, _ = _published_extension(tmp_path)
    before = evidence_tree_identity(output)
    path = tmp_path/'extension.json'
    spec = json.loads(path.read_bytes())
    spec['comparison_note'] = 'New explanation, same frozen inputs.'
    write(path, spec)
    original = Path.rename
    def fail_install(source, target):
        if source.name == 'report' and target == output:
            raise OSError('injected install failure')
        return original(source, target)
    monkeypatch.setattr(Path, 'rename', fail_install)
    with pytest.raises(OSError, match='injected install failure'):
        composition.refresh_published_extension(output, spec_path=path)
    assert evidence_tree_identity(output) == before
    assert composition.check_published_extension(output)['valid']


def test_extension_public_command_builds_verified_archive(tmp_path, monkeypatch):
    from harness.web_fetch import report_package
    output, baseline, _, _ = _published_extension(tmp_path)
    archive = tmp_path/'requested.zip'
    monkeypatch.setattr('sys.argv', ['package', str(output), str(archive), '--reuse-published', str(baseline)])
    report_package.main()
    assert report_package.check_extension_archive(archive, output, baseline=baseline)['valid']
    assert not archive.with_suffix('.content').exists()


@pytest.mark.parametrize('change', [None, 'altered'])
def test_extension_replaces_self_hosted_pack_using_exact_saved_bytes(tmp_path, change):
    import zipfile
    from harness.web_fetch import report_package
    output, baseline, _, _ = _published_extension(tmp_path)
    manifest = report_package._wire_manifest(baseline)
    name = manifest['packs'][0]
    pack = baseline/name
    original = pack.read_bytes()
    manifest['external_packs'][name].update(site_slug='the-report', bytes=len(original))
    report_package._save_wire_manifest(baseline, manifest)
    archive = tmp_path/'replacement.zip'
    if change:
        if change == 'missing':
            pack.unlink()
        else:
            pack.write_bytes(bytes([original[0] ^ 1])+original[1:])
        with pytest.raises(ValueError, match='requires its original pack bytes'):
            report_package.build(output, archive, reuse_published=baseline, replace_site='the-report')
        assert not archive.exists()
        return
    report_package.build(output, archive, reuse_published=baseline, replace_site='the-report')
    with zipfile.ZipFile(archive) as bundle:
        assert bundle.read(name) == original
    assert report_package.check_extension_archive(archive, output, baseline=baseline, replace_site='the-report')['valid']
    assert report_package._wire_manifest(baseline) == manifest


@pytest.mark.parametrize('replace_site', [None, 'the-report'])
def test_extension_partitions_local_packs_and_keeps_other_sites(tmp_path, monkeypatch, replace_site):
    import gzip
    import zipfile
    from harness.web_fetch import report_package
    output, baseline, _, _ = _published_extension(tmp_path)
    old = report_package._wire_manifest(baseline)
    name = old['packs'][0]
    old['external_packs'][name].update(site_slug='the-report', bytes=(baseline/name).stat().st_size)
    report_package._save_wire_manifest(baseline, old)
    partition = report_package.partition_content
    def force_detach(content, parts):
        packs = set(report_package._wire_manifest(content)['packs'])
        resources = sum(p.is_file() and p.relative_to(content).as_posix() not in packs
                        for p in content.rglob('*'))
        return partition(content, parts, max_files=resources)
    monkeypatch.setattr(report_package, 'partition_content', force_detach)
    archive = tmp_path/'partitioned.zip'
    plan = tmp_path/'parts'/'parts.json'
    report_package.build(output, archive, reuse_published=baseline, replace_site=replace_site,
                         parts_directory=plan.parent)
    attachments = report_package.part_archives(plan)
    assert attachments
    with pytest.raises(ValueError, match='has no published URL'):
        report_package.check_extension_archive(archive, output, baseline=baseline, replace_site=replace_site,
                                               external_archives=attachments)
    bindings = {label: {'base_url': 'https://reports.example', 'site_slug': label, 'version_id': 'ver_data'}
                for label in attachments}
    report_package.bind_data_parts(archive, plan, bindings)
    with zipfile.ZipFile(archive) as bundle:
        manifest = json.loads(gzip.decompress(bundle.read('manifest.json.gz')))
        assert name not in bundle.namelist()
    if replace_site:
        assert manifest['external_packs'][name]['site_slug'] in bindings
    else:
        assert manifest['external_packs'][name] == old['external_packs'][name]
    assert report_package.check_extension_archive(archive, output, baseline=baseline, replace_site=replace_site,
                                                  external_archives=attachments)['valid']
    with pytest.raises(ValueError, match='lacks its data attachment'):
        report_package.check_extension_archive(archive, output, baseline=baseline, replace_site=replace_site)


@pytest.mark.parametrize('external,declared', [(False, True), (True, False)])
def test_reuploaded_pack_rejects_unreferenced_private_bytes(tmp_path, external, declared):
    import gzip
    from harness.web_fetch import report_package
    output, baseline, _, _ = _published_extension(tmp_path, external=external)
    manifest = report_package._wire_manifest(baseline)
    name = manifest['packs'][-1]
    pack = baseline/name
    obsolete = b'Authorization: Bearer obsolete-private-example'
    packed = gzip.compress(gzip.decompress(pack.read_bytes()) + obsolete, mtime=0)
    pack.write_bytes(packed)
    if declared:
        catalog = baseline/'catalog.bin.gz'
        binary = gzip.decompress(catalog.read_bytes())
        offset = manifest['block_count']*2
        catalog.write_bytes(gzip.compress(binary[:offset]+len(obsolete).to_bytes(2,'little')+binary[offset:], mtime=0))
        manifest['block_count'] += 1
    if external:
        manifest['external_packs'][name].update(site_slug='the-report', bytes=len(packed),
                                               sha256=hashlib.sha256(packed).hexdigest())
    report_package._save_wire_manifest(baseline, manifest)
    archive = tmp_path/'replacement.zip'
    with pytest.raises(ValueError, match='Re-uploaded pack (contains unreferenced blocks|has undeclared bytes)'):
        report_package.build(output, archive, reuse_published=baseline, replace_site='the-report')
    assert not archive.exists()
    report_package.build(output, archive, reuse_published=baseline, replace_site='the-report', retire_packs=[name])
    assert report_package.check_extension_archive(archive, output, baseline=baseline, replace_site='the-report',
                                                  retire_packs=[name])['valid']


@pytest.mark.parametrize('still_referenced', [False, True])
def test_partition_allows_only_unreferenced_sparse_baseline_slots(tmp_path, still_referenced):
    import gzip
    from harness.web_fetch import report_package
    _, content, _, _ = _published_extension(tmp_path, external=False)
    manifest = report_package._wire_manifest(content)
    (content/manifest['packs'][0]).unlink()
    if not still_referenced:
        manifest['files'].clear()
        report_package._save_wire_manifest(content, manifest)
        catalog = content/'catalog.bin.gz'
        sizes = gzip.decompress(catalog.read_bytes())[:manifest['block_count']*2]
        catalog.write_bytes(gzip.compress(sizes, mtime=0))
    if still_referenced:
        with pytest.raises(ValueError, match='Referenced pack is absent'):
            report_package.partition_content(content, tmp_path/'parts')
    else:
        assert not report_package.partition_content(content, tmp_path/'parts')['parts']


def test_retired_baseline_pack_is_absent_and_its_files_are_rebuilt(tmp_path):
    import zipfile
    from harness.reporting.packs import read_packed_file
    from harness.web_fetch import report_package
    output, baseline, _, _ = _published_extension(tmp_path)
    retired = report_package._wire_manifest(baseline)['packs'][0]
    archive = tmp_path/'retired.zip'
    report_package.build(output, archive, reuse_published=baseline, retire_packs=[retired])
    with zipfile.ZipFile(archive) as bundle:
        assert retired not in bundle.namelist()
        assert read_packed_file(bundle, 'answer.txt') == (output/'answer.txt').read_bytes()
    assert report_package.check_extension_archive(archive, output, baseline=baseline, retire_packs=[retired])['valid']
    with pytest.raises(ValueError):
        report_package.check_extension_archive(archive, output, baseline=baseline)


@pytest.mark.parametrize('tampered', [False, True])
def test_mixed_reuse_verifies_the_local_slice(tmp_path, monkeypatch, tampered):
    import gzip
    import shutil
    from types import SimpleNamespace
    from harness.reporting import packs
    from harness.web_fetch import report_package
    source, baseline, _, _ = _published_extension(tmp_path)
    shutil.rmtree(baseline/'data')
    answer = (tmp_path/'base/answer.txt').read_bytes()
    cut = len(answer)//2
    def two_blocks(raw, **_):
        return [SimpleNamespace(data=chunk, length=len(chunk)) for chunk in (raw[:cut], raw[cut:]) if chunk]
    monkeypatch.setattr(packs, 'fastcdc', two_blocks)
    entry = ('answer.txt', {'size':len(answer), 'sha256':hashlib.sha256(answer).hexdigest(),
                            'mime':'text/plain'}, answer)
    manifest = packs.write_compact_packs([entry], baseline, pack_limit=1)
    local, external = manifest['packs']
    manifest['external_packs'] = {external:{'url':'https://example.com/pinned/'+external}}
    report_package._save_wire_manifest(baseline, manifest)
    if tampered:
        payload = gzip.decompress((baseline/local).read_bytes())
        (baseline/local).write_bytes(gzip.compress(bytes([payload[0]^1])+payload[1:], mtime=0))
    archive = tmp_path/'mixed.zip'
    if tampered:
        with pytest.raises(ValueError, match='Local block differs from the frozen source: answer.txt'):
            report_package.build(source, archive, reuse_published=baseline)
        assert not archive.exists()
    else:
        report_package.build(source, archive, reuse_published=baseline)
        assert report_package.check_extension_archive(archive, source, baseline=baseline)['valid']


@pytest.mark.parametrize('renamed,identical', [(True, False), (False, True), (True, True)])
def test_extension_join_preserves_repeated_url_name_cases(tmp_path, renamed, identical):
    import shutil
    from harness.web_fetch.report_saved_composition import _joined_presentation
    roots = []
    for index in range(2):
        folder = tmp_path/str(index)
        spec, source, record, _ = fixture(folder)
        case = json.loads((source/'dataset.json').read_bytes())['cases'][0]
        provider = 'method-'+str(index)
        spec['providers'] = [{'id': provider, 'label': provider}]
        record.update(provider=provider, attempt_id='original-'+str(index))
        second = json.loads(json.dumps(record))
        second.update(case_id='second', attempt_id='second-'+str(index), elapsed_ms=900+index)
        cases = [case, {**case, 'id': 'second', 'category': case['category'] if identical else 'repeat'}]
        if index and renamed:
            cases = [{**c, 'id': 'new-'+c['id']} for c in cases]
            record['case_id'], second['case_id'] = [c['id'] for c in cases]
        # Reverse both the case and result order in the added report. Mapping
        # must follow task identities/contracts, never file order or outcomes.
        if index:
            cases.reverse()
        spec['suites'][0]['dataset'] = write(source/'dataset.json', {'cases': cases})
        spec['sources'][0]['case_ids'] = [c['id'] for c in cases]
        records = [record, second] if not index else [second, record]
        (source/'results.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in records), encoding='utf-8')
        spec['sources'][0]['results']['sha256'] = hashlib.sha256((source/'results.jsonl').read_bytes()).hexdigest()
        roots.append(build(folder, spec).parent)
    output = tmp_path/'presentation'
    shutil.copytree(roots[0], output)
    shutil.copytree(roots[1], output/'additional')
    if identical and renamed:
        with pytest.raises(ValueError, match='ambiguous or unmatched task identities'):
            _joined_presentation(output, ctx=RenderContext())
        return
    cases, records, _, _, _ = _joined_presentation(output, ctx=RenderContext())
    assert len(cases) == 2 and len(records) == 4
    per_method = {p: {r['case_id']: r['elapsed_ms'] for r in records if r['provider'] == p}
                  for p in ('method-0', 'method-1')}
    assert set(per_method['method-0']) == set(per_method['method-1'])
    assert sorted(per_method['method-1'].values()) == [12, 901]
    if not identical or not renamed:
        assert per_method['method-1']['first--second'] == 901
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import _shared_presentations
    analysis = BeautifulSoup(_shared_presentations(output)['analysis'], 'html.parser')
    assert len(analysis.select('#compare-rows tr')) == 2
    assert len(analysis.select('#filtered-table tbody tr')) == 4
    if renamed:
        searches = [r['data-search'] for r in analysis.select('#filtered-table tr[data-provider="method-1"]')]
        assert any('first--second' in text and 'first--new-second' in text for text in searches)


@pytest.mark.parametrize('unmeasured_panel', [False, True])
def test_extension_adoption_keeps_added_interface_examples(unmeasured_panel):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import _extension_page
    def page(provider):
        return f'''<html><body><main><section id="method-guide-interfaces"><div class="wrap">
        <h2>Interfaces</h2><details class="interface-panel" id="interface-{provider}">
        <summary>{provider}</summary><dl><dt>Request</dt><dd>Native request</dd></dl>
        <pre data-file="adoption/interfaces/{provider}.json"></pre>
        <a href="interfaces/{provider}.json">Example JSON</a>
        <a href="../attempts/{provider}.html">Saved call</a></details></div></section></main></body></html>'''
    model = {'providers': [{'id': 'base'}], 'rows': []}
    added = {'providers': [{'id': 'extra'}], 'rows': []}
    base = page('base')
    if unmeasured_panel:
        base = base.replace('</div>', '<details class="interface-panel" id="interface-extra"><summary>Not measured</summary></details></div>')
    result = BeautifulSoup(_extension_page(base, page('extra'), 'adoption/index.html',
        model, added, [], ''), 'html.parser')
    panels = result.select('#method-guide-interfaces details.interface-panel')
    assert [p['id'] for p in panels] == ['interface-base', 'interface-extra']
    assert panels[1].pre['data-file'] == 'additional/adoption/interfaces/extra.json'
    assert [a['href'] for a in panels[1].select('a')] == [
        '../additional/adoption/interfaces/extra.json', '../additional/attempts/extra.html']


@pytest.mark.parametrize('added_review', ['unresolved', 'outside_scope'])
def test_extension_keeps_source_review_coverage_and_successful_latency(tmp_path, added_review):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import refresh_published_extension
    from harness.record_io import load_jsonl
    output, path = _real_extension(tmp_path)
    # Bind synthetic historical review states beside each source. Frozen input
    # audits may retain unresolved judgments; composing them cannot upgrade it.
    proof = json.loads((output/'saved-extension.json').read_bytes())
    originals = {}
    for prefix, state in [('', 'pass'), ('additional/', added_review)]:
        if state == 'absent':
            continue
        root = output/prefix
        records = load_jsonl(root/'results.jsonl')
        attempt_id = 'other-source-attempt' if state == 'outside_scope' else records[0]['attempt_id']
        attempts = [] if state == 'unreviewed' else [{'attempt_id': attempt_id,
            'final_verdict': None if state == 'unresolved' else 'pass'}]
        review = root/'result-review.json'
        write(review, {'attempts': attempts})
        originals[prefix] = review.read_bytes()
        source_audit = json.loads((root/'saved-matrix-audit.json').read_bytes())
        source_audit['files']['result-review.json'] = hashlib.sha256(review.read_bytes()).hexdigest()
        binding = write(root/'saved-matrix-audit.json', source_audit)
        proof['files'][prefix+'saved-matrix-audit.json'] = binding['sha256']
        proof['files'][prefix+'result-review.json'] = source_audit['files']['result-review.json']
        proof['additional_audit_sha256' if prefix else 'base_audit_sha256'] = binding['sha256']
    write(output/'saved-extension.json', proof)
    spec = json.loads(path.read_bytes())
    spec['presentation'] = 'ranked'
    spec['published_base']['audit']['sha256'] = proof['base_audit_sha256']
    spec['additional_report']['audit']['sha256'] = proof['additional_audit_sha256']
    write(path, spec)
    refresh_published_extension(output, spec_path=path)
    page = BeautifulSoup((output/'index.html').read_text(encoding='utf-8'), 'html.parser')
    rows = {Path(r.a['href']).stem: r for r in page.select('#ranking-overall tbody tr')}
    assert not page.select('#ranking-overall a[href*="review/index.html"]')
    assert '审查结果' not in page.select_one('#ranking-overall thead').get_text()
    assert '未绑定逐条复核记录' not in page.get_text()
    assert page.select_one('#ranking-overall thead th:last-child').get_text() == '参考价格'
    assert len(page.select('#ranking-overall .method-unit-price')) == 2
    assert page.select_one('#successful-final-call-latency') is None
    assert rows['method-1'].a['href'] == 'additional/providers/method-1.html'
    for prefix, original in originals.items():
        assert (output/prefix/'result-review.json').read_bytes() == original


@pytest.mark.parametrize('price,expected,billing_mode,note', [
    ('$2 / 千次调用', '$2 / 千次', None, None),
    ('$0.39–$0.51 / 千次', '$0.39–0.51 / 千次', None, None),
    ('$0.002 / request', '$2 / 千次', None, None),
    ('$19 / month', '—', None, None),
    ('$0.10 / million tokens', '$0.10', None, '每百万 token'),
    ('$0.09 / hour', '$0.09 / 小时', 'duration', '按浏览器实际运行时间收费'),
    ('$0.10–$0.50 / $0.50–$2.50 / million tokens', '输入 $0.10–$0.50 · 输出 $0.50–$2.50', 'tokens', '每百万 token'),
    ('$0.05–$2.00 / 1,000 requests', '$0.05–2.00 / 千页', 'difficulty', '按页面处理档位收费'),
    ('No public quote', '未公布单价', 'unpublished', None),
])
def test_home_price_column_keeps_native_rates_and_explains_units(price, expected, billing_mode, note):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import _home_method_summary
    page = BeautifulSoup('<table id="method-overview"><tbody><tr>'
        '<td><a href="providers/example.html">Example</a><small class="method-execution">API</small></td>'
        '<td>Default</td><td>'+price+'</td></tr></tbody></table>'
        '<table id="ranking-overall"><thead><tr><th>Method</th></tr></thead>'
        '<tbody><tr><td><a href="providers/example.html">Example</a></td></tr></tbody></table>', 'html.parser')
    prices = {'example': {'price': price, 'billing_mode': billing_mode}} if billing_mode else None
    _home_method_summary(page, prices)
    assert page.select_one('.method-price-amount').get_text() == expected
    detail = page.select_one('.method-price-note')
    assert (detail.get_text() if detail else None) == note
    from harness.web_fetch.report_i18n import localize_html
    english = BeautifulSoup(localize_html(str(page), Path('index.html')), 'html.parser')
    assert english.select_one('.method-price-amount').get_text() == ('Price not published' if billing_mode == 'unpublished' else expected.replace('千次', '1,000 requests').replace('千页', '1,000 pages').replace('小时', 'hour').replace('输入', 'Input').replace('输出', 'Output'))
    if detail:
        assert english.select_one('.method-price-note').get_text() != note
    assert page.select_one('.method-route-badge').get_text() == 'API'


@pytest.mark.parametrize('defect', ['english', 'rank', 'highlight'])
def test_method_presentation_rejects_mixed_prose_and_ranked_diagnostics(defect):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import _check_method_presentation
    body = ('<table id="method-overview"><tr><td>Method</td><td><p>'
            'These saved results use the same original configuration and contain many words from an English explanation'
            '</p></td></tr></table>' if defect == 'english' else
            '<table id="overall-matched-latency-table" data-row-index="false"><tr><td' +
            (' data-rank="1"' if defect == 'rank' else '') + '>' +
            ('<strong>1 ms</strong>' if defect == 'highlight' else '1 ms') + '</td></tr></table>')
    page = BeautifulSoup(body, 'html.parser')
    with pytest.raises(ValueError):
        _check_method_presentation(page)
    if defect == 'english':
        paragraph = page.select_one('p')
        quoted = page.new_tag('code')
        quoted.string = paragraph.get_text()
        paragraph.clear()
        paragraph.append(quoted)
        _check_method_presentation(page)


def test_price_notes_keep_translations_local_to_each_method():
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_i18n import TEXT, localize_html
    from harness.web_fetch.report_saved_composition import _home_method_summary
    before = dict(TEXT)
    page = BeautifulSoup('<p>参考价格</p><table id="method-overview"><tbody>' + ''.join(
        f'<tr><td><a href="providers/{key}.html">{key}</a>API</td><td>Default</td><td>$1 / request</td></tr>'
        for key in ('a', 'b')) + '</tbody></table><table id="ranking-overall"><thead><tr></tr></thead><tbody>' + ''.join(
        f'<tr><td><a href="providers/{key}.html">{key}</a></td></tr>' for key in ('a', 'b')) + '</tbody></table>', 'html.parser')
    _home_method_summary(page, {key: {'price': '$1 / request', 'note': {'zh': '参考价格', 'en': value}}
                               for key, value in [('a', 'Plan A'), ('b', 'Plan B')]})
    english = BeautifulSoup(localize_html(str(page), Path('index.html')), 'html.parser')
    assert [node.get_text() for node in english.select('.method-price-note')] == ['Plan A', 'Plan B']
    assert english.p.get_text() == 'Reference price'
    assert all(TEXT[key] == value for key, value in before.items())


def test_bound_billing_replaces_stale_method_overview_price_and_terms():
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import _home_method_summary
    page = BeautifulSoup('<table id="method-overview"><tbody><tr><td><a href="providers/example.html">Example</a>API</td>'
        '<td>Default</td><td><span class="method-price">$0.25</span><p class="method-price-scope">Old scope</p>'
        '<details class="method-billing"><p>Old billing</p><a href="https://example.com">Source</a></details></td>'
        '</tr></tbody></table><table id="ranking-overall"><thead><tr></tr></thead>'
        '<tbody><tr><td><a href="providers/example.html">Example</a></td></tr></tbody></table>', 'html.parser')
    _home_method_summary(page, {'example': {'price': '$0.05–$2.00 / 1,000 requests', 'billing_mode': 'difficulty',
        'billing': {'en': 'Archive hit and live processing rates', 'zh': '存档与实时处理价格'}}})
    cell = page.select_one('#method-overview td:last-child')
    assert cell.select_one('.method-price').get_text() == page.select_one('.method-price-amount').get_text()
    assert 'Old billing' not in cell.get_text()
    assert cell.p.get_text() == '存档与实时处理价格'
    assert cell.a['href'] == 'https://example.com'


_PRICE_QUOTES = [
    ({'price': '$0.002 / request', 'note': {'en': 'Standard plan', 'zh': '标准套餐'}}, '$2 / 千次'),
    ({'price': '$0.09 / hour', 'billing_mode': 'duration'}, '$0.09 / 小时'),
    ({'price': '$0.10 / $0.50 / million tokens', 'billing_mode': 'tokens'}, '输入 $0.10 · 输出 $0.50'),
]


def test_extension_price_refresh_uses_bound_quotes_and_retains_results(tmp_path):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import refresh_published_extension
    output, path = _real_extension(tmp_path)
    spec = json.loads(path.read_bytes())
    spec['presentation'] = 'ranked'
    prices = tmp_path/'prices.json'
    records = (output/'additional/results.jsonl').read_bytes()
    # One extension refreshed with each billing form; each refresh rebinds the quote.
    for quote, expected in _PRICE_QUOTES:
        spec['method_prices'] = write(prices, {'method-1': {**quote,
            'sources': [{'url': 'https://example.com/pricing', 'label': 'Official pricing'}],
            'checked_at': '2026-11-20'}})
        write(path, spec)
        refresh_published_extension(output, spec_path=path)
        page = BeautifulSoup((output/'index.html').read_bytes(), 'html.parser')
        row = next(row for row in page.select('#ranking-overall tbody tr') if 'method-1' in row.a['href'])
        assert row.select_one('.method-price-amount').get_text() == expected
        if 'note' in quote:
            assert row.select_one('.method-price-note').get_text() == quote['note']['zh']
        assert json.loads((output/'extension-prices.json').read_bytes())['method-1']['checked_at'] == '2026-11-20'
        assert (output/'additional/results.jsonl').read_bytes() == records
    _assert_passing_latency_once(output)
    before = (output/'index.html').read_bytes()
    prices.write_text('{}', encoding='utf-8')
    with pytest.raises(ValueError, match='Method price binding changed'):
        refresh_published_extension(output, spec_path=path)
    assert (output/'index.html').read_bytes() == before
    spec['method_prices'] = write(prices, {})
    write(path, spec)
    refresh_published_extension(output, spec_path=path)
    cleared = BeautifulSoup((output/'index.html').read_bytes(), 'html.parser')
    row = next(row for row in cleared.select('#ranking-overall tbody tr') if 'method-1' in row.a['href'])
    assert row.select_one('.method-unit-price').get_text() == '—'
    assert json.loads((output/'extension-prices.json').read_bytes()) == {}
    assert (output/'additional/results.jsonl').read_bytes() == records


def _assert_passing_latency_once(output):
    from bs4 import BeautifulSoup
    page = BeautifulSoup((output/'index.html').read_text(encoding='utf-8'), 'html.parser')
    assert page.select_one('#successful-final-call-latency') is None
    ranking = page.select_one('#ranking-overall')
    assert ranking.select_one('td[data-rank]')
    assert '--rank-column' in page.head.select_one('style[data-report-page-style]').get_text()
    assert len(ranking.select('[data-metric^="final_call_latency"]')) == 6
    assert '通过项耗时' in ranking.thead.get_text()
    assert page.select_one('a[href="analysis/index.html#all-final-call-timing"]')
    rows = ranking.select('tbody tr')
    assert {r.a['href'] for r in rows} == {'providers/method-0.html', 'additional/providers/method-1.html'}
    analysis = BeautifulSoup((output/'analysis/index.html').read_text(encoding='utf-8'), 'html.parser')
    rows = analysis.select('#all-final-call-latency tbody tr')
    assert {r.a['href'] for r in rows} == {'../providers/method-0.html', '../additional/providers/method-1.html'}
    assert not analysis.select('#all-final-call-latency .comparison-winner')


def test_extension_keeps_each_edition_task_rules_and_classification(tmp_path):
    from bs4 import BeautifulSoup
    from harness.web_fetch import report as renderer
    from harness.web_fetch.report_saved_composition import refresh_published_extension
    from harness.record_io import load_jsonl
    entries = []
    for index in range(2):
        folder = tmp_path/str(index)
        spec, source, record, _ = fixture(folder)
        provider = 'method-'+str(index)
        track = 'risk_control' if index else 'web'
        case = json.loads((source/'dataset.json').read_bytes())['cases'][0]
        case.update(track=track, min_content_chars=20 if index else 10)
        spec['suites'][0]['dataset'] = write(source/'dataset.json', {'cases': [case]})
        spec['report_families'] = [{'id': 'web', 'label': 'Source family', 'task_family': track}]
        spec['providers'] = [{'id': provider, 'label': provider}]
        # Both editions truthfully fail the same six-character saved answer;
        # their task rules and diagnosis categories nevertheless differ.
        record.update(provider=provider, attempt_id='source-call')
        record['metrics'].update(content_pass=False, length_pass=False, content_chars=6)
        raw = (json.dumps(record)+'\n').encode()
        (source/'results.jsonl').write_bytes(raw)
        spec['sources'][0]['results']['sha256'] = hashlib.sha256(raw).hexdigest()
        root = build(folder, spec).parent
        entries.append({'root': str(root), 'audit': {'path': str(root/'saved-matrix-audit.json'),
            'sha256': hashlib.sha256((root/'saved-matrix-audit.json').read_bytes()).hexdigest()}})
    output, path = _real_extension(tmp_path, source_reports=entries)
    native_cases = json.loads((output/'additional/dataset.json').read_bytes())['cases']
    native_record = load_jsonl(output/'additional/results.jsonl')[0]
    expected_category = renderer.failure_category(native_record, native_cases[0], ctx=RenderContext())
    base_case = json.loads((output/'dataset.json').read_bytes())['cases'][0]
    assert expected_category != renderer.failure_category(native_record, base_case, ctx=RenderContext())
    spec = json.loads(path.read_bytes())
    spec['presentation'] = 'ranked'
    write(path, spec)
    original = (output/'additional/dataset.json').read_bytes()
    refresh_published_extension(output, spec_path=path)
    page = BeautifulSoup((output/'analysis/index.html').read_text(encoding='utf-8'), 'html.parser')
    row = page.select_one('#filtered-table tr[data-provider="method-1"]')
    assert row['data-failure-category'] == expected_category
    task = page.select_one('#compare-rows tr')
    links = {a['href'] for a in task.select('a')}
    assert '../additional/datasets/first--same.html' in links
    assert '../datasets/first--same.html' in links
    # Native attempt IDs may overlap between independent reports. Each method
    # must still open its own retained result and requirement definition.
    base_result = page.select_one('#filtered-table tr[data-provider="method-0"] a[href*="attempts/"]')
    added_result = row.select_one('a[href*="attempts/"]')
    assert base_result['href'] == '../attempts/first--source-call.html'
    assert added_result['href'] == '../additional/attempts/first--source-call.html'
    guide = BeautifulSoup((output/'guide/index.html').read_text(encoding='utf-8'), 'html.parser')
    evidence_links = {a['href'] for a in guide.select('a[href*="attempts/"]')}
    assert {'../attempts/first--source-call.html', '../additional/attempts/first--source-call.html'} <= evidence_links
    assert (output/'additional/dataset.json').read_bytes() == original


@pytest.mark.parametrize('source_languages', [('en', 'en'), ('bilingual', 'zh')])
def test_bilingual_extension_build_refresh_and_mode_change(tmp_path, source_languages):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import build_published_extension, refresh_published_extension, check_published_extension
    output, path = _real_extension(tmp_path, source_languages=source_languages)
    spec = json.loads(path.read_bytes())
    base = Path(spec['published_base']['root'])
    original_english = (base/'en/index.html').read_bytes()
    def check_home(root):
        page = BeautifulSoup((root/'en/index.html').read_text(encoding='utf-8'), 'html.parser')
        assert len(page.select('#ranking-overall tbody tr')) == 2
        assert page.html['lang'] == 'en'
        assert not page.select('script[data-report-language-entry]')
        if source_languages[0] == 'en':
            assert 'report-language=zh' in page.select_one('a[hreflang="zh-CN"]')['href']
        return page
    page = check_home(output)
    assert (output/'extension-base-pages/en/index.html').read_bytes() == original_english
    target = '../additional/en/providers/method-1.html' if source_languages[1] != 'zh' else '../additional/providers/method-1.html'
    assert page.select_one('#ranking-overall a[href*="method-1"]')['href'] == target
    spec['presentation'] = 'ranked'
    write(path, spec)
    ranked = tmp_path/'ranked'
    build_published_extension(path, ranked)
    check_home(ranked)
    english = BeautifulSoup((ranked/'en/analysis/index.html').read_text(encoding='utf-8'), 'html.parser')
    assert len(english.select('#compare-a option')) == 2
    assert len(english.select('#filtered-table tbody tr')) == 2
    native_result = '../../additional/en/attempts/first--run-1.html' if source_languages[1] != 'zh' else '../../additional/attempts/first--run-1.html'
    assert english.select_one('#filtered-table tr[data-provider="method-1"] a[href*="attempts/"]')['href'] == native_result
    methods = json.loads((tmp_path/'methods.json').read_bytes())
    methods[0]['configuration'] = 'Refreshed configuration'
    spec['method_overview'] = write(tmp_path/'methods.json', methods)
    write(path, spec)
    refresh_published_extension(ranked, spec_path=path)
    assert 'Refreshed configuration' in check_home(ranked).get_text()
    assert check_published_extension(ranked)['valid']
    spec['presentation'] = 'audit'
    write(path, spec)
    refresh_published_extension(ranked, spec_path=path)
    check_home(ranked)
    assert (ranked/'analysis/index.html').read_bytes() == (base/'analysis/index.html').read_bytes()
    assert (ranked/'en/analysis/index.html').read_bytes() == (base/'en/analysis/index.html').read_bytes()
    assert check_published_extension(ranked)['valid']


@pytest.mark.parametrize('tamper', ['stale', 'omit'])
def test_bilingual_extension_rejects_rebound_base_only_english(tmp_path, tamper):
    from harness.web_fetch.report_saved_composition import check_published_extension
    output, path = _real_extension(tmp_path, source_languages=('bilingual', 'bilingual'))
    spec = json.loads(path.read_bytes())
    original = (Path(spec['published_base']['root'])/'en/index.html').read_bytes()
    (output/'en/index.html').write_bytes(original)
    proof = json.loads((output/'saved-extension.json').read_bytes())
    proof['files']['en/index.html'] = hashlib.sha256(original).hexdigest()
    if tamper == 'omit':
        proof['presentation_pages'].remove('en/index.html')
    write(output/'saved-extension.json', proof)
    with pytest.raises(ValueError, match='differs from its frozen sources|omitted comparison pages'):
        check_published_extension(output)


def test_frozen_combined_scope_banner_translates_without_regeneration():
    from pathlib import PurePosixPath
    from harness.web_fetch.report_i18n import localize_html, translate, MESSAGES, _SAVED_MATRIX_SOURCES
    counts = {'planned': 6, 'saved': 4, 'uncommitted': 1, 'not_called': 1, 'rejected': 0}
    raw = ' '.join(translate(MESSAGES, 'saved_matrix_'+key, 'zh', **counts)
                   for key in ('coverage_banner_counts', 'coverage_banner_note'))
    html = '<html lang="zh-CN"><body><span>'+raw+'</span></body></html>'
    english = localize_html(html, PurePosixPath('index.html'))
    assert _SAVED_MATRIX_SOURCES['coverage_banner_counts'].format(**counts) in english
    assert _SAVED_MATRIX_SOURCES['coverage_banner_note'] in english


def test_extension_preserves_each_source_review_scope(tmp_path):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report import write_review_page
    from harness.record_io import load_jsonl
    from harness.web_fetch.report_saved_composition import refresh_published_extension, check_published_extension
    _, entries = reports(tmp_path, families=True)
    originals = []
    for index, entry in enumerate(entries):
        root = Path(entry['root'])
        records = load_jsonl(root/'results.jsonl')
        write(root/'score-revision.json', {'steps': [{'rule_revision': True, 'task_verdict_changes': []}]*2,
                                          'changed_cases': []})
        audit = {'reviewed_attempts': 1-index, 'expected_attempts': 1, 'total_attempts': 1,
                 'unresolved': 0, 'review_protocol': {'scope': 'all', 'machine_judgments_withheld': not index},
                 'attempts': [{'attempt_id': records[0]['attempt_id'], 'final_verdict': 'pass'}] if not index else [],
                 'review_rounds': []}
        write(root/'result-review.json', audit)
        write_review_page(root, records, ctx=RenderContext())
        originals.append((root/'review/index.html').read_bytes())
    output, path = _real_extension(tmp_path, source_reports=entries, source_languages=('bilingual', 'bilingual'))
    spec = json.loads(path.read_bytes())
    spec['presentation'] = 'ranked'
    write(path, spec)
    refresh_published_extension(output, spec_path=path)
    for language in ('', 'en/'):
        page = BeautifulSoup((output/(language+'review/index.html')).read_text(encoding='utf-8'), 'html.parser')
        scopes = [s for s in page.select('section') if s.get('id', '').endswith('current-result-review')]
        assert len(scopes) == 2
        assert 'method-0' in scopes[0].h2.get_text() and 'method-1' in scopes[1].h2.get_text()
        assert '1/1' in scopes[0].get_text() and '0/1' in scopes[1].get_text()
        assert ('../../' if language else '../')+'result-review.json' in [a['href'] for a in scopes[0].select('a')]
        target = ('../../' if language else '../')+'additional/result-review.json'
        assert target in [a['href'] for a in scopes[1].select('a')]
        assert ('not an independent blind review' if language else '不是独立盲审') in scopes[1].get_text()
        ids = [s['id'] for s in page.select('[id]')]
        assert len(ids) == len(set(ids))
        tables = page.select('table[id$="score-revision-steps"]')
        assert len(tables) == 2
        for table in tables:
            assert len(table.select('tbody tr')) == 2
            assert all("sortTable('"+table['id']+"'," in button['onclick']
                       for button in table.select('thead button'))
        if language:
            assert all('Current status' in scope.h2.get_text() for scope in scopes)
    assert check_published_extension(output)['valid']
    assert (output/'extension-base-pages/review/index.html').read_bytes() == originals[0]
    assert (output/'additional/review/index.html').read_bytes() == originals[1]


def test_published_extension_accepts_fresh_base_without_method_overview(tmp_path):
    from bs4 import BeautifulSoup

    from harness.web_fetch.report_saved_composition import check_published_extension

    output, _, _, _ = _published_extension(
        tmp_path, external=False, base_method_overview=False)
    home = BeautifulSoup((output/'index.html').read_text(encoding="utf-8"), 'html.parser')
    assert home.select_one('#method-overview-section h2')
    assert len(home.select('#method-overview tbody tr')) == 1
    assert home.select_one('[data-added-method="extra"]')
    assert check_published_extension(output)['valid']


def test_ranked_extension_aggregates_both_native_usage_receipt_shapes(tmp_path):
    from bs4 import BeautifulSoup

    from harness.web_fetch.report_check import check_token_usage_presentation
    from harness.web_fetch.report_saved_composition import (
        check_published_extension,
        refresh_published_extension,
    )

    _, entries = reports(tmp_path, families=True, usage=True)
    output, path = _real_extension(tmp_path, source_reports=entries)
    spec = json.loads(path.read_bytes())
    spec['presentation'] = 'ranked'
    write(path, spec)
    refresh_published_extension(output, spec_path=path)
    assert check_published_extension(output)['valid']
    page = BeautifulSoup((output/'index.html').read_text(encoding="utf-8"), 'html.parser')
    rows = page.select('#token-usage tbody tr')
    assert [row['data-provider'] for row in rows] == ['method-0', 'method-1']
    assert [row.select('td')[2].get_text() for row in rows] == ['110', '220']
    assert rows[1].a['href'] == 'additional/providers/method-1.html'
    assert len(page.select('#token-usage .comparison-winner.good')) == 7
    records = [json.loads(line) for root in ('', 'additional/')
               for line in (output/root/'results.jsonl').read_text(encoding="utf-8").splitlines()]
    rows[1].decompose()
    with pytest.raises(ValueError, match='Token usage participant coverage'):
        check_token_usage_presentation(str(page), records)


def test_composition_applies_family_override_without_source_families(tmp_path):
    path, _ = reports(tmp_path, public=True)
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec['report_families'] = [{'id': 'web', 'label': 'Requested web content'}]
    write(path, spec)
    output = build_saved_matrix(path, tmp_path/'joined').parent
    assert check_saved_matrix(output, spec_path=path)['valid']
    model = json.loads((output/'matrix.json').read_text(encoding="utf-8"))
    assert model['report_families'] == spec['report_families']
    assert 'Requested web content' in (output/'index.html').read_text(encoding="utf-8")


def test_published_composition_retains_distinct_passing_and_all_call_latency(tmp_path):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import build_published_extension, check_published_extension
    _, entries = reports(tmp_path, families=True, mixed_latency=True)
    overview = write(tmp_path/'methods.json', [{'id':'method-1','label':'Method 1',
        'execution':'Fixture','configuration':'Default','price':'Unavailable',
        'billing':'Synthetic','sources':[{'url':'https://example.test/','label':'Fixture'}]}])
    path=tmp_path/'extension.json'
    write(path, {'published_base':entries[0], 'additional_report':entries[1],
        'method_overview':overview, 'comparison_note':'Saved results.', 'presentation':'ranked'})
    output=tmp_path/'extension'
    build_published_extension(path,output)
    assert check_published_extension(output)['valid']
    page=BeautifulSoup((output/'index.html').read_text(encoding="utf-8"),'html.parser')
    row=next(row for row in page.select('#ranking-overall tbody tr')
             if row.select_one('a')['href']=='additional/providers/method-1.html')
    assert [float(cell['data-sort']) for cell in row.select('td[data-metric-direction="min"]')] == [12, 12, 12]
    analysis=BeautifulSoup((output/'analysis/index.html').read_text(encoding="utf-8"),'html.parser')
    all_row=next(row for row in analysis.select('#all-final-call-latency tbody tr')
                 if row.select_one('a')['href']=='../additional/providers/method-1.html')
    assert [float(cell['data-sort']) for cell in all_row.select('td[data-sort]')][-3:] == [506, 506, 1000]


@pytest.mark.parametrize('columns', [2, 3])
def test_extension_preserves_existing_method_overview_columns(tmp_path, columns):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import build_published_extension
    _, spec_path = _real_extension(tmp_path)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    base = Path(spec['published_base']['root'])
    home = base/'index.html'
    headings = '<thead><tr><th>Method</th><th>Configuration</th>' + (
        '<th>Price</th>' if columns == 3 else '') + '</tr></thead>'
    home.write_text(home.read_text(encoding="utf-8").replace(
        '<table id="method-overview"><tbody>',
        '<table id="method-overview">' + headings + '<tbody>'), encoding="utf-8")
    audit = json.loads((base/'saved-matrix-audit.json').read_text(encoding="utf-8"))
    audit['files']['index.html'] = hashlib.sha256(home.read_bytes()).hexdigest()
    spec['published_base']['audit'] = write(base/'saved-matrix-audit.json', audit)
    write(spec_path, spec)
    output = tmp_path/'column-preserving-extension'
    build_published_extension(spec_path, output)
    page = BeautifulSoup((output/'index.html').read_text(encoding="utf-8"), 'html.parser')
    table = page.select_one('#method-overview')
    assert len(table.select('thead th')) == columns
    assert len(table.select('tbody tr')) == 1
    assert all(len(row.select('td')) == columns for row in table.select('tbody tr'))



@pytest.mark.parametrize('labels', [
    {'document':'Document body','web':'Static sites'},
    {'document':'Static websites','web':'Documents'},
])
def test_published_presentation_options_order_families_and_collapse_configuration(tmp_path, labels):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import build_published_extension, check_published_extension
    _, entries = reports(tmp_path, families=True, mixed_latency=True, two_families=True)
    _, path = _real_extension(tmp_path, source_reports=entries)
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec['presentation'] = 'ranked'
    spec['presentation_options'] = {'family_order':['document','web'],
        'family_labels':labels,
        'collapse_configuration':True, 'ranking_prices':False}
    base = Path(spec['published_base']['root'])
    home = base/'index.html'
    home.write_text(home.read_text(encoding="utf-8").replace('<section id="method-overview-section">',
        '<section id="method-overview-section"><h2>Configuration</h2>'), encoding="utf-8")
    audit = json.loads((base/'saved-matrix-audit.json').read_text(encoding="utf-8"))
    audit['files']['index.html'] = hashlib.sha256(home.read_bytes()).hexdigest()
    spec['published_base']['audit'] = write(base/'saved-matrix-audit.json', audit)
    write(path, spec)
    output = tmp_path/'reordered'
    build_published_extension(path, output)
    assert check_published_extension(output)['valid']
    page = BeautifulSoup((output/'index.html').read_text(encoding="utf-8"), 'html.parser')
    headers = [h.get_text(' ',strip=True).replace(' ↕','') for h in page.select('#ranking-overall thead th')]
    assert headers[4:6] == [labels['document'],labels['web']]
    assert headers[-1] != '参考价格'
    buttons = page.select('#home-rankings .tab-bar button')
    assert [button['data-tab'] for button in buttons] == ['document','web']
    assert [button.get_text(strip=True) for button in buttons] == [labels['document'],labels['web']]
    cards = page.select_one('#overview .grid').get_text(' ',strip=True)
    assert cards.index(labels['document']) < cards.index(labels['web'])
    details = page.select_one('#method-overview-section details.method-configuration')
    assert details is not None and not details.has_attr('open')
    assert details.select_one('summary') and details.select_one('#method-overview')
    page.select_one('#ranking-overall thead tr').insert(4, page.select('#ranking-overall thead th')[5].extract())
    (output/'index.html').write_text(str(page), encoding="utf-8")
    proof = json.loads((output/'saved-extension.json').read_text(encoding="utf-8"))
    proof['files']['index.html'] = hashlib.sha256((output/'index.html').read_bytes()).hexdigest()
    write(output/'saved-extension.json', proof)
    with pytest.raises(ValueError, match='comparison differs'):
        check_published_extension(output)


@pytest.mark.parametrize('options', [
    [], False, 0, '',
    {'family_order':['web','web']}, {'family_order':['missing']},
    {'family_labels':{'missing':'Unknown'}}, {'family_labels':{'web':''}},
    {'family_labels':[]},
    {'collapse_configuration':'yes'}, {'unknown':True},
])
def test_invalid_presentation_options_preserve_original_report(tmp_path, options):
    from harness.web_fetch.report_saved_composition import refresh_published_extension
    from harness.safety import evidence_tree_identity
    output, path = _real_extension(tmp_path)
    before = evidence_tree_identity(output)
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec.update(presentation='ranked', presentation_options=options)
    write(path, spec)
    with pytest.raises(ValueError, match='presentation|collapse'):
        refresh_published_extension(output, spec_path=path)
    assert evidence_tree_identity(output) == before


def test_composition_retains_source_review_pages_under_shared_navigation(tmp_path):
    from bs4 import BeautifulSoup
    spec_path, entries = reports(tmp_path)
    spec = json.loads(spec_path.read_bytes())
    spec['retain_source_reviews'] = True
    write(spec_path, spec)
    output = build_saved_matrix(spec_path, tmp_path/'combined').parent
    assert check_saved_matrix(output, spec_path=spec_path)['valid']
    page = BeautifulSoup((output/'review/index.html').read_text(encoding='utf-8'), 'html.parser')
    sections = page.select('[data-source-review]')
    assert len(sections) == 2
    for index, (section, entry) in enumerate(zip(sections, entries, strict=True)):
        original = BeautifulSoup((Path(entry['root'])/'review/index.html').read_text(encoding='utf-8'), 'html.parser')
        assert f'method-{index}' in section.h2.get_text()
        for paragraph in original.select('main p'):
            assert paragraph.get_text(' ', strip=True) in section.get_text(' ', strip=True)
    (output/'review/index.html').write_text('<html><main>Missing source review scopes</main></html>', encoding='utf-8')
    with pytest.raises(ValueError):
        check_saved_matrix(output)



def test_frozen_source_composition_accepts_published_audit_and_rejects_changed_bytes(tmp_path):
    spec_path, entries = reports(tmp_path)
    source = Path(entries[0]['root'])
    audit = source/'saved-matrix-audit.json'
    original = json.loads(audit.read_bytes())
    binding = write(audit, {'files': original['files']})
    spec = json.loads(spec_path.read_bytes())
    spec['saved_reports'][0]['audit'] = binding
    spec['frozen_sources'] = True
    write(spec_path, spec)
    output = build_saved_matrix(spec_path, tmp_path/'combined').parent
    assert check_saved_matrix(output, spec_path=spec_path)['valid']
    (source/'index.html').write_text('changed frozen source', encoding='utf-8')
    with pytest.raises(ValueError, match='Frozen report file changed'):
        build_saved_matrix(spec_path, tmp_path/'changed')



def test_frozen_revision_stays_source_history_without_inventing_private_attachments(tmp_path):
    spec_path, entries = reports(tmp_path)
    source = Path(entries[0]['root'])
    model = json.loads((source/'matrix.json').read_bytes())
    model['rows'][0]['score_revision'] = {'receipt_path': 'historical-revision.json'}
    matrix = write(source/'matrix.json', model)
    revision = write(source/'historical-revision.json', {'review_files': {'private': 'private-unpublished.json'}})
    audit = json.loads((source/'saved-matrix-audit.json').read_bytes())
    audit['files']['matrix.json'] = matrix['sha256']
    audit['files']['historical-revision.json'] = revision['sha256']
    audit_binding = write(source/'saved-matrix-audit.json', {'files': audit['files']})
    spec = json.loads(spec_path.read_bytes())
    spec['saved_reports'][0]['audit'] = audit_binding
    spec['frozen_sources'] = True
    write(spec_path, spec)
    output = build_saved_matrix(spec_path, tmp_path/'combined').parent
    assert check_saved_matrix(output, spec_path=spec_path)['valid']
    current = json.loads((output/'matrix.json').read_bytes())
    row = current['rows'][0]
    assert row['source_score_revision']['receipt_path'].endswith('/historical-revision.json')
    assert 'score_revision' not in row and current['scores_changed'] is True
    assert not (output/'private-unpublished.json').exists()



def test_frozen_comparison_keeps_each_saved_task_contract(tmp_path):
    spec_path, entries = reports(tmp_path, different_task=True)
    spec = json.loads(spec_path.read_bytes())
    spec.update(frozen_sources=True, retain_source_task_contracts=True)
    write(spec_path, spec)
    output = build_saved_matrix(spec_path, tmp_path/'combined').parent
    assert check_saved_matrix(output, spec_path=spec_path)['valid']
    records = [json.loads(line) for line in (output/'results.jsonl').read_text(encoding='utf-8').splitlines()]
    assert json.loads((output/records[1]['report_source_case_path']).read_bytes())['expected_any'] == ['different']
    assert json.loads((output/records[0]['report_source_case_path']).read_bytes())['expected_any'] != ['different']
    assert all('report_source_case' not in record for record in records)
    assert all(row['passed'] for row in json.loads((output/'matrix.json').read_bytes())['rows'])


def test_retained_review_preserves_sorting_and_query_links(tmp_path):
    from bs4 import BeautifulSoup
    from harness.web_fetch.report_saved_composition import render_source_reviews
    source = tmp_path/'evidence/source/review/index.html'
    source.parent.mkdir(parents=True)
    source.write_text("""<html><main><h1>Source review</h1>
        <table id="score-revision-steps"><thead><tr><th><button
        onclick="sortTable('score-revision-steps', 0)">Result</button></th></tr></thead>
        <tbody><tr><td>2</td></tr><tr><td>1</td></tr></tbody></table>
        <a href="../viewer/index.html?path=evidence.json#record">Evidence</a>
        <a href="?scope=fail#score-revision-steps">Selected scope</a>
        <a href="#score-revision-steps">Table</a></main></html>""", encoding='utf-8')
    target = tmp_path/'review/index.html'
    target.parent.mkdir()
    target.write_text('<html><main><h1>Combined review</h1></main></html>', encoding='utf-8')
    render_source_reviews(tmp_path, {'source_review_pages': [
        {'path': source.relative_to(tmp_path).as_posix(), 'providers': [{'id': 'local'}]}]})
    page = BeautifulSoup(target.read_text(encoding='utf-8'), 'html.parser')
    table = page.find('table')
    assert table.button['onclick'] == f"sortTable('{table['id']}', 0)"
    links = page.select('a[href]')
    assert links[0]['href'] == '../evidence/source/viewer/index.html?path=evidence.json#record'
    assert links[1]['href'] == '../evidence/source/review/index.html?scope=fail#score-revision-steps'
    assert links[2]['href'] == '#' + table['id']
    assert source.read_text(encoding='utf-8').count('source-review-') == 0

"""影格分段（docs/DESIGN.md §6、N20）。"""

import json

from Nukomfy.farm import chunks


def test_plan_splits_evenly_with_short_tail():
    got, reason = chunks.plan(True, 10, [('Sequence', 1001, 1025)], ['Range'])
    assert reason == ''
    assert [(c['offset'], c['count']) for c in got] == [(0, 10), (10, 10), (20, 5)]
    assert [c['index'] for c in got] == [0, 1, 2]


def test_plan_no_split_cases():
    seq = [('Sequence', 1, 50)]
    assert chunks.plan(False, 10, seq, ['Range']) == (None, '')
    assert chunks.plan(True, 0, seq, ['Range']) == (None, '')
    assert chunks.plan(True, 50, seq, ['Range']) == (None, '')  # 剛好一段
    assert chunks.plan(True, 10, seq, ['Range', 'Single'])[1]
    assert chunks.plan(True, 10, seq, ['Range'], batch_count=2)[1]
    assert chunks.plan(True, 10, [('Single', 5, 5)], ['Range'])[1]
    diff = [('Sequence', 1, 50), ('Sequence', 1, 40)]
    assert chunks.plan(True, 10, diff, ['Range'])[0] is None
    assert 'different' in chunks.plan(True, 10, diff, ['Range'])[1]


def test_plan_single_input_alongside_sequence():
    got, _ = chunks.plan(True, 10, [('Sequence', 1, 20), ('Single', 7, 7)], ['Range'])
    assert len(got) == 2


def test_apply_shifts_reads_and_writes():
    prompt = {
        '1': {'class_type': 'NukomfyRead', 'inputs': {'first_frame': 1001, 'last_frame': 1030}},
        '2': {'class_type': 'NukomfyRead', 'inputs': {'first_frame': 5, 'last_frame': 5}},
        '3': {'class_type': 'NukomfyRead', 'inputs': {'first_frame': 1, 'last_frame': 30}},
        '9': {'class_type': 'NukomfyWrite', 'inputs': {'frame_start': 1001}},
    }
    ips = [{'target_node_id': 1, 'io_mode': 'Sequence'},
           {'target_node_id': 2, 'io_mode': 'Single'},
           {'target_node_id': 3, 'io_mode': 'Sequence'}]
    ops = [{'target_node_id': 9, 'io_mode': 'Range'}]
    seg = chunks.apply(prompt, {'index': 1, 'offset': 10, 'count': 10},
                       ips, [(1001, 1030), (5, 5), (1, 30)], ops, [1001])
    assert seg == (1011, 1020)
    assert prompt['1']['inputs'] == {'first_frame': 1011, 'last_frame': 1020}
    assert prompt['2']['inputs'] == {'first_frame': 5, 'last_frame': 5}
    assert prompt['3']['inputs'] == {'first_frame': 11, 'last_frame': 20}
    assert prompt['9']['inputs']['frame_start'] == 1011


def test_record_entries():
    c = {'index': 2, 'offset': 20, 'count': 5}
    out = chunks.output_entries([{'name': 'o', 'start': 1001, 'end': None, 'io_mode': 'Range'}], c)
    assert out[0]['start'] == 1021 and out[0]['end'] == 1025
    inp = chunks.input_entries([{'name': 'a', 'start': 1, 'end': 25, 'io_mode': 'Sequence'},
                                {'name': 'b', 'start': 3, 'end': 3, 'io_mode': 'Single'}], c)
    assert (inp[0]['start'], inp[0]['end']) == (21, 25)
    assert (inp[1]['start'], inp[1]['end']) == (3, 3)


def test_iterations():
    assert chunks.iterations(3, None) == [(0, None), (1, None), (2, None)]
    cs = [{'index': 0}, {'index': 1}]
    assert chunks.iterations(1, cs) == [(0, cs[0]), (0, cs[1])]


def test_read_settings(tmp_path):
    wf = tmp_path / 'workflow.json'
    wf.write_text('{}')
    assert chunks.read_settings(str(wf)) == {'chunkable': False, 'chunk_size': 10}
    (tmp_path / 'metadata.json').write_text(json.dumps({'farm': {'chunkable': True, 'chunk_size': '25'}}))
    assert chunks.read_settings(str(wf)) == {'chunkable': True, 'chunk_size': 25}
    (tmp_path / 'metadata.json').write_text(json.dumps({'farm': {'chunkable': True, 'chunk_size': -3}}))
    assert chunks.read_settings(str(wf))['chunk_size'] == 1
    assert chunks.read_settings('')['chunkable'] is False

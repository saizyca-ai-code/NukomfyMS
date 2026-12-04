"""啟動參數的命令列寫法、新增 workflow 從 Farm 取節點資訊（docs/DESIGN.md §8.4、§9.4）。"""

import pytest

from Nukomfy.farm import compat, launch_text as lt


def test_parse_args_like_a_bat_file():
    text = '--lowvram --cuda-device 0 --port=8199\n--output-directory "\\\\server\\share\\my out" !--fast'
    assert lt.parse_args(text) == {
        '--lowvram': True, '--cuda-device': '0', '--port': '8199',
        '--output-directory': '\\\\server\\share\\my out', '--fast': None}


def test_format_round_trip():
    args = {'--lowvram': True, '--port': '8199', '--output-directory': 'D:\\my out', '--fast': None}
    assert lt.parse_args(lt.format_args(args)) == args
    assert lt.format_args(args) == '--lowvram --port 8199 --output-directory "D:\\my out" !--fast'


@pytest.mark.parametrize('text', ['lowvram', '--fast a b', '--x "open', '!--port=1', '--'])
def test_parse_args_errors(text):
    with pytest.raises(lt.LaunchTextError):
        lt.parse_args(text)


def test_env_lines():
    env = lt.parse_env('# note\nCUDA_VISIBLE_DEVICES=0\n\nHF_HOME=\\\\nas\\hf\n!OLD_VAR\n')
    assert env == {'CUDA_VISIBLE_DEVICES': '0', 'HF_HOME': '\\\\nas\\hf', 'OLD_VAR': None}
    assert lt.parse_env(lt.format_env(env)) == env
    with pytest.raises(lt.LaunchTextError):
        lt.parse_env('NOVALUE')


def test_ignore_shared_default():
    default = {'args': {'--lowvram': True, '--port': '8188'}, 'env': {'A': '1'}}
    own = {'args': {'--port': '8199'}, 'env': {}}
    saved = lt.with_shared_removed(default, own)
    assert saved == {'args': {'--port': '8199', '--lowvram': None}, 'env': {'A': None}}
    assert lt.ignores_shared(default, saved)
    assert lt.strip_shared_removals(default, saved) == own
    assert not lt.ignores_shared(default, own)
    assert not lt.ignores_shared({'args': {}, 'env': {}}, own)


def test_object_info_source_needs_an_online_worker(farm, farm_settings):
    assert compat.object_info_source() == ''
    farm.worker()
    assert compat.object_info_source() == farm.base + '/api/v1'


def test_object_info_source_without_farm(monkeypatch):
    from Nukomfy.core.settings import settings
    monkeypatch.setattr(type(settings), 'farm_dispatcher_url', '', raising=False)
    assert compat.object_info_source() == ''

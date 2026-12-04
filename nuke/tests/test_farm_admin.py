"""Farm 管理：密碼記在記憶體、管理 API、最後在哪台算（docs/DESIGN.md §9.4、N22）。"""

import pytest

from Nukomfy.farm import admin, api, jobs


@pytest.fixture(autouse=True)
def _clear_password():
    admin.clear()
    yield
    admin.clear()


def test_password_asked_once_and_retried_when_wrong(farm):
    c = api.FarmClient(farm.base)
    answers = ['wrong', farm.admin_password]
    asked = []

    def ask():
        asked.append(1)
        return answers.pop(0)

    assert admin.run(c.admin_check, ask) == {'ok': True}
    assert len(asked) == 2 and admin.has_password()
    assert admin.run(c.admin_check, ask) == {'ok': True}  # 記住了，不再問
    assert len(asked) == 2


def test_cancel_returns_none(farm):
    c = api.FarmClient(farm.base)
    assert admin.run(c.admin_check, lambda: None) is None
    assert not admin.has_password()


def test_admin_calls(farm):
    c = api.FarmClient(farm.base)
    pw = farm.admin_password
    w = farm.worker()
    wid = w["X-NMS-Worker-Id"]
    assert c.set_worker_mode(pw, wid, 'draining')['mode'] == 'draining'
    pool = c.create_pool(pw, 'GPU-A')
    assert c.set_worker_pools(pw, wid, [pool['id']]) == {'pool_ids': [pool['id']]}
    ws = c.list_workers()
    assert ws[0]['mode'] == 'draining' and ws[0]['pools'][0]['name'] == 'GPU-A'
    c.update_pool(pw, pool['id'], 'GPU-B')
    assert c.list_pools()[0]['name'] == 'GPU-B'
    c.put_launch(pw, {'args': {'--lowvram': True}, 'env': {}})
    assert c.get_launch(pw)['args'] == {'--lowvram': True}
    c.put_launch(pw, {'args': {'--port': '8200'}}, wid)
    eff = c.effective_launch(pw, wid)
    assert '--lowvram' in eff['argv'] and '8200' in eff['argv']
    c.delete_pool(pw, pool['id'])
    assert c.list_pools() == []
    with pytest.raises(api.FarmError) as e:
        c.admin_check('nope')
    assert e.value.status == 401


def test_last_worker_names():
    j = {'tasks': [{'last_worker': {'name': 'a'}}, {'last_worker': {'name': 'b'}},
                   {'last_worker': {'name': 'a'}}, {'last_worker': None}]}
    assert jobs.last_worker_names(j) == ['a', 'b']

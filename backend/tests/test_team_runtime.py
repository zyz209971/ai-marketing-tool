"""API contracts for the default team runtime, with external models mocked."""
import pytest

from test_marketing_agent import brand_setup, client, create, message
from app import analytics


@pytest.fixture
def team_client(client, monkeypatch):
    # The shared API fixture defaults to LangGraph for legacy contract tests.
    monkeypatch.delenv('AGENT_LEGACY_GRAPH', raising=False)
    yield client
    analytics.engine.dispose()


def test_poster_uses_template_and_selling_points_across_turns(team_client):
    _, product, task = brand_setup(team_client)
    task = message(team_client, task, '帮我做个海报', fields={'sku_id': product['id']})

    state = task['state']
    assert state['team_intent'] == 'poster'
    assert state['stage'] == 'collecting'
    assert state['pending_fields'] == ['style_template', 'points']
    assert not state['artifacts']

    task = message(team_client, task, '模板A，卖点·真鲜奶奶源，卖点·丝滑顺口')

    state = task['state']
    assert state['stage'] == 'completed'
    assert not state['pending_fields']
    assert state['style_template'] == 'heytea'
    poster, = state['artifacts']
    assert poster['kind'] == 'poster'
    assert poster['image']['mock'] is True
    assert product['name'] in poster['title']
    assert product['name'] in poster['prompt']
    assert poster['points'] == '真鲜奶奶源；丝滑顺口'
    assert f"卖点「{poster['points']}」" in poster['prompt']


def test_sales_request_returns_business_summary(team_client):
    task = message(team_client, create(team_client), '看看最近哪些饮品卖得不好')

    state = task['state']
    assert state['team_intent'] == 'analyst'
    assert state['stage'] == 'completed'
    assert state['tool_results']['get_sales_summary']['result']['metrics']
    assert not state['artifacts']

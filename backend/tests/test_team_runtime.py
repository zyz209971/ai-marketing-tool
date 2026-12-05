"""API contracts for the default team runtime, with external models mocked."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_marketing_agent import brand_setup, client, create, message
from app import analytics
from app.marketing_agent import poster_feedback, team
from app.marketing_agent.poster_feedback import PosterFeedback, clean_poster_points
from app.providers import image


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

    task = message(team_client, task, '模板A. 喜茶 · 稚趣手绘 卖点·真鲜奶奶源 卖点·丝滑顺口')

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


def test_feedback_does_not_generate_poster_copy(team_client, monkeypatch):
    sent_prompts = []
    generate_image = image.generate_image

    def record_image(prompt):
        sent_prompts.append(prompt)
        return generate_image(prompt)

    monkeypatch.setattr(image, 'generate_image', record_image)
    clarify = PosterFeedback(action='clarify')
    background = {'target': '背景色', 'instruction': '将背景颜色调整为米白色', 'evidence': '背景换成米白色'}
    cup = {'target': '杯身材质', 'instruction': '使用不透明的杯身材质', 'evidence': '杯子不用透明的'}
    blue = {'target': '背景色', 'instruction': '将背景颜色调整为浅蓝色', 'evidence': '背景换成浅蓝色'}
    responses = [clarify, clarify]
    responses.extend(PosterFeedback(action='edit', changes=[change]) for change in (background, cup, blue))
    monkeypatch.setattr(team, 'align_poster_feedback', Mock(side_effect=responses))
    _, product, task = brand_setup(team_client)
    feedback = '你现在的这个图片好丑'
    task = message(team_client, task, feedback)
    assert '没有可编辑的海报' in task['state']['reply']
    assert not sent_prompts

    task = message(team_client, task, '帮我做个海报', fields={'sku_id': product['id']})
    task = message(team_client, task, '模板A 卖点·真鲜奶奶源')
    original, = task['state']['artifacts']

    task = message(team_client, task, feedback)
    assert '具体想改哪里' in task['state']['reply']
    assert task['state']['artifacts'] == [original]

    task = message(team_client, task, '换个卖点重新出图')
    task = message(team_client, task, feedback)
    assert task['state']['stage'] == 'collecting'
    assert task['state']['pending_fields'] == ['points']
    assert task['state']['artifacts'] == [original]
    assert sent_prompts == [original['prompt']]

    task = message(team_client, task, '卖点：早晨现泡')
    assert task['state']['artifacts'][-1]['points'] == '早晨现泡'

    task = message(team_client, task, '你现在的这个图片好丑，背景换成米白色')
    edited = task['state']['artifacts'][-1]
    assert '将背景颜色调整为米白色' in edited['prompt']
    assert '卖点「早晨现泡」' in edited['prompt']
    assert feedback not in edited['prompt']

    task = message(team_client, task, '杯子不用透明的')
    edited = task['state']['artifacts'][-1]
    assert '使用不透明的杯身材质' in edited['prompt']
    assert '将背景颜色调整为米白色' in edited['prompt']
    assert '杯子不用透明的' not in edited['prompt']
    assert sent_prompts[-1] == edited['prompt']

    before_failure = task['state']['artifacts']
    monkeypatch.setattr(image, 'generate_image', lambda prompt: {'error': 'provider unavailable'})
    task = message(team_client, task, '背景换成浅蓝色')
    assert '生图失败' in task['state']['reply']
    assert task['state']['artifacts'] == before_failure
    assert task['state']['last_poster']['visual_edits']['背景色'] == '将背景颜色调整为米白色'


def test_free_form_edits_continue_across_turns_and_keep_confirmed_copy(team_client, monkeypatch):
    def tool_result(payload):
        function = SimpleNamespace(name='align_poster', arguments=json.dumps(payload, ensure_ascii=False))
        message = SimpleNamespace(tool_calls=[SimpleNamespace(function=function)])
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    client = Mock()
    client.chat.completions.create.side_effect = [
        tool_result({'action': 'clarify', 'question': '你想先改装饰还是版式？'}),
        tool_result({'action': 'edit', 'changes': [
            {'target': '右上角装饰', 'instruction': '将右上角的格纹替换为剪纸风柠檬枝',
             'evidence': '右上角格纹换成剪纸风的柠檬枝'},
            {'target': '桌面陈设', 'instruction': '减少桌面道具，增加桌面留白', 'evidence': '桌面再空一点'},
        ]}),
        tool_result({'action': 'edit', 'changes': [
            {'target': '右上角装饰', 'instruction': '将右上角的剪纸柠檬枝替换为银杏枝', 'evidence': '那枝柠檬改成银杏'},
        ]}),
        tool_result({'action': 'edit', 'changes': [
            {'target': '活动角标位置', 'instruction': '将活动角标挪到画面右下角', 'evidence': '活动角标挪到右下'},
        ]}),
        tool_result({'action': 'edit', 'headline': '这版像便利店价签', 'changes': []}),
        tool_result({'action': 'edit', 'changes': [
            {'target': '价格', 'instruction': '将价格改成19元', 'evidence': '改成19元'},
        ]}),
    ]
    monkeypatch.setattr(poster_feedback, 'AGENT_USE_MOCK', False)
    monkeypatch.setattr(poster_feedback, 'OpenAI', Mock(return_value=client))

    _, product, task = brand_setup(team_client)
    task = message(team_client, task, '帮我做个海报', fields={'sku_id': product['id']})
    task = message(team_client, task, '模板A 卖点：早晨现泡')
    task = message(team_client, task, '这版像便利店价签')
    assert task['state']['reply'] == '你想先改装饰还是版式？'
    assert len(task['state']['artifacts']) == 1

    task = message(team_client, task, '右上角格纹换成剪纸风的柠檬枝，桌面再空一点')
    prompt = task['state']['artifacts'][-1]['prompt']
    assert '剪纸风柠檬枝' in prompt and '增加桌面留白' in prompt
    assert '便利店价签' not in prompt

    task = message(team_client, task, '那枝柠檬改成银杏')
    prompt = task['state']['artifacts'][-1]['prompt']
    assert '替换为银杏枝' in prompt and '增加桌面留白' in prompt
    assert '替换为剪纸风柠檬枝' not in prompt
    assert '卖点「早晨现泡」' in prompt

    task = message(team_client, task, '活动角标挪到右下')
    assert task['state']['team_intent'] == 'poster'
    assert '将活动角标挪到画面右下角' in task['state']['artifacts'][-1]['prompt']

    before_invalid = task['state']['artifacts']
    task = message(team_client, task, '这张图片再改一下')
    assert task['state']['artifacts'] == before_invalid
    assert '具体想改哪里' in task['state']['reply']

    task = message(team_client, task, '把海报价格改成19元')
    assert task['state']['artifacts'] == before_invalid
    assert '具体想改哪里' in task['state']['reply']

    calls = client.chat.completions.create.call_args_list
    assert len(calls) == 6
    second_context = json.loads(calls[1].kwargs['messages'][1]['content'])
    assert {'role': 'assistant', 'text': '你想先改装饰还是版式？'} in second_context['recent_messages']
    third_context = json.loads(calls[2].kwargs['messages'][1]['content'])
    assert '右上角装饰' in third_context['poster']['edits']


def test_old_poster_selling_points_drop_a_stored_evaluation():
    assert clean_poster_points('早晨现泡；你现在的这个图片好丑') == ['早晨现泡']


def test_openrouter_returns_chat_image_as_an_artifact(monkeypatch):
    payload = {'images': [{'image_url': {'url': 'data:image/png;base64,aW1hZ2U='}}]}
    choice = SimpleNamespace(message=SimpleNamespace(model_dump=lambda: payload))
    client = Mock()
    client.chat.completions.create.return_value = SimpleNamespace(choices=[choice])
    monkeypatch.setattr(image, 'OpenAI', Mock(return_value=client))
    monkeypatch.setattr(image, 'IMAGE_BASE_URL', 'https://openrouter.ai/api/v1')
    monkeypatch.setattr(image, 'USE_IMAGE_MOCK', False)

    assert image.generate_image('蓝色背景') == {
        'format': 'png', 'base64': 'aW1hZ2U=', 'prompt': '蓝色背景', 'mock': False,
    }
    client.chat.completions.create.assert_called_once_with(
        model=image.IMAGE_MODEL,
        messages=[{'role': 'user', 'content': '蓝色背景'}],
        extra_body={'modalities': ['image', 'text']},
    )
    client.images.generate.assert_not_called()


def test_sales_request_returns_business_summary(team_client):
    task = message(team_client, create(team_client), '看看最近哪些饮品卖得不好')

    state = task['state']
    assert state['team_intent'] == 'analyst'
    assert state['stage'] == 'completed'
    assert state['tool_results']['get_sales_summary']['result']['metrics']
    assert not state['artifacts']

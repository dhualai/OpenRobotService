import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.models.learning import LearningQuestion
from app.modules.admin.api.learning import Generate, SaveArticle
from app.modules.admin.services import learning_service as service
from app.modules.admin.services.learning_content import ArticleContent, duplicate_question, duplicate_text
from backend.tests.test_knowledge import db
from backend.tests.test_learning import administrator, confirmed_article, content, learning_db, new_article, question


def test_different_numeric_conditions_are_not_duplicates():
    assert not duplicate_text('维护时测量的电压为2.5V。', '维护时测量的电压为25V。')
    assert not duplicate_text('仅适用于断电后执行维护操作。', '仅适用于断电前执行维护操作。')


@pytest.mark.parametrize('left,right', [('temperature -10 C', 'temperature +10 C'),
    ('voltage > 24V', 'voltage < 24V'), ('电压应当≥24V。', '电压应当≤24V。')])
def test_numeric_signs_and_comparisons_are_preserved(left, right):
    assert not duplicate_text(left, right)


def test_true_false_questions_about_different_entities_are_kept():
    first = {**question(), 'question_type': 'true_false', 'point_ids': ['KP1'],
        'stem': '根据文章，检查供电电压是判断设备供电是否正常的必要步骤。',
        'options': [{'key': 'T', 'text': '正确'}, {'key': 'F', 'text': '错误'}], 'correct_answer': ['T']}
    second = {**first, 'stem': first['stem'].replace('电压', '电流'), 'point_ids': ['KP2']}
    assert not duplicate_text(first['stem'], second['stem'])
    assert not duplicate_question(first, second)


def test_harmless_filler_does_not_bypass_duplicate_detection():
    assert duplicate_text('维护时先检查供电后再检查充电触点。', '维护时先检查一下供电后再检查充电触点。')


@pytest.mark.asyncio
async def test_article_generation_merges_repeated_points(learning_db, monkeypatch):
    article = await new_article(learning_db)
    result = content().model_dump()
    result['key_points'].append({**result['key_points'][0], 'id': 'KP2', 'text': '检查供电后，再检查充电触点！'})
    monkeypatch.setattr(service, 'get_llm_client', lambda: SimpleNamespace(complete=AsyncMock(return_value=json.dumps(result))))
    job = await service.generate(learning_db, administrator(), article['id'], Generate(
        request_id='dedup-article-1', revision=article['revision'], kind='article'))
    assert job['state'] == 'succeeded'
    assert len(job['result']['content']['key_points']) == 1
    assert '重复' in job['result']['errors'][0]


@pytest.mark.asyncio
async def test_manual_duplicate_points_cannot_be_saved(learning_db):
    article = await new_article(learning_db)
    value = content().model_dump()
    value['key_points'].append({**value['key_points'][0], 'id': 'KP2'})
    with pytest.raises(HTTPException, match='重复'):
        await service.save(learning_db, administrator(), article['id'], SaveArticle(
            revision=article['revision'], content=ArticleContent(**value)))


@pytest.mark.asyncio
async def test_questions_dedup_within_batch_and_across_generation_only_same_article(learning_db, monkeypatch):
    article = await confirmed_article(learning_db)
    other = await confirmed_article(learning_db)
    client = SimpleNamespace(complete=AsyncMock(return_value=json.dumps({'questions': [question(), question()]})))
    monkeypatch.setattr(service, 'get_llm_client', lambda: client)
    first = await service.generate(learning_db, administrator(), article['id'], Generate(
        request_id='dedup-questions-1', revision=article['revision'], kind='questions', count=2))
    assert first['result']['saved_count'] == 1
    assert '重复' in first['result']['errors'][0]
    repeated = await service.generate(learning_db, administrator(), article['id'], Generate(
        request_id='dedup-questions-2', revision=article['revision'], kind='questions', count=2))
    assert repeated['state'] == 'failed'
    assert '重复' in repeated['error']
    inputs = json.loads(client.complete.call_args.args[0])
    assert inputs['existing_questions'][0]['stem'] == question()['stem']
    assert len((await learning_db.execute(select(LearningQuestion).where(
        LearningQuestion.article_id == article['id']))).scalars().all()) == 1
    independent = await service.generate(learning_db, administrator(), other['id'], Generate(
        request_id='dedup-other-article', revision=other['revision'], kind='questions', count=2))
    assert independent['state'] == 'succeeded'


@pytest.mark.asyncio
async def test_similar_stems_filtered_but_opposite_conditions_are_kept(learning_db, monkeypatch):
    article = await confirmed_article(learning_db)
    stems = ['根据文章，检查充电故障时首先应该检查哪个部件？',
        '依据文章，检查充电故障时首先应该检查哪个部件呢？',
        '根据文章，检查充电故障时不应该首先检查哪个部件？']
    client = SimpleNamespace(complete=AsyncMock(return_value=json.dumps({'questions': [
        {**question(), 'stem': stem} for stem in stems]})))
    monkeypatch.setattr(service, 'get_llm_client', lambda: client)
    result = await service.generate(learning_db, administrator(), article['id'], Generate(
        request_id='dedup-similar-stems', revision=article['revision'], kind='questions', count=3))
    assert result['result']['saved_count'] == 2


@pytest.mark.asyncio
async def test_generic_stem_different_options_are_not_duplicate_questions(learning_db, monkeypatch):
    article = await confirmed_article(learning_db)
    first = {**question(), 'stem': '以下哪个做法符合文章要求？'}
    second = {**first, 'options': [{'key': 'A', 'text': '检查充电触点'}, {'key': 'B', 'text': '直接更换设备'}]}
    client = SimpleNamespace(complete=AsyncMock(return_value=json.dumps({'questions': [first, second]})))
    monkeypatch.setattr(service, 'get_llm_client', lambda: client)
    result = await service.generate(learning_db, administrator(), article['id'], Generate(
        request_id='dedup-generic-stems', revision=article['revision'], kind='questions', count=2))
    assert result['result']['saved_count'] == 2


@pytest.mark.asyncio
async def test_reordered_options_and_punctuation_do_not_bypass_dedup(learning_db, monkeypatch):
    article = await confirmed_article(learning_db)
    repeated = {**question(), 'options': [{'key': 'A', 'text': '充电触点！'}, {'key': 'B', 'text': '供电。'}],
        'correct_answer': ['B']}
    monkeypatch.setattr(service, 'get_llm_client', lambda: SimpleNamespace(complete=AsyncMock(
        return_value=json.dumps({'questions': [question(), repeated]}))))
    result = await service.generate(learning_db, administrator(), article['id'], Generate(
        request_id='dedup-reordered-options', revision=article['revision'], kind='questions', count=2))
    assert result['result']['saved_count'] == 1

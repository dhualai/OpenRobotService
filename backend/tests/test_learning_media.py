from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException, UploadFile
from minio.error import S3Error

from app.modules.admin.api.learning import Generate, SaveArticle
from app.modules.admin.services import learning_service as service
from app.modules.admin.services.learning_content import ArticleContent, reading_article
from backend.tests.test_knowledge import actor, db
from backend.tests.test_learning import administrator, content, learning_db, new_article


def media_service(monkeypatch):
    from app.modules.admin.services import learning_media

    objects = set()

    def store(raw, path, content_type):
        objects.add(path)
        return True

    def stat(bucket, name):
        if f'{bucket}/{name}' not in objects:
            raise S3Error('NoSuchKey', 'not found', '', '', '', None)

    storage = SimpleNamespace(upload_bytes=MagicMock(side_effect=store),
        get_presigned_url=MagicMock(return_value='https://storage.example/signed-media'),
        client=SimpleNamespace(stat_object=MagicMock(side_effect=stat)))
    monkeypatch.setattr(learning_media, 'minio_client', storage)
    return learning_media, storage


@pytest.mark.asyncio
async def test_media_upload_save_and_reading_preserve_reference(learning_db, monkeypatch):
    media, storage = media_service(monkeypatch)
    article = await new_article(learning_db)
    uploaded = await media.upload(learning_db, administrator(), article['id'],
        UploadFile(filename='diagram.png', file=BytesIO(b'\x89PNG\r\n\x1a\n' + b'x' * 40)))
    value = content().model_dump() | {'media': [{**uploaded, 'caption': '供电检查示意图'}]}
    saved = await service.save(learning_db, administrator(), article['id'], SaveArticle(
        revision=article['revision'], content=ArticleContent(**value)))
    assert saved['draft']['media'][0]['caption'] == '供电检查示意图'
    assert reading_article(saved['draft'])['media'] == saved['draft']['media']
    assert article['id'] in storage.upload_bytes.call_args.args[1]
    url = await media.url(learning_db, administrator(), article['id'], uploaded['id'])
    assert url['url'] == 'https://storage.example/signed-media'


@pytest.mark.asyncio
@pytest.mark.parametrize('name,raw', [('fake.png', b'<script>bad</script>'), ('evil.svg', b'<svg/>'),
    ('empty.mp4', b''), ('../photo.png', b'\x89PNG\r\n\x1a\n')])
async def test_media_rejects_invalid_files(learning_db, monkeypatch, name, raw):
    media, storage = media_service(monkeypatch)
    article = await new_article(learning_db)
    with pytest.raises(HTTPException):
        await media.upload(learning_db, administrator(), article['id'], UploadFile(filename=name, file=BytesIO(raw)))
    storage.upload_bytes.assert_not_called()


@pytest.mark.asyncio
async def test_private_media_not_visible_to_other_users(learning_db, monkeypatch):
    media, storage = media_service(monkeypatch)
    article = await new_article(learning_db)
    with pytest.raises(HTTPException):
        await media.url(learning_db, actor('outsider'), article['id'], 'a' * 32 + '.png')
    with pytest.raises(HTTPException):
        await media.upload(learning_db, actor('outsider'), article['id'],
            UploadFile(filename='diagram.png', file=BytesIO(b'\x89PNG\r\n\x1a\n')))
    storage.get_presigned_url.assert_not_called()


@pytest.mark.asyncio
async def test_regeneration_does_not_remove_human_media(learning_db, monkeypatch):
    media, storage = media_service(monkeypatch)
    article = await new_article(learning_db)
    uploaded = await media.upload(learning_db, administrator(), article['id'],
        UploadFile(filename='demo.mp4', file=BytesIO(b'\x00\x00\x00\x18ftypmp42' + b'x' * 24)))
    saved = await service.save(learning_db, administrator(), article['id'], SaveArticle(
        revision=article['revision'], content=ArticleContent(**(content().model_dump() | {'media': [uploaded]}))))
    client = SimpleNamespace(complete=AsyncMock(return_value=content().model_dump_json()))
    monkeypatch.setattr(service, 'get_llm_client', lambda: client)
    result = await service.generate(learning_db, administrator(), article['id'], Generate(
        request_id='media-regenerate-1', revision=saved['revision'], kind='article'))
    adopted = await service.adopt(learning_db, administrator(), article['id'], result['id'], saved['revision'])
    assert adopted['draft']['media'][0]['id'] == uploaded['id']
    assert uploaded['id'] not in client.complete.call_args.args[0]


@pytest.mark.asyncio
async def test_media_cannot_be_referenced_from_another_article(learning_db, monkeypatch):
    media, storage = media_service(monkeypatch)
    original = await new_article(learning_db)
    other = await new_article(learning_db)
    uploaded = await media.upload(learning_db, administrator(), original['id'],
        UploadFile(filename='diagram.png', file=BytesIO(b'\x89PNG\r\n\x1a\n')))
    with pytest.raises(HTTPException, match='不存在'):
        await service.save(learning_db, administrator(), other['id'], SaveArticle(
            revision=other['revision'], content=ArticleContent(**(content().model_dump() | {'media': [uploaded]}))))


@pytest.mark.asyncio
async def test_reviewer_upload_saved_version_and_legacy_edit_preserve_media(learning_db, monkeypatch):
    from app.modules.tasks.api.learning import ReviewEdit
    from app.services import learning_reviews
    from backend.tests.test_learning_article_review import pending_article

    media, storage = media_service(monkeypatch)
    article, first, second, submitted = await pending_article(learning_db)
    task_id = int(submitted['review_task_id'])
    reviewer = actor('alice')
    before = await learning_reviews.detail(learning_db, reviewer, task_id)
    uploaded = await media.upload(learning_db, reviewer, article['id'],
        UploadFile(filename='diagram.png', file=BytesIO(b'\x89PNG\r\n\x1a\n')), task_id)
    edited = await learning_reviews.edit(learning_db, reviewer, task_id, ReviewEdit(
        revision=before['revision'], article_revision=before['article_revision'],
        article={**before['article'], 'media': [uploaded]}))
    assert edited['article_id'] == article['id']
    assert edited['article']['media'][0]['id'] == uploaded['id']
    assert (await media.url(learning_db, reviewer, article['id'], uploaded['id'], task_id))['url']
    legacy = {key: value for key, value in edited['article'].items() if key != 'media'}
    legacy['title'] = '维护规范人工修订'
    again = await learning_reviews.edit(learning_db, reviewer, task_id, ReviewEdit(
        revision=edited['revision'], article_revision=edited['article_revision'], article=legacy))
    assert again['article']['media'][0]['id'] == uploaded['id']
    with pytest.raises(HTTPException):
        await media.url(learning_db, actor('bob'), article['id'], uploaded['id'], task_id)


@pytest.mark.asyncio
async def test_media_limits_and_upload_failure_do_not_change_draft(learning_db, monkeypatch):
    media, storage = media_service(monkeypatch)
    article = await new_article(learning_db)
    monkeypatch.setattr(media, 'IMAGE_LIMIT', 10)
    with pytest.raises(HTTPException) as error:
        await media.upload(learning_db, administrator(), article['id'],
            UploadFile(filename='big.png', file=BytesIO(b'\x89PNG\r\n\x1a\n' + b'x' * 20)))
    assert error.value.status_code == 413
    storage.upload_bytes.return_value = False
    storage.upload_bytes.side_effect = None
    with pytest.raises(HTTPException) as error:
        await media.upload(learning_db, administrator(), article['id'],
            UploadFile(filename='small.png', file=BytesIO(b'\x89PNG\r\n\x1a\n')))
    assert error.value.status_code == 502
    assert (await service.detail(learning_db, administrator(), article['id']))['draft'] == article['draft']


@pytest.mark.asyncio
async def test_manager_who_is_current_reviewer_can_upload_without_admin_draft(learning_db, monkeypatch):
    from backend.tests.test_learning_article_review import pending_article

    media, storage = media_service(monkeypatch)
    article, first, second, submitted = await pending_article(learning_db)
    reviewer = {**actor('alice'), 'permissions': administrator()['permissions']}
    uploaded = await media.upload(learning_db, reviewer, article['id'],
        UploadFile(filename='diagram.png', file=BytesIO(b'\x89PNG\r\n\x1a\n')), int(submitted['review_task_id']))
    assert uploaded['kind'] == 'image'


@pytest.mark.asyncio
async def test_upload_and_url_http_contract(learning_db, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.core.auth_routes import get_current_active_user_from_token
    from app.core.database import get_async_db
    from app.modules.tasks.api.learning import router

    media, storage = media_service(monkeypatch)
    article = await new_article(learning_db)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_active_user_from_token] = administrator

    async def dependency():
        yield learning_db

    app.dependency_overrides[get_async_db] = dependency
    with TestClient(app) as client:
        uploaded = client.post(f'/learning/articles/{article["id"]}/media', files={
            'file': ('diagram.png', b'\x89PNG\r\n\x1a\n', 'image/png')})
        assert uploaded.status_code == 200
        response = client.get(f'/learning/articles/{article["id"]}/media/{uploaded.json()["id"]}')
        assert response.status_code == 200
        assert response.json()['expires_in'] == 3600
        assert client.post(f'/learning/articles/{article["id"]}/media?review_id=0', files={
            'file': ('diagram.png', b'\x89PNG\r\n\x1a\n', 'image/png')}).status_code == 422


@pytest.mark.asyncio
async def test_learner_only_reads_current_media_and_old_version_is_retained(learning_db, monkeypatch):
    from app.modules.admin.api.learning import ConfirmArticle

    media, storage = media_service(monkeypatch)
    article = await new_article(learning_db)
    uploaded = await media.upload(learning_db, administrator(), article['id'],
        UploadFile(filename='diagram.png', file=BytesIO(b'\x89PNG\r\n\x1a\n')))
    saved = await service.save(learning_db, administrator(), article['id'], SaveArticle(
        revision=article['revision'], content=ArticleContent(**(content().model_dump() | {'media': [uploaded]}))))
    confirmed = await service.confirm(learning_db, administrator(), article['id'],
        ConfirmArticle(revision=saved['revision'], verified=True))
    assert (await media.url(learning_db, actor('bob'), article['id'], uploaded['id']))['url']
    draft = await service.fork(learning_db, administrator(), article['id'], confirmed['revision'])
    removed = await service.save(learning_db, administrator(), article['id'], SaveArticle(
        revision=draft['revision'], content=content()))
    current = await service.confirm(learning_db, administrator(), article['id'],
        ConfirmArticle(revision=removed['revision'], verified=True))
    assert next(version for version in current['versions'] if version['version'] == 1)['content']['media'][0]['id'] == uploaded['id']
    with pytest.raises(HTTPException):
        await media.url(learning_db, actor('bob'), article['id'], uploaded['id'])
    assert (await media.url(learning_db, administrator(), article['id'], uploaded['id']))['url']

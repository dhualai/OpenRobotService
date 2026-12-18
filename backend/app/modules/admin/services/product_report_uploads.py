import hashlib
import re
from contextlib import asynccontextmanager
from io import BytesIO

from starlette.formparsers import MultiPartException, MultiPartParser

from app.core.config import settings
from app.modules.admin.services.product_report_auth import fail


MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_FILE_BYTES = 30 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024
EXTENSIONS = {"md", "txt", "json", "xml", "png", "jpg", "jpeg", "pdf"}
OBJECT_KEY = re.compile(r"product-test-reports/[a-f0-9]{32}/[a-f0-9]{32}")


class UploadLimitExceeded(MultiPartException):
    pass


class ReportMultipartParser(MultiPartParser):
    def on_part_begin(self):
        self.part_bytes = 0
        super().on_part_begin()

    def on_part_data(self, data, start, end):
        self.part_bytes += end - start
        maximum = MAX_FILE_BYTES if self._current_part.file else MAX_MANIFEST_BYTES
        if self.part_bytes > maximum:
            raise UploadLimitExceeded('Report part is too large')
        super().on_part_data(data, start, end)


@asynccontextmanager
async def report_form(request):
    async def bounded_stream():
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_TOTAL_BYTES + MAX_MANIFEST_BYTES + 1024 * 1024:
                raise UploadLimitExceeded('Report body is too large')
            yield chunk

    parser = ReportMultipartParser(request.headers, bounded_stream(), max_files=20, max_fields=1)
    parser.max_part_size = MAX_MANIFEST_BYTES
    try:
        form = await parser.parse()
    except UploadLimitExceeded:
        fail(413, 'PAYLOAD_TOO_LARGE', '报告或附件超过大小限制')
    except (MultiPartException, ValueError):
        fail(400, 'INVALID_MULTIPART', '表单解析失败或字段数量超过限制')
    try:
        yield form
    finally:
        await form.close()


def put_object(key, data):
    from app.utils.minio_client import minio_client

    minio_client.client.put_object(settings.COMMENT_BUCKET, key, BytesIO(data), len(data), content_type="application/octet-stream")


def remove_object(key):
    from app.utils.minio_client import minio_client

    minio_client.client.remove_object(settings.COMMENT_BUCKET, key)


def get_object(key, size):
    from app.utils.minio_client import minio_client

    response = minio_client.client.get_object(settings.COMMENT_BUCKET, key)
    try:
        return response.read(min(size, MAX_FILE_BYTES) + 1)
    finally:
        response.close()
        response.release_conn()


async def read_files(manifest, files):
    names = [file.filename for file in files]
    if len(names) != len(set(names)) or set(names) != {item.filename for item in manifest.artifacts}:
        fail(400, "INVALID_MULTIPART", "附件文件名必须与清单一一对应")
    result = {}
    total = 0
    for file in files:
        if file.filename.rsplit(".", 1)[-1].lower() not in EXTENSIONS:
            fail(415, "UNSUPPORTED_FILE_TYPE", "不支持该附件类型")
        data = await file.read(MAX_FILE_BYTES + 1)
        total += len(data)
        if len(data) > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            fail(413, "PAYLOAD_TOO_LARGE", "附件超过大小限制")
        result[file.filename] = data
    return result


def download(artifact):
    if not OBJECT_KEY.fullmatch(artifact.get("object_key", "")):
        fail(502, "STORAGE_UNAVAILABLE", "附件引用无效")
    try:
        data = get_object(artifact["object_key"], artifact["size_bytes"])
        if len(data) != artifact["size_bytes"] or hashlib.sha256(data).hexdigest() != artifact["sha256"]:
            raise ValueError
        return data
    except Exception:
        fail(502, "STORAGE_UNAVAILABLE", "附件暂时无法读取，请稍后重试")

from posixpath import normpath
from urllib.parse import unquote

from fastapi import HTTPException


def ensure_generic_object(object_name: str) -> None:
    normalized = normpath(unquote(unquote(object_name)).replace('\\', '/')).lstrip('/')
    if normalized == 'product-test-reports' or normalized.startswith('product-test-reports/'):
        raise HTTPException(status_code=404, detail='附件不存在')

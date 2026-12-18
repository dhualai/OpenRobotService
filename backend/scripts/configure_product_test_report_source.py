import argparse
import getpass
import hashlib
import json
import re
import warnings


def build_source(source_id, name, token, products, allow_read=False):
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', source_id):
        raise ValueError('source_id must contain 1-64 letters, digits, dots, underscores or hyphens')
    if not name.strip() or len(name) > 200:
        raise ValueError('name must contain 1-200 non-blank characters')
    if not re.fullmatch(r'orsr_[A-Za-z0-9_-]{32,200}', token):
        raise ValueError('token must use the orsr_ prefix followed by at least 32 random URL-safe characters')
    if not products or set(products) - {'usp', 'ors'}:
        raise ValueError('products must contain usp or ors')
    scopes = ['versions:read', 'test-reports:write']
    if allow_read:
        scopes.append('test-reports:read')
    return {'source_id': source_id, 'name': name.strip(), 'token_sha256': hashlib.sha256(token.encode()).hexdigest(), 'products': list(dict.fromkeys(products)), 'scopes': scopes}


def main():
    parser = argparse.ArgumentParser(description='Build PRODUCT_TEST_REPORT_SOURCES offline; never outputs the raw token.')
    parser.add_argument('--source-id', required=True)
    parser.add_argument('--name', required=True)
    parser.add_argument('--product', choices=['usp', 'ors'], action='append', required=True)
    parser.add_argument('--allow-read', action='store_true')
    arguments = parser.parse_args()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            token = getpass.getpass('Dedicated token from your Secrets manager (hidden): ')
        source = build_source(arguments.source_id, arguments.name, token, arguments.product, arguments.allow_read)
    except (ValueError, EOFError, KeyboardInterrupt, getpass.GetPassWarning) as error:
        parser.exit(2, f'{error if isinstance(error, ValueError) else "Token input cancelled"}\n')
    print(json.dumps([source], ensure_ascii=True, separators=(',', ':')))


if __name__ == '__main__':
    main()

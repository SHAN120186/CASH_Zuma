"""Read-only file discovery. A client cannot supply a Drive folder, URL or file ID."""
import json
import os
import re
from hashlib import sha256

from fastapi import HTTPException
from sqlalchemy import select

from .bank_period_parser import parse_xlsx_statement
from .bank_statement_parser import MAX_BYTES, StatementParseError
from .db import Company

FILES = 'https://www.googleapis.com/drive/v3/files'
XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
ID = re.compile(r'[A-Za-z0-9_-]{10,200}')


def configured_folder(s):
    config = os.getenv('BANK_DRIVE_FOLDERS')
    if not config or not os.getenv('GOOGLE_APPLICATION_CREDENTIALS'):
        return None
    company = s.get(Company, s.info['company_id'])
    if not company or not company.active:
        return None
    try:
        folders = json.loads(config)
    except ValueError:
        return None
    value = folders.get(company.code) if isinstance(folders, dict) else None
    return value if isinstance(value, str) and ID.fullmatch(value) else None


def _session():
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    credentials = service_account.Credentials.from_service_account_file(
        os.environ['GOOGLE_APPLICATION_CREDENTIALS'],
        scopes=['https://www.googleapis.com/auth/drive.readonly'])
    return AuthorizedSession(credentials)


def _files(client, folder):
    params = {'q': f"'{folder}' in parents and trashed = false and mimeType = '{XLSX}'",
              'fields':'nextPageToken,incompleteSearch,files(id,sha256Checksum,size,mimeType,parents,trashed)',
              'supportsAllDrives':'true', 'includeItemsFromAllDrives':'true',
              'pageSize':100, 'orderBy':'modifiedTime desc'}
    tokens = set()
    while True:
        response = client.get(FILES, params=params, timeout=(5, 15))
        response.raise_for_status()
        data = response.json()
        if data.get('incompleteSearch'):
            raise ValueError('Incomplete Drive listing')
        for item in data.get('files', []):
            if (folder in item.get('parents', []) and not item.get('trashed')
                    and item.get('mimeType') == XLSX and ID.fullmatch(item.get('id', ''))
                    and 0 < int(item.get('size', 0)) <= MAX_BYTES):
                yield item
        token = data.get('nextPageToken')
        if not token:
            return
        if token in tokens:
            raise ValueError('Repeated Drive page')
        tokens.add(token)
        params['pageToken'] = token


def read_statements(folder, known, *, wanted=None):
    """No DB connection or write lock during remote reads. Never expose Drive metadata."""
    if not folder or not ID.fullmatch(folder):
        raise HTTPException(409, 'Папка выписок не подключена.')
    seen = set(known)
    try:
        with _session() as client:
            for item in _files(client, folder):
                expected = item.get('sha256Checksum')
                if expected in seen or (wanted and expected and expected != wanted):
                    continue
                with client.get(FILES+'/'+item['id'], params={'alt':'media','supportsAllDrives':'true'},
                                stream=True, timeout=(5, 15)) as response:
                    response.raise_for_status()
                    raw = bytearray()
                    for chunk in response.iter_content(65536):
                        raw.extend(chunk)
                        if len(raw) > MAX_BYTES:
                            break
                digest = sha256(raw).hexdigest()
                if (len(raw) != int(item['size']) or digest in seen or (expected and expected != digest)
                        or (wanted and digest != wanted)):
                    continue
                seen.add(digest)
                try:
                    source = parse_xlsx_statement(bytes(raw))
                except StatementParseError:
                    continue
                if (source.get('ready') and source.get('declared_totals_match') is True
                        and source.get('balance_matches') and source.get('owner_inn') and source.get('rows')):
                    yield digest, source
                if wanted:
                    return
    except Exception:
        raise HTTPException(503, 'Не удалось проверить папку выписок. Загрузка с компьютера доступна.') from None

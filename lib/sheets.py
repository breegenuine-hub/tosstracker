"""Google Sheets 적재 (gspread + 서비스 계정).

환경변수
- GOOGLE_SERVICE_ACCOUNT_JSON : 서비스 계정 키 JSON 원문 또는 base64
- SHEET_ID                     : 스프레드시트 ID (URL 의 /d/ 와 /edit 사이 문자열)
"""

from __future__ import annotations

import base64
import binascii
import json
import os

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


class SheetsConfigError(RuntimeError):
    """시크릿이 없거나 형식이 잘못된 경우."""


def _service_account_info() -> dict:
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        raise SheetsConfigError(
            "GOOGLE_SERVICE_ACCOUNT_JSON 이 없습니다. GitHub Secrets 또는 로컬 환경변수로 넣어주세요."
        )
    if not raw.startswith("{"):
        try:
            raw = base64.b64decode(raw).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise SheetsConfigError("GOOGLE_SERVICE_ACCOUNT_JSON 을 JSON 으로도 base64 로도 읽지 못했습니다.") from exc
    try:
        info = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SheetsConfigError("GOOGLE_SERVICE_ACCOUNT_JSON 이 올바른 JSON 이 아닙니다.") from exc
    if "client_email" not in info:
        raise SheetsConfigError("서비스 계정 JSON 에 client_email 이 없습니다.")
    return info


def _gspread():
    try:
        import gspread
    except ImportError as exc:
        raise SheetsConfigError(
            "gspread/google-auth 가 설치되지 않았습니다. pip install -r requirements.txt"
        ) from exc
    return gspread


def client():
    info = _service_account_info()
    gspread = _gspread()
    try:
        from google.oauth2.service_account import Credentials
    except ImportError as exc:
        raise SheetsConfigError(
            "gspread/google-auth 가 설치되지 않았습니다. pip install -r requirements.txt"
        ) from exc

    creds = Credentials.from_service_account_info(info, scopes=SCOPES)
    return gspread.authorize(creds)


def _worksheet(sheet_id: str, name: str, create: bool = True):
    book = client().open_by_key(sheet_id)   # client() 가 시크릿·패키지 순서로 확인
    gspread = _gspread()
    try:
        return book.worksheet(name)
    except gspread.WorksheetNotFound:
        if not create:
            raise
        return book.add_worksheet(title=name, rows=2000, cols=20)


def append_rows(sheet_id: str, worksheet: str, rows, header, create_sheet: bool = True) -> int:
    """행 목록을 한 번에 append. 헤더가 비어 있으면 먼저 넣습니다.

    시트 쓰기는 실행당 1~2회로 묶습니다(행 단위 append 금지).
    """
    ws = _worksheet(sheet_id, worksheet, create=create_sheet)
    existing = ws.get_all_values()
    if not existing:
        ws.append_row(header, value_input_option="RAW")
    if not rows:
        return 0
    ws.append_rows(rows, value_input_option="USER_ENTERED")
    return len(rows)

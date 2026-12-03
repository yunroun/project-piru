"""
authenticate_google.py
구글 캘린더 최초 1회 인증 스크립트입니다.
브라우저를 띄워 구글 계정 로그인 및 캘린더 권한을 승인받고,
data/token.json 파일을 생성하여 영구 보존합니다.
"""

from pathlib import Path
from google_auth_oauthlib.flow import InstalledAppFlow

DATA_DIR = Path(__file__).resolve().parent / "data"
CREDENTIALS_FILE = DATA_DIR / "credentials.json"
TOKEN_FILE = DATA_DIR / "token.json"

SCOPES = [
    'https://www.googleapis.com/auth/calendar',
    'https://www.googleapis.com/auth/drive',
    'https://www.googleapis.com/auth/documents',
    'https://www.googleapis.com/auth/spreadsheets',
]

def main():
    if not CREDENTIALS_FILE.exists():
        print(f"[오류] '{CREDENTIALS_FILE}' 파일을 찾을 수 없습니다.")
        return

    print("=" * 60)
    print("구글 통합 인증(Calendar · Drive · Docs · Sheets)을 시작합니다.")
    print("기본 웹 브라우저가 자동으로 열립니다. 구글 계정을 선택해 주십시오.")
    print("=" * 60)

    flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), SCOPES)
    creds = flow.run_local_server(port=0)

    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(TOKEN_FILE, 'w') as token:
        token.write(creds.to_json())

    print("\n" + "=" * 60)
    print("🎉 축하합니다! 구글 통합 인증(캘린더·드라이브·문서·시트)이 완료되었습니다.")
    print(f"토큰 저장 완료: {TOKEN_FILE}")
    print("이제 피루가 일정 관리와 Google Drive/Docs/Sheets 작업을 모두 수행합니다.")
    print("=" * 60)

if __name__ == "__main__":
    main()


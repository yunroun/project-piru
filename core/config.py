"""
core/config.py
피루 시스템의 환경 변수 및 설정을 로드하고 관리하는 모듈입니다.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# 프로젝트 루트 디렉터리 경로 (.env 파일 위치)
BASE_DIR = Path(__file__).resolve().parent.parent

# .env 파일 로드 — .env가 항상 우선합니다.
# 제어 센터·부팅 셸처럼 오래 떠 있는 부모 프로세스가 허브를 다시 띄우면, 부모가 예전에 읽은 .env 값
# (예: 토큰을 넣기 전의 빈 PIRU_ACCESS_TOKEN)이 환경 변수로 상속됩니다. override=False면 그 낡은 값이
# 새 .env를 가려 토큰을 넣어도 127.0.0.1에만 바인딩되는 문제가 생기므로 override=True로 다시 읽습니다.
load_dotenv(BASE_DIR / ".env", override=True)

class Settings:
    # 비서 및 사용자 기본 정보 (개인정보 보호를 위해 실제 이름/호칭은 .env에서만 설정)
    BOT_NAME: str = os.getenv("BOT_NAME", "피루 (Piru)")
    USER_NAME: str = os.getenv("USER_NAME", "사용자").strip() or "사용자"
    USER_CALL_NAME: str = os.getenv("USER_CALL_NAME", "사용자님").strip() or "사용자님"
    USER_GOAL: str = os.getenv("USER_GOAL", "").strip()
    STT_NAME_CORRECTIONS: str = os.getenv("STT_NAME_CORRECTIONS", "").strip()
    DEFAULT_LOCATION: str = os.getenv("DEFAULT_LOCATION", "서울특별시").strip()
    
    # LLM 설정 (Tier 1: Google Gemini)
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    DEFAULT_MODEL: str = os.getenv("DEFAULT_MODEL", "gemini-3.5-flash")

    # LLM 설정 (Tier 2-1: 1순위 예비 클라우드 - Groq / OpenAI 호환 API)
    SECONDARY_LLM_API_KEY: str = os.getenv("SECONDARY_LLM_API_KEY", "")
    SECONDARY_LLM_BASE_URL: str = os.getenv("SECONDARY_LLM_BASE_URL", "https://api.groq.com/openai/v1")
    SECONDARY_LLM_MODEL: str = os.getenv("SECONDARY_LLM_MODEL", "qwen/qwen3.8-27b")

    # LLM 설정 (Tier 2-2: 2순위 예비 클라우드 - OpenRouter)
    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", os.getenv("SECONDARY_LLM_2_API_KEY", ""))
    OPENROUTER_BASE_URL: str = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    OPENROUTER_MODEL: str = os.getenv("OPENROUTER_MODEL", "openrouter/free")

    def get_tier2_providers(self) -> list[dict]:
        """설정된 Tier 2 예비 클라우드 목록을 우선순위(1순위 Groq -> 2순위 OpenRouter) 순으로 반환합니다."""
        providers: list[dict] = []
        if self.SECONDARY_LLM_API_KEY.strip():
            providers.append({
                "name": "Tier 2-1 Groq",
                "base_url": self.SECONDARY_LLM_BASE_URL.strip(),
                "api_key": self.SECONDARY_LLM_API_KEY.strip(),
                "model": self.SECONDARY_LLM_MODEL.strip(),
            })
        if self.OPENROUTER_API_KEY.strip():
            providers.append({
                "name": "Tier 2-2 OpenRouter",
                "base_url": self.OPENROUTER_BASE_URL.strip(),
                "api_key": self.OPENROUTER_API_KEY.strip(),
                "model": self.OPENROUTER_MODEL.strip(),
            })
        return providers

    # LLM 설정 (Tier 3: 로컬 오프라인 비상 두뇌 - Ollama)
    OLLAMA_BASE_URL: str = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    OLLAMA_MODEL: str = os.getenv("OLLAMA_MODEL", "llama3.2:latest")
    OLLAMA_ENABLED: bool = os.getenv("OLLAMA_ENABLED", "true").lower() in ("1", "true", "yes")
    
    # 서버 네트워크 설정
    SERVER_HOST: str = os.getenv("SERVER_HOST", "0.0.0.0")
    SERVER_PORT: int = int(os.getenv("SERVER_PORT", "8088"))
    # 원격 접속 시 경량 API 인증 토큰 (비어 있으면 로컬 무인증 모드)
    PIRU_ACCESS_TOKEN: str = os.getenv("PIRU_ACCESS_TOKEN", "").strip()

    # [Phase 6] 스마트홈(IoT) & 스마트 TV 설정
    HOME_ASSISTANT_URL: str = os.getenv("HOME_ASSISTANT_URL", "").strip()
    HOME_ASSISTANT_TOKEN: str = os.getenv("HOME_ASSISTANT_TOKEN", "").strip()
    SMARTTHINGS_TOKEN: str = os.getenv("SMARTTHINGS_TOKEN", "").strip()
    SMART_TV_IP: str = os.getenv("SMART_TV_IP", "").strip()
    SMART_TV_MAC: str = os.getenv("SMART_TV_MAC", "").strip()
    SMART_TV_BRAND: str = os.getenv("SMART_TV_BRAND", "samsung").strip().lower()

    # [5-8] 로컬 데이터(data/) 암호화 자동 백업 설정
    BACKUP_ENABLED: bool = os.getenv("BACKUP_ENABLED", "true").lower() in ("1", "true", "yes")
    BACKUP_DIR: str = os.getenv("BACKUP_DIR", "").strip()
    BACKUP_CLOUD_DIR: str = os.getenv("BACKUP_CLOUD_DIR", "").strip()
    BACKUP_PASSPHRASE: str = os.getenv("BACKUP_PASSPHRASE", "").strip()
    BACKUP_RETENTION_COUNT: int = int(os.getenv("BACKUP_RETENTION_COUNT", "14"))
    BACKUP_HOUR: int = int(os.getenv("BACKUP_HOUR", "3"))

settings = Settings()


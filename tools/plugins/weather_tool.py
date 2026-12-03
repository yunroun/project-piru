"""
tools/plugins/weather_tool.py
피루(Piru) 실시간 고정밀 기상 조회 도구 (Open-Meteo JSON API 직통 연동)
- 웹페이지 스크래핑 HTML 깨짐 및 LLM 기온 환각을 원천 차단합니다.
- 현재 기온, 체감 온도, 습도, 풍속, 날씨 상태, 오늘 최고/최저 기온, 강수 확률을
  정확한 수치(JSON)로 0.5초 내에 조회합니다.
"""

from typing import Dict, Any, Optional, Tuple
import httpx
from tools.base import BaseTool
from core.config import settings


# 국내 주요 도시 좌표 (세부 동·구는 Open-Meteo Geocoding API로 자동 조회)
KNOWN_LOCATIONS: Dict[str, Tuple[float, float, str]] = {
    "서울": (37.5665, 126.9780, "서울특별시"),
    "부산": (35.1796, 129.0756, "부산광역시"),
    "인천": (37.4563, 126.7052, "인천광역시"),
    "대구": (35.8714, 128.6014, "대구광역시"),
    "대전": (36.3504, 127.3845, "대전광역시"),
    "광주": (35.1595, 126.8526, "광주광역시"),
    "수원": (37.2636, 127.0286, "경기도 수원시"),
    "제주": (33.4996, 126.5312, "제주특별자치도"),
}

WMO_CODE_KR: Dict[int, str] = {
    0: "맑음",
    1: "대체로 맑음",
    2: "구름 조금",
    3: "흐림",
    45: "안개",
    48: "서리 안개",
    51: "가벼운 이슬비",
    53: "이슬비",
    55: "강한 이슬비",
    61: "약한 비",
    63: "비",
    65: "강한 비",
    71: "약한 눈",
    73: "눈",
    75: "강한 눈",
    80: "약한 소나기",
    81: "소나기",
    82: "강한 소나기",
    95: "천둥번개",
}

# 환경부 미세먼지 예보 등급 기준 (µg/m³, 상한 포함)
PM10_GRADES = ((30, "좋음"), (80, "보통"), (150, "나쁨"))
PM25_GRADES = ((15, "좋음"), (35, "보통"), (75, "나쁨"))
GRADE_RANK = {"좋음": 0, "보통": 1, "나쁨": 2, "매우나쁨": 3}


def grade_pm(value: Optional[float], kind: str) -> str:
    """PM10('pm10') / PM2.5('pm2_5') 농도를 환경부 4단계 등급으로 변환합니다."""
    if value is None:
        return "정보 없음"
    table = PM10_GRADES if kind == "pm10" else PM25_GRADES
    for upper, label in table:
        if value <= upper:
            return label
    return "매우나쁨"


async def fetch_air_quality(lat: float, lon: float, forecast_days: int = 1) -> Dict[str, Any]:
    """Open-Meteo Air Quality API로 현재 + 시간별 PM10/PM2.5 농도를 조회합니다. 실패 시 빈 dict."""
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get(
                "https://air-quality-api.open-meteo.com/v1/air-quality",
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "current": "pm10,pm2_5",
                    "hourly": "pm10,pm2_5",
                    "timezone": "Asia/Seoul",
                    "forecast_days": max(1, min(int(forecast_days), 5)),
                },
            )
            r.raise_for_status()
            return r.json()
    except Exception:
        return {}


class WeatherTool(BaseTool):
    @property
    def name(self) -> str:
        return "weather_tool"

    @property
    def description(self) -> str:
        return (
            "지정한 지역의 현재 실시간 기온, 체감 온도, 습도, 날씨 상태, 오늘 최고/최저 기온, "
            "강수 확률, 미세먼지(PM10)·초미세먼지(PM2.5) 농도와 등급을 기상 API(Open-Meteo)로 정확하게 조회합니다. "
            "옷차림·우산·마스크 등 외출 준비 조언이 필요하면 outing_outfit_advisor를 사용하십시오. "
            "날씨·기온·우산 필요 여부 질문에는 반드시 browser_agent보다 이 도구를 최우선 사용하십시오."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "location": {
                    "type": "string",
                    "description": "조회할 지역명 (예: '서울', '부산', '제주'). 생략 시 기본 지역(DEFAULT_LOCATION) 사용."
                }
            },
            "required": []
        }

    async def _resolve_coords(self, location: str) -> Tuple[float, float, str]:
        loc = (location or settings.DEFAULT_LOCATION or "서울특별시").strip()

        for key, coords in KNOWN_LOCATIONS.items():
            if key in loc:
                return coords

        # 기타 세부 지역은 Open-Meteo Geocoding API로 좌표 조회
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(
                    "https://geocoding-api.open-meteo.com/v1/search",
                    params={"name": loc, "count": 1, "language": "ko", "format": "json"},
                )
                if r.status_code == 200:
                    results = r.json().get("results") or []
                    if results:
                        top = results[0]
                        return float(top["latitude"]), float(top["longitude"]), top.get("name", loc)
        except Exception:
            pass
        return KNOWN_LOCATIONS["서울"]

    async def execute(self, location: str = "", **kwargs) -> Dict[str, Any]:
        lat, lon, display_name = await self._resolve_coords(location or settings.DEFAULT_LOCATION)
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(
                    "https://api.open-meteo.com/v1/forecast",
                    params={
                        "latitude": lat,
                        "longitude": lon,
                        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
                        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                        "timezone": "Asia/Seoul",
                        "forecast_days": 1,
                    },
                )
                resp.raise_for_status()
                data = resp.json()

            cur = data.get("current") or {}
            daily = data.get("daily") or {}

            temp = cur.get("temperature_2m")
            feels = cur.get("apparent_temperature")
            humidity = cur.get("relative_humidity_2m")
            wind = cur.get("wind_speed_10m")
            wcode = int(cur.get("weather_code", 0))
            condition = WMO_CODE_KR.get(wcode, f"기상코드({wcode})")
            obs_time = cur.get("time", "")

            t_max = (daily.get("temperature_2m_max") or [None])[0]
            t_min = (daily.get("temperature_2m_min") or [None])[0]
            rain_prob = (daily.get("precipitation_probability_max") or [None])[0]

            aq_cur = (await fetch_air_quality(lat, lon)).get("current") or {}
            pm10 = aq_cur.get("pm10")
            pm25 = aq_cur.get("pm2_5")
            dust_text = (
                f" 미세먼지 PM10 {pm10}µg/m³({grade_pm(pm10, 'pm10')}) · "
                f"초미세먼지 PM2.5 {pm25}µg/m³({grade_pm(pm25, 'pm2_5')})."
                if pm10 is not None or pm25 is not None
                else " 미세먼지 정보는 조회되지 않았습니다."
            )

            summary = (
                f"{display_name} 현재 날씨({obs_time} 기준): {condition}, "
                f"현재 기온 {temp}°C (체감 {feels}°C), 습도 {humidity}%, 풍속 {wind}km/h. "
                f"오늘 최고 {t_max}°C / 최저 {t_min}°C, 최대 강수 확률 {rain_prob}%."
                f"{dust_text} "
                f"[출처: Open-Meteo 실시간 기상 관측 · 대기질 모델(CAMS) 추정치]"
            )
            return {
                "status": "success",
                "location": display_name,
                "observed_at": obs_time,
                "condition": condition,
                "temperature_c": temp,
                "feels_like_c": feels,
                "humidity_percent": humidity,
                "wind_kmh": wind,
                "today_max_c": t_max,
                "today_min_c": t_min,
                "rain_probability_percent": rain_prob,
                "pm10": pm10,
                "pm10_grade": grade_pm(pm10, "pm10"),
                "pm2_5": pm25,
                "pm2_5_grade": grade_pm(pm25, "pm2_5"),
                "source": "Open-Meteo 실시간 기상 관측 · 대기질 모델(CAMS) 추정치",
                "message": summary,
            }
        except Exception as e:
            return {
                "status": "error",
                "location": display_name,
                "message": f"실시간 기상 API 조회에 실패했습니다({str(e)[:80]}). 기온을 임의로 추측하지 말고 조회 실패를 안내하십시오.",
            }

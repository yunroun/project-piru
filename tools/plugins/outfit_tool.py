"""
tools/plugins/outfit_tool.py
피루(Piru) 외출 코디 & 미세먼지 브리핑 도구 (outing_outfit_advisor)
- 외출 시간대(출발 시각 ~ 귀가 예상 시각)의 시간별 체감 기온·강수 확률·풍속·자외선과
  PM10/PM2.5 미세먼지 예보를 Open-Meteo에서 수치로 받아,
  옷차림 · 우산 · 마스크 · 자외선 차단 필요 여부를 규칙 기반으로 결정합니다.
- 판단은 결정론적 코드로 수행하므로 LLM이 기온·미세먼지를 추측하지 않습니다.
- `build_outing_advice()`는 능동 데몬(외출 일정 30분 전 알림)과 종합 브리핑에서도 재사용합니다.
"""

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import httpx

from core.config import settings
from tools.base import BaseTool
# 클래스가 아닌 모듈로 가져와야 레지스트리가 WeatherTool을 이 모듈에서 중복 등록하지 않습니다.
from tools.plugins import weather_tool as _wt


# 체감 기온(°C) 하한 → 권장 옷차림 (위에서부터 매칭)
OUTFIT_TABLE: Tuple[Tuple[float, str], ...] = (
    (28, "민소매·반팔·반바지·린넨 소재 (통기성 위주)"),
    (23, "반팔·얇은 셔츠·면바지"),
    (20, "얇은 가디건이나 긴팔 티셔츠·면바지/청바지"),
    (17, "얇은 니트·맨투맨·가디건·청바지"),
    (12, "자켓·가디건·야상·청바지"),
    (9, "트렌치코트·야상·니트·기모 바지"),
    (5, "코트·가죽자켓·히트텍·니트"),
    (-100, "패딩·두꺼운 코트·목도리·장갑·기모 이너"),
)

# Open-Meteo 지오코딩은 국내 지명/역 이름을 엉뚱한 곳(북한·동명 마을)으로 찾는 경우가 많아,
# 자주 쓰는 지역은 시 단위 좌표 테이블로 먼저 매칭합니다. (날씨 해상도상 시 단위면 충분)
SEOUL = (37.5665, 126.9780)
SEOUL_AREAS = (
    "강남", "강동", "강북", "강서", "관악", "광진", "구로", "금천", "노원", "도봉", "동대문", "동작",
    "마포", "서대문", "서초", "성동", "성북", "송파", "양천", "영등포", "용산", "은평", "종로", "중랑",
    "홍대", "신촌", "잠실", "여의도", "성수", "건대", "이태원", "명동", "광화문", "삼성역", "코엑스", "을지로",
)
KOREA_CITIES: Dict[str, Tuple[float, float, str]] = {
    "세종": (36.4800, 127.2890, "세종특별자치시"),
    "울산": (35.5384, 129.3114, "울산광역시"),
    "판교": (37.3947, 127.1112, "경기도 성남시 판교"),
    "분당": (37.3826, 127.1189, "경기도 성남시 분당"),
    "성남": (37.4200, 127.1265, "경기도 성남시"),
    "고양": (37.6584, 126.8320, "경기도 고양시"),
    "일산": (37.6584, 126.7700, "경기도 고양시 일산"),
    "용인": (37.2411, 127.1776, "경기도 용인시"),
    "안양": (37.3943, 126.9568, "경기도 안양시"),
    "부천": (37.5034, 126.7660, "경기도 부천시"),
    "화성": (37.1995, 126.8312, "경기도 화성시"),
    "평택": (36.9921, 127.1129, "경기도 평택시"),
    "의정부": (37.7381, 127.0337, "경기도 의정부시"),
    "춘천": (37.8813, 127.7298, "강원특별자치도 춘천시"),
    "강릉": (37.7519, 128.8761, "강원특별자치도 강릉시"),
    "원주": (37.3422, 127.9202, "강원특별자치도 원주시"),
    "청주": (36.6424, 127.4890, "충청북도 청주시"),
    "천안": (36.8151, 127.1139, "충청남도 천안시"),
    "전주": (35.8242, 127.1480, "전북특별자치도 전주시"),
    "여수": (34.7604, 127.6622, "전라남도 여수시"),
    "목포": (34.8118, 126.3922, "전라남도 목포시"),
    "포항": (36.0190, 129.3435, "경상북도 포항시"),
    "경주": (35.8562, 129.2247, "경상북도 경주시"),
    "창원": (35.2280, 128.6811, "경상남도 창원시"),
    "김해": (35.2285, 128.8894, "경상남도 김해시"),
    "해운대": (35.1631, 129.1635, "부산광역시 해운대구"),
    "서귀포": (33.2541, 126.5600, "제주특별자치도 서귀포시"),
    "가평": (37.8315, 127.5105, "경기도 가평군"),
    "양평": (37.4917, 127.4875, "경기도 양평군"),
    "속초": (38.2070, 128.5918, "강원특별자치도 속초시"),
    "안동": (36.5684, 128.7294, "경상북도 안동시"),
    "구미": (36.1195, 128.3446, "경상북도 구미시"),
    "진주": (35.1800, 128.1076, "경상남도 진주시"),
    "통영": (34.8544, 128.4331, "경상남도 통영시"),
    "거제": (34.8806, 128.6211, "경상남도 거제시"),
    "군산": (35.9676, 126.7369, "전북특별자치도 군산시"),
    "익산": (35.9483, 126.9577, "전북특별자치도 익산시"),
    "순천": (34.9507, 127.4872, "전라남도 순천시"),
}

SNOW_CODES ={71, 73, 75, 77, 85, 86}
RAIN_CODES = {51, 53, 55, 61, 63, 65, 80, 81, 82, 95, 96, 99}
ONLINE_HINTS = ("zoom", "meet.google", "teams", "온라인", "화상", "webex", "discord", "http://", "https://")


def outfit_for(temp_c: float) -> str:
    for lower, outfit in OUTFIT_TABLE:
        if temp_c >= lower:
            return outfit
    return OUTFIT_TABLE[-1][1]


def is_physical_location(location: str) -> bool:
    """캘린더 일정 장소가 실제 외출 장소인지(온라인 회의 링크가 아닌지) 판단합니다."""
    loc = (location or "").strip().lower()
    return bool(loc) and not any(h in loc for h in ONLINE_HINTS)


async def _geocode(name: str) -> Optional[Tuple[float, float, str]]:
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": name, "count": 5, "language": "ko", "format": "json", "countryCode": "KR"},
            )
            if r.status_code == 200:
                for top in r.json().get("results") or []:
                    # 동명 마을·골짜기 오매칭을 막기 위해 시·군·구 소재지/행정구역 결과만 신뢰
                    if str(top.get("feature_code", "")) in ADMIN_FEATURE_CODES:
                        return float(top["latitude"]), float(top["longitude"]), top.get("name", name)
    except Exception:
        pass
    return None


ADMIN_FEATURE_CODES = {"PPLC", "PPLA", "PPLA2", "PPLA3", "ADM1", "ADM2", "ADM3"}


async def resolve_location(location: str) -> Tuple[float, float, str, bool]:
    """(위도, 경도, 표시명, 요청 장소를 정확히 찾았는지) 반환. 못 찾으면 기본 지역으로 폴백합니다."""
    loc = (location or "").strip()
    if loc:
        # 구체적인 지명(해운대, 서귀포 등)이 광역 지명(부산, 제주)보다 먼저 매칭되도록 도시 테이블 우선
        for key, coords in KOREA_CITIES.items():
            if key in loc:
                return coords[0], coords[1], coords[2], True
        for key, coords in _wt.KNOWN_LOCATIONS.items():
            if key in loc:
                return coords[0], coords[1], coords[2], True
        for area in SEOUL_AREAS:
            if area in loc:
                return SEOUL[0], SEOUL[1], f"서울 {area}", True
        # "강남역 스타벅스", "서울 마포구 ..." 같은 일정 장소는 전체 → 앞 단어 순으로 시도
        candidates: List[str] = [loc]
        tokens = [t for t in loc.replace(",", " ").split() if len(t) >= 2]
        for t in tokens[:2]:
            base = t[:-1] if t.endswith("도") and len(t) >= 3 else t  # '거제도' → '거제'
            candidates += [t, f"{base}시", f"{base}군"]
        for cand in candidates:
            hit = await _geocode(cand)
            if hit:
                return hit[0], hit[1], hit[2], True
    default = settings.DEFAULT_LOCATION or "서울특별시"
    lat, lon, name = await _wt.WeatherTool()._resolve_coords(default)
    return lat, lon, name, not loc


def _hour_keys(start: datetime, hours: int) -> List[str]:
    base = start.replace(minute=0, second=0, microsecond=0)
    return [(base + timedelta(hours=i)).strftime("%Y-%m-%dT%H:00") for i in range(max(1, hours))]


def _pick(hourly: Dict[str, Any], field: str, keys: List[str]) -> List[float]:
    times = hourly.get("time") or []
    values = hourly.get(field) or []
    index = {t: i for i, t in enumerate(times)}
    out = []
    for k in keys:
        i = index.get(k)
        if i is not None and i < len(values) and values[i] is not None:
            out.append(float(values[i]))
    return out


async def build_outing_advice(
    location: str = "",
    depart_at: Optional[datetime] = None,
    duration_hours: int = 3,
) -> Dict[str, Any]:
    """외출 시간대 날씨·미세먼지를 수집해 옷차림/우산/마스크 조언을 구조화된 dict로 반환합니다."""
    now = datetime.now()
    depart = depart_at or now
    if depart < now - timedelta(hours=1):
        depart = now
    duration = max(1, min(int(duration_hours or 3), 14))
    lat, lon, display_name, exact = await resolve_location(location)

    days_needed = (((depart + timedelta(hours=duration)).date() - now.date()).days) + 1
    forecast_days = max(1, min(days_needed, 5))

    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "hourly": "temperature_2m,apparent_temperature,precipitation_probability,weather_code,wind_speed_10m,uv_index",
                    "daily": "temperature_2m_max,temperature_2m_min",
                    "timezone": "Asia/Seoul",
                    "forecast_days": forecast_days,
                },
            )
            resp.raise_for_status()
            wx = resp.json()
    except Exception as e:
        return {
            "status": "error",
            "location": display_name,
            "message": f"외출 날씨 예보 조회에 실패했습니다({str(e)[:80]}). 기온·미세먼지를 추측하지 말고 조회 실패를 안내하십시오.",
        }

    aq = await _wt.fetch_air_quality(lat, lon, forecast_days)
    keys = _hour_keys(depart, duration)
    hourly = wx.get("hourly") or {}
    temps = _pick(hourly, "temperature_2m", keys)
    feels = _pick(hourly, "apparent_temperature", keys)
    rain_probs = _pick(hourly, "precipitation_probability", keys)
    codes = {int(c) for c in _pick(hourly, "weather_code", keys)}
    winds = _pick(hourly, "wind_speed_10m", keys)
    uvs = _pick(hourly, "uv_index", keys)
    aq_hourly = (aq or {}).get("hourly") or {}
    pm10s = _pick(aq_hourly, "pm10", keys)
    pm25s = _pick(aq_hourly, "pm2_5", keys)

    if not temps:
        return {
            "status": "error",
            "location": display_name,
            "message": "요청한 외출 시간대의 예보 데이터가 없습니다(예보 범위 밖). 시간을 다시 확인해 주십시오.",
        }

    # 해당 날짜의 일교차 (출발일 기준)
    daily = wx.get("daily") or {}
    day_times = daily.get("time") or []
    day_key = depart.strftime("%Y-%m-%d")
    day_idx = day_times.index(day_key) if day_key in day_times else 0
    maxes = daily.get("temperature_2m_max") or []
    mins = daily.get("temperature_2m_min") or []
    t_max = maxes[day_idx] if day_idx < len(maxes) else None
    t_min = mins[day_idx] if day_idx < len(mins) else None
    day_range = round(t_max - t_min, 1) if (t_max is not None and t_min is not None) else None

    feels_min = min(feels) if feels else min(temps)
    feels_max = max(feels) if feels else max(temps)
    rain_max = max(rain_probs) if rain_probs else None
    wind_max = max(winds) if winds else None
    uv_max = max(uvs) if uvs else None
    pm10_max = max(pm10s) if pm10s else None
    pm25_max = max(pm25s) if pm25s else None

    tips: List[str] = []

    # 1) 옷차림: 외출 중 가장 추운 체감 기온 기준
    outfit = outfit_for(feels_min)
    tips.append(f"👕 옷차림: {outfit}")
    if day_range is not None and day_range >= 10:
        tips.append(f"🧥 일교차 {day_range}°C로 큽니다. 벗고 입기 쉬운 겉옷을 겹쳐 입으세요.")
    elif feels_max - feels_min >= 6:
        tips.append(f"🧥 외출 중 체감 기온이 {feels_min:.0f}~{feels_max:.0f}°C로 변합니다. 얇은 겉옷을 챙기세요.")

    # 2) 우산 / 눈
    if codes & SNOW_CODES:
        tips.append("❄️ 눈 예보가 있습니다. 우산과 미끄럼 방지 신발을 챙기세요.")
        umbrella = "필수"
    elif rain_max is not None and (rain_max >= 60 or (codes & RAIN_CODES and rain_max >= 40)):
        tips.append(f"☔ 강수 확률 최대 {rain_max:.0f}% — 장우산을 꼭 챙기세요.")
        umbrella = "필수"
    elif rain_max is not None and rain_max >= 30:
        tips.append(f"🌂 강수 확률 최대 {rain_max:.0f}% — 접이식 우산을 가방에 넣어 두세요.")
        umbrella = "권장"
    else:
        umbrella = "불필요"

    # 3) 마스크 (PM10 / PM2.5 중 더 나쁜 등급)
    g10 = _wt.grade_pm(pm10_max, "pm10")
    g25 = _wt.grade_pm(pm25_max, "pm2_5")
    worst = max((g for g in (g10, g25) if g in _wt.GRADE_RANK), key=lambda g: _wt.GRADE_RANK[g], default="정보 없음")
    if worst == "매우나쁨":
        mask = "필수(KF94)"
        tips.append("😷 미세먼지 '매우나쁨' — KF94 마스크 필수, 야외 활동은 최소화하세요.")
    elif worst == "나쁨":
        mask = "권장(KF80 이상)"
        tips.append("😷 미세먼지 '나쁨' — KF80 이상 마스크를 착용하세요.")
    elif worst == "보통":
        mask = "선택"
    elif worst == "좋음":
        mask = "불필요"
    else:
        mask = "정보 없음"

    # 4) 바람 · 자외선
    if wind_max is not None and wind_max >= 30:
        tips.append(f"💨 바람이 강합니다(최대 {wind_max:.0f}km/h). 체감 온도가 더 낮게 느껴질 수 있어요.")
    if uv_max is not None and uv_max >= 6:
        tips.append(f"🧴 자외선 지수 최대 {uv_max:.0f}(높음) — 선크림·모자를 챙기세요.")

    window_label = f"{depart.strftime('%m/%d %H:%M')}부터 약 {duration}시간"
    loc_note = "" if exact else f" (요청 장소 '{location}'의 좌표를 찾지 못해 기본 지역 기준)"
    pm_text = (
        f"PM10 최대 {pm10_max:.0f}µg/m³({g10}) · PM2.5 최대 {pm25_max:.0f}µg/m³({g25})"
        if pm10_max is not None and pm25_max is not None
        else "미세먼지 예보 조회 실패"
    )
    def _rng(lo: float, hi: float) -> str:
        return f"{lo:.0f}" if round(lo) == round(hi) else f"{lo:.0f}~{hi:.0f}"

    temp_line = f"- 기온 {_rng(min(temps), max(temps))}°C (체감 {_rng(feels_min, feels_max)}°C)"
    if day_range is not None:
        temp_line += f", 일교차 {day_range}°C"
    rain_line = (
        f"- 강수 확률 최대 {rain_max:.0f}% · 우산 {umbrella}" if rain_max is not None else f"- 우산 {umbrella}"
    )
    message = "\n".join([
        f"[외출 코디 브리핑] {display_name}{loc_note} · {window_label}",
        temp_line,
        rain_line,
        f"- {pm_text} · 마스크 {mask}",
        *tips,
        "[출처: Open-Meteo 시간별 예보 · 대기질 모델(CAMS) 추정치]",
    ])

    return {
        "status": "success",
        "location": display_name,
        "location_exact": exact,
        "window_start": depart.strftime("%Y-%m-%d %H:%M"),
        "duration_hours": duration,
        "temp_range_c": [min(temps), max(temps)],
        "feels_like_range_c": [feels_min, feels_max],
        "daily_temp_range_c": day_range,
        "rain_probability_max": rain_max,
        "umbrella": umbrella,
        "pm10_max": pm10_max,
        "pm10_grade": g10,
        "pm2_5_max": pm25_max,
        "pm2_5_grade": g25,
        "mask": mask,
        "wind_max_kmh": wind_max,
        "uv_index_max": uv_max,
        "outfit": outfit,
        "tips": tips,
        "message": message,
    }


def parse_depart_time(depart_time: str, now: Optional[datetime] = None) -> Optional[datetime]:
    """'15:30', '2026-12-03 15:30', '2026-12-03T15:30' 형식을 datetime으로 변환합니다.
    시각만 주어졌고 이미 지났다면 내일 같은 시각으로 해석합니다."""
    raw = (depart_time or "").strip()
    if not raw:
        return None
    now = now or datetime.now()
    try:
        return datetime.fromisoformat(raw.replace(" ", "T"))
    except ValueError:
        pass
    try:
        hh, mm = raw.split(":")[:2]
        dt = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        if dt < now - timedelta(minutes=30):
            dt += timedelta(days=1)
        return dt
    except Exception:
        return None


class OutingOutfitTool(BaseTool):
    @property
    def name(self) -> str:
        return "outing_outfit_advisor"

    @property
    def description(self) -> str:
        return (
            "외출 시간대의 시간별 체감 기온·일교차·강수 확률·바람·자외선과 미세먼지(PM10/PM2.5) 예보를 종합해 "
            "옷차림, 우산, 마스크, 선크림 필요 여부를 정확한 수치 기반으로 판단합니다. "
            "'뭐 입고 나가지?', '우산 챙겨야 해?', '마스크 써야 해?', '3시에 나가는데 옷 추천해줘' 같은 질문에 사용하십시오."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "location": {
                    "type": "string",
                    "description": "외출 장소/지역 (예: '강남역', '부산'). 생략 시 기본 지역.",
                },
                "depart_time": {
                    "type": "string",
                    "description": "출발 시각 'HH:MM' 또는 'YYYY-MM-DD HH:MM'. 생략 시 지금.",
                },
                "duration_hours": {
                    "type": "integer",
                    "description": "외출 예상 시간(시간 단위, 1~14). 생략 시 3시간.",
                },
            },
            "required": [],
        }

    async def execute(self, location: str = "", depart_time: str = "", duration_hours: int = 3, **kwargs) -> Dict[str, Any]:
        depart = parse_depart_time(depart_time)
        if depart_time and depart is None:
            return {"status": "error", "message": f"출발 시각 '{depart_time}'을 해석하지 못했습니다. 'HH:MM' 형식으로 알려주세요."}
        return await build_outing_advice(location=location, depart_at=depart, duration_hours=duration_hours)

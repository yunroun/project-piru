"""
core/permissions.py
피루(Piru) 접점별 세분화 권한 정책 (Permission Tiers) 엔진입니다.
- 접점(PC 로컬 / 사설망 모바일 / 외부 원격 / 메신저 브리지 / 자동 트리거)별로
  3단계 권한 등급(`read_only` < `standard` < `full`)을 차등 적용합니다.
- 권한 정책 변경(승격/하향)은 오직 PC 로컬(`pc_local`)에서만 허용해 원격 자가 권한 상승을 원천 차단합니다.
"""

from __future__ import annotations

import ipaddress
import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

KST = timezone(timedelta(hours=9))
DEFAULT_POLICY_PATH = Path(__file__).resolve().parent.parent / "data" / "permission_policy.json"

TIER_LEVELS: Dict[str, int] = {
    "read_only": 1,
    "standard": 2,
    "full": 3,
}

TIER_LABELS: Dict[str, str] = {
    "read_only": "읽기 전용 (read_only)",
    "standard": "일반 실행 (standard)",
    "full": "전체 권한 (full)",
}

SURFACE_LABELS: Dict[str, str] = {
    "pc_local": "PC 로컬 (직접 접속)",
    "mobile_lan": "모바일 · 사설망/VPN",
    "remote_external": "외부 원격 접속",
    "messenger_bridge": "텔레그램 · 디스코드 브리지",
    "automation": "위치·스케줄 자동 트리거",
}

DEFAULT_SURFACE_TIERS: Dict[str, str] = {
    "pc_local": "full",
    "mobile_lan": "standard",
    "remote_external": "read_only",
    "messenger_bridge": "standard",
    "automation": "standard",
}

# 순수 읽기 전용 도구 목록
READ_ONLY_TOOLS = {
    "get_current_datetime",
    "weather_tool",
    "phone_battery_status",
    "galaxy_health_briefing",
    "pc_health_monitor",
    "llm_monitor",
    "outing_outfit_advisor",
    "conversation_history",
}

# 지금 PC 화면을 캡처하는 도구: 조회 성격이어도 외부 원격(read_only)에는 노출하지 않음 (최소 standard)
LIVE_CAPTURE_TOOLS = {"screen_reader"}

# 다중 액션 도구에서 읽기 전용으로 인정되는 action 값
READ_ONLY_ACTIONS = {
    "list", "get", "read", "search", "status", "summary", "check",
    "today", "upcoming", "diff", "log", "inspect", "preview", "verify",
    "failovers", "health", "recent", "report", "stats", "fetch_url",
    "view", "show", "info", "audit", "list_files", "get_events", "list_notes",
    "search_notes", "list_cards", "get_quiz", "list_layouts",
}

# 고위험(full 등급 필수) 도구 및 액션 매핑
HIGH_RISK_TOOL_ACTIONS: Dict[str, set] = {
    "pc_controller": {
        "send_kakaotalk_message", "shutdown", "restart", "sleep", "lock",
        "run_command", "kill_process", "close_app",
    },
    "email_assistant": {"send"},
    "github_assistant": {"commit_and_push", "create_issue", "push"},
    "file_organizer": {"organize", "undo"},
    "google_calendar": {"delete"},
    "plugin_manager": {"scaffold", "remove_scaffold"},
    "data_backup": {"restore"},
    "mcp_manager": {"reload", "call_tool"},
    "permission_policy": {"set_policy", "reset"},
}


def is_loopback_host(host: Optional[str]) -> bool:
    h = (host or "").strip().lower()
    if not h:
        return True
    if h in ("localhost", "127.0.0.1", "::1", "testclient"):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


_LAN_AND_VPN_V4_NETS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("100.64.0.0/10"),  # Tailscale CGNAT
)
_LAN_V6_NETS = (
    ipaddress.IPv6Network("fc00::/7"),
    ipaddress.IPv6Network("fe80::/10"),
)


def is_private_or_tailscale_host(host: Optional[str]) -> bool:
    h = (host or "").strip().lower()
    if not h:
        return False
    if is_loopback_host(h) or h == TAILSCALE_PROXY_HOST:
        return True
    try:
        ip = ipaddress.ip_address(h)
        if isinstance(ip, ipaddress.IPv4Address):
            return any(ip in net for net in _LAN_AND_VPN_V4_NETS)
        return any(ip in net for net in _LAN_V6_NETS)
    except ValueError:
        return False


# Tailscale Serve 등 로컬 리버스 프록시가 붙이는 헤더 (있으면 127.0.0.1 접속이라도 실제로는 다른 기기)
_PROXY_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded", "tailscale-user-login", "tailscale-user-name")
TAILSCALE_PROXY_HOST = "tailscale-proxy"


def resolve_client_host(peer_host: Optional[str], headers: Any = None) -> str:
    """요청의 실제 접속 주소를 반환합니다.
    - 직접 접속이면 소켓 주소 그대로
    - 로컬 프록시(Tailscale Serve 등)를 거친 요청이면 전달 헤더의 원래 주소
      (주소를 알 수 없으면 Tailscale 헤더 유무로 'tailscale-proxy' 또는 'proxied'를 반환 → 절대 loopback으로 보지 않음)"""
    peer = (peer_host or "").strip()
    if not is_loopback_host(peer) or headers is None:
        return peer
    try:
        get = headers.get
        present = [h for h in _PROXY_HEADERS if get(h)]
    except Exception:
        return peer
    if not present:
        return peer
    forwarded_ip = (get("x-forwarded-for") or "").split(",")[0].strip() or (get("x-real-ip") or "").strip()
    if forwarded_ip and not is_loopback_host(forwarded_ip):
        return forwarded_ip
    if get("tailscale-user-login") or get("tailscale-user-name"):
        return TAILSCALE_PROXY_HOST
    return "proxied"


def classify_tool_risk(tool_name: str, tool_args: Optional[Dict[str, Any]] = None) -> str:
    """도구와 인자를 분석해 요구 권한 등급('read_only' | 'standard' | 'high_risk')을 반환합니다."""
    t_name = (tool_name or "").strip().lower()
    args = tool_args or {}
    action = str(args.get("action", "")).strip().lower()

    # 범용 스크립트 실행기는 인자와 무관하게 항상 고위험 (full 등급 + 아래 check의 pc_local 조건)
    if t_name == "script_runner":
        return "high_risk"

    if t_name in HIGH_RISK_TOOL_ACTIONS:
        if action in HIGH_RISK_TOOL_ACTIONS[t_name]:
            return "high_risk"

    # 외부 MCP 원격 도구(mcp_*)는 기본 standard (단, delete/send/exec 성격 이름은 high_risk)
    if t_name.startswith("mcp_") and t_name != "mcp_manager":
        if any(k in t_name for k in ("delete", "remove", "drop", "exec", "shell", "send", "push", "write")):
            return "high_risk"
        if any(k in t_name for k in ("read", "get", "list", "search", "status", "query")):
            return "read_only"
        return "standard"

    if t_name in LIVE_CAPTURE_TOOLS:
        return "standard"

    if t_name in READ_ONLY_TOOLS:
        return "read_only"

    if action and action in READ_ONLY_ACTIONS:
        return "read_only"

    return "standard"


def required_tier_for_risk(risk: str) -> str:
    if risk == "high_risk":
        return "full"
    if risk == "standard":
        return "standard"
    return "read_only"


class PermissionManager:
    """접점별 권한 정책을 영구 저장하고 세션별 도구 실행 권한을 검증하는 매니저"""

    def __init__(self, policy_path: Optional[Path] = None):
        self.policy_path = Path(policy_path) if policy_path else DEFAULT_POLICY_PATH
        self._lock = threading.Lock()
        self._surface_tiers: Dict[str, str] = dict(DEFAULT_SURFACE_TIERS)
        self._session_hosts: Dict[str, str] = {}
        self._session_surfaces: Dict[str, str] = {}
        self._recent_denials: List[Dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        try:
            if self.policy_path.exists():
                raw = json.loads(self.policy_path.read_text(encoding="utf-8"))
                saved = raw.get("surface_tiers") or {}
                for surf, tier in saved.items():
                    if surf in DEFAULT_SURFACE_TIERS and tier in TIER_LEVELS:
                        self._surface_tiers[surf] = tier
        except Exception:
            pass

    def _save(self) -> None:
        try:
            self.policy_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "updated_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
                "surface_tiers": self._surface_tiers,
            }
            self.policy_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def register_session(self, session_id: str, client_host: Optional[str] = None) -> str:
        """클라이언트 IP와 세션 식별자를 기반으로 접점(surface)을 판별해 등록합니다."""
        sid = (session_id or "default").strip()
        host = (client_host or "").strip()
        surface = self._infer_surface(sid, host)
        with self._lock:
            if host:
                self._session_hosts[sid] = host
            self._session_surfaces[sid] = surface
        return surface

    def _infer_surface(self, session_id: str, client_host: str = "") -> str:
        # 1) 네트워크 너머 요청은 기기 이름과 무관하게 접속 주소로만 판정합니다.
        #    (원격에서 session_id를 'pc_voice'·'telegram_x' 등으로 위장해 권한을 올리는 것 차단)
        if client_host and not is_loopback_host(client_host):
            return "mobile_lan" if is_private_or_tailscale_host(client_host) else "remote_external"

        # 2) 이 PC 안에서 온 호출(로컬 클라이언트·브리지·자동 트리거)만 이름으로 세분화합니다.
        sid_l = (session_id or "").strip().lower()
        if sid_l.startswith(("telegram", "discord")):
            return "messenger_bridge"
        if sid_l.startswith(("geofence", "proactive", "routine_auto", "cron")):
            return "automation"
        if any(k in sid_l for k in ("remote", "external", "guest")):
            return "remote_external"
        if any(k in sid_l for k in ("mobile", "phone", "watch", "pwa", "android", "ios")):
            return "mobile_lan"
        return "pc_local"

    def resolve_surface(self, session_id: str) -> str:
        sid = (session_id or "default").strip()
        with self._lock:
            if sid in self._session_surfaces:
                return self._session_surfaces[sid]
            host = self._session_hosts.get(sid, "")
        return self._infer_surface(sid, host)

    def get_session_tier(self, session_id: str) -> Tuple[str, str]:
        surface = self.resolve_surface(session_id)
        with self._lock:
            tier = self._surface_tiers.get(surface, "read_only")
        return surface, tier

    def check(
        self,
        session_id: str,
        tool_name: str,
        tool_args: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """세션의 접점 권한으로 해당 도구 호출이 허용되는지 검사합니다."""
        surface, current_tier = self.get_session_tier(session_id)
        risk = classify_tool_risk(tool_name, tool_args)
        req_tier = required_tier_for_risk(risk)

        # 정책 변경(permission_policy set_policy/reset)은 오직 pc_local에서만 허용.
        # pc_local에서는 등급과 무관하게 항상 허용 → pc_local을 낮춰도 스스로 잠기지 않음
        if tool_name == "permission_policy" and risk == "high_risk":
            allowed = surface == "pc_local"
            reason = "" if allowed else "권한 정책 변경은 보안상 PC 로컬(pc_local)에서만 수행할 수 있습니다."
        elif (tool_name or "").strip().lower() == "script_runner":
            # 기능 스위치(PIRU_SCRIPT_RUNNER) + PC 로컬 + full 세 조건을 모두 만족해야 함.
            # 모바일·원격을 full로 올려도 허용하지 않음 (등급 승격으로 우회 불가)
            from core.script_gate import is_enabled
            if not is_enabled():
                allowed, reason = False, "범용 스크립트 실행기는 꺼져 있습니다 (PIRU_SCRIPT_RUNNER=off)."
            elif surface != "pc_local" or current_tier != "full":
                allowed, reason = False, "범용 스크립트 실행은 PC 로컬(pc_local) 접점의 전체 권한(full)에서만 허용됩니다."
            else:
                allowed, reason = True, ""
        else:
            allowed = TIER_LEVELS.get(current_tier, 1) >= TIER_LEVELS.get(req_tier, 3)
            reason = "" if allowed else (
                f"현재 접점 `{SURFACE_LABELS.get(surface, surface)}`의 권한 등급은 "
                f"**{TIER_LABELS.get(current_tier, current_tier)}**이며, "
                f"`{tool_name}`({risk}) 실행에는 **{TIER_LABELS.get(req_tier, req_tier)}** 이상이 필요합니다."
            )

        if not allowed:
            entry = {
                "ts_kst": datetime.now(KST).isoformat(timespec="seconds"),
                "session_id": session_id,
                "surface": surface,
                "current_tier": current_tier,
                "tool_name": tool_name,
                "action": str((tool_args or {}).get("action", "")),
                "required_tier": req_tier,
                "reason": reason,
            }
            with self._lock:
                self._recent_denials.insert(0, entry)
                del self._recent_denials[50:]

        return {
            "allowed": allowed,
            "session_id": session_id,
            "surface": surface,
            "surface_label": SURFACE_LABELS.get(surface, surface),
            "current_tier": current_tier,
            "risk": risk,
            "required_tier": req_tier,
            "reason": reason,
            "block_message": (
                f"🔒 **접점 권한 제한으로 실행이 차단되었습니다**\n"
                f"- {reason}\n"
                f"- 고위험 제어는 PC 로컬에서 직접 실행하시거나, PC 로컬에서 접점 권한 정책을 조정해 주세요."
                if not allowed
                else ""
            ),
        }

    def set_surface_tier(self, surface: str, tier: str) -> Dict[str, Any]:
        """특정 접점의 권한 등급을 변경하고 영구 저장합니다."""
        surf = (surface or "").strip().lower()
        t = (tier or "").strip().lower()
        if surf not in DEFAULT_SURFACE_TIERS:
            raise ValueError(f"알 수 없는 접점입니다: '{surface}' (허용: {', '.join(DEFAULT_SURFACE_TIERS.keys())})")
        if t not in TIER_LEVELS:
            raise ValueError(f"알 수 없는 권한 등급입니다: '{tier}' (허용: read_only, standard, full)")
        with self._lock:
            prev = self._surface_tiers.get(surf)
            self._surface_tiers[surf] = t
            self._save()
        return {
            "status": "success",
            "surface": surf,
            "surface_label": SURFACE_LABELS.get(surf, surf),
            "previous_tier": prev,
            "new_tier": t,
            "message": f"접점 '{SURFACE_LABELS.get(surf, surf)}'의 권한 등급을 `{prev}` → `{t}`로 변경했습니다.",
        }

    def reset_defaults(self) -> Dict[str, Any]:
        with self._lock:
            self._surface_tiers = dict(DEFAULT_SURFACE_TIERS)
            self._save()
        return {
            "status": "success",
            "surface_tiers": dict(self._surface_tiers),
            "message": "모든 접점 권한 정책을 기본값으로 초기화했습니다.",
        }

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            policies = [
                {
                    "surface": surf,
                    "label": SURFACE_LABELS.get(surf, surf),
                    "tier": tier,
                    "tier_label": TIER_LABELS.get(tier, tier),
                }
                for surf, tier in self._surface_tiers.items()
            ]
            sessions = [
                {
                    "session_id": sid,
                    "surface": surf,
                    "host": self._session_hosts.get(sid, ""),
                    "tier": self._surface_tiers.get(surf, "read_only"),
                }
                for sid, surf in sorted(self._session_surfaces.items())
            ]
            denials = list(self._recent_denials[:20])
        return {
            "status": "success",
            "policies": policies,
            "surface_tiers": dict(self._surface_tiers),
            "active_sessions": sessions,
            "recent_denials": denials,
            "denial_count": len(denials),
        }


# 중앙 싱글톤 인스턴스
permission_manager = PermissionManager()

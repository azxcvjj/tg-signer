import asyncio
import json
import logging
import math
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx

from tg_signer.sign_record_store import DailyTaskResult

logger = logging.getLogger("tg-signer")
# Bot tokens are part of Telegram API URLs; keep transport loggers from exposing them.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

SETTINGS_FILENAME = "signer_notification.json"
BOT_TOKEN_ENV = "TG_SIGNER_NOTIFY_BOT_TOKEN"
CHAT_ID_ENV = "TG_SIGNER_NOTIFY_CHAT_ID"
DEFAULT_SUCCESS_KEYWORDS = ["签到成功", "今日已签到", "已经签到", "签到过了"]


@dataclass
class SignNotificationSettings:
    success_keywords: list[str] = field(
        default_factory=lambda: list(DEFAULT_SUCCESS_KEYWORDS)
    )
    confirmation_timeout: float = 10
    daily_summary_enabled: bool = False
    daily_summary_time: str = "08:00"
    immediate_failure_alert: bool = False

    def normalized(self) -> "SignNotificationSettings":
        keywords = []
        for keyword in self.success_keywords:
            cleaned = str(keyword).strip()
            if cleaned and cleaned not in keywords:
                keywords.append(cleaned)
        if not keywords:
            raise ValueError("至少需要配置一个成功关键词")
        timeout = float(self.confirmation_timeout)
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError("成功确认等待时间不能小于 0")
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", self.daily_summary_time):
            raise ValueError("每日汇总时间必须为 HH:MM 格式")
        return SignNotificationSettings(
            success_keywords=keywords,
            confirmation_timeout=timeout,
            daily_summary_enabled=bool(self.daily_summary_enabled),
            daily_summary_time=self.daily_summary_time,
            immediate_failure_alert=bool(self.immediate_failure_alert),
        )


class SignNotificationSettingsStore:
    def __init__(self, workdir: str | Path):
        self.workdir = Path(workdir).expanduser()
        self.workdir.mkdir(parents=True, exist_ok=True)

    @property
    def path(self) -> Path:
        return self.workdir / SETTINGS_FILENAME

    def load(self) -> SignNotificationSettings:
        if not self.path.is_file():
            return SignNotificationSettings()
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            return SignNotificationSettings(
                success_keywords=payload.get(
                    "success_keywords", DEFAULT_SUCCESS_KEYWORDS
                ),
                confirmation_timeout=payload.get("confirmation_timeout", 10),
                daily_summary_enabled=payload.get("daily_summary_enabled", False),
                daily_summary_time=payload.get("daily_summary_time", "08:00"),
                immediate_failure_alert=payload.get("immediate_failure_alert", False),
            ).normalized()
        except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
            logger.warning("读取签到通知设置失败，使用默认值: %s", exc)
            return SignNotificationSettings()

    def save(self, settings: SignNotificationSettings) -> SignNotificationSettings:
        normalized = settings.normalized()
        payload = {"version": 1, **asdict(normalized)}
        temp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        temp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temp_path.replace(self.path)
        return normalized


class TelegramBotNotifier:
    def __init__(self, *, proxy: str | None = None):
        self.token = (os.environ.get(BOT_TOKEN_ENV) or "").strip()
        self.chat_id = (os.environ.get(CHAT_ID_ENV) or "").strip()
        self.proxy = (
            proxy if proxy is not None else (os.environ.get("TG_PROXY") or None)
        )
        from .networking import http_proxy_routes

        self._proxy_routes = http_proxy_routes(
            proxy if proxy is not None else "telegram"
        )

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id)

    async def send(self, text: str) -> bool:
        if not self.configured:
            return False
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        if len(text) > 4000:
            text = f"{text[:3950]}\n…内容过长已截断"
        for attempt in range(3):
            route = self._proxy_routes[attempt % len(self._proxy_routes)]
            client_kwargs = {"timeout": 10.0, "trust_env": False}
            if route:
                client_kwargs["proxy"] = route
            try:
                async with httpx.AsyncClient(**client_kwargs) as client:
                    response = await client.post(
                        url,
                        data={"chat_id": self.chat_id, "text": text},
                    )
                if response.is_success:
                    data = response.json()
                    if data.get("ok") is True:
                        return True
                description = "Telegram Bot API 返回失败"
                try:
                    description = response.json().get("description", description)
                except (ValueError, TypeError):
                    pass
                logger.warning("发送 TG Bot 通知失败: %s", description)
            except (httpx.HTTPError, OSError) as exc:
                logger.warning("发送 TG Bot 通知失败: %s", exc.__class__.__name__)
            if attempt == 0:
                await asyncio.sleep(1)
        return False

    async def send_test(self) -> bool:
        return await self.send("✅ TG Signer 测试通知发送成功")

    async def send_failure(self, result: DailyTaskResult) -> bool:
        reason = result.error_message or "未匹配成功关键词"
        return await self.send(
            "❌ 签到失败\n\n"
            f"账号：{result.account}\n"
            f"任务：{result.task_name}\n"
            f"原因：{reason}\n"
            f"时间：{result.finished_at}"
        )


def format_daily_summary(
    run_date: str,
    expected_tasks: list[tuple[str, str]],
    results: list[DailyTaskResult],
) -> str:
    result_by_key = {(item.account, item.task_name): item for item in results}
    all_keys = sorted(set(expected_tasks) | set(result_by_key))
    success_count = sum(
        result_by_key.get(key) is not None and result_by_key[key].status == "success"
        for key in all_keys
    )
    failed = [
        result_by_key[key]
        for key in all_keys
        if result_by_key.get(key) is not None and result_by_key[key].status == "failed"
    ]
    pending = [key for key in all_keys if key not in result_by_key]
    lines = [
        f"📊 {run_date} 签到汇总",
        "",
        f"总任务：{len(all_keys)}",
        f"✅ 成功：{success_count}",
        f"❌ 失败：{len(failed)}",
        f"⏳ 未执行：{len(pending)}",
    ]
    if failed:
        lines.extend(["", "异常任务："])
        for item in failed:
            lines.append(
                f"- [{item.account}] {item.task_name}："
                f"{item.error_message or '未匹配成功关键词'}"
            )
    return "\n".join(lines)

import json
import os
from pathlib import Path
from typing import Callable, Dict

from nicegui import app, ui
from pydantic import TypeAdapter

from tg_signer.ai_tools import (
    DEFAULT_FALLBACK_IMAGE_TIMEOUT,
    DEFAULT_IMAGE_TIMEOUT,
    FALLBACK_API_KEY_ENV,
    OpenAIConfigManager,
)
from tg_signer.sign_notifications import (
    BOT_TOKEN_ENV,
    CHAT_ID_ENV,
    SignNotificationSettings,
    SignNotificationSettingsStore,
    TelegramBotNotifier,
)
from tg_signer.sign_record_store import SignRecordStore
from tg_signer.utils import get_now
from tg_signer.webui.data import (
    CONFIG_META,
    DEFAULT_LOG_FILE,
    DEFAULT_WORKDIR,
    LOG_DIR,
    ConfigKind,
    delete_config,
    get_workdir,
    list_log_files,
    list_task_names,
    load_config,
    load_logs,
    load_sign_records,
    load_user_infos,
    save_config,
)
from tg_signer.webui.interactive import InteractiveSignerConfig
from tg_signer.webui.schema_utils import clean_schema, parse_json_editor_content
from tg_signer.webui.task_manager import (
    TaskSpec,
    automation_task_manager,
    list_session_accounts,
    task_manager,
)

SIGNER_TEMPLATE: Dict[str, object] = {
    "chats": [
        {
            "chat_id": "@channel_or_user",
            "message_thread_id": None,
            "name": "示例任务",
            "delete_after": None,
            "actions": [{"action": 1, "text": "签到"}],
            "action_interval": 1,
        }
    ],
    "sign_at": "0 6 * * *",
    "random_seconds": 0,
    "sign_interval": 1,
}

MONITOR_TEMPLATE: Dict[str, object] = {
    "match_cfgs": [
        {
            "chat_id": "@channel_or_user",
            "rule": "contains",
            "rule_value": "关键词",
            "from_user_ids": None,
            "always_ignore_me": False,
            "default_send_text": "自动回复",
            "ai_reply": False,
            "ai_prompt": None,
            "send_text_search_regex": None,
            "send_text_template": None,
            "delete_after": None,
            "ignore_case": True,
            "forward_to_chat_id": None,
            "external_forwards": None,
            "push_via_server_chan": False,
            "server_chan_send_key": None,
        }
    ]
}

AUTOMATION_TEMPLATE: Dict[str, object] = {
    "rules": [
        {
            "id": "click_callback_button",
            "enabled": True,
            "triggers": [
                {
                    "type": "message",
                    "params": {
                        "chat_id": "@channel_or_group",
                        "from_user_ids": ["@bot_username"],
                    },
                }
            ],
            "filters": {"text_rule": "all"},
            "handlers": [
                {
                    "handler": "click_inline_button",
                    "params": {"text": "好運連連", "match": "contains"},
                }
            ],
            "vars": {},
        }
    ]
}


AUTH_CODE_ENV = "TG_SIGNER_GUI_AUTHCODE"
AUTH_STORAGE_KEY = "tg_signer_gui_auth_code"


class UIState:
    def __init__(self) -> None:
        self.workdir: Path = get_workdir(DEFAULT_WORKDIR)
        self.session_dir: Path = Path(
            os.environ.get("TG_SIGNER_SESSION_DIR", ".")
        ).expanduser()
        self.log_path: Path = DEFAULT_LOG_FILE
        self.log_limit: int = 200
        self.record_filter: str = ""

    def set_workdir(self, path_str: str) -> None:
        self.workdir = get_workdir(Path(path_str).expanduser())

    def set_session_dir(self, path_str: str) -> None:
        self.session_dir = Path(path_str).expanduser()

    def set_log_path(self, path_str: str) -> None:
        self.log_path = Path(path_str).expanduser()


state = UIState()


def pretty_json(data: Dict[str, object]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def notify_error(exc: Exception) -> None:
    ui.notify(f"{exc}", type="negative")


class BaseConfigBlock:
    def __init__(
        self,
        kind: ConfigKind,
        template: Dict[str, object],
    ):
        self.kind = kind
        self.template = template
        self.title = {
            "signer": "签到配置 (signer)",
            "monitor": "监控配置 (monitor)",
            "automation": "自动化配置 (automation)",
        }[kind]
        self.root_dir, self.cfg_cls = CONFIG_META[kind]
        with ui.card().classes("w-full shadow-md"):
            ui.label(self.title).classes("text-lg font-semibold")
            ui.label(f"目录: {self.root_dir}/<name>/config.json").classes(
                "text-sm text-gray-500"
            )
            with ui.row().classes("items-end w-full gap-3"):
                self.select = ui.select(
                    label="选择配置",
                    options=[],
                    with_input=True,
                    on_change=self.load_current,
                ).classes("min-w-[240px]")
                ui.button("重置", on_click=self.clear_selection).props("outline")
                self.name_input = ui.input(
                    label="保存为/新建名称",
                    placeholder="my_task",
                ).classes("min-w-[200px]")
                ui.button("使用示例", on_click=self.fill_template)
                self.setup_toolbar()

            # MonitorConfig schema causes json_editor to fail rendering due to "format": "uri" etc.
            # We need to clean the schema before passing it to the editor.
            schema = TypeAdapter(self.cfg_cls | None).json_schema()
            if self.kind in {"monitor", "automation"}:
                schema = clean_schema(schema)

            def on_change(e):
                self.editor.properties["content"] = e.content

            self.editor = ui.json_editor(
                {"content": {"json": None}},
                schema=schema,
                on_change=on_change,
            )
            self.selected_name: dict[str, str] = {"value": ""}

            with ui.row().classes("gap-2 items-center"):
                ui.button("刷新列表", on_click=self.refresh_options)
                ui.button("加载", on_click=self.load_current)
                ui.button("保存", color="primary", on_click=self.save_current)
                ui.button("删除", color="negative", on_click=self.delete_current)
            self.setup_footer()

    def clear_selection(self) -> None:
        self.select.value = None
        self.name_input.value = ""
        self.fill_template()
        self.selected_name["value"] = ""

    def setup_toolbar(self):
        """Override to add more buttons to the top toolbar"""
        pass

    def setup_footer(self):
        """Override to add more buttons to the bottom footer"""
        pass

    def __call__(self, *args, **kwargs):
        self.refresh_options()

    def refresh_options(self) -> None:
        options = list_task_names(self.kind, state.workdir)
        self.select.options = options
        self.select.update()

    def load_current(self) -> None:
        target = self.select.value
        if not target:
            return
        try:
            entry = load_config(self.kind, target, workdir=state.workdir)
            self.editor.properties["content"] = {"json": entry.payload}
            self.name_input.value = entry.name
            self.editor.update()
            self.name_input.update()
            self.editor.run_editor_method(":expand", "[]", "path => true")
            self.selected_name["value"] = target
            self.on_loaded(target)
        except Exception as exc:  # noqa: BLE001
            notify_error(exc)

    def on_loaded(self, target: str):
        """Hook called after config is loaded"""
        pass

    def save_current(self) -> None:
        target = (self.name_input.value or self.select.value or "").strip()
        if not target:
            ui.notify("请先填写配置名称", type="warning")
            return
        try:
            save_config(
                self.kind,
                target,
                parse_json_editor_content(self.editor.properties["content"]) or {},
                workdir=state.workdir,
            )
            self.refresh_options()
            self.select.value = target
            self.select.update()
            ui.notify("保存成功", type="positive")
        except Exception as exc:  # noqa: BLE001
            notify_error(exc)

    def fill_template(self) -> None:
        self.editor.properties["content"] = {"json": self.template}
        self.editor.update()

    def delete_current(self) -> None:
        target = (self.select.value or "").strip() or (
            self.name_input.value or ""
        ).strip()
        if not target:
            ui.notify("请选择要删除的配置", type="warning")
            return
        try:
            delete_config(self.kind, target, workdir=state.workdir)
            self.refresh_options()
            if self.select.value == target:
                self.select.value = None
                self.select.update()
            ui.notify("已删除配置", type="positive")
        except Exception as exc:  # noqa: BLE001
            notify_error(exc)


class SignerBlock(BaseConfigBlock):
    def __init__(
        self,
        template: Dict[str, object],
        *,
        goto_records: Callable[[str], None] = lambda _task: None,
    ):
        self.record_btn = None
        self.record_hint = None
        self._goto_records = goto_records
        super().__init__("signer", template)

    def setup_toolbar(self):
        ui.button("交互式配置", on_click=self.open_interactive).props("outline")

    def setup_footer(self):
        self.record_hint = ui.label("").classes("text-sm text-primary")
        self.record_btn = ui.button(
            "查看签到记录",
            color="primary",
            on_click=self.goto_records,
        ).classes("min-w-[120px]")
        self.record_btn.disable()

    def on_loaded(self, target: str):
        records = load_sign_records(state.workdir)
        has_record = any(r.task == target for r in records)
        if has_record:
            self.record_btn.enable()
            self.record_hint.text = f"发现签到记录: {target}"
        else:
            self.record_btn.disable()
            self.record_hint.text = "无签到记录"
        self.record_hint.update()
        self.record_btn.update()

    def goto_records(self):
        self._goto_records(self.selected_name["value"])

    def open_interactive(self):
        def on_complete():
            self.refresh_options()
            # If the user saved a config with the same name as currently selected, reload it
            if self.select.value:
                self.load_current()

        try:
            initial_config = parse_json_editor_content(
                self.editor.properties["content"]
            )
        except ValueError as exc:
            notify_error(exc)
            return
        initial_name = self.name_input.value or self.select.value or ""

        wizard = InteractiveSignerConfig(
            state.workdir,
            on_complete=on_complete,
            initial_config=initial_config,
            initial_name=initial_name,
        )
        wizard.open()


class TodayOverviewBlock:
    def __init__(self) -> None:
        with ui.card().classes("w-full shadow-md"):
            with ui.row().classes("items-center justify-between w-full"):
                ui.label("今日签到概览").classes("text-lg font-semibold")
                ui.button("刷新", icon="refresh", on_click=self.refresh).props(
                    "outline"
                )
            self.summary = ui.label("").classes("text-base")
            self.table = (
                ui.table(
                    columns=[
                        {"name": "account", "label": "账号", "field": "account"},
                        {"name": "task", "label": "任务", "field": "task"},
                        {"name": "status", "label": "状态", "field": "status"},
                        {"name": "reason", "label": "结果/原因", "field": "reason"},
                        {"name": "time", "label": "执行时间", "field": "time"},
                    ],
                    rows=[],
                )
                .classes("w-full")
                .props("flat dense")
            )

        with ui.card().classes("w-full shadow-md"):
            ui.label("签到确认与通知").classes("text-lg font-semibold")
            ui.label(
                "成功关键词每行一个，所有签到任务共用。Bot Token 和 Chat ID 从环境变量读取。 "
            ).classes("text-sm text-gray-500")
            self.keywords = ui.textarea(label="成功关键词").classes("w-full")
            with ui.row().classes("items-end w-full gap-4 flex-wrap"):
                self.confirmation_timeout = ui.number(
                    label="成功确认等待（秒）", min=0, step=1
                ).classes("w-48")
                self.daily_summary_enabled = ui.switch("每日汇总")
                self.daily_summary_time = ui.input(
                    label="每日汇总时间", placeholder="08:00"
                ).classes("w-40")
                self.immediate_failure_alert = ui.switch("失败立即告警")
            self.bot_status = ui.label("").classes("text-sm text-gray-500")
            with ui.row().classes("gap-2"):
                ui.button("保存通知设置", icon="save", on_click=self.save_settings)
                ui.button(
                    "发送测试通知",
                    icon="send",
                    on_click=self.send_test_notification,
                ).props("outline")
        self.load_settings()
        self.refresh()
        ui.timer(10.0, self.refresh)

    def load_settings(self) -> None:
        settings = SignNotificationSettingsStore(state.workdir).load()
        self.keywords.value = "\n".join(settings.success_keywords)
        self.confirmation_timeout.value = settings.confirmation_timeout
        self.daily_summary_enabled.value = settings.daily_summary_enabled
        self.daily_summary_time.value = settings.daily_summary_time
        self.immediate_failure_alert.value = settings.immediate_failure_alert
        for control in (
            self.keywords,
            self.confirmation_timeout,
            self.daily_summary_enabled,
            self.daily_summary_time,
            self.immediate_failure_alert,
        ):
            control.update()
        notifier = TelegramBotNotifier()
        if notifier.configured:
            self.bot_status.text = "TG Bot 通知已配置"
            self.bot_status.classes(replace="text-sm text-positive")
        else:
            self.bot_status.text = (
                f"TG Bot 通知未配置，请设置 {BOT_TOKEN_ENV} 和 {CHAT_ID_ENV}"
            )
            self.bot_status.classes(replace="text-sm text-warning")
        self.bot_status.update()

    def save_settings(self) -> None:
        try:
            settings = SignNotificationSettings(
                success_keywords=(self.keywords.value or "").splitlines(),
                confirmation_timeout=float(self.confirmation_timeout.value or 0),
                daily_summary_enabled=bool(self.daily_summary_enabled.value),
                daily_summary_time=str(self.daily_summary_time.value or "").strip(),
                immediate_failure_alert=bool(self.immediate_failure_alert.value),
            )
            SignNotificationSettingsStore(state.workdir).save(settings)
            ui.notify("签到确认与通知设置已保存", type="positive")
        except Exception as exc:
            notify_error(exc)

    async def send_test_notification(self) -> None:
        notifier = TelegramBotNotifier()
        if not notifier.configured:
            ui.notify("请先配置 TG Bot Token 和 Chat ID", type="warning")
            return
        if await task_manager.send_test_notification():
            ui.notify("测试通知发送成功", type="positive")
        else:
            ui.notify("测试通知发送失败，请查看日志", type="negative")

    def refresh(self) -> None:
        run_date = str(get_now().date())
        results = SignRecordStore(state.workdir).list_task_results(run_date)
        result_by_key = {(item.account, item.task_name): item for item in results}
        expected = set(task_manager.expected_tasks(state.workdir))
        all_keys = sorted(expected | set(result_by_key))
        success_count = sum(
            result_by_key.get(key) is not None
            and result_by_key[key].status == "success"
            for key in all_keys
        )
        failed_count = sum(
            result_by_key.get(key) is not None and result_by_key[key].status == "failed"
            for key in all_keys
        )
        pending_count = len(all_keys) - success_count - failed_count
        self.summary.text = (
            f"今日任务：{len(all_keys)}　✅ 成功：{success_count}　"
            f"❌ 失败：{failed_count}　⏳ 未执行：{pending_count}"
        )
        self.summary.update()
        rows = []
        for account, task_name in all_keys:
            result = result_by_key.get((account, task_name))
            if result is None:
                rows.append(
                    {
                        "account": account,
                        "task": task_name,
                        "status": "未执行",
                        "reason": "-",
                        "time": "-",
                    }
                )
                continue
            rows.append(
                {
                    "account": account,
                    "task": task_name,
                    "status": "成功" if result.status == "success" else "失败",
                    "reason": result.matched_keyword or result.error_message or "-",
                    "time": result.finished_at,
                }
            )
        self.table.rows = rows
        self.table.update()

    def __call__(self) -> None:
        self.load_settings()
        self.refresh()


class LLMConfigBlock:
    def __init__(self) -> None:
        with ui.card().classes("w-full shadow-md"):
            ui.label("主模型服务商").classes("text-lg font-semibold")
            ui.label(
                "支持 OpenAI 兼容接口。密钥框留空保存会保留原密钥；已保存密钥不会回显。"
            ).classes("text-sm text-gray-500")
            with ui.row().classes("items-end w-full gap-3 flex-wrap"):
                self.primary_api_key = ui.input(
                    label="API Key（留空保留）",
                    password=True,
                    password_toggle_button=True,
                ).classes("min-w-[280px]")
                self.primary_base_url = ui.input(
                    label="Base URL",
                    placeholder="https://api.openai.com/v1",
                ).classes("min-w-[320px]")
                self.primary_model = ui.input(
                    label="模型",
                    placeholder="gpt-4o",
                ).classes("min-w-[220px]")
                self.primary_timeout = ui.number(
                    label="主模型首次/重试超时（秒）",
                    min=1,
                    max=20,
                    step=1,
                ).classes("w-48")
                self.primary_proxy = ui.input(
                    label="主模型代理",
                    placeholder="direct / telegram / socks5://主机:端口",
                ).classes("min-w-[360px]")
            ui.label(
                "代理填 direct 表示直连，telegram 跟随 Telegram 当前线路，"
                "也可填写独立 HTTP/SOCKS5 代理地址。主、备用模型分别配置。"
            ).classes("text-sm text-gray-500")
            self.primary_status = ui.label("").classes("text-sm text-gray-500")

        with ui.card().classes("w-full shadow-md"):
            ui.label("备用视觉模型服务商").classes("text-lg font-semibold")
            ui.label(
                "主模型临时失败时与备用模型并行竞速；审核拒绝等明确错误直接切换。"
            ).classes("text-sm text-gray-500")
            self.fallback_enabled = ui.switch("启用备用视觉模型")
            with ui.row().classes("items-end w-full gap-3 flex-wrap"):
                self.fallback_api_key = ui.input(
                    label="备用 API Key（留空保留）",
                    password=True,
                    password_toggle_button=True,
                ).classes("min-w-[280px]")
                self.fallback_base_url = ui.input(
                    label="备用 Base URL",
                    placeholder="https://provider.example/v1",
                ).classes("min-w-[320px]")
                self.fallback_model = ui.input(
                    label="备用视觉模型",
                    placeholder="vision-model-name",
                ).classes("min-w-[220px]")
                self.fallback_timeout = ui.number(
                    label="备用竞速超时（秒）",
                    min=1,
                    max=20,
                    step=1,
                ).classes("w-48")
                self.fallback_proxy = ui.input(
                    label="备用模型代理",
                    placeholder="direct / telegram / socks5://主机:端口",
                ).classes("min-w-[360px]")
            self.fallback_status = ui.label("").classes("text-sm text-gray-500")
            with ui.row().classes("gap-2"):
                ui.button("保存大模型配置", icon="save", on_click=self.save)
                ui.button("重新载入", icon="refresh", on_click=self.load).props(
                    "outline"
                )
        self.load()

    @staticmethod
    def _clean(value) -> str | None:
        cleaned = str(value or "").strip()
        return cleaned or None

    def load(self) -> None:
        manager = OpenAIConfigManager(state.workdir)
        effective = manager.load_config() or {}

        self.primary_api_key.value = ""
        self.primary_base_url.value = effective.get("base_url") or ""
        self.primary_model.value = effective.get("model") or "gpt-4o"
        self.primary_proxy.value = effective.get("proxy") or "direct"
        self.fallback_proxy.value = effective.get("fallback_proxy") or "direct"
        self.primary_timeout.value = float(
            effective.get("image_timeout", DEFAULT_IMAGE_TIMEOUT)
        )
        primary_source = "Docker 环境变量" if manager.has_env_config() else "WebUI 文件"
        self.primary_status.text = (
            f"主模型已配置（{primary_source}）"
            if effective.get("api_key")
            else "主模型尚未配置"
        )

        fallback_configured = bool(
            effective.get("fallback_api_key") and effective.get("fallback_model")
        )
        self.fallback_enabled.value = fallback_configured
        self.fallback_api_key.value = ""
        self.fallback_base_url.value = effective.get("fallback_base_url") or ""
        self.fallback_model.value = effective.get("fallback_model") or ""
        self.fallback_timeout.value = float(
            effective.get(
                "fallback_image_timeout",
                DEFAULT_FALLBACK_IMAGE_TIMEOUT,
            )
        )
        fallback_from_env = bool(os.environ.get(FALLBACK_API_KEY_ENV))
        self.fallback_status.text = (
            "备用视觉模型已配置（Docker 环境变量）"
            if fallback_configured and fallback_from_env
            else (
                "备用视觉模型已配置（WebUI 文件）"
                if fallback_configured
                else "备用视觉模型尚未配置"
            )
        )
        for control in (
            self.primary_api_key,
            self.primary_base_url,
            self.primary_model,
            self.primary_timeout,
            self.primary_status,
            self.primary_proxy,
            self.fallback_proxy,
            self.fallback_enabled,
            self.fallback_api_key,
            self.fallback_base_url,
            self.fallback_model,
            self.fallback_timeout,
            self.fallback_status,
        ):
            control.update()

    def save(self) -> None:
        try:
            manager = OpenAIConfigManager(state.workdir)
            current = manager.load_file_config() or {}
            primary_api_key = self._clean(self.primary_api_key.value) or current.get(
                "api_key"
            )
            if not primary_api_key and not manager.has_env_config():
                raise ValueError("请填写主模型 API Key")

            fallback_enabled = bool(self.fallback_enabled.value)
            fallback_api_key = None
            fallback_base_url = None
            fallback_model = None
            if fallback_enabled:
                fallback_api_key = self._clean(
                    self.fallback_api_key.value
                ) or current.get("fallback_api_key")
                fallback_base_url = self._clean(self.fallback_base_url.value)
                fallback_model = self._clean(self.fallback_model.value)
                if not fallback_api_key and not os.environ.get(FALLBACK_API_KEY_ENV):
                    raise ValueError("请填写备用服务商 API Key")
                if not fallback_model:
                    raise ValueError("请填写备用视觉模型名称")

            manager.save_config(
                primary_api_key or "",
                base_url=self._clean(self.primary_base_url.value),
                model=self._clean(self.primary_model.value),
                image_timeout=float(
                    self.primary_timeout.value or DEFAULT_IMAGE_TIMEOUT
                ),
                fallback_api_key=fallback_api_key,
                fallback_base_url=fallback_base_url,
                fallback_model=fallback_model,
                fallback_image_timeout=float(
                    self.fallback_timeout.value or DEFAULT_FALLBACK_IMAGE_TIMEOUT
                ),
                proxy=self._clean(self.primary_proxy.value) or "direct",
                fallback_proxy=self._clean(self.fallback_proxy.value) or "direct",
            )
            self.load()
            ui.notify("大模型配置已保存，后续识别立即生效", type="positive")
        except Exception as exc:  # noqa: BLE001
            notify_error(exc)


class TaskRuntimeBlock:
    def __init__(self, kind: str = "signer") -> None:
        self.kind = kind
        self.manager = automation_task_manager if kind == "automation" else task_manager
        self.autostart_choices: dict[tuple[str, str], bool] = {}
        self.status_labels: dict[str, object] = {}
        with ui.card().classes("w-full shadow-md"):
            title = (
                "Automation 运行管理" if kind == "automation" else "签到任务运行管理"
            )
            ui.label(title).classes("text-lg font-semibold")
            ui.label(
                "启动后会在 WebUI 容器内持续监听消息和定时触发器；停止任务会同时取消自动恢复。"
                if kind == "automation"
                else "启动任务后会在 WebUI 容器内持续等待签到时间；停止任务会同时取消自动恢复。"
            ).classes("text-sm text-gray-500")
            with ui.row().classes("items-end w-full gap-3"):
                self.account_select = ui.select(
                    label="Telegram 账号",
                    options=[],
                    on_change=lambda _e: self.refresh(),
                ).classes("min-w-[240px]")
                self.dialog_count = ui.number(
                    label="读取最近对话数",
                    value=50,
                    min=1,
                    step=1,
                ).classes("w-40")
                ui.button("刷新任务", icon="refresh", on_click=self.refresh).props(
                    "outline"
                )
            self.account_hint = ui.label("").classes("text-sm text-gray-500")
            self.container = ui.column().classes("w-full gap-2")
        ui.timer(2.0, self.refresh_statuses)
        self.refresh()

    def __call__(self) -> None:
        self.refresh()

    def _selected_account(self) -> str:
        return str(self.account_select.value or "").strip()

    def _spec(self, task_name: str) -> TaskSpec:
        return TaskSpec(
            task_name=task_name,
            account=self._selected_account(),
            workdir=state.workdir,
            session_dir=state.session_dir,
            num_of_dialogs=int(self.dialog_count.value or 50),
        )

    @staticmethod
    def _status_text(snapshot) -> tuple[str, str]:
        labels = {
            "stopped": "已停止",
            "starting": "启动中",
            "running": "运行中",
            "stopping": "停止中",
            "error": "运行失败",
        }
        text = labels.get(snapshot.state, snapshot.state)
        color = {
            "running": "text-positive",
            "starting": "text-primary",
            "stopping": "text-warning",
            "error": "text-negative",
        }.get(snapshot.state, "text-gray-500")
        if snapshot.run_once_active:
            text += " · 正在立即运行"
            color = "text-primary"
        if snapshot.error:
            text += f" · {snapshot.error}"
        if snapshot.run_once_error:
            text += f" · 单次运行失败: {snapshot.run_once_error}"
            color = "text-negative"
        return text, color

    def refresh(self) -> None:
        accounts = list_session_accounts(state.session_dir)
        selected = self._selected_account()
        self.account_select.options = accounts
        if selected in accounts:
            self.account_select.value = selected
        else:
            env_account = (os.environ.get("TG_ACCOUNT") or "").strip()
            self.account_select.value = (
                env_account
                if env_account in accounts
                else (accounts[0] if accounts else None)
            )
        self.account_select.update()

        if accounts:
            self.account_hint.text = f"Session 目录: {state.session_dir}"
        else:
            self.account_hint.text = (
                f"未在 {state.session_dir} 找到 *.session，请先登录 Telegram 账号。"
            )
        self.account_hint.update()

        self.container.clear()
        self.status_labels.clear()
        task_names = list_task_names(self.kind, state.workdir)
        with self.container:
            if not task_names:
                empty_text = (
                    "暂无 Automation 任务，请先在配置管理中添加。"
                    if self.kind == "automation"
                    else "暂无签到任务，请先在配置管理中添加。"
                )
                ui.label(empty_text).classes("text-gray-500")
                return
            if not self._selected_account():
                ui.label("没有可用的 Telegram Session，暂时无法运行任务。").classes(
                    "text-warning"
                )
                return
            for task_name in task_names:
                spec = self._spec(task_name)
                snapshot = self.manager.snapshot(spec)
                choice_key = (spec.account, task_name)
                if choice_key not in self.autostart_choices:
                    self.autostart_choices[choice_key] = self.manager.is_autostart(spec)
                with ui.card().classes("w-full"):
                    with ui.row().classes("items-center justify-between w-full gap-3"):
                        with ui.column().classes("gap-0"):
                            ui.label(task_name).classes("font-semibold")
                            status_text, status_color = self._status_text(snapshot)
                            status_label = ui.label(status_text).classes(
                                f"text-sm {status_color}"
                            )
                            self.status_labels[task_name] = status_label
                        autostart_switch = ui.switch(
                            "容器重启后自动启动",
                            value=self.autostart_choices[choice_key],
                            on_change=lambda e, name=task_name: (
                                self._set_autostart_choice(name, bool(e.value))
                            ),
                        )
                        with ui.row().classes("gap-2"):
                            ui.button(
                                "启动",
                                icon="play_arrow",
                                color="positive",
                                on_click=lambda _e, name=task_name, switch=autostart_switch: (
                                    self.start_task(name, bool(switch.value))
                                ),
                            )
                            ui.button(
                                "停止",
                                icon="stop",
                                color="negative",
                                on_click=lambda _e, name=task_name: self.stop_task(
                                    name
                                ),
                            ).props("outline")
                            if self.kind == "signer":
                                ui.button(
                                    "立即运行一次",
                                    icon="bolt",
                                    on_click=lambda _e, name=task_name: (
                                        self.run_task_once(name)
                                    ),
                                ).props("outline")

    def _set_autostart_choice(self, task_name: str, enabled: bool) -> None:
        spec = self._spec(task_name)
        self.autostart_choices[(spec.account, task_name)] = enabled
        try:
            self.manager.set_autostart(spec, enabled)
        except Exception as exc:  # noqa: BLE001
            notify_error(exc)

    async def start_task(self, task_name: str, autostart: bool) -> None:
        try:
            spec = self._spec(task_name)
            await self.manager.start(spec, autostart=autostart)
            ui.notify(f"任务 {task_name} 已启动", type="positive")
        except Exception as exc:  # noqa: BLE001
            notify_error(exc)
        self.refresh_statuses()

    async def stop_task(self, task_name: str) -> None:
        try:
            spec = self._spec(task_name)
            await self.manager.stop(spec, disable_autostart=True)
            self.autostart_choices[(spec.account, task_name)] = False
            ui.notify(f"任务 {task_name} 已停止", type="positive")
        except Exception as exc:  # noqa: BLE001
            notify_error(exc)
        self.refresh()

    async def run_task_once(self, task_name: str) -> None:
        try:
            await task_manager.run_once(self._spec(task_name))
            ui.notify(f"任务 {task_name} 已开始立即运行", type="positive")
        except Exception as exc:  # noqa: BLE001
            notify_error(exc)
        self.refresh_statuses()

    def refresh_statuses(self) -> None:
        if not self._selected_account():
            return
        for task_name, label in self.status_labels.items():
            snapshot = self.manager.snapshot(self._spec(task_name))
            text, color = self._status_text(snapshot)
            label.text = text
            label.classes(replace=f"text-sm {color}")
            label.update()


class MonitorBlock(BaseConfigBlock):
    def __init__(self, template: Dict[str, object]):
        super().__init__("monitor", template)


class AutomationBlock(BaseConfigBlock):
    def __init__(self, template: Dict[str, object]):
        super().__init__("automation", template)

    def setup_toolbar(self):
        ui.button("校验配置", on_click=self.validate_current).props("outline")

    def validate_current(self) -> None:
        try:
            content = parse_json_editor_content(self.editor.properties["content"]) or {}
            loaded = self.cfg_cls.load(content)
            if loaded is None:
                raise ValueError("配置校验失败")
            ui.notify("Automation 配置校验通过", type="positive")
        except Exception as exc:  # noqa: BLE001
            notify_error(exc)


def user_info_block() -> Callable[[], None]:
    container = ui.column().classes("w-full gap-2")

    def refresh() -> None:
        container.clear()
        entries = load_user_infos(state.workdir)
        with container:
            if not entries:
                ui.label("未找到用户信息").classes("text-gray-500")
                return
            for entry in entries:
                name = entry.data.get("first_name") or ""
                header = f"{entry.user_id} {name}".strip()
                with ui.expansion(header, icon="person"):
                    ui.label(f"文件: {entry.path}")
                    ui.code(pretty_json(entry.data), language="json").classes("w-full")

                    if entry.latest_chats:
                        ui.separator().classes("my-2")
                        ui.label(f"最近聊天 ({len(entry.latest_chats)})").classes(
                            "font-semibold"
                        )

                        chat_rows = []
                        for chat in entry.latest_chats:
                            chat_rows.append(
                                {
                                    "id": chat.get("id"),
                                    "title": chat.get("title")
                                    or chat.get("first_name")
                                    or "N/A",
                                    "type": chat.get("type"),
                                    "username": chat.get("username") or "",
                                }
                            )

                        ui.table(
                            columns=[
                                {
                                    "name": "id",
                                    "label": "ID",
                                    "field": "id",
                                    "align": "left",
                                },
                                {
                                    "name": "title",
                                    "label": "名称",
                                    "field": "title",
                                    "align": "left",
                                },
                                {
                                    "name": "type",
                                    "label": "类型",
                                    "field": "type",
                                    "align": "left",
                                },
                                {
                                    "name": "username",
                                    "label": "用户名",
                                    "field": "username",
                                    "align": "left",
                                },
                            ],
                            rows=chat_rows,
                            pagination=10,
                        ).classes("w-full").props("flat dense")
                    else:
                        ui.label("未找到最近聊天记录").classes(
                            "text-gray-500 text-sm mt-2"
                        )

    return refresh


class SignRecordBlock:
    def __init__(self):
        self.container = ui.column().classes("w-full gap-3")
        with ui.row().classes("items-end gap-3"):
            self.filter_input = ui.input(
                label="筛选任务/用户",
                placeholder="输入任务名或用户ID过滤",
                value=state.record_filter,
                on_change=lambda e: self._update_filter(e.value),
            ).classes("w-full")
            ui.button("清除筛选", on_click=lambda: self._update_filter("")).props(
                "outline"
            )
        self.status = ui.label("").classes("text-sm text-gray-500")

    def _update_filter(self, value: str) -> None:
        state.record_filter = value or ""
        self.refresh()

    def refresh(
        self,
    ) -> None:
        self.container.clear()
        records = load_sign_records(state.workdir)
        keyword = (state.record_filter or "").lower().strip()
        if keyword:
            records = [
                r
                for r in records
                if keyword in r.task.lower()
                or (r.user_id and keyword in str(r.user_id).lower())
            ]
        with self.container:
            if not records:
                self.status.text = "未找到匹配的签到记录" if keyword else "尚无签到记录"
                self.status.update()
                return
            self.status.text = f"共 {len(records)} 组记录"
            self.status.update()
            for record in records:
                user_text = record.user_id or "默认"
                header = f"{record.task} / {user_text}（{len(record.records)}条）"
                with ui.expansion(header, icon="event").classes("shadow-sm"):
                    ui.label(f"来源: {record.path}").classes("text-gray-500")
                    if not record.records:
                        ui.label("暂无记录").classes("text-gray-500")
                        continue
                    rows = [{"日期": k, "时间": v} for k, v in record.records]
                    ui.table(
                        columns=[
                            {"name": "日期", "label": "日期", "field": "日期"},
                            {"name": "时间", "label": "时间", "field": "时间"},
                        ],
                        rows=rows,
                    ).classes("w-full").props("flat dense")

    def __call__(self, *args, **kwargs):
        return self.refresh()


def log_block() -> Callable[[], None]:
    with ui.card().classes("w-full shadow-sm"):
        ui.label("日志查看").classes("text-md font-semibold")
        ui.label("查看最新日志行，可自定义文件路径和行数。").classes(
            "text-sm text-gray-500 mb-1"
        )

        with ui.row().classes("items-end w-full gap-3 flex-wrap"):
            limit_input = ui.number(
                label="日志行数",
                value=state.log_limit,
                min=10,
                max=2000,
                format="%d",
            ).classes("w-32")
            log_select = ui.select(
                label=f"选择日志文件（{LOG_DIR}/）",
                options=[],
                on_change=lambda e: select_log_file(e.value),
            ).classes("min-w-[220px]")
            log_path_input = ui.input(
                label="日志路径（可自定义）", value=str(state.log_path)
            ).classes("w-full")
        log_area = ui.scroll_area().classes(
            "w-full bg-gray-50 rounded-lg border border-gray-200"
        )
        log_area.style("max-height: 420px")
        with log_area:
            log_list = (
                ui.column()
                .classes("w-full gap-0 p-3 font-mono text-sm")
                .style("white-space: pre;")
            )

        def classify_line(line: str) -> str:
            upper = line.upper()
            if "ERROR" in upper:
                return "text-red-700"
            if "WARN" in upper:
                return "text-amber-700"
            if "INFO" in upper:
                return "text-blue-700"
            return "text-gray-800"

        def refresh_log_options() -> None:
            options = [str(p) for p in list_log_files(LOG_DIR)]
            current_path = str(log_path_input.value or state.log_path)
            if current_path and current_path not in options:
                options.insert(0, current_path)
            log_select.options = options
            log_select.value = current_path
            log_select.update()

        def select_log_file(path_value: str | None) -> None:
            if not path_value:
                return
            log_path_input.value = path_value
            log_path_input.update()
            refresh()

        def refresh() -> None:
            refresh_log_options()
            try:
                state.log_limit = int(limit_input.value or state.log_limit)
            except ValueError:
                state.log_limit = 200
            state.set_log_path(log_path_input.value or str(DEFAULT_LOG_FILE))
            path, lines = load_logs(state.log_limit, log_path_input.value)
            log_list.clear()
            if not lines:
                with log_list:
                    ui.label(f"未找到日志文件: {path}").classes("text-gray-500 text-sm")
                log_list.update()
                refresh_status(f"未找到日志文件: {path}")
                return

            with log_list:
                for line in lines:
                    color = classify_line(line)
                    ui.label(line).classes(f"w-full {color}").style("white-space: pre;")
            log_list.update()
            refresh_status(f"文件: {path} | 显示最新 {len(lines)} 行")

        with ui.row().classes("gap-2 mt-2 items-center justify-between"):
            ui.button("刷新日志", on_click=refresh)
            log_status = ui.label("").classes("text-xs text-gray-500")

        def refresh_status(text: str) -> None:
            log_status.text = text
            log_status.update()

        refresh_log_options()

    return refresh


def top_controls(on_refresh: Callable[[], None]) -> None:
    with ui.card().classes("w-full"):
        ui.label("基础设置").classes("text-lg font-semibold")
        with ui.row().classes("items-end w-full"):
            workdir_input = ui.input(
                label="工作目录",
                value=str(state.workdir),
                placeholder=".signer",
            ).classes("w-full")
            session_dir_input = ui.input(
                label="Telegram Session 目录",
                value=str(state.session_dir),
                placeholder=".",
            ).classes("w-full")
            ui.button(
                "应用并刷新",
                color="primary",
                on_click=lambda: _apply_paths(
                    workdir_input, session_dir_input, on_refresh
                ),
            )


async def _apply_paths(
    workdir_input, session_dir_input, on_refresh: Callable[[], None]
) -> None:
    try:
        state.set_workdir(workdir_input.value or str(DEFAULT_WORKDIR))
        state.set_session_dir(session_dir_input.value or ".")
        ui.notify(f"已切换工作目录: {state.workdir}", type="positive")
    except Exception as exc:  # noqa: BLE001
        notify_error(exc)
        return
    on_refresh()
    await task_manager.start_services(state.workdir)


def _build_dashboard(container) -> None:
    with container:
        ui.label("TG Signer Web 控制台").classes(
            "text-2xl font-semibold tracking-wide mb-2"
        )
        refreshers: list[Callable[[], None]] = []
        refresh_records: "SignRecordBlock"

        def refresh_all() -> None:
            for refresh in refreshers:
                refresh()

        top_controls(refresh_all)

        with ui.tabs().classes("w-full") as tabs:
            tab_configs = ui.tab("配置管理")
            tab_llm = ui.tab("大模型")
            tab_overview = ui.tab("今日概览")
            tab_runtime = ui.tab("任务运行")
            tab_users = ui.tab("用户信息")
            tab_records = ui.tab("签到记录")
            tab_logs = ui.tab("日志")

        def goto_records(task_name: str) -> None:
            tabs.value = tab_records
            tabs.update()
            refresh_records.filter_input.set_value(task_name)

        with ui.tab_panels(tabs, value=tab_configs).classes("w-full"):
            with ui.tab_panel(tab_configs):
                ui.label(
                    "管理 signer、monitor 和 automation 的配置文件，支持查看、编辑和删除。"
                ).classes("text-gray-600")
                with ui.tabs().classes("mt-2") as sub_tabs:
                    tab_signer = ui.tab("Signer")
                    tab_monitor = ui.tab("Monitor")
                    tab_automation = ui.tab("Automation")
                with ui.tab_panels(sub_tabs, value=tab_signer).classes("w-full"):
                    with ui.tab_panel(tab_signer):
                        refreshers.append(
                            SignerBlock(SIGNER_TEMPLATE, goto_records=goto_records)
                        )
                    with ui.tab_panel(tab_monitor):
                        refreshers.append(MonitorBlock(MONITOR_TEMPLATE))
                    with ui.tab_panel(tab_automation):
                        refreshers.append(AutomationBlock(AUTOMATION_TEMPLATE))

            with ui.tab_panel(tab_llm):
                ui.label(
                    "配置主模型和备用视觉模型；设置保存在当前工作目录中。"
                ).classes("text-gray-600")
                llm_block = LLMConfigBlock()
                refreshers.append(llm_block.load)

            with ui.tab_panel(tab_overview):
                overview_block = TodayOverviewBlock()
                refreshers.append(overview_block)

            with ui.tab_panel(tab_runtime):
                ui.label(
                    "直接管理签到和 Automation 任务；无需再进入容器执行命令。"
                ).classes("text-gray-600")
                with ui.tabs().classes("mt-2") as runtime_tabs:
                    runtime_signer_tab = ui.tab("Signer")
                    runtime_automation_tab = ui.tab("Automation")
                with ui.tab_panels(runtime_tabs, value=runtime_signer_tab).classes(
                    "w-full"
                ):
                    with ui.tab_panel(runtime_signer_tab):
                        signer_runtime_block = TaskRuntimeBlock("signer")
                        refreshers.append(signer_runtime_block)
                    with ui.tab_panel(runtime_automation_tab):
                        automation_runtime_block = TaskRuntimeBlock("automation")
                        refreshers.append(automation_runtime_block)

            with ui.tab_panel(tab_users):
                ui.label("查看当前已登录账户信息 (users/*/me.json)。").classes(
                    "text-gray-600"
                )
                refreshers.append(user_info_block())

            with ui.tab_panel(tab_records):
                ui.label(
                    "签到记录（优先读取 SQLite，兼容旧 sign_record.json）"
                ).classes("text-gray-600")
                refresh_records = SignRecordBlock()
                refreshers.append(refresh_records)

            with ui.tab_panel(tab_logs):
                ui.label("查看日志文件的最新行。").classes("text-gray-600")
                refreshers.append(log_block())

        refresh_all()


def _auth_gate(container, auth_code: str, on_success: Callable[[], None]) -> None:
    with container:
        ui.label("TG Signer Web 控制台").classes(
            "text-2xl font-semibold tracking-wide mb-2"
        )
        ui.label("已启用访问控制，请输入 Auth Code 继续使用 Web 控制台。").classes(
            "text-gray-600"
        )
        with ui.column().classes("w-full items-center"):
            with ui.card().classes("w-full max-w-xl shadow-md"):
                ui.label("Auth Code 验证").classes("text-lg font-semibold")
                ui.label("检测到auth_code环境变量已配置，首次访问需验证。").classes(
                    "text-sm text-gray-500"
                )
                code_input = ui.input(
                    label="Auth Code",
                    placeholder="请输入授权码",
                    password=True,
                    password_toggle_button=True,
                ).classes("w-full")
                status = ui.label("").classes("text-sm text-negative")

                def verify() -> None:
                    # TODO: Security improvements needed
                    # 1. Add rate limiting (e.g. max 5 attempts per minute) to prevent brute-force attacks.
                    # 2. Use secrets.compare_digest(code, auth_code) to prevent timing attacks.
                    code = (code_input.value or "").strip()
                    if not code:
                        ui.notify("请输入授权码", type="warning")
                        return
                    if code != auth_code:
                        status.text = "授权码错误，请重试"
                        status.update()
                        code_input.set_value("")
                        ui.notify("认证失败", type="negative")
                        return
                    app.storage.user[AUTH_STORAGE_KEY] = auth_code
                    ui.notify("认证成功", type="positive")
                    container.clear()
                    on_success()

                ui.button("验证并进入", color="primary", on_click=verify).classes(
                    "w-full mt-2"
                )


def build_ui(auth_code: str = None) -> None:
    ui.page_title("TG Signer Web 控制台")
    root = ui.column().classes("w-full gap-3")

    def render_dashboard() -> None:
        root.clear()
        _build_dashboard(root)

    auth_code = auth_code or (os.environ.get(AUTH_CODE_ENV) or "").strip()
    if not auth_code:
        render_dashboard()
        return

    if app.storage.user.get(AUTH_STORAGE_KEY) == auth_code:
        render_dashboard()
        return

    root.clear()
    _auth_gate(root, auth_code, render_dashboard)


_runtime_hooks_registered = False


def _register_runtime_hooks() -> None:
    global _runtime_hooks_registered
    if _runtime_hooks_registered:
        return

    async def restore_tasks() -> None:
        await task_manager.restore_autostart(state.workdir)
        await automation_task_manager.restore_autostart(state.workdir)
        await task_manager.start_services(state.workdir)

    async def shutdown_tasks() -> None:
        await task_manager.shutdown()
        await automation_task_manager.shutdown()

    app.on_startup(restore_tasks)
    app.on_shutdown(shutdown_tasks)
    _runtime_hooks_registered = True


def main(host: str = None, port: int = None, storage_secret: str = None) -> None:
    _register_runtime_hooks()
    ui.run(
        build_ui,
        title="TG Signer WebUI",
        favicon="⚙️",
        reload=False,
        host=host,
        port=port,
        show=False,
        storage_secret=storage_secret or os.urandom(10).hex(),
    )

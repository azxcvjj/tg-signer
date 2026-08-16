import asyncio
import base64
import json
import logging
import os
import pathlib
from typing import TYPE_CHECKING, Union

import json_repair
from pydantic import TypeAdapter
from typing_extensions import Optional, TypedDict

if TYPE_CHECKING:
    from openai import AsyncOpenAI  # 在性能弱的机器上导入openai包实在有些慢

from tg_signer.utils import UserInput, print_to_user

DEFAULT_MODEL = "gpt-4o"
DEFAULT_IMAGE_TIMEOUT = 8.0
DEFAULT_FALLBACK_IMAGE_TIMEOUT = 10.0
IMAGE_RECOGNITION_BUDGET = 24.0
FALLBACK_RETRY_TIMEOUT = 6.0

FALLBACK_API_KEY_ENV = "OPENAI_FALLBACK_API_KEY"
FALLBACK_BASE_URL_ENV = "OPENAI_FALLBACK_BASE_URL"
FALLBACK_MODEL_ENV = "OPENAI_FALLBACK_MODEL"
IMAGE_TIMEOUT_ENV = "OPENAI_IMAGE_TIMEOUT"
FALLBACK_IMAGE_TIMEOUT_ENV = "OPENAI_FALLBACK_IMAGE_TIMEOUT"

logger = logging.getLogger("tg-signer")


def encode_image(image: bytes):
    return base64.b64encode(image).decode("utf-8")


class OpenAIConfig(TypedDict, total=False):
    api_key: str
    base_url: Optional[str]
    model: Optional[str]
    image_timeout: float
    fallback_api_key: Optional[str]
    fallback_base_url: Optional[str]
    fallback_model: Optional[str]
    fallback_image_timeout: float


class OpenAIConfigManager:
    def __init__(self, workdir: Union[str, pathlib.Path]):
        self.workdir = pathlib.Path(workdir)

    def get_config_file(self) -> pathlib.Path:
        return self.workdir / ".openai_config.json"

    def has_env_config(self):
        return bool(os.environ.get("OPENAI_API_KEY"))

    def has_config(self) -> bool:
        return bool(self.load_config())

    def load_file_config(self) -> Optional[dict]:
        config_file = self.get_config_file()
        if config_file.exists():
            with open(config_file, "r", encoding="utf-8") as fp:
                c = json.load(fp)
            return TypeAdapter(OpenAIConfig).validate_python(c)
        return None

    def save_config(
        self,
        api_key: str,
        base_url: str = None,
        model: str = None,
        *,
        image_timeout: float = DEFAULT_IMAGE_TIMEOUT,
        fallback_api_key: str = None,
        fallback_base_url: str = None,
        fallback_model: str = None,
        fallback_image_timeout: float = DEFAULT_FALLBACK_IMAGE_TIMEOUT,
    ):
        config_file = self.get_config_file()
        config = OpenAIConfig(
            api_key=api_key,
            base_url=base_url,
            model=model,
            image_timeout=image_timeout,
            fallback_api_key=fallback_api_key,
            fallback_base_url=fallback_base_url,
            fallback_model=fallback_model,
            fallback_image_timeout=fallback_image_timeout,
        )
        config_file.parent.mkdir(parents=True, exist_ok=True)
        with open(config_file, "w", encoding="utf-8") as fp:
            json.dump(config, fp, ensure_ascii=False, indent=2)
        os.chmod(config_file, 0o600)

    def load_config(self) -> Optional[OpenAIConfig]:
        config = dict(self.load_file_config() or {})
        # Environment variables override their corresponding file values while
        # still allowing the fallback provider to be configured in the WebUI.
        if self.has_env_config():
            config.update(
                api_key=os.environ["OPENAI_API_KEY"],
                base_url=os.environ.get("OPENAI_BASE_URL"),
                model=os.environ.get("OPENAI_MODEL", DEFAULT_MODEL),
            )
        env_mappings = {
            FALLBACK_API_KEY_ENV: "fallback_api_key",
            FALLBACK_BASE_URL_ENV: "fallback_base_url",
            FALLBACK_MODEL_ENV: "fallback_model",
            IMAGE_TIMEOUT_ENV: "image_timeout",
            FALLBACK_IMAGE_TIMEOUT_ENV: "fallback_image_timeout",
        }
        for env_name, config_name in env_mappings.items():
            value = os.environ.get(env_name)
            if value not in (None, ""):
                config[config_name] = value
        if not config.get("api_key"):
            return None
        return TypeAdapter(OpenAIConfig).validate_python(config)

    def ask_for_config(self):
        print_to_user("开始配置OpenAI API并保存至本地。")
        input_ = UserInput()
        api_key = input_("请输入 OPENAI_API_KEY: ").strip()
        while not api_key:
            print_to_user("API Key不能为空！")
            api_key = input_("请输入 OPENAI_API_KEY: ").strip()

        base_url = (
            input_(
                "请输入 OPENAI_BASE_URL (可选，直接回车使用默认OpenAI地址): "
            ).strip()
            or None
        )
        model = (
            input_(
                f"请输入 OPENAI_MODEL (可选，直接回车使用默认模型({DEFAULT_MODEL})): "
            ).strip()
            or None
        )
        self.save_config(api_key, base_url=base_url, model=model)
        print_to_user("OpenAI配置已保存。")
        return self.load_config()


def get_openai_client(
    api_key: str = None,
    base_url: str = None,
    **kwargs,
) -> Optional["AsyncOpenAI"]:
    from openai import AsyncOpenAI, OpenAIError

    try:
        return AsyncOpenAI(api_key=api_key, base_url=base_url, **kwargs)
    except OpenAIError:
        return None


class AITools:
    def __init__(self, cfg: OpenAIConfig):
        self.client = get_openai_client(
            api_key=cfg["api_key"], base_url=cfg.get("base_url")
        )
        self.default_model = cfg.get("model") or DEFAULT_MODEL
        self.image_timeout = max(
            float(cfg.get("image_timeout", DEFAULT_IMAGE_TIMEOUT)), 1.0
        )
        fallback_api_key = cfg.get("fallback_api_key")
        fallback_model = cfg.get("fallback_model")
        self.fallback_client = None
        self.fallback_model = fallback_model
        if fallback_api_key and fallback_model:
            self.fallback_client = get_openai_client(
                api_key=fallback_api_key,
                base_url=cfg.get("fallback_base_url"),
            )
        self.fallback_image_timeout = max(
            float(
                cfg.get(
                    "fallback_image_timeout",
                    DEFAULT_FALLBACK_IMAGE_TIMEOUT,
                )
            ),
            1.0,
        )

    @staticmethod
    def _safe_error_summary(exc: Exception) -> str:
        status_code = getattr(exc, "status_code", None)
        if status_code:
            return f"{exc.__class__.__name__} HTTP {status_code}"
        return exc.__class__.__name__

    @staticmethod
    def _is_timeout_error(exc: Exception) -> bool:
        return isinstance(exc, (TimeoutError, asyncio.TimeoutError)) or (
            exc.__class__.__name__
            in {
                "APITimeoutError",
                "ConnectTimeout",
                "ReadTimeout",
            }
        )

    async def _request_image_option(
        self,
        *,
        client: "AsyncOpenAI",
        model: str,
        messages: list[dict],
        temperature: float,
        timeout: float,
        option_count: int,
    ) -> int:
        completion = await asyncio.wait_for(
            client.chat.completions.create(
                messages=messages,
                model=model,
                response_format={"type": "json_object"},
                stream=False,
                temperature=temperature,
            ),
            timeout=timeout,
        )
        message = completion.choices[0].message
        result = json_repair.loads(message.content)
        option = int(result["option"])
        if option < 0 or option >= option_count:
            raise ValueError("image model returned an invalid option index")
        return option

    async def choose_option_by_image(
        self,
        image: bytes,
        query: str,
        options: list[tuple[int, str]],
        client: "AsyncOpenAI" = None,
        model: str = None,
        temperature=0.1,
    ) -> int:
        started_at = asyncio.get_running_loop().time()

        def remaining_budget() -> float:
            elapsed = asyncio.get_running_loop().time() - started_at
            return max(IMAGE_RECOGNITION_BUDGET - elapsed, 0.0)

        sys_prompt = """你是一个**图片识别助手**，可以根据提供的图片和问题选择出**唯一正确**的选项，如果你觉得每个都不对，也要给出一个你认为最符合的答案，以如下JSON格式输出你的回复：
    {
      "option": 1,  // 整数，表示选项的序号，从0开始。
      "reason": "这么选择的原因，30字以内"
    }
    option字段表示你选择的选项。
    """
        client = client or self.client
        model = model or self.default_model
        text_query = f"问题为：{query}, 选项为：{json.dumps(options)}。"
        messages = [
            {"role": "system", "content": sys_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": text_query},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{encode_image(image)}"
                        },
                    },
                ],
            },
        ]
        try:
            return await self._request_image_option(
                client=client,
                model=model,
                messages=messages,
                temperature=temperature,
                timeout=min(self.image_timeout, remaining_budget()),
                option_count=len(options),
            )
        except Exception as primary_exc:
            if self.fallback_client is None or client is not self.client:
                raise
            logger.warning(
                "主模型图像识别失败，切换备用服务商: %s",
                self._safe_error_summary(primary_exc),
            )
            try:
                return await self._request_image_option(
                    client=self.fallback_client,
                    model=self.fallback_model,
                    messages=messages,
                    temperature=temperature,
                    timeout=min(
                        self.fallback_image_timeout,
                        remaining_budget(),
                    ),
                    option_count=len(options),
                )
            except Exception as fallback_exc:
                if self._is_timeout_error(fallback_exc):
                    retry_timeout = min(
                        FALLBACK_RETRY_TIMEOUT,
                        remaining_budget(),
                    )
                    if retry_timeout > 0:
                        logger.warning(
                            "备用模型图像识别超时，立即重试一次: timeout=%.1fs",
                            retry_timeout,
                        )
                        try:
                            return await self._request_image_option(
                                client=self.fallback_client,
                                model=self.fallback_model,
                                messages=messages,
                                temperature=temperature,
                                timeout=retry_timeout,
                                option_count=len(options),
                            )
                        except Exception as retry_exc:
                            raise RuntimeError(
                                "主模型、备用模型及其超时重试均失败："
                                f"{self._safe_error_summary(primary_exc)}；"
                                f"{self._safe_error_summary(fallback_exc)}；"
                                f"{self._safe_error_summary(retry_exc)}"
                            ) from retry_exc
                raise RuntimeError(
                    "主模型与备用模型图像识别均失败："
                    f"{self._safe_error_summary(primary_exc)}；"
                    f"{self._safe_error_summary(fallback_exc)}"
                ) from fallback_exc

    async def calculate_problem(
        self,
        query: str,
        sys_prompt: str = """你是一个**答题助手**，可以根据用户的问题给出正确的回答，只需要回复答案，不要解释，不要输出任何其他内容。""",
        client: "AsyncOpenAI" = None,
        model: str = None,
        temperature=0.1,
    ) -> str:
        model = model or self.default_model
        client = client or self.client
        messages = []
        if sys_prompt:
            messages.append({"role": "system", "content": sys_prompt})
        text = f"问题是: {query}\n\n只需要给出答案，不要解释，不要输出任何其他内容。The answer is:"
        messages.append({"role": "user", "content": text})
        # noinspection PyTypeChecker
        completion = await client.chat.completions.create(
            messages=messages,
            model=model,
            stream=False,
            temperature=temperature,
        )
        return completion.choices[0].message.content.strip()

    async def get_reply(
        self,
        sys_prompt: str,
        query: str,
        client: "AsyncOpenAI" = None,
        model: str = None,
    ) -> str:
        model = model or self.default_model
        client = client or self.client
        messages = [
            {
                "role": "system",
                "content": sys_prompt,
            },
            {"role": "user", "content": f"{query}"},
        ]
        # noinspection PyTypeChecker
        completion = await client.chat.completions.create(
            messages=messages,
            model=model,
            stream=False,
        )
        message = completion.choices[0].message
        return message.content

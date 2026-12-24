"""文本翻译:在线(Google 公开接口 / OpenAI 兼容) + 可选离线(Argos)。

对应 Android 版的 SubtitleTranslator.kt(离线 ML Kit)与 OnlineTranslator.kt。
Windows 上没有 ML Kit,离线翻译改用可选的 argostranslate(需自行安装)。
"""

from __future__ import annotations

import json
import re
import threading
from typing import Callable, Optional

import requests

LANGUAGE_TO_ISO = {"en": "en", "ja": "ja", "cn": "zh"}
TARGET_LANGUAGE = "zh-CN"

ENGINE_LABELS = {
    "auto": "自动(优先离线,失败转在线)",
    "google": "在线 · Google 公开接口(免费,无需密钥)",
    "openai": "在线 · OpenAI 兼容接口(需密钥)",
    "offline": "离线 · Argos(需额外安装)",
    "none": "不翻译(只显示原文)",
}


class TranslateError(RuntimeError):
    pass


# --------------------------------------------------------------- 在线:Google


class GoogleTranslator:
    """Google 翻译公开网页接口(client=gtx),免费、无需密钥。

    注意:中国大陆网络直连通常不通,可在设置里把接口地址换成可用镜像,
    或改用「不翻译」/ 离线 Argos。
    """

    def __init__(self, endpoint: str, timeout: tuple = (6, 15)) -> None:
        self.endpoint = (endpoint or "").strip()
        self.timeout = timeout

    def translate(self, text: str, source_lang: str, target: str = TARGET_LANGUAGE) -> str:
        if not self.endpoint:
            raise TranslateError("在线翻译接口地址为空")
        source = LANGUAGE_TO_ISO.get(source_lang, "en")
        params = {"client": "gtx", "sl": source, "tl": target, "dt": "t", "q": text}
        try:
            resp = requests.get(
                self.endpoint,
                params=params,
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise TranslateError(f"在线翻译请求失败:{exc}") from exc
        if not 200 <= resp.status_code < 300:
            raise TranslateError(f"在线翻译返回 HTTP {resp.status_code}")
        try:
            rows = resp.json()[0]
        except Exception as exc:
            raise TranslateError("在线翻译返回内容无法解析") from exc
        return "".join(segment[0] for segment in rows if segment and segment[0]).strip()


# ------------------------------------------------------- 在线:OpenAI 兼容接口


class OpenAITranslator:
    """用 OpenAI 兼容的 /chat/completions 接口做翻译(硅基流动、DeepSeek 等)。"""

    SYSTEM_PROMPT = (
        "你是专业的影视字幕翻译。把用户给出的台词翻译成简体中文,"
        "只输出译文本身,不要解释、不要引号、不要原文。保持口语化与原有标点节奏。"
    )

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout: tuple = (8, 30),
    ) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_key = api_key or ""
        self.model = model or "gpt-4o-mini"
        self.timeout = timeout

    def translate(self, text: str, source_lang: str, target: str = TARGET_LANGUAGE) -> str:
        if not self.base_url:
            raise TranslateError("在线翻译需要填写接口地址")
        url = f"{self.base_url}/chat/completions"
        language = {"ja": "日语", "cn": "中文"}.get(source_lang, "英语")
        payload = {
            "model": self.model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": self.SYSTEM_PROMPT},
                {"role": "user", "content": f"源语言:{language}\n台词:{text}"},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=self.timeout)
        except requests.RequestException as exc:
            raise TranslateError(f"在线翻译请求失败:{exc}") from exc
        if not 200 <= resp.status_code < 300:
            raise TranslateError(f"翻译接口返回 HTTP {resp.status_code} {(resp.text or '')[:200]}")
        try:
            content = resp.json()["choices"][0]["message"]["content"]
        except Exception as exc:
            raise TranslateError("翻译接口返回内容无法解析") from exc
        return _clean_model_output(content)


def _clean_model_output(content: str) -> str:
    text = (content or "").strip()
    text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text).strip()
    return text.strip().strip('"').strip("“”").strip()


# ------------------------------------------------------------ 离线:Argos


class ArgosTranslator:
    """可选离线翻译(argostranslate)。未安装时 available() 返回 False。"""

    _install_lock = threading.Lock()

    def __init__(self, source_lang: str) -> None:
        self.source = LANGUAGE_TO_ISO.get(source_lang, "en")
        self.target = "zh"
        self._ready = False

    @staticmethod
    def available() -> bool:
        try:
            import argostranslate.translate  # noqa: F401
            return True
        except Exception:
            return False

    def ensure_model(self, on_status: Optional[Callable[[str], None]] = None) -> None:
        if self._ready:
            return
        try:
            from argostranslate import package, translate  # type: ignore
        except Exception as exc:
            raise TranslateError(
                "未安装离线翻译组件,执行 pip install argostranslate 后可用"
            ) from exc
        with ArgosTranslator._install_lock:
            installed = translate.get_installed_languages()
            have = any(l.code == self.source for l in installed) and any(
                l.code == self.target for l in installed
            )
            if not have:
                if on_status:
                    on_status("正在准备离线翻译模型(首次约需下载 100MB)…")
                package.update_package_index()
                candidates = package.get_available_packages()
                pkg = next(
                    (
                        p
                        for p in candidates
                        if p.from_code == self.source and p.to_code == self.target
                    ),
                    None,
                )
                if pkg is None:
                    raise TranslateError(f"没有 {self.source} → {self.target} 的离线语言包")
                package.install_from_path(pkg.download())
            self._ready = True

    def translate(self, text: str, source_lang: str = "", target: str = "") -> str:
        from argostranslate import translate  # type: ignore

        self.ensure_model()
        return translate.translate(text, self.source, self.target).strip()


# ------------------------------------------------------------ 统一调度


class TranslationService:
    """与 Android 版 translateOrNull 对齐的翻译调度:

    - 中文源 / 仅原文模式直接返回原文
    - 引擎选择 auto / google / openai / offline / none
    - 离线引擎失败时按需在线兜底,全部失败则保留原文并提示
    """

    def __init__(
        self,
        engine: str,
        source_lang: str,
        *,
        google_endpoint: str = "",
        openai_base_url: str = "",
        openai_api_key: str = "",
        openai_model: str = "",
        online_fallback: bool = True,
        original_only: bool = False,
        notify: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.engine = engine if engine in ENGINE_LABELS else "auto"
        self.source_lang = source_lang
        self.original_only = original_only
        self.online_fallback = online_fallback
        self.notify = notify or (lambda _msg: None)

        self._google = GoogleTranslator(google_endpoint)
        self._openai = OpenAITranslator(openai_base_url, openai_api_key, openai_model)
        self._offline: Optional[ArgosTranslator] = None
        self._offline_ready = False
        self._preparing = threading.Lock()
        self.fail_count = 0
        self.last_error: str = ""

    # ---------- 离线准备 ----------

    @property
    def wants_offline(self) -> bool:
        if self.source_lang == "cn" or self.original_only:
            return False
        if self.engine == "offline":
            return True
        if self.engine == "auto":
            return ArgosTranslator.available()
        return False

    def uses_online(self) -> bool:
        if self.source_lang == "cn" or self.original_only:
            return False
        if self.engine in ("google", "openai"):
            return True
        if self.engine == "none":
            return False
        if self.engine == "offline":
            return self.online_fallback
        # auto
        return not ArgosTranslator.available() or self.online_fallback

    def prepare_offline(self) -> None:
        """后台把离线模型准备好;失败不抛异常,只记录状态。"""
        if not self.wants_offline or self._offline_ready:
            return
        if not ArgosTranslator.available():
            return
        if not self._preparing.acquire(blocking=False):
            return
        try:
            translator = ArgosTranslator(self.source_lang)
            translator.ensure_model(on_status=self.notify)
            self._offline = translator
            self._offline_ready = True
            self.notify("离线翻译引擎就绪")
        except Exception as exc:
            self.last_error = str(exc)
            self.notify(f"离线翻译暂未就绪:{exc}")
        finally:
            self._preparing.release()

    # ---------- 翻译 ----------

    def translate(self, text: str) -> Optional[str]:
        cleaned = (text or "").strip()
        if not cleaned:
            return None
        if self.source_lang == "cn" or self.original_only:
            return cleaned
        if self.engine == "none":
            return None
        try:
            result = self._dispatch(cleaned)
        except Exception as exc:
            self.fail_count += 1
            self.last_error = str(exc)
            if self.fail_count == 1 or self.fail_count % 10 == 0:
                self.notify(f"翻译失败,已保留原文:{exc}")
            return None
        if result:
            self.fail_count = 0
        return result

    def _dispatch(self, text: str) -> Optional[str]:
        if self.engine == "google":
            return self._google.translate(text, self.source_lang)
        if self.engine == "openai":
            return self._openai.translate(text, self.source_lang)
        if self.engine == "offline":
            if self._offline_ready and self._offline is not None:
                return self._offline.translate(text, self.source_lang)
            # 离线模型由流水线在后台准备,这里不做阻塞等待
            if self.online_fallback:
                return self._google.translate(text, self.source_lang)
            raise TranslateError("离线翻译模型尚未就绪,先显示原文")
        # auto:优先离线,不可用或失败时在线兜底
        if self._offline_ready and self._offline is not None:
            try:
                return self._offline.translate(text, self.source_lang)
            except Exception as exc:
                self._offline_ready = False
                self.last_error = str(exc)
                if not self.online_fallback:
                    raise
        if self.online_fallback:
            return self._google.translate(text, self.source_lang)
        raise TranslateError("离线翻译模型尚未就绪,先显示原文")

    def close(self) -> None:
        self._offline = None
